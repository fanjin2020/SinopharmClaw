"""调度闭环回归。所有用例使用临时授权目录与临时数据库。"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from test_light_router import demo

from app.enterprise.router_v3 import embedder, routing, slm_planner
from app.enterprise.router_v3.schemas import Plan, Step
from app.gateway.dispatching import engine, manager, runtime
from sinopharm.persistence.intelligence_router import models, traces

hr_data = fixtures.hr_data


def policy(**kwargs):
    return manager.Policy(router_v3=True, **kwargs)


def test_exact_survives_semantics_and_revocation(monkeypatch):
    agents = demo()
    model = engine.train([dict(question="预算完成情况", agent_id="fin", app_id="fin", skill="sales")])
    model["semantic"] = True
    monkeypatch.setattr(embedder, "scores", lambda *args: {"fin/sales": 0.65, "hr/staff": 0.99})
    pick = engine.route("预算完成情况", agents, model=model)
    assert (pick.agent, pick.skill, pick.exact) == ("fin", "sales", True)
    assert not engine.route("预算完成情况", agents[:1], model=model).skill


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,state",
    [
        ("不要统计工资总额", "cancelled"),
        ("先别查员工人数", "cancelled"),
        ("不用了", "cancelled"),
        ("停止查询", "cancelled"),
        ("撤销刚才的任务", "cancelled"),
        ("前一个呢", "clarify"),
        ("再算一次吧", "clarify"),
        ("请按季度", "clarify"),
        ("其中女性多少？", "clarify"),
    ],
)
async def test_no_execution_even_with_anchor_and_planner(text, state, monkeypatch):
    agents = demo()

    async def forbidden(*args, **kwargs):
        pytest.fail("取消和缺少前文时不能进入模型规划")

    monkeypatch.setattr(slm_planner, "plan_with_local_slm", forbidden)
    anchor = Plan(mode="single", steps=[Step(step_id="s1", target="hr::hr::pay", source_kind="skill")])
    result = await routing.select(text, agents, policy(local_planner=True), anchor=anchor)
    assert result.state == state and not result.agent and not result.tasks and not result.plan_json["steps"]


def test_context_carries_only_authorized_conditions():
    agents = demo()
    seed = engine.route("2026年上半年公司编码61003统计人员结构", agents)
    a = engine.route("其中女性多少？", agents, previous=seed.context())
    b = engine.route("按二级公司展示", agents, previous=a.context())
    assert (a.skill, b.skill, b.period, b.company) == ("staff", "staff", "2026年上半年", "公司编码61003")
    assert b.group == "二级公司"
    assert engine.route("按部门统计公司编码61003的人员结构", agents).company == "公司编码61003"
    c = engine.route("不是人员结构，改为工资总额", agents, previous=b.context())
    assert (c.skill, c.inherited, c.period, c.group) == ("pay", True, "2026年上半年", "二级公司")
    assert engine.route("请按季度", agents, previous=c.context(), inherit=False).state == "clarify"
    assert engine.route("再算一次", agents[1:], previous=c.context()).state == "clarify"
    assert not engine.route("换个话题，财务营业收入", agents, previous=c.context()).inherited
    assert not engine.route("不要再查工资了", agents, previous=c.context()).skill
    assert engine.route("不要查工资，改成营业收入", agents, previous=c.context()).skill == "sales"
    assert engine.route("不用查库，解释下工资总额", agents).state in ("general", "cancelled")


@pytest.mark.asyncio
async def test_composed_plan_preserves_all_steps_and_order(monkeypatch):
    agents = demo()

    async def wrong(*args, **kwargs):
        return Plan(mode="multi_app_parallel", steps=[Step(step_id="s1", target="hr::hr::staff", source_kind="skill"), Step(step_id="s2", target="hr::hr::pay", source_kind="skill")]), 0.99

    monkeypatch.setattr(slm_planner, "plan_with_local_slm", wrong)
    pick = await routing.select("统计人员结构，然后统计营业收入", agents, policy(local_planner=True))
    assert pick.state == "multi_task" and pick.plan_json["mode"] == "multi_app_dag"
    assert [s["target"] for s in pick.plan_json["steps"]] == ["hr::hr::staff", "fin::fin::sales"]
    assert pick.plan_json["steps"][1]["depends_on"] == ["s1"]
    prev = engine.route("按部门统计人员结构", agents)
    addition = await routing.select("再加上工资总额", agents, policy(), previous=prev.context())
    assert [s["target"] for s in addition.plan_json["steps"]] == ["hr::hr::staff", "hr::hr::pay"]
    assert addition.group == "部门"
    denied = await routing.select("统计人员结构，同时统计营业收入", agents[:1], policy())
    assert not denied.agent and not denied.tasks
    reversed_plan = await routing.select("同时统计人员结构和营业收入", agents, policy())
    assert reversed_plan.plan_json["mode"] == "multi_app_parallel"


@pytest.mark.asyncio
async def test_review_feedback_controls_and_observability(hr_data, monkeypatch):
    _, _, sf = await fixtures.setup(hr_data)
    agents = demo()
    async with sf.begin() as db:
        await manager.change_policy(db, policy(), "", 0)
    item = engine.Choice(state="skill", agent="hr", app="hr", skill="staff", tracked=True, elapsed_ms=27.5, user="private-id", thread="secret-thread", inherited=True)
    await runtime.record(item, "evt")
    async with sf.begin() as db:
        await db.execute(traces.update().values(failure_type="FALSE_INHERIT"))
    example = manager.Sample(question="请把刚才那个按季拆开", intent="clarify")
    row = await manager.sample(example, agents, event_id="evt")
    assert not (await manager.dashboard(agents))["samples"][0]["approved"]
    with pytest.raises(ValueError):
        await manager.sample(manager.Sample(question="不查收入情况", agent_id="hr", skill="pay"), agents)
    await manager.review(row["id"], True, agents)
    for text in ("这次免了", "不用再统计员工人数"):
        q = manager.Sample(question=text, intent="cancel")
        await manager.review((await manager.sample(q, agents))["id"], True, agents)
    await manager.review((await manager.sample(manager.Sample(question="查看营业收入", agent_id="fin", skill="sales"), agents))["id"], True, agents)
    candidate = await manager.train(agents)
    async with sf() as db:
        weights = await db.scalar(sa.select(models.c.weights).where(models.c.id == candidate["id"]))
        assert "这次免了" not in str(weights)
        assert engine.route("这次免了", agents, model=weights).state == "cancelled"
    dash = await manager.dashboard(agents)
    assert dash["events"][0]["corrected"] and dash["events"][0]["elapsed_ms"] == 27.5
    stats = await manager.metrics(agents, 24)
    assert stats["total"] == 1 and stats["p95_ms"] == 27.5 and stats["inherited"] == 1
    assert stats["failures"]["FALSE_INHERIT"] == 1
    assert "secret-thread" not in str(stats) and "private-id" not in str(dash)
    assert stats["validation_accuracy"] is None


@pytest.mark.asyncio
async def test_control_regressions_are_measured():
    from app.enterprise.router_v3.regression_gate import measure

    rows = [dict(intent=k, question=q, agent_id="", skill="", app_id="") for k, q in [("cancel", "别再查工资总额"), ("clarify", "那上一个呢"), ("general", "你好")]]
    report = await measure(policy(), demo(), None, rows, [], [], set())
    assert report["golden_acc"] is None and report["totals"]["controls"] == 3
    assert report["control_errors"] == 0


@pytest.mark.asyncio
async def test_scheduled_cpu_training_runs_regression_without_promoting(hr_data, monkeypatch):
    from app.enterprise.router_v3 import rollout

    users, _, sf = await fixtures.setup(hr_data)
    from app.gateway.organization.controls import operator

    token = operator.set(users["admin"])
    agents = demo()

    async def catalog(*args, **kwargs):
        return agents

    monkeypatch.setattr(runtime, "catalog", catalog)
    try:
        async with sf.begin() as db:
            await manager.change_policy(db, policy(scheduled=True, auto_evaluate=True), "", 0)
        await manager.review((await manager.sample(manager.Sample(question="统计人员结构", agent_id="hr", skill="staff"), agents))["id"], True, agents)
        result = await manager.scheduled_training()
        async with sf() as db:
            assert not (await manager.policy(db))[1]
            report = await rollout.latest(db, result["id"])
            assert report and not report["passed_gate"]
            assert (await rollout.model(db, result["id"]))["status"] == "candidate"
    finally:
        operator.reset(token)


@pytest.mark.asyncio
async def test_multiple_skill_tool_requires_complete_plan_and_rechecks_permissions():
    from pydantic import ValidationError

    from app.gateway.dispatching.composition import execute_bound
    from sinopharm.tools.skill_plan import PlanQuery

    agents = demo()
    request = await routing.select("人员结构，然后营业收入", agents, policy(auto_compose=True))
    plan = Plan.model_validate(request.plan_json)
    seen = []

    async def refresh():
        return agents

    async def read(step, query):
        seen.append((step.step_id, query.metrics[0]))
        return {"values": [dict(metric=query.metrics[0], value="20")]}

    calls = [PlanQuery(step_id="s1", metrics=["期末人数"]), PlanQuery(step_id="s2", metrics=["营业收入"])]
    assert (await execute_bound(plan, calls[:1], refresh, read)).outcome == "condition"
    assert (await execute_bound(plan, [calls[0], calls[0]], refresh, read)).outcome == "condition"
    assert not seen
    for fields in [dict(action="people"), dict(action="my_profile"), dict(action="metric", sql="select 1"), dict(action="headcount", source="fake")]:
        with pytest.raises(ValidationError):
            PlanQuery(step_id="s1", **fields)
    answer = await execute_bound(plan, calls, refresh, read)
    assert answer.outcome == "ok" and len(answer.internal_data_blocks) == 2
    assert seen == [("s1", "期末人数"), ("s2", "营业收入")]

    async def revoked(step, query):
        data = await read(step, query)
        agents.pop()
        return data

    changed = await execute_bound(plan, calls, refresh, revoked)
    assert changed.outcome == "denied" and not changed.internal_data_blocks


@pytest.mark.asyncio
async def test_composition_history_rejects_second_agent_revocation(hr_data, monkeypatch):
    from fastapi import HTTPException

    from app.gateway import services
    from app.gateway.organization import result_scope as scope

    users, _, sf = await fixtures.setup(hr_data)
    uid = users["admin"]
    cfg = NS(database_capabilities=NS(data_query=True, skill_guidance=True), skills=["pay", "staff"], database_source_ids=["one"], _application_id="hr")
    configs = {"staff": cfg, "pay": cfg}

    async def resolve(assistant_id, user_id):
        return configs.get(assistant_id)

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    monkeypatch.setattr(runtime, "enabled_skills", lambda *args: {"staff": "", "pay": ""})
    await scope.freeze("run-multi", "thread-multi", uid, "staff", "hr", config=cfg, skill="staff", bindings=[("pay", "hr", "pay", cfg)])
    from sinopharm.persistence.governance import results

    async with sf.begin() as db:
        await scope.record_sources(db, "run-multi", uid, "hr", [("hr", "human-data")], reference="staff", skill="staff", position=0)
        await scope.record_sources(db, "run-multi", uid, "hr", [("hr", "payroll-data")], reference="pay", skill="pay", position=1)
        saved = await db.scalar(sa.select(results.c.scope).where(results.c.run_id == "run-multi"))
        assert saved["used_sources"] == [["hr", "human-data"]]
        assert saved["bindings"][0]["scope"]["used_sources"] == [["hr", "payroll-data"]]
    await scope.authorize_history("thread-multi", uid, required=True)
    del configs["pay"]
    with pytest.raises(HTTPException):
        await scope.authorize_history("thread-multi", uid, required=True)


@pytest.mark.asyncio
async def test_multiple_steps_deliver_only_verified_skill_outputs():
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from sinopharm.tools.hr_verification import FAILURE
    from sinopharm.tools.skill_plan import SkillPlanMiddleware, query_skill_plan

    plan = SkillPlanMiddleware("步骤 s1 和 s2", ["s1", "s2"])
    body = "[s1] 本次在岗人数为9人。\n[s2] 收入20元。"

    async def handler(current):
        assert len(current.tools) == 1 and current.tools[0].name == "query_skill_plan"
        assert "上回私密结果" not in str(current.messages)
        return ModelResponse(result=[AIMessage(body)])

    def request(data):
        return ModelRequest(model=object(), messages=[AIMessage("上回私密结果"), HumanMessage("人员和财务汇总"), ToolMessage(json.dumps(data), name="query_skill_plan", tool_call_id="call")], tools=[query_skill_plan])

    blocks = [{"step_id": "s1", "data": {"summary": {"headcount": 9}}}, {"step_id": "s2", "data": {"values": [{"metric": "营业收入", "value": "20"}]}}]
    assert (await plan.awrap_model_call(request({"blocks": blocks}), handler)).result[0].text == body
    for invalid in ({"blocks": blocks[:1]}, {"error": "denied"}, {"blocks": [blocks[0], blocks[0]]}):
        assert (await plan.awrap_model_call(request(invalid), handler)).result[0].text == FAILURE
    body = "[s1] 在岗人数为20人。\n[s2] 收入9元。"
    assert (await plan.awrap_model_call(request({"blocks": blocks}), handler)).result[0].text == FAILURE
    body = "[s1] 在岗人数为9人。\n[s2] 收入61003元。"
    blocks[1]["data"]["values"][0]["group"] = "61003"
    assert (await plan.awrap_model_call(request({"blocks": blocks}), handler)).result[0].text == FAILURE
    body = "[s1] 在岗人数为9人。\n[s2] 收入20元。"
    blocks[1]["data"]["simulated"] = True
    assert (await plan.awrap_model_call(request({"blocks": blocks}), handler)).result[0].text == FAILURE
    body = "收入5000元。"
    assert (await plan.awrap_model_call(request({"blocks": blocks}), handler)).result[0].text == FAILURE


@pytest.mark.asyncio
async def test_preview_chain_and_boundaries(hr_data, monkeypatch):
    _, _, sf = await fixtures.setup(hr_data)
    async with sf.begin() as db:
        await manager.change_policy(db, policy(history_limit=2, auto_compose=True), "", 0)

    async def catalog(*args, **kwargs):
        return demo()

    monkeypatch.setattr(runtime, "catalog", catalog)
    r = NS(state=NS(user=NS(id="admin")))
    q = await runtime.plan(r, "请按季度", preview=True, previous_questions=["2026年人员结构", "其中女性多少"])
    assert q.skill == "staff" and q.period == "2026年" and q.depth == 2
    assert (await runtime.plan(r, "请按季度", preview=True, previous_questions=["统计人员结构", "按部门拆分", "请再算一次"])).state == "clarify"
    q = await runtime.plan(r, "统计人员结构和营业收入", preview=True)
    assert not q.compose  # 自动组合要求各步骤都有固定来源。

    async def complete_catalog(*args, **kwargs):
        agents = demo()
        agents[0].sources["staff-data"] = ["人员结构"]
        agents[0].source_kinds["staff-data"] = "database"
        agents[1].sources["sales-data"] = ["营业收入"]
        agents[1].source_kinds["sales-data"] = "database"
        return agents

    monkeypatch.setattr(runtime, "catalog", complete_catalog)
    q = await runtime.plan(r, "统计人员结构和营业收入", preview=True)
    assert q.compose and q.plan_json["mode"] == "multi_app_parallel"
    assert (await runtime.plan(r, "请按季度", thread="new")).state == "clarify"


@pytest.mark.asyncio
async def test_guard_rolls_back_once_only_for_explicitly_enabled_bad_plans(hr_data, monkeypatch):
    from app.enterprise.router_v3 import rollout
    from app.gateway.organization.controls import operator

    users, _, sf = await fixtures.setup(hr_data)
    token = operator.set(users["admin"])

    async def catalog(*args):
        return demo()

    monkeypatch.setattr(runtime, "catalog", catalog)
    try:
        async with sf.begin() as db:
            await manager.change_policy(db, policy(auto_rollback=True), "live", 0)
            await db.execute(models.insert().values(id="live", status="active", engine_type="sc_router_2_5", summary=dict(targets=[], activated_at=(datetime.now(UTC) - timedelta(minutes=2)).isoformat()), weights={}, fingerprint="test"))
        for i in range(19):
            await runtime.record(engine.Choice(state="skill", app="hr", skill="staff", agent="hr", tracked=True, user=users["admin"], version="live", invalid_plan=i < 5), f"guard-{i}")
        assert not await manager.scheduled_guard()
        await runtime.record(engine.Choice(state="skill", app="hr", skill="staff", agent="hr", tracked=True, user=users["admin"], version="live"), "guard-last")
        assert (await manager.metrics(demo()))["failures"]["INVALID_PLAN"] == 5
        assert await manager.scheduled_guard()
        assert not await manager.scheduled_guard()
        async with sf() as db:
            assert (await manager.policy(db))[1] == ""
            assert (await rollout.model(db, "live"))["status"] == "rolled_back"
    finally:
        operator.reset(token)


@pytest.mark.asyncio
async def test_monitor_ignores_unavailable_targets_and_protects_admin_api(hr_data, monkeypatch):
    import httpx
    from fastapi import FastAPI, Request

    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import intelligent_dispatch

    await fixtures.setup(hr_data)

    async def catalog(*args):
        return demo()[:1]

    monkeypatch.setattr(runtime, "catalog", catalog)
    await runtime.record(engine.Choice(agent="fin", app="fin", state="skill", skill="sales", tracked=True), "unavailable")
    app = FastAPI()
    app.include_router(intelligent_dispatch.router)

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.user = hr_data[0][request.headers.get("x-user", "admin")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/admin/dispatch/") as client:
        assert (await client.get("metrics", headers={"x-user": "branch"})).status_code == 403
        assert (await client.get("metrics")).json()["total"] == 0
        assert (await client.get("metrics?hours=0")).status_code == 422
        payload = dict(question="暂时不查", intent="cancel")
        assert (await client.post("corrections/unavailable", json=payload)).status_code == 409
        assert (await client.post("corrections/unavailable", headers={"x-user": "branch"}, json=payload)).status_code == 403


@pytest.mark.asyncio
async def test_composed_sqlite_and_api_apply_both_company_scopes(hr_data, monkeypatch):
    """同一个自然语言问题分解为两个已发布的指标。仅替换外部 HTTP 及智能体目录，保留实际查询和授权。"""
    import test_intelligence_suite as suite

    from app.gateway import services
    from app.gateway.dispatching.composition import BoundPlan, eligible
    from app.gateway.organization import result_scope as scope
    from sinopharm.persistence.applications import app_users
    from sinopharm.tools.skill_plan import PlanQuery

    uid, home, other, api_id, sf, definition, _ = await suite.prepare(hr_data, monkeypatch)
    sql_id = definition.parts[0].source_id
    agents = [
        engine.Agent("sales", home, "销售分析", "营业额", {"income": "营业额"}, reference="sales", sources={sql_id: ["营业额"]}, source_kinds={sql_id: "database"}),
        engine.Agent("orders", other, "订单分析", "有效单量", {"count": "有效单量"}, reference="orders", sources={api_id: ["有效单量"]}, source_kinds={api_id: "api"}),
    ]
    choice = await routing.select("202601营业额，然后202601有效单量", agents, policy(auto_compose=True))
    assert eligible(choice), choice
    plan = Plan.model_validate(choice.plan_json)
    assert [s.source_id for s in plan.steps] == [sql_id, api_id]
    configs = {a.id: NS(database_capabilities=NS(data_query=True, skill_guidance=True), skills=list(a.skills), database_source_ids=list(a.sources), _application_id=a.app) for a in agents}

    async def resolve(assistant_id, user_id):
        return configs.get(assistant_id) if user_id == uid else None

    async def refresh():
        return agents

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    monkeypatch.setattr(runtime, "enabled_skills", lambda *args: {"income": "", "count": ""})
    bindings = [(a.reference, a.app, next(iter(a.skills)), configs[a.id]) for a in agents]
    await scope.freeze("run-both", "thread-both", uid, "sales", home, config=configs["sales"], skill="income", bindings=bindings[1:])
    bound = BoundPlan(uid, "thread-both", plan, bindings, choice.parts, "", refresh, {"s1": {}, "s2": {}})
    raw = await bound.query(
        [PlanQuery(step_id=step.step_id, metrics=[metric], period_start=202601, period_end=202601) for step, metric in zip(plan.steps, ("营业额", "有效单量"), strict=True)],
        "run-both",
    )
    blocks = json.loads(raw)["blocks"]
    assert [[float(v["value"]) for v in item["data"]["values"]] for item in blocks] == [[80], [4]]
    assert await bound.verify(raw)
    assert not await bound.verify(raw.replace('"value"', '"changed"'))
    async with sf.begin() as db:
        await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
    assert not await bound.verify(raw)


def test_history_never_carries_a_stale_branch_into_data_prompts():
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage, HumanMessage

    from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware

    reader = NS(dispatch_selection=engine.Choice(agent="hr", skill="staff"))
    mid = HRDatabaseHistoryMiddleware(history_turns=12, reader=reader)

    def prompt(text):
        req = ModelRequest(model=object(), messages=[HumanMessage("查询61002工资总额"), AIMessage("旧统计"), HumanMessage("查61003员工总数"), AIMessage("新统计"), HumanMessage(text)], tools=[])
        return mid._current_data_view(req, inherit_scope=True).messages[0].text

    assert "61002" not in prompt("查询本月所有员工人数")
    reader.dispatch_selection = engine.Choice(agent="hr", skill="staff", inherited=True, depth=1, operation="follow")
    current = prompt("按部门拆分")
    assert "61003" in current and "61002" not in current
    reader.dispatch_selection = engine.Choice(agent="hr", skill="pay", inherited=True, depth=2, operation="correction", company="公司编码61003")
    corrected = prompt("改为工资总额")
    assert "公司编码61003" in corrected and "旧统计" not in corrected and "查询61002" not in corrected
    assert "人员结构" not in prompt("不要查人员结构，改为工资总额")
    reader.dispatch_selection = engine.Choice(agent="hr", skill="pay", inherited=True, depth=3, operation="follow")
    req = ModelRequest(model=object(), messages=[HumanMessage("原本的无关条件"), HumanMessage("不要查人员结构，改为工资总额"), HumanMessage("按部门拆分")], tools=[])
    current = mid._current_data_view(req, inherit_scope=True).messages[0].text
    assert "工资总额" in current and "人员结构" not in current and "原本的无关条件" not in current


@pytest.mark.asyncio
async def test_regression_exercises_order_and_follow_up_without_inflating_accuracy():
    from app.enterprise.router_v3 import regression_gate

    rows = [dict(question="人员结构", app_id="hr", agent_id="hr", skill="staff"), dict(question="营业收入", app_id="fin", agent_id="fin", skill="sales")]
    score = await regression_gate.measure(policy(), demo(), None, rows, [], [], set())
    assert score["totals"]["golden"] == 2 and score["golden_acc"] == 1
    assert score["totals"]["dag"] == 2 and score["dag_f1"] == 1
    assert score["totals"]["followups"] == 2 and score["followup_errors"] == 0
    assert score["totals"]["derived"] == 6


@pytest.mark.asyncio
async def test_incomplete_shadow_is_not_mistaken_for_a_clean_observation(hr_data):
    import asyncio

    from app.enterprise.router_v3.rollout import stats

    _, _, sf = await fixtures.setup(hr_data)

    async def unfinished():
        raise TimeoutError()

    choice = engine.Choice(user="tester", tracked=True, shadow=unfinished, shadow_version="candidate")
    await runtime.record(choice, "failed-comparison")
    await asyncio.gather(*runtime._comparisons)
    async with sf.begin() as db:
        summary = await stats(db, dict(id="candidate", parent_id="", shadow_at=datetime.now(UTC) - timedelta(hours=1)))
    assert summary["count"] == summary["timeout"] == 1 and not summary["ready"]
    assert summary["invalid"] == summary["valid"] == summary["completed"] == 0


def test_monitor_distinguishes_stopped_turns_invalid_plans_and_reader_failures():
    from app.enterprise.router_v3.reward_scorer import score

    trace = dict(state="skill", l0_retries=0, context={})
    for state in ("cancelled", "clarify", "general"):
        assert not score(dict(trace, state=state), [])["failure_type"]
    for outcome, reason in [("timeout", "TIMEOUT"), ("empty", "EMPTY"), ("read_error", "READ_ERROR"), ("drift", "DRIFT")]:
        result = score(trace, [dict(outcome=outcome, rating="")])
        assert result["failure_type"] == reason and result["reward_score"] < 0.90
    fallback = score(dict(trace, context={"invalid_plan": True}), [dict(outcome="ok", rating="good")])
    assert fallback["failure_type"] == "INVALID_PLAN" and fallback["reward_score"] < 0.90


@pytest.mark.asyncio
async def test_choice_admission_persists_across_sessions(hr_data, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from app.gateway.dispatching import choices

    _, _, sf = await fixtures.setup(hr_data)
    monkeypatch.setattr(choices, "REQUESTS_PER_MINUTE", 3)

    async def request(key):
        try:
            async with sf.begin() as db:
                await choices.admit(db, choices.actor_key(key))
        except HTTPException as exc:
            return exc.status_code
        return 200

    codes = await asyncio.gather(*(request("account-1") for _ in range(7)))
    assert codes.count(200) == 3 and codes.count(429) == 4
    assert await request("account-2") == 200


@pytest.mark.asyncio
async def test_failed_adapter_registration_keeps_recoverable_record(hr_data, monkeypatch):
    import httpx
    from fastapi import HTTPException

    from app.enterprise.router_v3 import rollout

    _, _, sf = await fixtures.setup(hr_data)
    async with sf.begin() as db:
        await manager.change_policy(db, policy(local_planner=True), "", 0)
    aliases = []

    async def load(alias, name):
        async with sf.begin() as db:
            await manager.change_policy(db, policy(local_planner=True), "", 1)

    async def unavailable(alias):
        aliases.append(alias)
        raise httpx.ConnectError("test")

    monkeypatch.setattr(slm_planner, "load_adapter", load)
    monkeypatch.setattr(slm_planner, "unload_adapter", unavailable)
    with pytest.raises(HTTPException) as failed:
        await rollout.register("fixture", demo())
    assert failed.value.status_code == 409 and len(aliases) == 1
    async with sf() as db:
        row = (await db.execute(sa.select(models).where(models.c.engine_type == "local_slm_lora"))).mappings().one()
        assert row["status"] == "rolled_back" and not row["summary"].get("adapter_released")

    async def unload(alias):
        aliases.append(alias)

    monkeypatch.setattr(slm_planner, "unload_adapter", unload)
    await rollout.recover_adapters()
    await rollout.recover_adapters()
    assert aliases == [aliases[0], aliases[0]]
