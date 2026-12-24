"""调度测试以能否命中正确的智能体和技能为准，同时验证旧模型不会恢复已撤销的权限。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.dispatching import engine, manager, runtime
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, app_users
from sinopharm.persistence.intelligence_router import TABLES, traces

hr_data = fixtures.hr_data


def demo():
    return [
        engine.Agent("hr", "hr", "人力资源", "人事组织与人员统计", {"staff": "人力资源报告 人员结构 年龄分布", "pay": "薪酬报告 工资总额 年终奖"}),
        engine.Agent("fin", "fin", "财务", "财务收入与经营分析", {"sales": "营业收入 应收账款分析"}),
    ]


def test_two_levels_followup_and_no_match():
    agents = demo()
    pick = engine.route("2026年上半年分析人员年龄结构", agents)
    assert (pick.agent, pick.skill) == ("hr", "staff")
    follow = engine.route("那工资总额呢", agents, previous=pick.context())
    assert (follow.agent, follow.skill) == ("hr", "pay")
    assert "2026年上半年" in follow.period
    other = engine.route("应收账款分析", agents, previous=pick.context())
    assert (other.agent, other.skill) == ("fin", "sales") and not other.period
    assert not engine.route("你好", agents, previous=pick.context()).agent
    assert not engine.route("写一首关于月亮的诗", agents).agent
    assert engine.route("薪酬报告", agents, locked="fin").agent == "fin"
    assert not engine.route("薪酬报告", agents, locked="fin").skill


def test_supervised_vectors_and_live_whitelist():
    examples = [dict(question="年末红利结算", agent_id="hr", skill="pay"), dict(question="年度人效图", agent_id="hr", skill="staff")]
    learned = engine.fit(examples)
    assert "红利结算" not in json.dumps(learned, ensure_ascii=False)
    choice = engine.route("请分析年末红利结算", demo(), model=learned)
    assert (choice.agent, choice.skill) == ("hr", "pay")
    blocked = demo()
    del blocked[0].skills["pay"]
    assert not engine.route("请分析年末红利结算", blocked, model=learned).skill
    assert not engine.route("年末红利结算", blocked[1:], model=learned).agent
    assert engine.route("财务分析", [engine.Agent(str(i), "a", "财务分析", "财务分析", {}) for i in (1, 2)]).state == "ambiguous"


@pytest.mark.asyncio
async def test_inherited_skills_train_and_revoke(hr_data, monkeypatch):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    owner = users["admin"]
    key = uuid4().hex
    async with sf.begin() as db:
        await (await db.connection()).run_sync(lambda conn: TABLES[0].metadata.create_all(conn, tables=list(TABLES)))
        db.add(AgentRow(id=key, user_id=owner, name="personnel", config={"display_name": "人力顾问", "skills": ["staff", "disabled", "payroll-report"]}))
        await db.flush()
        await db.execute(app_agents.insert().values(app_id="hr", agent_id=key, all_members=False))
        await db.execute(agent_account_grants.insert().values(agent_id=key, user_id=uid))
        if not await db.scalar(sa.select(app_users.c.user_id).where(app_users.c.app_id == "hr", app_users.c.user_id == uid)):
            await db.execute(app_users.insert().values(app_id="hr", user_id=uid))
    users_seen = []

    def skills(owner_id, *args, **kwargs):
        users_seen.append(owner_id)
        return {"staff": "人员年龄结构", "payroll-report": "薪酬工资"}

    monkeypatch.setattr(runtime, "enabled_skills", skills)
    request = SimpleNamespace(state=SimpleNamespace(user=hr_data[0]["branch"], auth_source="session"))
    agents = await runtime.catalog(request)
    assert users_seen == [owner]
    assert list(agents[0].skills) == ["staff"]
    plan = await runtime.plan(request, "人员年龄结构分析", thread="thread-1")
    assert plan.reference == "assigned-agent-" + key and plan.skill == "staff"
    await runtime.record(plan, "run1")
    async with sf.begin() as db:
        assert "人员年龄结构分析" not in str((await db.execute(sa.select(traces))).all())
    sample = manager.Sample(question="查看团队梯队结构", agent_id=key, skill="staff")
    row = await manager.sample(sample, agents)
    with pytest.raises(ValueError):
        await manager.train(agents)
    await manager.review(row["id"], True, agents)
    trained = await manager.train(agents)
    await manager.activate(trained["id"], agents)
    picked = await runtime.plan(request, sample.question, thread="thread-2")
    assert picked.skill == "staff"
    await manager.activate("", agents)
    async with sf.begin() as db:
        await db.execute(agent_account_grants.delete().where(agent_account_grants.c.agent_id == key))
    assert not await runtime.catalog(request)
    assert not (await runtime.plan(request, sample.question, thread="thread-2")).agent


@pytest.mark.asyncio
async def test_active_skill_only_and_manual_override():
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.messages import AIMessage, HumanMessage

    from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database

    async def reader(_):
        raise AssertionError("普通路由测试不能自行查询员工明细")

    reader.dispatch_selection = engine.Choice(agent="hr", skill="staff", state="skill", inherited=True, period="2026年上半年")
    mid = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"staff": "人员报告规则", "pay": "薪酬报告规则"})
    seen = []

    async def handle(current):
        seen.append(current.messages[0].text)
        return ModelResponse(result=[AIMessage("完成")])

    for selected in [None, ["pay"]]:
        question = HumanMessage("再统计一下员工人数", additional_kwargs={"skill_references": selected} if selected else {})
        request = ModelRequest(model=object(), messages=[question], tools=[query_hr_database])
        await mid.awrap_model_call(request, handle)
        assert question.text == "再统计一下员工人数"
    assert "人员报告规则" in seen[0] and "薪酬报告规则" not in seen[0] and "2026年上半年" in seen[0]
    assert "薪酬报告规则" in seen[1] and "人员报告规则" not in seen[1]
    reader.dispatch_selection = engine.Choice(agent="hr", skill="removed", state="skill")
    result = await mid.awrap_model_call(request.override(messages=[HumanMessage("生成一份人力资源报告")]), handle)
    assert "技能" in result.result[0].text and len(seen) == 2


def test_builtin_model_dispatches_only_current_bindings():
    # 这些措辞没有直接复用启动语料，避免仅测精确文本匹配。
    a = engine.Agent("employee", "hr", "人力服务", "", {"hr-organization-personnel-report-v3": "", "payroll-report": "", "chart-visualization": "", "ppt-generation": ""})
    assert engine.route("你好", [a], locked=a.id).agent == ""
    for q, target in [
        ("梳理组织人才梯队", "hr-organization-personnel-report-v3"),
        ("看看本月到手报酬", "payroll-report"),
        ("给我一份薪酬分析报告", "payroll-report"),
        ("人员年龄分层", "hr-organization-personnel-report-v3"),
        ("把上文做成演示文稿", "ppt-generation"),
        ("画一幅柱状图", "chart-visualization"),
    ]:
        assert engine.route(q, [a]).skill == target, q
    del a.skills["payroll-report"]
    assert engine.route("看看本月到手报酬", [a]).skill == ""


@pytest.mark.asyncio
async def test_admin_route_training_preview_and_revision(hr_data, monkeypatch):
    import httpx
    from fastapi import FastAPI, Request

    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import intelligent_dispatch

    _, _, sf = await fixtures.setup(hr_data)
    async with sf.begin() as db:
        await (await db.connection()).run_sync(lambda conn: TABLES[0].metadata.create_all(conn, tables=list(TABLES)))

    async def catalog(*args):
        return demo()

    monkeypatch.setattr(runtime, "catalog", catalog)
    app = FastAPI()
    app.include_router(intelligent_dispatch.router)

    @app.middleware("http")
    async def login(request: Request, call_next):
        request.state.user = hr_data[0][request.headers.get("x-user", "admin")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    root = "/api/v1/admin/dispatch"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(root, headers={"x-user": "branch"})).status_code == 403
        settings = (await client.get(root)).json()["settings"]
        change = dict(settings=settings, revision=0)
        assert (await client.put(root + "/policy", json=change)).status_code == 200
        assert (await client.put(root + "/policy", json=change)).status_code == 409
        batch = dict(rows=[dict(question="岗位缺口变化", agent_id="hr", skill="staff")])
        assert (await client.post(root + "/samples/import", json=batch, headers={"x-user": "branch"})).status_code == 403
        assert (await client.post(root + "/samples/import", json=dict(rows=[*batch["rows"], dict(question="岗位缺口变化", agent_id="hr", skill="pay")]))).status_code in (400, 422)
        assert (await client.post(root + "/samples/import", json=batch)).json()["count"] == 1
        assert (await client.post(root + "/samples/import", json=batch)).json()["count"] == 0
        sample = (await client.get(root)).json()["samples"][0]
        assert not sample["approved"]
        approvals = {"rows": [{"id": sample["id"], "revision": sample["revision"]}]}
        assert (await client.post(root + "/samples/approve", json=approvals)).json()["count"] == 1
        assert (await client.post(root + "/samples/approve", json=approvals)).status_code == 409
        assert (await client.post(root + "/samples/" + sample["id"] + "/remove", json={"revision": sample["revision"] + 1})).status_code == 200
        assert (await client.post(root + "/generate")).json()["count"] > 0
        assert (await client.post(root + "/train")).status_code in (400, 422)
        for q, check in [("研发团队年度人才梯队", False), ("年度人才梯队", True)]:
            res = await client.post(root + "/samples", json=dict(agent_id="hr", skill="staff", question=q, validation=check))
            url = root + "/samples/" + res.json()["id"] + "/approve"
            assert (await client.post(url, json=dict(revision=1))).status_code == 200
        trained = (await client.post(root + "/train")).json()
        assert trained["summary"]["validation"]["total"] == 1 and trained["summary"]["size"] == 1
        probe = dict(question="研发团队年度人才梯队", model_id=trained["id"])
        trial = (await client.post(root + "/preview", json=probe)).json()
        assert trial["skill"] == "staff" and trial["version"] == trained["id"]
        assert (await client.post(root + "/preview", json={**probe, "model_id": "missing"})).status_code == 422
        assert not (await client.get(root)).json()["active"]
        assert (await client.post(root + "/activate", json=dict(model_id=trained["id"], revision=1))).status_code == 200
        res = (await client.post(root + "/preview", json=dict(question="研发团队年度人才梯队"))).json()
        assert res["skill"] == "staff" and not (await client.get(root)).json()["events"]
        probe = (await client.post(root + "/preview", json=dict(previous_question="2026年上半年分析人员年龄结构", question="那去年呢"))).json()
        assert probe["inherited"] and probe["skill"] == "staff" and probe["period"] == "去年"
        assert probe["elapsed_ms"] >= 0 and not (await client.get(root)).json()["events"]


def test_reviewed_sample_resolves_ambiguity_and_cannot_resurrect_a_binding():
    q = "查询今年薪酬报告"
    a = engine.Agent("hr", "hr", "人事", "", {"payroll-report": "薪酬报告", "team": "人均成本"})
    b = engine.Agent("fin", "fin", "财务", "", {"fin-report": "薪酬报告 资金预算"})
    weights = engine.fit([dict(question=q, agent_id=a.id, skill="team")])
    chosen = engine.route(q, [a, b], model=weights)
    assert (chosen.agent, chosen.skill) == ("hr", "team")
    assert engine.route(q, [a, b], model=weights, locked="fin").agent == "fin"
    del a.skills["team"]
    assert engine.route(q, [a, b], model=weights).skill != "team"
    assert not engine.route("那天气怎么样", [a, b], previous=chosen.context()).skill


@pytest.mark.asyncio
async def test_encrypted_or_disabled_skill_cannot_enter_catalog(monkeypatch):
    storage = SimpleNamespace(load_skills=lambda *, enabled_only: [SimpleNamespace(name="enabled", description="允许")] if enabled_only else [SimpleNamespace(name="sealed", description="已封存")])
    monkeypatch.setattr(runtime, "get_or_new_user_skill_storage", lambda *a, **kw: storage)
    monkeypatch.setattr(runtime, "get_app_config", object)
    monkeypatch.setattr(runtime, "resolve_skill_authorization", lambda *a: None)
    monkeypatch.setattr(runtime, "filter_available_skills_by_authorization", lambda names, **kw: names)
    monkeypatch.setattr(runtime, "skill_activation_allowed", lambda *a: True)
    assert runtime.enabled_skills("creator", SimpleNamespace(id="caller")) == {"enabled": "允许"}


@pytest.mark.asyncio
async def test_application_general_question_uses_selected_skill_without_data_tools():
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.messages import AIMessage, HumanMessage

    from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database

    async def reader(_):
        raise AssertionError("无需查询的任务不应调用业务工具")

    decision = {"general": True, "allow_guidance": True}

    async def route(*_):
        return decision

    reader.application_route = route
    reader.dispatch_selection = engine.Choice(app="fin", agent="accounting", skill="policy", state="skill")
    middleware = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"policy": "合同材料检查步骤"})
    request = ModelRequest(model=object(), messages=[HumanMessage("梳理一下归档流程")], tools=[query_hr_database])
    seen = []

    async def handle(r):
        assert not r.tools
        seen.append(r.messages[-1].text)
        return ModelResponse(result=[AIMessage("答复")])

    await middleware.awrap_model_call(request, handle)
    assert "合同材料检查步骤" in seen[-1]
    decision.clear()
    decision["deny"] = "角色已撤销"
    result = await middleware.awrap_model_call(request, handle)
    assert len(seen) == 1
    assert result.result[0].additional_kwargs["delivery_blocked"] and result.result[0].text == "角色已撤销"
