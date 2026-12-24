"""从线上权限配置编译计划，预检不接触业务连接，也不生成结果。"""

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
import test_business_apps as apps
import test_semantic_analysis as semantic
import test_skill_studio as studio
from fastapi import FastAPI, Request

from app.gateway.applications import analysis, execute
from app.gateway.auth_disabled import AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.data_sources import database
from app.gateway.deps import get_user_repository
from app.gateway.organization import access_diagnosis
from app.gateway.routers import management
from app.gateway.skill_studio import delivery, release, workflow
from app.gateway.skill_studio.contracts import Apply, Case, Decision, Trial
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, app_users
from sinopharm.persistence.governance import audit_events, fields
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.organization.business import employee_accounts, user_business_roles
from sinopharm.persistence.user.model import UserRow
from sinopharm.tools.hr_database import MetricRequest

hr_data = apps.hr_data


def forbid_business_reads(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("权限诊断不得打开业务连接、读取业务结果或制作报告")

    monkeypatch.setattr(analysis, "collect", forbidden)
    monkeypatch.setattr(execute, "_fetch", forbidden)
    monkeypatch.setattr(database, "external_read_connection", forbidden)
    monkeypatch.setattr(delivery, "lookup", forbidden)
    monkeypatch.setattr(delivery, "render_evidence_report", forbidden)


@pytest.mark.asyncio
async def test_metric_diagnosis_current_access_and_audit(hr_data, monkeypatch):
    uid, app, sid, sf, _ = await semantic.prepare_app(hr_data)
    users, _, _ = hr_data
    actor = str(users["admin"].id)
    agent = uuid4().hex
    await apps.grant_resources(sf, app, sid, [uid], ["personnel_records"])
    async with sf.begin() as db:
        db.add(AgentRow(id=agent, user_id=actor, name="diagnostic", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id=agent, app_id=app, all_members=False))

    forbid_business_reads(monkeypatch)
    body = access_diagnosis.MetricCheck(kind="metric", app=app, agent=agent, source=sid, query=MetricRequest(metrics=["营业额"], period_start=202601, period_end=202601))

    async def check(request=body):
        async with sf.begin() as db:
            return await access_diagnosis.diagnose(db, actor, uid, request)

    assert (await check())["outcome"] == "agent_denied"
    async with sf.begin() as db:
        await db.execute(app_agents.update().where(app_agents.c.agent_id == agent).values(all_members=True))
        choices = await access_diagnosis.options(db, uid, app, agent)
    assert any(item["name"] == "营业额" for item in choices["metrics"])
    ready = await check()
    assert ready["executable"] and ready["bound"] and not ready["export_allowed"]
    assert ready["result_availability"] == "not_evaluated"
    assert ready["sources"][0]["tables"] == ["personnel_records"]
    assert set(ready["sources"][0]["fields"][0]["actions"]) == {"aggregate", "group"}
    assert {"values", "groups", "report", "sample_size", "cell_count"}.isdisjoint(ready)
    async with sf.begin() as db:
        permissions = await db.scalar(sa.select(fields.c.permissions).where(fields.c.source_id == sid))
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions={key: [*actions, "export"] for key, actions in permissions.items()}))
    assert (await check())["export_allowed"]
    async with sf.begin() as db:
        await db.execute(sa.update(AgentRow).where(AgentRow.id == agent).values(config={"database_capabilities": {"export_formats": []}}))
    formats_disabled = await check()
    assert formats_disabled["executable"] and not formats_disabled["export_allowed"]
    assert (await check(body.model_copy(update={"app": "hr"})))["outcome"] == "agent_wrong_application"
    unauthorized = body.model_copy(update={"query": body.query.model_copy(update={"company_code": "62001"})})
    assert (await check(unauthorized))["outcome"] == "organization_denied"

    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == uid).values(disabled=True))
    assert (await check())["outcome"] == "account_disabled"
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == uid).values(disabled=False))
        await db.execute(employee_accounts.delete().where(employee_accounts.c.user_id == uid))
    assert (await check())["bound"] is False
    async with sf.begin() as db:
        await db.execute(user_business_roles.delete().where(user_business_roles.c.user_id == uid))
    assert (await check())["outcome"] == "role_denied"
    async with sf.begin() as db:
        await db.execute(app_users.delete().where(app_users.c.app_id == app, app_users.c.user_id == uid))
    assert (await check())["outcome"] == "application_denied"
    async with sf() as db:
        events = (await db.execute(sa.select(audit_events.c.actor, audit_events.c.target, audit_events.c.changes).where(audit_events.c.action == "权限诊断"))).all()
    assert len(events) == 10
    assert all(row.actor == actor and row.target == uid and row.changes["source_id"] == sid for row in events)
    assert {row.changes["diagnosis"] for row in events} >= {"plan_ready", "role_denied"}


@pytest.mark.asyncio
async def test_published_skill_checks_each_plan_and_live_cross_app_grants(hr_data, monkeypatch):
    uid, app, other, sf, blueprint = await studio.setup(hr_data, monkeypatch)
    users, _, _ = hr_data
    actor = str(users["admin"].id)
    agent = uuid4().hex
    async with sf.begin() as db:
        db.add(AgentRow(id=agent, user_id=uid, name="selling", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id=agent, app_id=app, all_members=False))
    blueprint = blueprint.model_copy(update={"cases": [Case(month="2026-01")], "questions": ["统计月度经营分析报告"]})
    draft = await workflow.save(uid, app, blueprint)
    await workflow.test(uid, app, draft["id"], 1, Trial(month="2026-01"))

    async def verified(*args):
        return "policy"

    monkeypatch.setattr(release, "scan", verified)
    ticket = await release.submit(uid, app, draft["id"], Apply(revision=1, agent_id=agent, ticket="diagnostic"))
    for action in ("approve", "publish"):
        await release.decide(actor, app, ticket["id"], Decision(action=action, epoch=0, reason="核验通过"), admin=True)

    forbid_business_reads(monkeypatch)
    body = access_diagnosis.SkillCheck(kind="skill", app=app, agent=agent, skill=draft["id"], trial=Trial(month="2026-01", end_month="2026-02"))
    async with sf.begin() as db:
        choices = await access_diagnosis.options(db, uid, app, agent)
        assert choices["skills"] == [dict(id=draft["id"], name=blueprint.title, revision=1)]
        ready = await access_diagnosis.diagnose(db, actor, uid, body)
        assert ready["executable"] and not ready["export_allowed"]
        assert len({item["name"] for item in ready["sources"]}) == 2
        joint = await db.scalar(sa.select(joint_rules.c.id).where(joint_rules.c.app_id == app))
        assert choices["joints"] == [dict(id=joint, name="每单营业额")]
        joint_body = access_diagnosis.JointCheck(kind="joint", app=app, agent=agent, joint=joint, query={"company_code": "61003", "start": 202601, "end": 202601})
        standalone = await access_diagnosis.diagnose(db, actor, uid, joint_body)
        assert standalone["executable"] and not standalone["export_allowed"]
        await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
        revoked = await access_diagnosis.diagnose(db, actor, uid, body)
    assert revoked["outcome"] == "skill_plan_denied" and not revoked["executable"]


@pytest.mark.asyncio
async def test_diagnosis_routes_require_an_interactive_system_administrator(hr_data):
    users, _, sf = await apps.setup(hr_data)
    app = FastAPI()
    app.include_router(management.router)
    app.dependency_overrides[get_user_repository] = lambda: SimpleNamespace(session_factory=sf)

    @app.middleware("http")
    async def login(request: Request, call_next):
        request.state.user = SimpleNamespace(id=users["admin"], system_role=request.headers["role"], disabled=False)
        request.state.auth_source = AUTH_SOURCE_PAT if "pat" in request.headers else AUTH_SOURCE_SESSION
        return await call_next(request)

    path = f"/api/v1/admin/effective/{users['branch']}/diagnosis"
    body = {"kind": "metric", "app": "wrong", "agent": "other", "source": "source", "query": {"metrics": ["指标"]}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for headers in ({"role": "regional_admin"}, {"role": "user"}, {"role": "admin", "pat": "yes"}):
            assert (await client.post(path, headers=headers, json=body)).status_code == 403
            assert (await client.get(path + "-options", headers=headers)).status_code == 403
        options = await client.get(path + "-options", headers={"role": "admin"})
        assert options.status_code == 200 and "no-store" in options.headers["cache-control"]
        result = await client.post(path, headers={"role": "admin"}, json=body)
        assert result.status_code == 200 and result.json()["outcome"] == "application_denied"
