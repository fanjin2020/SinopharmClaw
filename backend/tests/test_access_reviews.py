"""申请目录不透露其他资源，审批、预检和审计均按实际会话核对。"""

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
import test_business_apps as apps
from fastapi import FastAPI, Request

from app.gateway.auth_disabled import AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.deps import get_user_repository
from app.gateway.routers import access_reviews, management
from sinopharm.persistence.access_reviews import access_timeline
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, app_users, applications
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import user_business_roles as links
from sinopharm.persistence.user.model import UserRow

hr_data = apps.hr_data
SELF = "/api/v1/access-requests"
ADMIN = "/api/v1/admin/access-requests"
TIMELINE = "/api/v1/admin/access-timeline"


async def client_for(data):
    users, units, sf = await apps.setup(data)
    app = FastAPI()
    app.include_router(management.router)
    app.include_router(access_reviews.personal)

    async def lock(_):
        pass

    app.dependency_overrides[get_user_repository] = lambda: SimpleNamespace(session_factory=sf, _serialize_account_role_mutation=lock)

    @app.middleware("http")
    async def login(request: Request, call_next):
        key = request.headers.get("who", "branch")
        role = {"admin": "admin", "ungranted": "regional_admin"}.get(key, "regional_admin" if "regional" in request.headers else "user")
        request.state.user = SimpleNamespace(id=users[key], system_role=role, disabled=False)
        request.state.auth_source = AUTH_SOURCE_PAT if "pat" in request.headers else AUTH_SOURCE_SESSION
        return await call_next(request)

    return users, units, sf, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_offer_is_private_scoped_and_approval_only_adds_one_agent(hr_data, monkeypatch):
    from test_access_diagnosis import forbid_business_reads

    users, units, sf, client = await client_for(hr_data)
    uid, actor = users["branch"], users["admin"]
    one, two = uuid4().hex, uuid4().hex
    admin = {"who": "admin"}
    async with sf.begin() as db:
        await db.execute(applications.insert().values(id="demo", name="示例应用"))
        await db.execute(app_users.insert().values(app_id="demo", user_id=uid))
        await db.execute(grants.insert().values(department_unit_id=units["61004"], user_id=uid, include_descendants=False))
        for key in (one, two):
            db.add(AgentRow(id=key, user_id=actor, name="agent-" + key, config={}))
            await db.flush()
            await db.execute(app_agents.insert().values(agent_id=key, app_id="demo", all_members=False))
        before = set(await db.execute(sa.select(grants).where(grants.c.user_id == uid)))
        roles = set(await db.execute(sa.select(links).where(links.c.user_id == uid)))

    forbid_business_reads(monkeypatch)
    monkeypatch.setattr(access_reviews, "_require_agents_api_enabled", lambda: None)
    async with client:
        offer = {"user_id": uid, "app": "demo", "agent": one, "label": "销售助手"}
        assert (await client.post(ADMIN, json=offer)).status_code == 403
        assert (await client.post(ADMIN, json=offer, headers={"who": "ungranted"})).status_code == 403
        assert (await client.get(SELF, headers={"pat": "1"})).status_code == 403
        assert (await client.get(SELF)).json() == []
        response = await client.post(ADMIN, headers=admin, json=offer)
        assert response.status_code == 200, response.text
        key = response.json()["id"]
        catalog = await client.get(SELF)
        assert "no-store" in catalog.headers["cache-control"]
        assert catalog.json() == [{"id": key, "label": "销售助手", "status": "offered"}]
        assert (await client.post(f"{SELF}/{key}", headers={"who": "ungranted"})).status_code == 404
        assert (await client.post(f"{SELF}/{key}")).json()["status"] == "pending"
        assert (await client.post(f"{SELF}/{key}")).status_code == 409
        async with sf() as db:
            t = access_timeline.c
            assert await db.scalar(sa.select(sa.func.count()).select_from(access_timeline).where(t.approval == key, t.action == "提交补权申请")) == 1
        path = f"{ADMIN}/{key}"
        assert (await client.post(path, headers={"who": "ungranted"}, json={"action": "approve"})).status_code == 403
        assert (await client.post(path, headers=admin, json={"action": "approve", "agent": two})).status_code == 422
        approved = await client.post(path, headers=admin, json={"action": "approve"})
        assert approved.json()["status"] == "approved"
        assert (await client.post(path, headers=admin, json={"action": "approve"})).status_code == 409
        assert (await client.get(SELF)).json()[0]["status"] == "approved"
        timeline = await client.get(TIMELINE, headers=admin, params={"account": "branch@", "application": "示例", "approval": key})
        assert any(row["after"] == "可使用" and row["before"] == "未授权" for row in timeline.json())
        async with sf.begin() as db:
            assert set(await db.scalars(sa.select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == uid))) == {one}
            assert before == set(await db.execute(sa.select(grants).where(grants.c.user_id == uid)))
            assert roles == set(await db.execute(sa.select(links).where(links.c.user_id == uid)))
            await db.execute(app_users.delete().where(app_users.c.app_id == "demo"))
        assert (await client.get(SELF)).json()[0]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_regional_history_needs_separate_grant_and_event_department(hr_data):
    users, units, sf, client = await client_for(hr_data)
    reader, uid = users["branch"], users["ungranted"]
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == reader).values(system_role="regional_admin"))
        await db.execute(grants.insert().values(department_unit_id=units["61003"], user_id=uid, include_descendants=False))
        for dept in ("61003", "61004"):
            await db.execute(
                access_timeline.insert().values(user_id=uid, account="ungranted@example.com", actor="private@example.com", department_id=units[dept], department=dept, action="账号调整", field="部门授权", before="无", after="本部门")
            )
    async with client:
        assert (await client.get(TIMELINE)).status_code == 403
        regional = {"regional": "1"}
        admin = {"who": "admin"}
        path = f"/api/v1/admin/audit-readers/{reader}"
        assert (await client.get(TIMELINE, headers=regional)).status_code == 403
        assert (await client.put(path, headers=regional, json={"enabled": True})).status_code == 403
        assert (await client.put(path, headers=admin, json={"enabled": True})).status_code == 200
        records = (await client.get(TIMELINE, headers=regional, params={"account": "ungranted"})).json()
        assert len(records) == 1 and records[0]["department"] == "61003"
        assert "private@" not in str(records)
        assert not (await client.get(TIMELINE, headers=regional, params={"department": "61004"})).json()
        assert not (await client.get(TIMELINE, headers=regional, params={"approval": "unknown"})).json()
        assert len((await client.get(TIMELINE, headers=admin, params={"account": uid})).json()) == 2
        assert (await client.get(TIMELINE, headers=admin, params={"start": "2026-03-01", "end": "2026-02-01"})).status_code == 422
        assert (await client.put(path, headers=admin, json={"enabled": False})).status_code == 200
        assert (await client.get(TIMELINE, headers=regional)).status_code == 403


@pytest.mark.asyncio
async def test_transfer_removes_agent_and_preserves_event_history(hr_data):
    from app.gateway.organization import accounts
    from app.gateway.organization.access_timeline import history
    from app.gateway.organization.controls import revision
    from sinopharm.persistence.organization.personnel import personnel_records as people

    users, units, sf = await apps.setup(hr_data)
    uid, key = users["branch"], uuid4().hex
    async with sf.begin() as db:
        db.add(AgentRow(id=key, user_id=users["admin"], name="demo", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id=key, app_id="hr", all_members=False))
        await db.execute(agent_account_grants.insert().values(agent_id=key, user_id=uid))
        destination = await db.scalar(sa.select(people.c.record_id).where(people.c.psncode == "C"))
        assignment = accounts.EmployeeAssignment(company_id=units["62001"], record_id=destination, role_ids=[], app_ids=[], scope_action="company", revision=await revision(db, "user/" + uid))
        await accounts.bind_employee(db, uid, assignment)
        records = await history(db, None, account=uid)
        assert any(row["department_id"] == units["61003"] and row["field"] == "部门授权" and row["after"] == "无" for row in records)
        assert any(row["department_id"] == units["62001"] and row["field"] == "部门授权" and row["after"] == "本部门" for row in records)
        assert any(row["field"] == "智能体 · demo" and row["after"] == "未授权" for row in records)
        assert any(row["field"] == "应用成员" and row["app_id"] == "hr" and row["after"] == "未授权" for row in records)
        assert not await db.scalar(sa.select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == uid))


@pytest.mark.asyncio
async def test_role_and_department_require_independent_approvals(hr_data):
    users, units, sf, client = await client_for(hr_data)
    uid = users["ungranted"]
    actor = {"who": "admin"}
    applicant = {"who": "ungranted"}
    async with sf.begin() as db:
        await db.execute(app_users.insert().values(app_id="hr", user_id=uid))
    role = dict(kind="role", user_id=uid, app="hr", role_id="hr", label="人事查询")
    department = dict(kind="department", user_id=uid, department_id=units["61003"], label="本部门")
    async with client:
        assert (await client.post(ADMIN, headers=actor, json={**role, "department_id": units["61003"]})).status_code == 422
        assert (await client.post(ADMIN, headers=actor, json={**department, "role_id": "hr"})).status_code == 422
        assert (await client.post(ADMIN, headers=actor, json={**role, "app": "other"})).status_code == 409
        role_id = (await client.post(ADMIN, headers=actor, json=role)).json()["id"]
        unit_id = (await client.post(ADMIN, headers=actor, json=department)).json()["id"]
        for key in (role_id, unit_id):
            response = await client.post(f"{SELF}/{key}", headers=applicant)
            assert response.status_code == 200, response.text
            assert "role_id" not in response.text and "department_id" not in response.text
        assert (await client.post(f"{ADMIN}/{role_id}", headers=actor, json={"action": "approve"})).json()["outcome"] == "role_ready"
        async with sf() as db:
            assert list(await db.scalars(sa.select(links.c.role_id).where(links.c.user_id == uid))) == ["hr"]
            assert not await db.scalar(sa.select(grants.c.department_unit_id).where(grants.c.user_id == uid))
        assert (await client.post(f"{ADMIN}/{unit_id}", headers=actor, json={"action": "approve"})).json()["outcome"] == "department_ready"
        async with sf() as db:
            assert (await db.execute(sa.select(grants.c.department_unit_id, grants.c.include_descendants).where(grants.c.user_id == uid))).all() == [(units["61003"], False)]
            assert list(await db.scalars(sa.select(links.c.role_id).where(links.c.user_id == uid))) == ["hr"]
            assert not await db.scalar(sa.select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == uid))
            assert (await db.get(UserRow, uid)).system_role == "user"


@pytest.mark.asyncio
async def test_regional_cannot_delegate_beyond_own_scope_or_role(hr_data):
    users, units, sf, client = await client_for(hr_data)
    uid, manager = users["ungranted"], users["branch"]
    admin = {"who": "admin"}
    regional = {"regional": "1"}
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == manager).values(system_role="regional_admin"))
        await db.execute(app_users.insert().values(app_id="hr", user_id=uid))
        await db.execute(grants.insert().values(user_id=uid, department_unit_id=units["61003"], include_descendants=False))
    async with client:
        options = (await client.get(f"{ADMIN}/options", params={"user_id": uid}, headers=regional)).json()
        assert [row["id"] for row in options["roles"]] == ["hr"]
        assert options["departments"] == []
        outside = dict(kind="department", user_id=uid, department_id=units["62001"], include_descendants=True, label="外部")
        assert (await client.post(ADMIN, headers=regional, json=outside)).status_code == 403
        key = (await client.post(ADMIN, headers=admin, json=outside)).json()["id"]
        assert (await client.post(f"{SELF}/{key}", headers={"who": "ungranted"})).status_code == 200
        assert (await client.post(f"{ADMIN}/{key}", headers=regional, json={"action": "approve"})).status_code == 403
        assert (await client.get(ADMIN, headers=regional, params={"user_id": uid})).json() == []
        requested = dict(kind="role", user_id=uid, app="hr", role_id="hr", label="人事查询")
        key = (await client.post(ADMIN, headers=regional, json=requested)).json()["id"]
        assert (await client.post(f"{SELF}/{key}", headers={"who": "ungranted"})).status_code == 200
        async with sf.begin() as db:
            await db.execute(links.delete().where(links.c.user_id == manager))
        assert (await client.post(f"{ADMIN}/{key}", headers=regional, json={"action": "approve"})).status_code == 403
        assert (await client.post(f"{ADMIN}/{key}", headers=admin, json={"action": "approve"})).status_code == 200


@pytest.mark.asyncio
async def test_delegated_department_respects_cutoff_and_explicit_tree(hr_data):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    users, units, sf, client = await client_for(hr_data)
    uid, manager = users["ungranted"], users["branch"]
    regional = {"regional": "1"}
    until = datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=5)
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == manager).values(system_role="regional_admin"))
        await db.execute(grants.update().where(grants.c.user_id == manager).values(include_descendants=True, valid_until=until))
        await db.execute(grants.insert().values(user_id=uid, department_unit_id=units["61003"], include_descendants=False))
    async with client:
        target = dict(kind="department", user_id=uid, department_id=units["61004"], include_descendants=True, label="下级部门")
        assert (await client.post(ADMIN, headers=regional, json=target)).status_code == 403
        assert (await client.post(ADMIN, headers=regional, json={**target, "valid_until": (until + timedelta(days=1)).isoformat()})).status_code == 403
        opened = await client.post(ADMIN, headers=regional, json={**target, "valid_until": until.isoformat()})
        assert opened.status_code == 200, opened.text
        key = opened.json()["id"]
        assert (await client.post(f"{SELF}/{key}", headers={"who": "ungranted"})).status_code == 200
        decision = await client.post(f"{ADMIN}/{key}", headers=regional, json={"action": "approve"})
        assert decision.json()["outcome"] == "department_ready"
        async with sf() as db:
            granted = await db.execute(sa.select(grants.c.include_descendants, grants.c.valid_until).where(grants.c.user_id == uid, grants.c.department_unit_id == units["61004"]))
            assert granted.one() == (True, until)
            assert not await db.scalar(sa.select(links.c.role_id).where(links.c.user_id == uid))
            assert not await db.scalar(sa.select(app_users.c.app_id).where(app_users.c.user_id == uid))
