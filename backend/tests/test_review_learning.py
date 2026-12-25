"""校验智能学习版本、字段试算及外库统计。用合成结构，不读取生产数据。"""

from copy import deepcopy

import pytest
import sqlalchemy as sa

from app.gateway.applications import catalog, learning_jobs, lineage, profiling


def make_source():
    def table(key):
        return dict(enabled=True, company_key=key, mode="code", fields={k: dict(type="TEXT", enabled=True) for k in ("code", "org", "dept", "id")})

    tables = {k: table("org") for k in ["cost", "person", "company", "other"]}

    def relation(a, b, name):
        return dict(left=a, right=b, column="code", target="id", enabled=True, route=name)

    edges = [relation("cost", "person", "人员"), relation("person", "company", "归属"), relation("person", "other", "承担")]
    return dict(tables=tables, relations=edges, metrics=[])


def test_explicit_path_never_silently_falls_back():
    raw = make_source()

    def locate(name):
        return catalog.scope_path(raw["tables"], raw["relations"], "cost", name)

    assert locate("人员")[0] == "person"
    assert locate("人员→归属")[0] == "company"
    assert locate("人员→承担")[0] == "other"
    for value in ("人员→失效", "人员→", "人员→归属→不存在"):
        with pytest.raises(ValueError):
            locate(value)
    raw["relations"][1]["enabled"] = False
    with pytest.raises(ValueError):
        locate("人员→归属")


def test_critical_contract_and_isolated_additions():
    old = make_source()
    old["tables"]["cost"].update(dept_key="dept", composite_keys=[["code", "dept"]])
    new = deepcopy(old)
    new["tables"]["cost"]["fields"]["extra"] = dict(enabled=False, type="TEXT")
    assert lineage.assess(old, new) == (set(), [])
    for field in ("composite_keys", "dept_key"):
        tmp = deepcopy(new)
        tmp["tables"]["cost"].pop(field)
        assert lineage.assess(old, tmp) is None


def test_snapshot_quality_and_denominators():
    from app.gateway.applications.profile_policy import budget, candidate, signature

    assert budget(-1, 1).mode == "bounded"
    assert budget(None, 1).mode == "bounded"
    assert budget(200000, 1).mode == "full"
    assert budget(200001, 1).mode == "bounded"
    assert budget(200000, 24).mode == "bounded"
    assert signature(dict(restricted=True), True) == {}
    p = signature(profiling.describe(100, 100, 100), True)
    assert len(p["features"]) == 8 and len(p["valid"]) == 8
    assert candidate({"numeric": True}, {"numeric": True}, p, p, "pay", "pay2") is None
    p = signature({**profiling.describe(100, 100, 100), "negative_rate": 0.1, "length_norm": 0.05}, True)
    field = {"numeric": True, "type": "NUMBER", "unit": "元", "sensitive": False}
    assert candidate(field, dict(field, unit="分"), p, p, "pay", "salary") is None
    assert candidate(field, field, p, {}, "pay", "salary") is None
    assert candidate(field, field, p, p, "pay", "pay2")["requires_review"]


@pytest.mark.parametrize("engine", ["postgresql", "mysql", "oracle", "dameng", "vastbase"])
def test_bounded_aggregate_has_no_raw_output(engine):
    from sqlalchemy.dialects import mysql, oracle, postgresql

    from app.gateway.applications.profile_policy import bounded_query

    dialect = {"oracle": oracle, "dameng": oracle, "mysql": mysql}.get(engine, postgresql).dialect()
    table = sa.table("pay", sa.column("wage"), schema="hr")
    sql = str(bounded_query(table, "wage", True, engine, 50000).compile(dialect=dialect)).lower()
    assert "count(" in sql and ("limit" in sql or "rownum" in sql or "fetch first" in sql)
    assert "order by" not in sql and "select *" not in sql


def test_cluster_bounds_and_input_stability():
    from app.gateway.applications.learning_jobs import semantic_groups

    keys = ["k" + str(i) for i in range(53)]
    vectors = {k: [1.0, 0.0] if j % 2 else [0.0, 1.0] for j, k in enumerate(keys)}
    groups = semantic_groups(keys, vectors)
    assert groups == semantic_groups(list(reversed(keys)), vectors)
    assert sorted(k for _, ks in groups for k in ks) == sorted(keys)
    assert all(len(ks) <= 24 and len({int(k[1:]) % 2 for k in ks}) == 1 for _, ks in groups)


@pytest.mark.parametrize("name", ["sc_column_profiles", "sc_router_conformal_states"])
def test_tables_in_migration_and_metadata(name):
    from importlib import import_module

    from sinopharm.persistence.evolution import TABLES

    mod = import_module("sinopharm.persistence.migrations.versions.0072_review")
    assert mod.down_revision == "0071_evolution"
    live = next(t for t in TABLES if t.name == name)
    db = sa.create_engine("sqlite://")
    with db.begin() as conn:
        mod.metadata.create_all(conn)
        assert set(live.c.keys()) == {r["name"] for r in sa.inspect(conn).get_columns(name)}
        mod.metadata.drop_all(conn)
        assert not sa.inspect(conn).has_table(name)


@pytest.mark.asyncio
async def test_approved_scope_is_used_in_trial(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.gateway.applications import service

    raw = make_source()
    raw["metrics"] = [dict(name="费用", table="cost", field="amount", route="人员→承担")]

    @asynccontextmanager
    async def session():
        yield object()

    async def source(*args):
        return dict(published=None, draft=raw)

    monkeypatch.setattr(service.database, "require_session_factory", lambda: session)
    monkeypatch.setattr(service, "source_row", source)
    monkeypatch.setattr(service, "reviewed", lambda row, body: raw)
    report = await service.inspect_rules("a", "s", SimpleNamespace(samples={"费用": "12"}))
    assert "other" in str(report) and "company" not in str(report)


def test_wide_table_recovery_and_dependencies():
    cols = [f"v{i:04d}" for i in range(1500)]
    table = {"fields": {c: dict(type="TEXT") for c in cols}}
    table["fields"][cols[0]]["time_key"] = cols[-1]
    for size in (200, 1500):
        b = learning_jobs.RequestBody(table="sheet", columns=cols[:size], revision=1)
        groups = learning_jobs.cluster(table, b.columns)
        assert sum(len(ks) for _, ks in groups) == size
        assert all(len(ks) <= 24 for _, ks in groups)
        assert learning_jobs.plan_review(table, groups, b) == [cols[0]]
        assert learning_jobs.fingerprint("a", "s", "u", b, table, "model1") != learning_jobs.fingerprint("a", "s", "u", b, table, "model2")


@pytest.mark.asyncio
async def test_profile_snapshots_require_same_source_and_explicit_changes():
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.gateway.applications.profile_policy import snapshots
    from sinopharm.persistence.evolution import profiles

    engine = create_async_engine("sqlite+aiosqlite://")
    body = SimpleNamespace(table="staff")
    cfg = dict(app_id="demo", id="source", config={"connection": "postgresql", "database": "hr"})
    field = dict(type="INTEGER", numeric=True, unit="元")

    async def record(db, key, changes, restricted=False):
        fields = {key: field}
        src = dict(cfg, draft=dict(tables={"staff": {"fields": fields}}, changes=changes))
        data = {key: {"restricted": True} if restricted else dict(restricted=False, null_rate=0, distinct_rate=0.4, negative_rate=0.02, month_rate=0, sample_size=32)}
        await snapshots(db, src, body, fields, data, "full", None)
        return data[key]

    try:
        async with engine.begin() as db:
            await db.run_sync(profiles.create)
            await record(db, "pay", {})
            changes = {"added": ["staff.wage"], "removed": ["staff.pay"]}
            assert (await record(db, "wage", changes))["review_candidates"][0]["previous"] == "pay"
            cfg["config"]["database"] = "other"
            assert "review_candidates" not in await record(db, "wage", changes)
            await record(db, "secret", {}, True)
            saved = (await db.execute(sa.select(profiles.c.summary).where(profiles.c.column_name == "secret"))).scalar_one()
            assert saved == {"restricted": True}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_model_profile_hints_require_current_large_full_non_sensitive_profile():
    from types import SimpleNamespace

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.gateway.applications.profile_policy import model_hints, snapshots
    from sinopharm.persistence.evolution import profiles

    field = {"type": "INTEGER", "numeric": True, "unit": ""}
    fields = {key: dict(field) for key in ("period", "segment", "reserved", "private", "old")}
    fields["private"]["sensitive"] = True
    table = {"fields": fields, "company_key": "segment"}
    source = dict(app_id="demo", id="source", revision=2, config={"connection": "postgresql", "database": "hr"}, draft={"tables": {"data": table}})
    body = SimpleNamespace(table="data")
    result = dict(restricted=False, null_rate=0.3, distinct_rate=0.08, month_rate=0.99, sample_size=123, negative_rate=0.31, exact_value="只限本次测试")
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as db:
            await db.run_sync(profiles.create)
            await snapshots(db, {**source, "revision": 1}, body, fields, {"old": result.copy()}, "full", None)
            await snapshots(db, source, body, fields, {"reserved": result.copy()}, "bounded", 50000)
            await snapshots(db, source, body, fields, {k: result.copy() for k in ("period", "segment", "private")}, "full", None)
            hints = await model_hints(db, source, body.table, table, list(fields))
            assert hints == {"period": ["空值较多，请确认缺失口径", "重复值较多，请核对是否属于分类", "多数值符合年月格式"]}
            assert await model_hints(db, {**source, "app_id": "another"}, body.table, table, list(fields)) == {}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_published_terms_only_reuse_same_app_valid_compatible_dictionary():
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.gateway.applications.learning_jobs import published_terms
    from sinopharm.persistence.applications import app_sources

    table = {"fields": {"amount": {"type": "INTEGER"}, "time": {"type": "DATE"}}}
    cfg = {"connection": "postgresql"}
    source = dict(app_id="demo", id="original", kind="database", config=cfg, published=None)

    def peer(key, app="demo", label="已审金额", stale=False):
        reviewed = dict(enabled=True, fields={"amount": dict(type="INTEGER", label=label, aliases="审核别名", enabled=True), "time": dict(type="TEXT", label="错型时间", enabled=True)})
        checked = datetime.now(UTC) - timedelta(days=4 if stale else 0)
        return dict(app_id=app, id=key, name=key, kind="database", config=cfg, enabled=True, published=dict(scanned_at=checked.isoformat(), tables={"data": reviewed}))

    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as db:
            await db.run_sync(app_sources.create)
            await db.execute(app_sources.insert(), [peer("approved"), peer("unrelated", app="other", label="不应看到"), peer("stale", label="已过期", stale=True)])
            assert await published_terms(db, source, "data", table, ["amount", "time"]) == {"amount": ("审核别名", "已审金额")}
            await db.execute(app_sources.insert(), peer("conflict", label="其他业务含义"))
            assert await published_terms(db, source, "data", table, ["amount", "time"]) == {}
    finally:
        await engine.dispose()


def test_metric_review_tracks_nested_base_filter_and_external_dependencies():
    items = [
        dict(name="工资", table="staff", field="amount", time_key="month", filters=[dict(field="valid", op="=", value="Y")]),
        dict(name="人数", table="staff", field="cnt"),
        dict(name="人均", formula="[工资]/[人数]"),
        dict(name="预算", table="cost", field="cap"),
        dict(name="差距", formula="[预算]-[人均]"),
    ]
    table = {"_metrics": items}
    body = learning_jobs.RequestBody(table="staff", columns=["amount", "cnt"], revision=1, cores=["month"])
    groups = [("a", ["amount"]), ("b", ["cnt"])]
    notes = learning_jobs.metric_review(table, groups, body)
    assert any("人均" in n and "valid" in n and "不同批次" in n for n in notes)
    assert any("差距" in n and "其他表" in n for n in notes)
    body.cores = ["month", "valid", "cnt"]
    assert learning_jobs.metric_review(table, groups, body) == ["差距（涉及其他表）"]
    items.append(dict(name="未知", formula="[未定义]+1"))
    assert "冲突" in learning_jobs.metric_review(table, groups, body)[0]
