"""逐格核对同一轮的同源合读与原始单月读取，使用隔离的 SQLite 和模拟分页接口。"""

import json
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_skill_studio as studio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.applications import analysis, catalog, execute, periods, planner, query_budget
from app.gateway.skill_studio import assets
from app.gateway.skill_studio.contracts import Trial

hr_data = studio.hr_data


def _source(kind):
    fields = {key: {"numeric": key in ("amount", "month"), "type": "INTEGER" if key in ("amount", "month") else "TEXT"} for key in ("company", "person", "month", "amount")}
    metrics = [dict(name=name, table="rows", field="amount", time_key="month", time_mode="年月", operation=op) for name, op in (("金额", "合计"), ("均值", "平均值"), ("笔数", "非空数"))]
    metrics[0].update(unit="元", units=dict(storage="分", display="元", precision=2))
    table = dict(fields=fields, enabled=True, mode="code", company_key="company")
    cfg = dict(connection="sqlite", company_map={"甲": "A"}, company_field="company", page_param="page", size_param="size", page_size=25, snapshot_field="version", path="items")
    return dict(kind=kind, id="s", app_id="app", config=cfg, published=dict(tables={"rows": table}, relations=[], metrics=metrics), minimum_people=2, studio_person_key="person")


def _year():
    return [planner.Plan((key,), month, False, "公司", {key: None}, (key,), False) for month in periods.Period(202501, 202701).months() for key in ("金额", "均值", "笔数")]


def _records():
    # 1 月为真实零，2 月有重复人员，3 月含空值，4 月缺少人员键，5 月无本公司记录。
    records = []
    for month in periods.Period(202501, 202701).months():
        for person, amount in (("p1", 0), ("p2", 0 if month.start == 202501 else 5)):
            if person == "p2":
                person = {202502: "p1", 202504: " "}.get(month.start, person)
                if month.start == 202503:
                    amount = None
            records.append(dict(id=len(records), company="B" if month.start == 202505 else "A", person=person, month=month.start, amount=amount))
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["database", "api"])
async def test_full_year_matches_individual_months(monkeypatch, kind):
    row, plans, records, scope = _source(kind), _year(), _records(), {"u": "甲"}
    requests = []
    statements = []
    engine = create_async_engine("sqlite+aiosqlite://")

    async def page(row, *, params):
        number = params["page"]
        requests.append(number)
        return json.dumps(dict(version="v1", items=records[(number - 1) * 25 : number * 25], total=len(records)))

    @asynccontextmanager
    async def connect(row):
        async with engine.connect() as conn:
            yield conn, None

    def counted(*args):
        requests.append("sql")
        statements.append(args[2])

    monkeypatch.setattr(catalog, "connection", connect)
    monkeypatch.setattr(execute, "_fetch", page)
    try:
        if kind == "database":
            async with engine.begin() as conn:
                await conn.execute(sa.text("CREATE TABLE rows (company TEXT, person TEXT, month INTEGER, amount INTEGER)"))
                await conn.execute(sa.text("INSERT INTO rows VALUES (:company, :person, :month, :amount)"), records)
            sa.event.listen(engine.sync_engine, "before_cursor_execute", counted)
        reference = [await analysis.collect(row, plan, scope) for plan in plans]
        assert len(requests) == (72 if kind == "database" else 144)
        requests.clear()
        with query_budget.measure_reads() as measured:
            actual = await analysis.collect_batch(row, plans, scope)
        assert actual == reference
        assert actual[0][(202501, 202502)]["金额"] == {"甲": Decimal(0)}
        assert all(next(iter(result.values()))["金额"] == {"甲": None} for result in actual[3:15:3])
        assert actual[15][(202506, 202507)]["金额"] == {"甲": Decimal("0.05")}
        assert actual[16][(202506, 202507)]["均值"] == {"甲": Decimal("2.5")}
        assert requests == (["sql"] * 3 if kind == "database" else [1, 2])
        assert measured.requests == len(requests)
        if kind == "database":
            assert all("UNION ALL" not in sql and "CASE" in sql for sql in statements[-3:])
            # 非连续、逆序及跨年月份只读指定切片。按公司或不分组都须保留本月的人数阈值。
            for group in ("公司", ""):
                selected = [replace(plans[i], group=group) for i in (69, 3, 0, 15)]
                expected = [await analysis.collect(row, plan, scope) for plan in selected]
                assert await analysis.collect_batch(row, selected, scope) == expected
            with pytest.raises(ValueError, match="分组超过"):
                await analysis.collect_batch({**row, "_breakdown_limit": 0}, selected, scope)
        assert measured.p95_ms >= 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_snapshot_change_and_period_gap(monkeypatch):
    row, records = _source("api"), _records()
    plans = [_year()[0], _year()[-1]]
    calls = []

    async def page(row, *, params):
        number = params["page"]
        calls.append(number)
        return json.dumps(dict(version=number if len(calls) <= 2 else 3, items=records[(number - 1) * 25 : number * 25], total=len(records)))

    monkeypatch.setattr(execute, "_fetch", page)
    with pytest.raises(ValueError, match="快照"):
        await analysis.collect_batch(row, plans, {"u": "甲"})
    results = await analysis.collect_batch(row, plans, {"u": "甲"})
    assert [list(result) for result in results] == [[(202501, 202502)], [(202612, 202701)]]
    assert calls == [1, 2, 1, 2]
    with pytest.raises(ValueError):
        await analysis.collect_batch(row, [replace(plans[0], period=periods.Period(202501, 202503))], {"u": "甲"})
    assert calls == [1, 2, 1, 2]


@pytest.mark.asyncio
async def test_only_equal_disclosure_rules_reuse_the_same_result(monkeypatch):
    row, plan = _source("api"), _year()[15]
    records = [r for r in _records() if r["month"] == 202506]
    calls = []

    async def page(row, *, params):
        calls.append(params["page"])
        return json.dumps(dict(version="v1", items=records, total=2))

    monkeypatch.setattr(execute, "_fetch", page)
    policies = [(2, "person"), (3, "person"), (2, "person")]
    first, suppressed, repeated = await analysis.collect_batch(row, [plan] * 3, {"u": "甲"}, policies=policies)
    assert calls == [1]
    assert first == repeated == {(202506, 202507): {"金额": {"甲": Decimal("0.05")}}}
    assert suppressed == {(202506, 202507): {"金额": {"甲": None}}}


@pytest.mark.asyncio
async def test_hr_union_keeps_each_month_inside_approved_departments(hr_data, monkeypatch):
    uid, app, _, sf, body = await studio.setup(hr_data, monkeypatch)
    months = ("2026-01", "2026-02", "2025-01", "2025-02")
    async with sf() as db:
        selected = [(await assets.prepare(db, uid, app, body.steps[:1], Trial(month=month)))[0][0] for month in months]
    source, scope = selected[0].row, selected[0].scope
    plans = [item.plan for item in selected]
    reference = [await analysis.collect(source, plan, scope) for plan in plans]
    with query_budget.measure_reads() as measured:
        actual = await analysis.collect_batch(source, plans, scope)
    assert actual == reference
    assert actual[0][(202601, 202602)]["营业额"] == {"": Decimal(80)}
    assert measured.requests == 1
    denied = await analysis.collect_batch({**source, "_department_ids": frozenset()}, plans, scope)
    assert all(next(iter(result.values()))["营业额"] == {"": None} for result in denied)


@pytest.mark.asyncio
async def test_pending_month_and_changed_source_stop_delivery(hr_data, monkeypatch, caplog):
    uid, app, _, sf, body = await studio.setup(hr_data, monkeypatch)
    trial = Trial(month="2026-01")
    with caplog.at_level("INFO", logger=assets.__name__):
        report = await assets.run(uid, app, body, trial)
    assert [c["value"] for c in report["cells"]] == ["80", "20"]
    assert any("requests=2 " in record.message and "request_p95_ms=" in record.message for record in caplog.records)
    async with sf() as db:
        plans, _ = await assets.prepare(db, uid, app, body.steps[:1], trial)
    plan = plans[0]
    altered = replace(plan, row={**plan.row, "columns": {}})
    with pytest.raises(HTTPException) as changed_scope:
        await assets.extract_all({"2026-01": [plan, altered]})
    assert changed_scope.value.status_code == 409
    pending = replace(plan, info={**plan.info, "closed_through": "2025-12"})
    result = await assets.extract_all({"2026-01": [pending]})
    assert result == {("2026-01", plan.info["id"]): [("", "pending", None)]}

    original = analysis.collect_batch

    async def changed(*args, **kwargs):
        result = await original(*args, **kwargs)
        from sinopharm.persistence.applications import app_sources

        async with sf.begin() as db:
            await db.execute(app_sources.update().where(app_sources.c.id == plan.row["id"]).values(revision=plan.row["revision"] + 1))
        return result

    monkeypatch.setattr(analysis, "collect_batch", changed)
    with pytest.raises(HTTPException) as err:
        await assets.extract_all({"2026-01": [plan]})
    assert err.value.status_code == 409
