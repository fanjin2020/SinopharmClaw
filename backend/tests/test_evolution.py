"""使用虚拟口径复核学习、调度和交付，不接生产来源。"""

from decimal import Decimal
from types import SimpleNamespace

import pytest
import test_skill_studio as studio
from fastapi import HTTPException


def test_slot_preservation():
    from app.gateway.skill_studio.execution import parameters

    orgs = [SimpleNamespace(code="A01", name="青岚公司"), SimpleNamespace(code="B01", name="远帆公司")]

    def read(q):
        return parameters(q, ["人工成本月报", "人工成本"], organizations=orgs)

    x = read("帮我看一下青岚公司 2026 年 1 月至 9 月的人工成本同比")
    assert (x.month, x.end_month, x.comparison, x.companies) == ("2026-01", "2026-09", "同比", ["A01"])
    assert read("2026-10 除远帆之外我能看的公司人工成本合计").companies == ["A01"]
    assert read("远帆 2026年十月 人工成本").companies == ["B01"]
    for q in ["只看骨干", "不含奖金", "不要查", "公司=C01", "排除远帆和青岚", "关闭弹窗", "一月至三月", "公司=A01或者远帆"]:
        with pytest.raises(HTTPException):
            read("2026-10 人工成本 " + q)


def test_breakdown():
    from app.gateway.skill_studio.compute import split_change

    assert split_change(1000, 100, 1320, 110) == (110, 210)
    assert sum(split_change(1000, 100, 1320, 110, method="lmdi")) == Decimal(320)
    assert split_change(1000, 0, 1100, 3) is None
    assert split_change(-1, 1, 5, 1, method="lmdi") is None


def test_cosmetic_and_technical_columns():
    from app.gateway.applications.lineage import dependency_graph, projection

    raw = {"tables": {"s": {"enabled": True, "company_key": "co", "fields": {"co": {"enabled": True, "type": "TEXT"}, "amount": {"enabled": True, "aliases": ["cost"]}, "unused": {"enabled": False}}}}, "metrics": []}
    from copy import deepcopy

    next_version = deepcopy(raw)
    del next_version["tables"]["s"]["fields"]["unused"]
    next_version["tables"]["s"]["fields"]["amount"]["aliases"] = []
    assert projection(raw) == projection(next_version)
    next_version["tables"]["s"]["fields"]["amount"]["minimum"] = 2
    assert projection(raw) != projection(next_version)
    assert dependency_graph(raw) is not None


def test_prior_and_probabilities():
    from app.enterprise.router_v3.experimental import calibrate, score

    assert score([0] * 8) == 0
    assert 0 < score([1] * 8) <= 1
    assert calibrate([0.99], 0.99, 0.99, None) is None


def test_safe_sketch():
    from app.gateway.applications.profiling import describe

    assert not describe(100, 100, 100, valid_month=0)["month"]
    assert describe(100, 100, 99, valid_month=98)["month"]
    assert describe(100, 99, 99, risky=1)["restricted"]
    assert not describe(0, 0, 0)["unique_candidate"]


def test_reporting_gate():
    from app.enterprise.router_v3.regression_gate import check

    item = dict(golden_acc=1, dag_f1=1, cases_pass_rate=1, regression_fix_rate=0.89, recurrence_rate=0.015, auth_leak_count=0, invalid_json_count=0, p95_ms=20)
    assert not check(item, item)["passed_gate"]


hr_data = studio.hr_data


@pytest.mark.asyncio
async def test_multimonth_and_comparison(hr_data, monkeypatch):
    from app.gateway.skill_studio.contracts import Trial

    uid, app, _, _, body = await studio.setup(hr_data, monkeypatch)
    body = body.model_copy(update={"steps": [body.steps[0].model_copy(update={"chart": "trend"})]})
    result = await studio.assets.run(uid, app, body, Trial(month="2026-01", end_month="2026-02", comparison="环比"))
    values = {(c["kind"], c["period"]): c["value"] for c in result["cells"]}
    assert values["base", "2026-01"] == "80"
    assert ("base", "2026-02") in values
    assert values["rate", "2026-01"] is None
    assert len(set(c["id"] for c in result["cells"])) == len(result["cells"])


@pytest.mark.asyncio
async def test_current_policy_applies_to_report_months_only(hr_data, monkeypatch):
    from app.gateway.skill_studio import delivery
    from app.gateway.skill_studio.contracts import Reference, Trial

    uid, app, _, _, body = await studio.setup(hr_data, monkeypatch)
    ref = Reference(dataset="rules", document="sales", edition="经营统计制度", valid_from="2026-01", valid_until="2026-02")
    await delivery.register("admin", app, ref, True)
    body = body.model_copy(update={"steps": body.steps[:1], "references": [ref]})

    async def lookup(who, reference):
        assert who == uid and reference == ref
        return {"title": reference.edition, "page": 1, "fingerprint": "verified"}

    monkeypatch.setattr(delivery, "lookup", lookup)
    for comparison in ("同比", "环比"):
        trial = Trial(month="2026-01", end_month="2026-02", comparison=comparison)
        result = await studio.assets.run(uid, app, body, trial)
        assert result["citations"][0]["title"] == ref.edition
        assert {c["period"] for c in result["cells"]} == {"2026-01", "2026-02"}
        with pytest.raises(HTTPException) as exc:
            await studio.assets.run(uid, app, body, trial.model_copy(update={"end_month": "2026-03"}))
        assert exc.value.status_code == 409


def test_composite_scope():
    import sqlalchemy as sa

    from app.gateway.applications.execute import department_filter

    db = sa.create_engine("sqlite://")
    table = sa.table("sample", sa.column("org"), sa.column("dept"))
    row = {"_department_ids": {"a1", "b2"}, "_department_map": {"a": [("a1", "1"), ("a2", "2")], "b": [("b1", "1"), ("b2", "2")]}}

    def condition(mapping):
        return department_filter(row, {"a": "A", "b": "B"}, table.c.org, table.c.dept, mapping, {"a", "b"})

    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE sample(org TEXT, dept TEXT)")
        conn.exec_driver_sql("INSERT INTO sample VALUES ('A','1'),('A','2'),('B','1'),('B','2')")
        assert conn.execute(sa.select(table).where(condition({}))).all() == [("A", "1"), ("B", "2")]
        with pytest.raises(ValueError):
            condition({"a1": "xx", "a2": "XX"})


def test_parallel_and_policy():
    from app.gateway.skill_studio import delivery, parallel
    from app.gateway.skill_studio.contracts import Reference

    ref = Reference(dataset="kb", document="d", edition="例", valid_from="2026-01", valid_until="2026-11", condition=dict(clause="第十条", asset_id="a", op="gt", threshold="15", unit="元"))
    docs = [{}]
    info = [dict(org=[("a", "A"), ("b", "B")], unit="元")] * 2
    item = dict(id="s1.1", group="A", unit="元", kind="base", asset_id="a", value="16", state="value")
    delivery.signals(SimpleNamespace(references=[ref]), [item, dict(item, id="s1.2", value=None, state="unavailable")], docs)
    assert docs[0]["review"] == ["s1.1"]
    results = [dict(companies=["A", "B"], cells=[item]), dict(companies=["A", "B"], cells=[dict(item, group="B", value="0")])]
    aligned = parallel.align(info, results)
    assert aligned[1]["values"][0]["value"] is None and aligned[1]["values"][1]["value"] == "0"
    results[1]["companies"] = ["A"]
    with pytest.raises(HTTPException):
        parallel.align(info, results)


@pytest.mark.asyncio
async def test_resume_and_aggregate_review(hr_data, monkeypatch):
    import json

    from app.gateway.applications import learning_jobs as j
    from app.gateway.dispatching import diagnostics as d
    from app.gateway.dispatching.engine import Agent
    from sinopharm.persistence.intelligence_router import traces

    uid, _, app, sid, sf, _, _ = await studio.fixtures.prepare(hr_data, monkeypatch)
    async with sf() as db:
        row = await j.source_row(db, app, sid)
    body = j.RequestBody(table="rows", columns=["orders"], revision=row["revision"], cores=["period"])
    calls = []

    async def invoke(payload):
        calls.append(payload)
        return json.dumps({"fields": {"orders": "订单数量"}})

    monkeypatch.setattr(j.learning, "_invoke", invoke)
    job = await j.run(app, sid, uid, body)
    page = body.model_copy(update={"job": job["job"], "position": 0, "consent": True})
    assert (await j.run(app, sid, uid, page))["fields"]["orders"]["label"] == "订单数量"
    assert (await j.run(app, sid, uid, body))["batches"][0]["status"] == "done"
    await j.run(app, sid, uid, page)
    assert len(calls) == 1 and "period" in calls[0]["context"]["keys"]
    a = Agent("agent", app, "测试", "", {"sample": "测试"})
    async with sf.begin() as db:
        await db.execute(traces.insert().values(id="test-run", user_id=uid, thread_id="test", agent_id="agent", skill="sample", context={"app": app}, state="clarify", version="", score=0))
    view = await d.report([a], build=True)
    assert len(view["stages"]) == 6 and view["count"] == 1 and len(view["practice"]) == 30
    assert (await d.report([]))["tasks"] == []
    await d.finish([a], uid, view["tasks"][0]["id"])
    assert (await d.report([a]))["tasks"] == []


def test_embedded_delivery():
    import io
    import zipfile

    from app.gateway.skill_studio import charts, delivery
    from app.gateway.skill_studio.contracts import Blueprint

    b = Blueprint(title="成本分析", purpose="对账", steps=[dict(asset_id="t", version=1, chart="trend")])
    data = dict(proof="k", cells=[dict(id="s1." + str(i), asset_id="t", version=1, group="", period=f"2026-0{i}", unit="元", value=str(i), state="value", label="总计") for i in range(1, 5)])
    chart = charts.specs(b, data["cells"])[0]
    with zipfile.ZipFile(io.BytesIO(delivery.render(b, 1, data, "xlsx"))) as z:
        assert any(p.startswith("xl/charts/") for p in z.namelist())
    if charts.image(chart) is None:
        pytest.skip("环境未安装可用中文字体")
    with zipfile.ZipFile(io.BytesIO(delivery.render(b, 1, data, "docx"))) as z:
        assert any(p.startswith("word/media/") for p in z.namelist())
    assert b"/Image" in delivery.render(b, 1, data, "pdf")


@pytest.mark.asyncio
async def test_authorized_pair_and_revocation(hr_data, monkeypatch):
    import sqlalchemy as sa

    from app.gateway.applications import federation
    from app.gateway.skill_studio import access, assets, parallel, release, workflow
    from app.gateway.skill_studio.contracts import Apply, Asset, Case, Decision, Trial
    from sinopharm.persistence.agents.model import AgentRow
    from sinopharm.persistence.applications import app_agents, app_sources, app_users
    from sinopharm.persistence.organization.role_scope import assigned_roles
    from sinopharm.persistence.studio import events

    uid, app, other, sf, template = await studio.setup(hr_data, monkeypatch)
    async with sf.begin() as db:
        role = await db.scalar(assigned_roles(uid, other))
        sid = await db.scalar(sa.select(app_sources.c.id).where(app_sources.c.app_id == other))
    await access.grant("admin", other, role, ["author"])
    right = await assets.register("admin", other, Asset(name="有效单量", meaning="测试单据", source_id=sid, metric="有效单量"))

    async def verified(*args):
        return "policy"

    monkeypatch.setattr(release, "scan", verified)

    async def publish(aid, agent, asset):
        async with sf.begin() as db:
            db.add(AgentRow(id=agent, user_id=uid, name=agent, config={}))
            await db.flush()
            await db.execute(app_agents.insert().values(agent_id=agent, app_id=aid, all_members=False))
        step = template.steps[0].model_copy(update={"asset_id": asset, "group": "公司"})
        body = template.model_copy(update={"steps": [step], "cases": [Case(month="2026-01")]})
        draft = await workflow.save(uid, aid, body)
        key = draft["id"]
        await workflow.test(uid, aid, key, 1, Trial(month="2026-01"))
        ticket = await release.submit(uid, aid, key, Apply(revision=1, agent_id=agent, ticket="try-" + agent))
        for action in ("approve", "publish"):
            await release.decide("operator", aid, ticket["id"], Decision(action=action, reason="隔离测试"), admin=True)
        return parallel.Target(app=aid, agent=agent, key=key)

    left = await publish(app, "sales", template.steps[0].asset_id)
    right = await publish(other, "orders", right["id"])
    body = parallel.Compare(left=left, right=right, month="2026-01")
    assert len(await parallel.choices(uid)) == 2
    result = await parallel.compare(uid, body)
    assert [x["value"] for x in result["rows"][0]["values"]] == ["80", "4"]
    assert not result["suggest"]
    previous_rules = (await federation.listing(left.app))["rules"]
    with pytest.raises(HTTPException, match="不足十次"):
        await parallel.propose(uid, body)
    async with sf.begin() as db:
        pair = await db.scalar(sa.select(events.c.target).where(events.c.operation == "parallel"))
        for _ in range(9):
            await access.log(db, uid, left.app, "parallel", pair)
    key = (await parallel.propose(uid, body))["id"]
    assert (await parallel.propose(uid, body))["id"] == key
    reversed_pair = body.model_copy(update={"left": body.right, "right": body.left})
    assert (await parallel.propose(uid, reversed_pair))["id"] == key
    catalog = await federation.listing(left.app)
    assert catalog["rules"] == previous_rules
    [candidate] = catalog["proposals"]
    assert candidate["id"] == key and not candidate["stale"]
    assert (await federation.listing(right.app))["proposals"] == [candidate]
    rules = federation.Definition(name="每单销售额", unit="元/单", roles=[catalog["roles"][0]["id"]], formula="[A]/[B]", parts=candidate["parts"])
    await federation.save(left.app, rules, proposal=key)
    catalog = await federation.listing(left.app)
    assert catalog["proposals"] == []
    assert (await federation.listing(right.app))["proposals"] == []
    [added] = [rule for rule in catalog["rules"] if rule["id"] not in {prior["id"] for prior in previous_rules}]
    assert not added["active"]
    with pytest.raises(HTTPException, match="已办理"):
        await federation.save(left.app, rules, proposal=key)
    async with sf.begin() as db:
        await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
    with pytest.raises(HTTPException):
        await parallel.compare(uid, body)
    with pytest.raises(HTTPException):
        await parallel.propose(uid, body)


def test_chinese_period_and_alias_switch():
    from app.gateway.dispatching import engine
    from app.gateway.skill_studio import followup, slots

    orgs = [SimpleNamespace(code="A01", name="青岚公司"), SimpleNamespace(code="B01", name="远帆公司")]

    def parse(s):
        return slots.parameters(s, ["人工成本月报", "人工成本"], organizations=orgs, unit="元")

    assert parse("青岚和远帆两家 2026 年 1 月人工成本总计").companies == ["A01", "B01"]
    assert parse("查询青岚 2026 年 5 月人工成本，金额用元").month == "2026-05"
    with pytest.raises(HTTPException):
        parse("查询青岚 2026 年 5 月人工成本，金额用万元")
    assert parse("人工成本月报，2026 年 10 月，青岚和 A01").companies == ["A01"]
    assert followup.change("换成 2026 年 11 月", "2026-10", ["A01"]).month == "2026-11"
    assert followup.change("改成远帆", "2026-10", ["A01"], organizations=orgs).companies == ["B01"]
    assert followup.change("这次把青岚也去掉", "2026-10", ["A01"], organizations=orgs) is None
    assert followup.change("按部门拆一下", "2026-10", ["A01"], organizations=orgs) is None
    assert engine.route("取消刚才那份人工成本月报", [engine.Agent("a", "hr", "人力", "", {"test": "人工成本月报"})]).state == "cancelled"


@pytest.mark.asyncio
async def test_reviewed_aliases_expand_only_explicit_same_source_lists(monkeypatch):
    from app.gateway.applications import experiences, federation

    version = federation.signature({})
    aliases = [
        {"alias": "实收", "metric": "销售额", "source_id": "sales", "signature": version},
        {"alias": "有效单", "metric": "有效单量", "source_id": "sales", "signature": version},
        {"alias": "计划额", "metric": "计划销售额", "source_id": "plan", "signature": version},
    ]

    class Db:
        async def execute(self, stmt):
            return self

        def mappings(self):
            return self

        def all(self):
            return aliases

    source = [{"id": "sales", "permissions": {"reader"}, "published": {}}]
    assert await experiences.expand(Db(), "finance", "上月实收、有效单", source, None) == {"source": "sales", "text": "上月销售额、有效单量"}
    assert "deny" in await experiences.expand(Db(), "finance", "上月实收和计划额", source, None)
    assert "deny" in await experiences.expand(Db(), "finance", "上月实收除以有效单", source, None)
    aliases[1]["signature"] = "v-old"
    assert "deny" in await experiences.expand(Db(), "finance", "上月实收和有效单", source, None)


def test_training_labels_are_never_features():
    from app.enterprise.router_v3 import experimental
    from app.gateway.dispatching.engine import Agent

    a = Agent("test", "one", "演练", "", {"k1": "月度人工成本", "k2": "订单信息"})
    options = dict(agents=[a], text="订单信息", encoded=[])
    pair = experimental.compare(**options, training_target="test/k1")
    normal = experimental.compare(**options)
    assert [v for _, v in pair] == [1, 0]
    assert normal["target"] == "test/k2" and normal["features"] == pair[1][0]


def test_semantic_neighbors_cross_alphabetical_pages():
    from app.gateway.applications.learning_jobs import semantic_groups

    names = ["a_total", *(f"m{i:03}" for i in range(260)), "z_total"]
    vectors = {name: (1, 0) if name.endswith("total") else (0, 1) for name in names}
    groups = semantic_groups(names, vectors)
    assert any(set(names) == {"a_total", "z_total"} for _, names in groups)
    assert sorted(k for _, names in groups for k in names) == names
    assert all(len(names) <= 24 for _, names in groups)


def test_profiles_share_bounded_scan_without_exporting_samples():
    import sqlalchemy as sa
    from sqlalchemy.dialects import mysql, oracle, postgresql

    from app.gateway.applications import profile_policy

    table = sa.table("sc_profile", sa.column("a"), sa.column("b"))
    for name, dialect in [("postgresql", postgresql.dialect()), ("vastbase", postgresql.dialect()), ("oracle", oracle.dialect()), ("mysql", mysql.dialect()), ("dameng", oracle.dialect())]:
        stmt = profile_policy.batched_query(table, {"a": True, "b": False}, name, 50_000)
        sql = str(stmt.compile(dialect=dialect)).lower()
        assert sql.count("from sc_profile") == 1 and len(stmt.selected_columns) == 17
    assert profile_policy.restricted_field("employee_email", {"label": "联系渠道"})
    assert profile_policy.restricted_field("custom", {"label": "身份证号"})
    assert not profile_policy.restricted_field("serial_number", {"label": "业务流水号"})
