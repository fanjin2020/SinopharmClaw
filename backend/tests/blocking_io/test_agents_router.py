"""Regression anchors: the custom-agent router must not block the event loop.

The custom-agent handlers resolve the active store, access agent directories,
and may perform filesystem or database IO. Create/read/check/update/delete all
offload their complete blocking operations via ``asyncio.to_thread``; if any of
that work regresses onto the event loop, the strict Blockbuster gate raises
``BlockingError`` and these tests fail.

Imports live at module scope so the one-time FastAPI app construction (which
reads files while building OpenAPI schemas) happens at collection time, not on
the event loop under test. Test-side path resolution is itself offloaded with
``asyncio.to_thread`` (matching ``test_uploads_middleware``) so only the
handlers' own filesystem access is exercised on the loop.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from _router_auth_helpers import make_authed_request

from app.gateway.routers.agents import (
    AgentCreateRequest,
    AgentUpdateRequest,
    UserProfileUpdateRequest,
    check_agent_name,
    create_agent_endpoint,
    delete_agent,
    get_agent,
    get_user_profile,
    list_agents,
    update_agent,
    update_user_profile,
)
from sinopharm.config.agents_api_config import load_agents_api_config_from_dict
from sinopharm.config.paths import get_paths
from sinopharm.runtime.user_context import get_effective_user_id

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _isolate_agent_store_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SINOPHARM_CONFIG_PATH", raising=False)
    monkeypatch.setenv("SINOPHARM_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.app_config._legacy_config_candidates", lambda: ())


async def test_create_agent_does_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    try:
        response = await create_agent_endpoint(AgentCreateRequest(name="loop-make-agent", soul="You are a test agent."), request=make_authed_request())
        assert response is not None

        user_id = get_effective_user_id()
        # 测试侧检查( 解析已卸载。 未在回路上运行)
        agent_dir = await asyncio.to_thread(get_paths().user_agent_dir, user_id, "loop-make-agent")
        assert await asyncio.to_thread((agent_dir / "config.yaml").exists)
    finally:
        load_agents_api_config_from_dict({})


async def test_delete_agent_does_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    try:
        user_id = get_effective_user_id()
        # 试验侧播种(解析出。不循环进行)
        agent_dir = await asyncio.to_thread(get_paths().user_agent_dir, user_id, "loop-test-agent")
        await asyncio.to_thread(agent_dir.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((agent_dir / "config.yaml").write_text, "name: loop-test-agent\n", encoding="utf-8")

        await delete_agent("loop-test-agent", request=make_authed_request())

        assert not await asyncio.to_thread(agent_dir.exists)
    finally:
        load_agents_api_config_from_dict({})


async def test_read_endpoints_do_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    # 列表/get/检查通过同步智能体商店读取。在db后端上每个是一次 DB 回程。
    # 它们必须经由 asyncio.to_thread 卸载，或在这里严格的
    # Blockbuster门升起 BlockingError (调查:在回程上读取)。
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    try:
        await create_agent_endpoint(AgentCreateRequest(name="loop-read-agent", soul="You are a test agent."), request=make_authed_request())

        listed = await list_agents(request=make_authed_request())
        assert any(a.name == "loop-read-agent" for a in listed.agents)

        got = await get_agent("loop-read-agent", request=make_authed_request())
        assert got.name == "loop-read-agent"

        check = await check_agent_name("loop-read-agent", request=make_authed_request())
        assert check["available"] is False
        assert (await check_agent_name("never-created-agent", request=make_authed_request()))["available"] is True
    finally:
        load_agents_api_config_from_dict({})


async def test_update_agent_does_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    try:
        await create_agent_endpoint(AgentCreateRequest(name="loop-update-agent", soul="Original soul"), request=make_authed_request())

        response = await update_agent("loop-update-agent", AgentUpdateRequest(description="Updated description"), request=make_authed_request())

        assert response.description == "Updated description"
    finally:
        load_agents_api_config_from_dict({})


async def test_user_profile_endpoints_do_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    # GET 统计并读 USER.md, PUT 创建用户桶并作"活字".
    # 这个路由器中的其他处理器都会卸下它的文件系统的工作。这两个人运行
    # 在回路上，所以严格的门在这里提升了 BlockingError.
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    load_agents_api_config_from_dict({"enabled": True})
    try:
        # 缺少配置文件: 存在检查也不得被屏蔽。
        assert (await get_user_profile(request=make_authed_request())).content is None

        saved = await update_user_profile(UserProfileUpdateRequest(content="I prefer terse answers.\n"), request=make_authed_request())
        assert saved.content == "I prefer terse answers.\n"

        assert (await get_user_profile(request=make_authed_request())).content == "I prefer terse answers."

        # 测试侧检查( 解析已卸载。 未在回路上运行)
        user_md = await asyncio.to_thread(get_paths().user_md_file, get_effective_user_id())
        assert await asyncio.to_thread(user_md.read_text, encoding="utf-8") == "I prefer terse answers.\n"
    finally:
        load_agents_api_config_from_dict({})
