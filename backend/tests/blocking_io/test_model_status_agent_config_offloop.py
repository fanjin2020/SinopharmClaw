"""Regression anchor: ``/model`` status must not read agent configs on the event loop.

``_resolve_configured_model_name`` resolves a custom-agent selection into its
configured model, which means reading the owner's agent config from disk.
Every run and channel shares the Gateway event loop, so that read must happen
in a worker thread (``asyncio.to_thread``), mirroring ``_handle_agent_command``.
If the ``to_thread`` wrapper is ever dropped, the strict Blockbuster gate raises
``BlockingError`` at the real filesystem read below.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.channels import manager as manager_module
from app.channels.manager import ChannelManager
from app.channels.message_bus import InboundMessage, MessageBus
from app.channels.store import JsonChannelStore

pytestmark = pytest.mark.asyncio


async def test_resolve_configured_model_name_loads_agent_config_off_loop(monkeypatch, tmp_path) -> None:
    config_file = tmp_path / "agent.yaml"
    await asyncio.to_thread(config_file.write_text, "model: cfg-agent-model\n", encoding="utf-8")

    def spy_load_agent_config(name, *, user_id=None):
        # 一个真正的文件系统读取: 如果 ``_resolve_configured_model_name``
        # 再次同步调用加载器， Blockbuster 闸门在此起火。
        text = config_file.read_text(encoding="utf-8")
        assert name == "cfg-agent"
        return SimpleNamespace(model=text.split(":", 1)[1].strip())

    # 模块级导入( 收集时间): 在此导入路径本身将
    # 执行 Blockbuster 门下读取的文件。
    monkeypatch.setattr(manager_module, "load_agent_config", spy_load_agent_config)

    # JSON 存储构造器只解析路径。保持设置 I/O 出环，
    # 与上面的文件写作相同——只有管理器呼叫是被测试的单元。
    store = await asyncio.to_thread(JsonChannelStore, path=tmp_path / "store.json")
    manager = ChannelManager(bus=MessageBus(), store=store)
    thread_id = "thread-1"
    # 种子缓存:助理解析不需要客户端回转。
    manager._thread_agent_names[thread_id] = "cfg-agent"
    msg = InboundMessage(channel_name="test", chat_id="chat1", user_id="platform-user", text="/model")

    resolved, source = await manager._resolve_configured_model_name(MagicMock(), msg, thread_id)

    assert (resolved, source) == ("cfg-agent-model", "agent")
