"""核对管理员分配、会话使用和撤销后的权限边界。"""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.auth.models import User
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import AuthContext, resolve_route_permissions
from app.gateway.routers import agents
from app.gateway.services import _load_scope_agent_config
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX, load_runnable_agent_config, load_runnable_agent_soul
from sinopharm.config.authorization_config import AuthorizationConfig, AuthorizationProviderConfig
from sinopharm.persistence import bootstrap
from sinopharm.persistence.agents import AgentRow
from sinopharm.persistence.agents.sql import SqlAgentStore
from sinopharm.persistence.applications import app_agents, app_users, applications
from sinopharm.persistence.user.model import UserRow
from sinopharm.runtime.user_context import reset_current_user, set_current_user


async def _agent_gateway(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    path = tmp_path / "agent-access.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        config = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, config, "0052_org_user_grants")
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
    finally:
        await engine.dispose()
    store = SqlAgentStore(f"sqlite:///{path}")
    users = {key: User(id=uuid4(), email=f"{key}@example.com", system_role=role) for key, role in (("owner", "admin"), ("reader", "user"), ("outsider", "user"), ("other-admin", "admin"), ("regional", "regional_admin"))}
    owner_id, reader_id = str(users["owner"].id), str(users["reader"].id)
    with store._Session.begin() as session:
        session.execute(sa.insert(UserRow), [{"id": str(user.id), "email": user.email, "system_role": user.system_role} for user in users.values()])
    store.create("hr", {"display_name": "人力助手", "database_source_ids": ["system-hr"]}, "管理员的智能体指令", user_id=owner_id)
    store.create("hr", {"display_name": "我的智能体"}, "接收者自己的指令", user_id=reader_id)
    with store._Session() as session:
        reference = ASSIGNED_AGENT_PREFIX + session.scalar(sa.select(AgentRow.id).where(AgentRow.user_id == owner_id))

    monkeypatch.setattr(agents, "get_agent_store", lambda: store)
    monkeypatch.setattr("sinopharm.persistence.agents.get_agent_store", lambda: store)
    monkeypatch.setattr(agents, "_require_agents_api_enabled", lambda: None)
    # 模拟未配置分级管理员的旧版策略，经过真实的网关权限解析，避免预先授予测试账号读取权限。
    authorization = AuthorizationConfig(
        enabled=True,
        fail_closed=True,
        default_role="user",
        provider=AuthorizationProviderConfig(
            use="sinopharm.authz.rbac:RbacAuthorizationProvider",
            config={"roles": {"admin": {}, "internal": {}, "user": {"routes": {"allow": ["agents:read", "agents:write"]}}}},
        ),
    )
    monkeypatch.setattr("app.gateway.authz._get_route_authorization_config", lambda: authorization)
    app = FastAPI()
    app.include_router(agents.router)

    @app.middleware("http")
    async def bind_user(request: Request, call_next):
        user = users[request.headers["x-test-user"]]
        request.state.user = user
        request.state.auth_source = AUTH_SOURCE_SESSION
        request.state.auth = AuthContext(user=user, permissions=await resolve_route_permissions(user, is_internal=False))
        token = set_current_user(user)
        try:
            return await call_next(request)
        finally:
            reset_current_user(token)

    return app, store, users, reference


@pytest.mark.asyncio
async def test_regional_agent_list_requires_membership_and_assignment(tmp_path: Path, monkeypatch):
    app, store, users, reference = await _agent_gateway(tmp_path, monkeypatch)
    owner = {"x-test-user": "owner"}
    manager = {"x-test-user": "regional"}
    uid = str(users["regional"].id)
    app_id = str(uuid4())
    with store._Session.begin() as db:
        db.execute(applications.insert().values(id=app_id, name="人力资源"))
        db.execute(app_agents.insert().values(app_id=app_id, agent_id=reference.removeprefix(ASSIGNED_AGENT_PREFIX), all_members=False))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=manager) as client:

        async def visible():
            response = await client.get("/api/agents")
            assert response.status_code == 200
            return response.json()["agents"]

        # 空名单、仅分配智能体、补齐应用资格、撤权在同一登录上下文内依次生效。
        assert await visible() == []
        url = "/api/agents/hr/assignments"
        response = await client.put(url, headers=owner, json={"user_ids": [uid]})
        assert response.status_code == 200
        assert await visible() == []
        with store._Session.begin() as db:
            db.execute(app_users.insert().values(app_id=app_id, user_id=uid))
        assert [(row["name"], row["is_assigned"], row["can_assign"]) for row in await visible()] == [(reference, True, False)]
        assert (await client.get(f"/api/agents/{reference}")).status_code == 200
        assert (await client.put(url, json={"user_ids": []})).status_code == 403
        assert (await client.put(url, headers=owner, json={"user_ids": []})).status_code == 200
        assert await visible() == []
        assert (await client.get(f"/api/agents/{reference}")).status_code == 404


@pytest.mark.asyncio
async def test_assign_use_and_revoke_agent(tmp_path: Path, monkeypatch):
    app, store, users, reference = await _agent_gateway(tmp_path, monkeypatch)
    owner_id, reader_id, outsider_id = (str(users[key].id) for key in ("owner", "reader", "outsider"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        owner = {"x-test-user": "owner"}
        reader = {"x-test-user": "reader"}
        outsider = {"x-test-user": "outsider"}
        other_admin = {"x-test-user": "other-admin"}
        grants_url = "/api/agents/hr/assignments"
        shared_url = f"/api/agents/{reference}"

        assert (await client.get(shared_url, headers=reader)).status_code == 404
        assert (await client.put(grants_url, headers=reader, json={"user_ids": [reader_id]})).status_code == 403
        assert (await client.put(grants_url, headers=other_admin, json={"user_ids": [reader_id]})).status_code == 404
        grant = await client.put(grants_url, headers=owner, json={"user_ids": [reader_id]})
        assert grant.json() == {"user_ids": [reader_id]}
        assert (await client.put(grants_url, headers=owner, json={"user_ids": [], "unexpected": True})).status_code == 422
        assert (await client.put(grants_url, headers=owner, json={"user_ids": [str(uuid4())]})).status_code == 422
        assert (await client.get(grants_url, headers=owner)).json() == {"user_ids": [reader_id]}
        owner_agents = (await client.get("/api/agents", headers=owner)).json()["agents"]
        assert owner_agents[0]["can_assign"]
        visible = (await client.get("/api/agents", headers=reader)).json()["agents"]
        assert {agent["name"] for agent in visible} == {"hr", reference}
        assigned = (await client.get(shared_url, headers=reader)).json()
        assert assigned["is_assigned"] and assigned["soul"] is None and not assigned["can_assign"]
        assert (await client.get(shared_url, headers=outsider)).status_code == 404
        assert (await client.get(shared_url + "/export", headers=reader)).status_code == 403
        assert (await client.put(shared_url, headers=reader, json={"description": "修改"})).status_code == 403
        assert (await client.delete(shared_url, headers=reader)).status_code == 403
        new_agent = {"name": "monthly-report", "display_name": "人员月报助手", "soul": "按月生成报告"}
        created = await client.post("/api/agents", headers=owner, json=new_agent)
        assert created.status_code == 201 and created.json()["can_assign"]
        assert (await client.get("/api/agents/monthly-report", headers=owner)).json()["can_assign"]
        created_by_user = await client.post("/api/agents", headers=reader, json=new_agent)
        assert created_by_user.status_code == 201 and not created_by_user.json()["can_assign"]
        assert not (await client.get("/api/agents/monthly-report", headers=reader)).json()["can_assign"]
        assert (await client.get("/api/agents/monthly-report", headers=other_admin)).status_code == 404
        assert (await _load_scope_agent_config(assistant_id=reference, user_id=reader_id)).display_name == "人力助手"
        runnable = load_runnable_agent_config(reference, user_id=reader_id)
        assert runnable._assigned_owner_id == owner_id
        assert "_assigned_owner_id" not in runnable.model_dump()
        assert runnable.database_follow_up_context is True
        update = await client.put("/api/agents/hr", headers=owner, json={"database_follow_up_context": False})
        assert update.json()["can_assign"] is True
        assert update.status_code == 200 and update.json()["database_follow_up_context"] is False
        assert (await client.put(shared_url, headers=reader, json={"database_follow_up_context": True})).status_code == 403
        assert (await client.put("/api/agents/hr", headers=owner, json={"description": "调整说明"})).status_code == 200
        assert load_runnable_agent_config(reference, user_id=reader_id).database_follow_up_context is False
        assert load_runnable_agent_soul(reference, user_id=reader_id) == "管理员的智能体指令"
        with pytest.raises(HTTPException) as unavailable:
            await _load_scope_agent_config(assistant_id=reference, user_id=outsider_id)
        assert unavailable.value.status_code == 404

        # 已分配后再绑定，接收者无需重装。只有当前智能体能看到创建者的只读摘要。
        from sinopharm.config.app_config import AppConfig
        from sinopharm.config.paths import get_paths
        from sinopharm.skills.storage import get_or_new_user_skill_storage

        cfg = AppConfig.model_construct()
        monkeypatch.setattr(agents, "get_app_config", lambda: cfg)
        for account, description in ((owner_id, "管理员版本"), (reader_id, "同名个人版本")):
            for name in ("monthly", "private", "stopped"):
                folder = get_paths().user_custom_skills_dir(account) / name
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n内部规则", encoding="utf-8")
        owner_storage = get_or_new_user_skill_storage(owner_id, app_config=cfg)
        owner_storage.set_skill_enabled_state("stopped", False)
        change = await client.put("/api/agents/hr", headers=owner, json={"skills": ["monthly", "stopped", "missing"]})
        assert change.json()["skills"] == ["monthly", "stopped", "missing"]
        assert "assigned_skills" not in change.json()
        detail = (await client.get(shared_url, headers=reader)).json()
        item = next(a for a in (await client.get("/api/agents", headers=reader)).json()["agents"] if a["name"] == reference)
        for result in (detail, item):
            assert result["skills"] == ["monthly"]
            assert len(result["assigned_skills"]) == 1
            entry = result["assigned_skills"][0]
            assert entry["name"] == "monthly" and entry["description"] == "管理员版本"
            assert entry["enabled"] and not entry["editable"]
            assert all(value not in str(result) for value in (owner_id, "同名个人版本", "内部规则", "private", "SKILL.md"))
        assert "assigned_skills" not in (await client.get("/api/agents/hr", headers=reader)).json()
        assert (await client.get(shared_url, headers=outsider)).status_code == 404
        with monkeypatch.context() as denied:
            denied.setattr(agents, "skill_activation_allowed", lambda authorization, name: False)
            assert (await client.get(shared_url, headers=reader)).json()["assigned_skills"] == []
        with monkeypatch.context() as hidden:
            hidden.setattr(agents, "filter_available_skills_by_authorization", lambda *args, **kwargs: set())
            assert (await client.get(shared_url, headers=reader)).json()["assigned_skills"] == []
        assert (await client.put("/api/agents/hr", headers=owner, json={"database_capabilities": {"skill_guidance": False}})).status_code == 200
        assert (await client.get(shared_url, headers=reader)).json()["assigned_skills"] == []
        assert (await client.put("/api/agents/hr", headers=owner, json={"database_capabilities": {"skill_guidance": True}})).status_code == 200
        # 同一份授权同时继承个人和内置技能，更新其他设置不能清空绑定。
        mixed = ["monthly", "payroll-report"]
        assert (await client.put("/api/agents/hr", headers=owner, json={"skills": mixed})).json()["skills"] == mixed
        assert (await client.put("/api/agents/hr", headers=owner, json={"description": "月报"})).json()["skills"] == mixed
        inherited = (await client.get(shared_url, headers=reader)).json()
        assert inherited["skills"] == mixed
        assert [(item["name"], item["category"], item["editable"]) for item in inherited["assigned_skills"]] == [
            ("monthly", "custom", False),
            ("payroll-report", "public", False),
        ]
        owner_storage.set_skill_enabled_state("monthly", False)
        assert (await client.get(shared_url, headers=reader)).json()["skills"] == ["payroll-report"]
        owner_storage.set_skill_enabled_state("monthly", True)
        assert (await client.put("/api/agents/hr", headers=owner, json={"skills": []})).status_code == 200
        assert (await client.get(shared_url, headers=reader)).json()["assigned_skills"] == []
        assert (await client.put("/api/agents/hr", headers=owner, json={"skills": ["monthly"]})).status_code == 200

        store.update("hr", None, "更新后的指令", user_id=owner_id)
        assert load_runnable_agent_soul(reference, user_id=reader_id) == "更新后的指令"
        assert (await client.put(grants_url, headers=owner, json={"user_ids": []})).status_code == 200
        assert (await client.get(shared_url, headers=reader)).status_code == 404
        with pytest.raises(HTTPException) as revoked:
            await _load_scope_agent_config(assistant_id=reference, user_id=reader_id)
        assert revoked.value.status_code == 404

        assert (await client.put(grants_url, headers=owner, json={"user_ids": [reader_id]})).status_code == 200
        assert store.delete("hr", user_id=owner_id) == "deleted"
        store.create("hr", {}, "新建的智能体", user_id=owner_id)
        assert store.grants.recipients(owner_id, "hr") == []
        assert (await client.get(shared_url, headers=reader)).status_code == 404
