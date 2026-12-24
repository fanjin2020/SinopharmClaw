"""API tests for per-agent model settings (issue #4336).

Exercises the ``/api/agents`` create/update handlers directly: the new
``model_settings`` / ``thinking_enabled`` / ``reasoning_effort`` fields
persist and round-trip, an omitted field is preserved on update, and an
unknown ``model`` is rejected before it reaches the runtime.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _router_auth_helpers import make_authed_request
from fastapi import HTTPException

from app.gateway.routers.agents import (
    AgentCreateRequest,
    AgentUpdateRequest,
    create_agent_endpoint,
    get_agent,
    update_agent,
)
from sinopharm.config.agents_api_config import load_agents_api_config_from_dict
from sinopharm.config.app_config import AppConfig, reset_app_config, set_app_config
from sinopharm.config.model_config import ModelConfig
from sinopharm.config.sandbox_config import SandboxConfig

pytestmark = pytest.mark.asyncio


@pytest.fixture
def _agent_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    set_app_config(
        AppConfig(
            models=[ModelConfig(name="agent-model", display_name="Agent Model", description=None, use="langchain_openai:ChatOpenAI", model="agent-model")],
            sandbox=SandboxConfig(use="sinopharm.sandbox.local:LocalSandboxProvider"),
        )
    )
    try:
        yield
    finally:
        load_agents_api_config_from_dict({})
        reset_app_config()


async def test_create_persists_model_settings(_agent_env) -> None:
    resp = await create_agent_endpoint(
        AgentCreateRequest(
            name="researcher",
            model="agent-model",
            model_settings={"temperature": 0.2, "max_tokens": 12000},
            thinking_enabled=True,
            reasoning_effort="high",
            soul="You are a researcher.",
        ),
        request=make_authed_request(),
    )
    assert resp.model == "agent-model"
    assert resp.model_settings is not None
    assert resp.model_settings.temperature == 0.2
    assert resp.model_settings.max_tokens == 12000
    assert resp.thinking_enabled is True
    assert resp.reasoning_effort == "high"

    # 重新装入读取路径以确认它被绕入磁盘。
    fetched = await get_agent("researcher", request=make_authed_request())
    assert fetched.model_settings is not None
    assert fetched.model_settings.temperature == 0.2
    assert fetched.reasoning_effort == "high"


async def test_create_rejects_unknown_model(_agent_env) -> None:
    with pytest.raises(HTTPException) as excinfo:
        await create_agent_endpoint(AgentCreateRequest(name="bad", model="ghost-model"), request=make_authed_request())
    assert excinfo.value.status_code == 422


async def test_update_preserves_unset_model_settings(_agent_env) -> None:
    await create_agent_endpoint(
        AgentCreateRequest(
            name="researcher",
            model="agent-model",
            model_settings={"temperature": 0.2, "max_tokens": 12000},
            thinking_enabled=True,
        ),
        request=make_authed_request(),
    )

    # 只更新描述—— model_settings /思考必须保留。
    resp = await update_agent("researcher", AgentUpdateRequest(description="updated"), request=make_authed_request())
    assert resp.description == "updated"
    assert resp.model_settings is not None
    assert resp.model_settings.temperature == 0.2
    assert resp.thinking_enabled is True


async def test_update_changes_model_settings(_agent_env) -> None:
    await create_agent_endpoint(AgentCreateRequest(name="researcher", model="agent-model", model_settings={"temperature": 0.2}), request=make_authed_request())

    resp = await update_agent("researcher", AgentUpdateRequest(model_settings={"temperature": 0.9, "max_tokens": 2048}), request=make_authed_request())
    assert resp.model_settings is not None
    assert resp.model_settings.temperature == 0.9
    assert resp.model_settings.max_tokens == 2048


async def test_update_model_settings_merges_omitted_subfields(_agent_env) -> None:
    await create_agent_endpoint(
        AgentCreateRequest(
            name="researcher",
            model="agent-model",
            model_settings={"temperature": 0.2, "max_tokens": 12000},
        ),
        request=make_authed_request(),
    )

    resp = await update_agent("researcher", AgentUpdateRequest(model_settings={"temperature": 0.9}), request=make_authed_request())

    assert resp.model_settings is not None
    assert resp.model_settings.temperature == 0.9
    assert resp.model_settings.max_tokens == 12000


async def test_update_model_settings_null_subfield_clears_only_that_subfield(_agent_env) -> None:
    await create_agent_endpoint(
        AgentCreateRequest(
            name="researcher",
            model="agent-model",
            model_settings={"temperature": 0.2, "max_tokens": 12000},
        ),
        request=make_authed_request(),
    )

    resp = await update_agent("researcher", AgentUpdateRequest(model_settings={"max_tokens": None}), request=make_authed_request())

    assert resp.model_settings is not None
    assert resp.model_settings.temperature == 0.2
    assert resp.model_settings.max_tokens is None


async def test_update_rejects_unknown_model(_agent_env) -> None:
    await create_agent_endpoint(AgentCreateRequest(name="researcher", model="agent-model"), request=make_authed_request())
    with pytest.raises(HTTPException) as excinfo:
        await update_agent("researcher", AgentUpdateRequest(model="ghost-model"), request=make_authed_request())
    assert excinfo.value.status_code == 422


async def test_allowed_subagents_round_trip_and_explicit_null_clears(_agent_env) -> None:
    created = await create_agent_endpoint(AgentCreateRequest(name="delegator", allowed_subagents=["planner"]), request=make_authed_request())
    assert created.allowed_subagents == ["planner"]

    denied = await update_agent("delegator", AgentUpdateRequest(allowed_subagents=[]), request=make_authed_request())
    assert denied.allowed_subagents == []

    unrestricted = await update_agent("delegator", AgentUpdateRequest(allowed_subagents=None), request=make_authed_request())
    assert unrestricted.allowed_subagents is None


async def test_plugin_selection_persists_empty_omitted_and_null(_agent_env):
    created = await create_agent_endpoint(AgentCreateRequest(name="selected", mcp_plugins=["stable-installation"], skills=["research"]), request=make_authed_request())
    assert created.mcp_plugins == ["stable-installation"]
    fetched = await get_agent("selected", request=make_authed_request())
    assert fetched.mcp_plugins == ["stable-installation"]
    assert (await update_agent("selected", AgentUpdateRequest(description="changed"), request=make_authed_request())).mcp_plugins == ["stable-installation"]
    assert (await update_agent("selected", AgentUpdateRequest(mcp_plugins=[]), request=make_authed_request())).mcp_plugins == []
    assert (await get_agent("selected", request=make_authed_request())).mcp_plugins == []
    cleared = await update_agent("selected", AgentUpdateRequest(mcp_plugins=None), request=make_authed_request())
    assert cleared.mcp_plugins is None
    assert cleared.skills == ["research"]
