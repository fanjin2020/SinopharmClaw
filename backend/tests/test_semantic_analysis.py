"""业务知识、公式审核和真实问答链路的回归测试。"""

from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.applications import catalog, learning, metrics, periods, runtime, service
from app.gateway.applications.contracts import Application, Knowledge, Source

hr_data = fixtures.hr_data


def basic(name, field, operation="合计"):
    return dict(
        name=name,
        table="personnel_records",
        field=field,
        operation=operation,
        time_key="ledger_period",
        unit="元",
        aggregation={"time": "可加" if operation == "合计" else "重算", "organization": "可加" if operation == "合计" else "重算", "organization_basis": "测试数据按独占法人归属"},
    )


def definitions():
    compound = {"time": "重算", "organization": "重算", "organization_basis": "按相同范围重算分子和分母"}
    return [
        basic("营业额", "sales"),
        basic("成本额", "cost"),
        dict(name="毛利润", formula="营业额减去成本额", unit="元", aggregation=compound),
        dict(name="毛利率", aliases="销售毛利占比", formula="毛利润除以营业额乘以100", unit="%", aggregation=compound),
    ]


def test_decimal_graph_and_natural_formula():
    graph = metrics.Graph(definitions())
    assert graph.leaves("毛利率") == ["营业额", "成本额"]
    assert graph.value("毛利率", {"营业额": Decimal(80), "成本额": Decimal(20)}) == Decimal(75)
    assert graph.value("毛利率", {"营业额": 0, "成本额": 12}) is None
    assert graph.value("毛利率", {"营业额": 1}) is None
    for expr in ("[毛利率]+1", "[未知]+[成本额]", "sum([成本额])", "营业额 ** 2", "1/2"):
        items = definitions()
        items[2]["formula"] = expr
        with pytest.raises(ValueError):
            metrics.Graph(items)


def test_periods_and_invalid_filters():
    parsed = periods.parse("2026年第一季度按公司同比")
    assert (parsed.start, parsed.end, parsed.comparison) == (202601, 202604, "同比")
    assert parsed.baseline().start == 202501
    assert periods.parse("202601环比").baseline().start == 202512
    from datetime import date

    assert periods.parse("上季度", date(2026, 1, 1)).start == 202510
    assert periods.parse("本季度", date(2026, 6, 1)).start == 202604
    for bad in ("2026年13月", "明年前三季", "同比", "2026年3月至2月", "昨天"):
        with pytest.raises(ValueError):
            periods.parse(bad)


def test_metadata_only_inference_and_unique_key():
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("create table dept(department_id integer primary key,company_code text)")
        db.exec_driver_sql("create table workers(dept_id integer, salary numeric, birth_date date)")
        draft = catalog._scan(db, ["dept", "workers"], None, {}, False)
    hints = learning.infer(draft)
    assert hints["tables"]["workers"]["fields"]["salary"]["sensitive"]
    assert not draft["tables"]["workers"]["fields"]["salary"]["enabled"]
    assert any(x["column"] == "dept_id" and x["target"] == "department_id" and not x["enabled"] for x in hints["relations"])


async def prepare_app(data):
    users, _, sf = await fixtures.setup(data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="综合分析", user_ids=[uid])))["id"]
    sid = (await service.save_source(aid, Source(kind="database", name="测试库", connection="system-hr")))["id"]
    async with sf.begin() as db:
        for field in ["sales", "cost", "ledger_period"]:
            await db.execute(sa.text(f"alter table personnel_records add column {field} integer"))
        await db.execute(sa.text("update personnel_records set sales=case psncode when 'A' then 80 else 7000 end, cost=20, ledger_period=202601"))
    draft = await service.learn(aid, sid)
    table = draft["tables"]["personnel_records"]
    table["enabled"] = True
    for col in ["sales", "cost", "ledger_period"]:
        table["fields"][col]["enabled"] = True
    body = Knowledge(**{k: draft[k] for k in ("tables", "relations", "revision")}, metrics=definitions())
    await service.publish(aid, sid, body)
    return uid, aid, sid, sf, body


@pytest.mark.asyncio
async def test_published_metrics_scope_and_refresh(hr_data):
    uid, aid, sid, sf, body = await prepare_app(hr_data)

    async def ask(text, ctx=None):
        return await runtime.dispatch(uid, aid, text, "data", context=ctx)

    assert "deny" in await ask("2026年1月毛利率")
    await fixtures.grant_resources(sf, aid, sid, [uid], ["personnel_records"])
    one = await ask("2026年1月销售毛利占比")
    assert "75%" in one["answer"] and not one["export_allowed"]
    assert "75%" in (await ask("按公司呢", one["query_context"]))["answer"]
    assert "无可比" in (await ask("2026年一季度毛利率同比"))["answer"]
    assert "60元" in (await ask("202601毛利润"))["answer"]
    assert "7000" not in (await ask("2026年按公司营业额"))["answer"]
    assert "75%" not in (await ask("2026年只看北京地区毛利率"))["answer"]
    refreshed = await service.learn(aid, sid)
    assert len(refreshed["metrics"]) == 4
    assert "75%" in (await ask("2026年毛利率"))["answer"]
    assert "75%" in (await ask("2026年按月毛利率"))["answer"]
    assert "75%" in (await ask("2026年1月毛利率高于50%"))["answer"]
    assert "75%" not in (await ask("2026年1月毛利率高于90%"))["answer"]
    from sinopharm.persistence.governance import fields

    async with sf.begin() as db:
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions={"sales": ["aggregate"], "ledger_period": ["aggregate"]}))
    assert "deny" in await ask("2026年毛利率")
