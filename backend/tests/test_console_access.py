"""后台应用、业务角色、智能体和用量统计的权限回归。"""

from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import test_hr_database_sources as fixtures
from fastapi import HTTPException
from pydantic import ValidationError
from test_business_apps import setup

from app.gateway.applications import service
from app.gateway.applications.contracts import Application, Source
from app.gateway.organization.accounts import EmployeeAssignment, bind_employee, directory
from app.gateway.organization.role_policy import BusinessRole
from app.gateway.routers import business_roles, management
from deerflow.persistence.organization.administration import usage

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_role_requires_matching_application_and_revocation(hr_data):
    users, companies, sf = await setup(hr_data)
    repo = SimpleNamespace(_sf=sf)
    admin, branch = users["admin"], users["branch"]
    finance = (await service.save_app(Application(name="财务")))["id"]
    key = (await business_roles.create_role(BusinessRole(name="应收", app_id=finance), repo))["id"]
    with pytest.raises(HTTPException):
        await business_roles.create_role(BusinessRole(name="错配", app_id=finance, payroll_access=True), repo)
    async with sf.begin() as db:
        from app.gateway.applications.runtime import _policy
        from app.gateway.data_sources.payroll import business_access
        from deerflow.persistence.applications import app_users

        # 批量分配应用也会更新账号版本，模拟管理页读取最新版本后提交。
        current = (await directory(db))["accounts"][branch]["revision"]
        params = dict(company_id=companies["61003"], record_id=1, role_ids=[key], revision=current)
        # 单独回滚被拒绝的请求，避免测试会话保留本应随请求回滚的版本号。
        with pytest.raises(ValueError):
            async with db.begin_nested():
                await bind_employee(db, branch, EmployeeAssignment(**params, app_ids=["hr"]))
        await bind_employee(db, branch, EmployeeAssignment(**params, app_ids=[finance]))
        account = (await directory(db))["accounts"][branch]
        assert account["app_ids"] == [finance] and account["role_ids"] == [key]
        assert not await business_access(db, branch)
        assert await _policy(db, branch, "hr") is None
        assert key in (await _policy(db, branch, finance))[0]
        assert await _policy(db, admin, finance) is None
        await db.execute(app_users.delete().where(app_users.c.app_id == finance))
        assert await _policy(db, branch, finance) is None


@pytest.mark.asyncio
async def test_usage_grouped_before_pagination(hr_data):
    from datetime import UTC, datetime

    users, companies, sf = await setup(hr_data)
    async with sf.begin() as db:
        await (await db.connection()).run_sync(lambda c: usage.create(c, checkfirst=True))
        for i, (code, user, amount) in enumerate([("61003", "branch", 3), ("61003", "branch", 7), ("61003", "admin", 9), ("61004", "admin", 1)]):
            await db.execute(usage.insert().values(run_id=str(i), user_id=users[user], company_id=companies[code], company_code=code, company_name=code, created_at=datetime.now(UTC), status="success", total_tokens=amount))

    async def read(group, **kwargs):
        return await management.token_usage(SimpleNamespace(state=SimpleNamespace(user=None)), q="", offset=0, limit=1, repo=SimpleNamespace(_sf=sf), group_by=group, **kwargs)

    result = await read("company")
    assert result["summary"]["total_tokens"] == 20 and result["total"] == 2
    assert result["items"][0]["total_tokens"] == 19 and result["items"][0]["users"] == 2
    result = await read("account", company_id=companies["61003"])
    assert result["items"][0]["total_tokens"] == 10 and result["total"] == 2
    assert (await read("detail", user_id=users["admin"]))["total"] == 2


def test_no_connector_role_and_supported_profiles():
    with pytest.raises(ValidationError):
        Source(kind="database", name="角色越界", connection="system-hr", role_ids=["hr"])
    for name in ("mysql", "oracle", "dameng", "vastbase", "postgresql"):
        with pytest.raises(ValidationError):
            Source(kind="database", name=name, connection=name)
        assert Source(kind="database", name=name, connection=name, host="example.org", username="read", database="db", tables=["balances"]).connection == name


@pytest.mark.asyncio
async def test_console_agent_lifecycle_and_scope(hr_data, monkeypatch, tmp_path):
    from fastapi import FastAPI, Request
    from httpx import ASGITransport, AsyncClient

    from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.deps import get_user_repository
    from app.gateway.routers import agents
    from deerflow.persistence.agents.sql import SqlAgentStore

    users, _, sf = await setup(hr_data)
    repo = SQLiteUserRepository(sf)
    store = SqlAgentStore(f"sqlite:///{tmp_path / 'hr.db'}")
    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("deerflow.config.paths._paths", None)
    monkeypatch.setattr(agents, "get_agent_store", lambda: store)
    monkeypatch.setattr(management, "_require_agents_api_enabled", lambda: None)
    app = FastAPI()
    app.include_router(management.router)
    app.dependency_overrides[get_user_repository] = lambda: repo

    @app.middleware("http")
    async def auth(request: Request, call_next):
        request.state.user = hr_data[0][request.headers.get("x-role", "admin")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    route = "/api/v1/admin/agents"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        data = dict(display_name="数据问答", soul="按权限查询", description="测试", follow_up=False)
        payload = {**data, "app_id": "hr"}
        denied = {"x-role": "branch"}
        assert (await client.post(route, headers=denied, json=payload)).status_code == 403
        created = await client.post(route, json=payload)
        assert created.status_code == 201
        key = created.json()["id"]
        url = route + "/" + key
        first = (await client.get(route)).json()[0]
        assert first["app_id"] == "hr" and not first["follow_up"] and not first["all_members"]
        assert not store.grants.definition(key, users["branch"])
        grant = {"app_id": "hr", "revision": 2, "user_ids": [users["branch"]], "company_ids": []}
        assert (await client.put(url + "/grants", headers=denied, json=grant)).status_code == 403
        assert (await client.put(url + "/grants", json=grant)).status_code == 200
        assert store.grants.definition(key, users["branch"])
        assert (await client.put(url + "/grants", json=grant)).status_code == 409
        assert (await client.put(url, json={**data, "updated_at": first["updated_at"], "follow_up": True})).status_code == 200
        entry = (await client.get(route)).json()[0]
        assert entry["follow_up"]
        params = {"updated_at": entry["updated_at"]}
        assert (await client.delete(url, headers=denied, params=params)).status_code == 403
        assert (await client.delete(url, params=params)).status_code == 200
        assert (await client.get(route)).json() == []


@pytest.mark.parametrize("kind,dialect", [("oracle", "oracle+oracledb"), ("dameng", "dm+dmAsync"), ("mysql", "mysql+aiomysql")])
def test_profile_parameters_are_structured(kind, dialect):
    from app.gateway.applications.connectors import driver_settings

    cfg = dict(connection=kind, port=443, database="db", host="example.org", username="reader")
    url, options, sql = driver_settings(cfg, "a@b/c?d")
    if kind == "oracle":
        assert options["dsn"] is None and options["protocol"] == "tcps" and options["service_name"] == cfg["database"]
    assert url.drivername == dialect and url.host == cfg["host"] and url.password == "a@b/c?d" and "READ ONLY" in sql


@pytest.mark.asyncio
async def test_company_inheritance_does_not_create_direct_membership(hr_data):
    from app.gateway.applications.runtime import _policy
    from app.gateway.organization.role_policy import Resource, save_role
    from deerflow.persistence.applications import app_companies, app_users

    users, companies, sf = await setup(hr_data)
    target = users["branch"]
    key = (await service.save_app(Application(name="运营", company_ids=[companies["61003"]])))["id"]
    other = (await service.save_app(Application(name="应收系统")))["id"]
    sid = (await service.save_source(other, Source(kind="api", name="账单", url="https://example.org/bills", company_field="unit", keywords=["账单"])))["id"]
    async with sf.begin() as db:
        with pytest.raises(HTTPException):
            async with db.begin_nested():
                await save_role(db, "ops", BusinessRole(name="订单", app_id=key, resources=[Resource(source_id=sid)]), create=True)
        await save_role(db, "ops", BusinessRole(name="订单", app_id=key), create=True)
        current = (await directory(db))["accounts"][target]["revision"]
        await bind_employee(db, target, EmployeeAssignment(company_id=companies["61003"], record_id=1, role_ids=["ops"], app_ids=[], revision=current))
        item = (await directory(db))["accounts"][target]
        assert item["inherited_app_ids"] == [key] and item["app_ids"] == []
        assert not await db.scalar(sa.select(app_users.c.app_id).where(app_users.c.user_id == target))
        assert (await _policy(db, target, key))[0] == {"ops"}
        await db.execute(app_companies.delete().where(app_companies.c.app_id == key))
        assert await _policy(db, target, key) is None


@pytest.mark.asyncio
async def test_regional_scope_applies_to_totals_and_delegation(hr_data):
    from datetime import UTC, datetime

    from app.gateway.organization.management import check_assignment
    from deerflow.persistence.user.model import UserRow

    users, companies, sf = await setup(hr_data)
    uid = users["branch"]
    async with sf.begin() as db:
        await (await db.connection()).run_sync(lambda c: usage.create(c, checkfirst=True))
        await db.execute(sa.update(UserRow).where(UserRow.id == uid).values(system_role="regional_admin"))
        for num, code in enumerate(("61003", "61004")):
            await db.execute(usage.insert().values(run_id=str(num), company_id=companies[code], user_id=uid, created_at=datetime.now(UTC), status="success", total_tokens=10 + num))
        for apps, roles in [(["hr", "outside"], ["hr"]), (["hr"], ["payroll"])]:
            with pytest.raises(HTTPException):
                await check_assignment(db, uid, EmployeeAssignment(company_id=companies["61003"], record_id=1, app_ids=apps, role_ids=roles))
    caller = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid, system_role="regional_admin", disabled=False)))
    for kind in ["company", "account", "detail"]:
        data = await management.token_usage(caller, group_by=kind, q="", offset=0, limit=10, repo=SimpleNamespace(_sf=sf))
        assert data["summary"]["total_tokens"] == 10 and data["total"] == 1
