"""Regression anchor: get_custom_skill_history must not block the event loop.

``app.gateway.routers.skills.get_custom_skill_history`` is an async route handler
that probes custom-skill storage (``custom_skill_exists`` /
``get_skill_history_file().exists()``) and reads the per-skill ``.history`` file —
all blocking filesystem IO. It offloads that work via ``asyncio.to_thread``; if it
regresses back onto the event loop, the strict Blockbuster gate raises
``BlockingError`` and this test fails.

Seeding the history on disk is itself offloaded with ``asyncio.to_thread`` so only
the handler's own filesystem access is exercised on the loop.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request

from app.gateway.routers.skills import _get_user_skill_storage, get_custom_skill_history
from sinopharm.config.authorization_config import AuthorizationConfig
from sinopharm.runtime.user_context import get_effective_user_id

pytestmark = pytest.mark.asyncio


def _config(skills_root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        authorization=AuthorizationConfig(),
        skills=SimpleNamespace(
            get_skills_path=lambda: skills_root,
            container_path="/mnt/skills",
            use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage",
        ),
    )


def _admin_request() -> Request:
    # 路线只限行政 ``AuthMiddleware``,一般为邮票
    # ``request.state.user``;如
    # ``test_channel_runtime_config_store`` 出于同样原因，直接在此提供。
    user = SimpleNamespace(id=get_effective_user_id(), system_role="admin")
    return Request({"type": "http", "headers": [], "state": {"user": user, "auth_source": "session"}})


async def test_get_custom_skill_history_does_not_block_event_loop(tmp_path: Path) -> None:
    config = _config(tmp_path / "skills")

    def _seed() -> None:
        # 通过处理器使用的相同的用户扫描访问器进行种
        # 子， 这样既能解析相同的存储根。 已有的历
        # 史文件足以让处理器跳过404分支并读取它。
        storage = _get_user_skill_storage(config)
        storage.write_custom_skill("demo-skill", "SKILL.md", "---\nname: demo-skill\ndescription: Demo\n---\n正文")
        history_file = storage.get_skill_history_file("demo-skill")
        history_file.parent.mkdir(parents=True, exist_ok=True)
        history_file.write_text(json.dumps({"action": "human_edit", "new_content": "x"}) + "\n", encoding="utf-8")

    request = await asyncio.to_thread(_admin_request)
    await asyncio.to_thread(_seed)

    response = await get_custom_skill_history("demo-skill", request, config)

    assert len(response.history) == 1
    assert response.history[-1]["action"] == "human_edit"
