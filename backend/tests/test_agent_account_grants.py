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
from app.gateway.authz import AuthContext, Permissions
from app.gateway.routers import agents
from app.gateway.services import _load_scope_agent_config
from deerflow.config.agents_config import ASSIGNED_AGENT_PREFIX, load_runnable_agent_config, load_runnable_agent_soul
from deerflow.persistence import bootstrap
from deerflow.persistence.agents import AgentRow
from deerflow.persistence.agents.sql import SqlAgentStore
from deerflow.persistence.user.model import UserRow
from deerflow.runtime.user_context import reset_current_user, set_current_user


@pytest.mark.asyncio
async def test_assign_use_and_revoke_agent(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("deerflow.config.paths._paths", None)
    path = tmp_path / "agent-access.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        config = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, config, "0052_org_user_grants")
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
    finally:
        await engine.dispose()
    store = SqlAgentStore(f"sqlite:///{path}")
    users = {key: User(id=uuid4(), email=f"{key}@example.com", system_role=role) for key, role in (("owner", "admin"), ("reader", "user"), ("outsider", "user"), ("other-admin", "admin"))}
    owner_id, reader_id, outsider_id = (str(users[key].id) for key in ("owner", "reader", "outsider"))
    with store._Session.begin() as session:
        session.execute(sa.insert(UserRow), [{"id": str(user.id), "email": user.email, "system_role": user.system_role} for user in users.values()])
    store.create("hr", {"display_name": "人力助手", "database_source_ids": ["system-hr"]}, "管理员的智能体指令", user_id=owner_id)
    store.create("hr", {"display_name": "我的智能体"}, "接收者自己的指令", user_id=reader_id)
    with store._Session() as session:
        reference = ASSIGNED_AGENT_PREFIX + session.scalar(sa.select(AgentRow.id).where(AgentRow.user_id == owner_id))

    monkeypatch.setattr(agents, "get_agent_store", lambda: store)
    monkeypatch.setattr("deerflow.persistence.agents.get_agent_store", lambda: store)
    monkeypatch.setattr(agents, "_require_agents_api_enabled", lambda: None)
    app = FastAPI()
    app.include_router(agents.router)

    @app.middleware("http")
    async def bind_user(request: Request, call_next):
        user = users[request.headers["x-test-user"]]
        request.state.user = user
        request.state.auth_source = AUTH_SOURCE_SESSION
        request.state.auth = AuthContext(user=user, permissions=[Permissions.AGENTS_READ, Permissions.AGENTS_WRITE])
        token = set_current_user(user)
        try:
            return await call_next(request)
        finally:
            reset_current_user(token)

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
