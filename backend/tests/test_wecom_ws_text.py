"""Regression tests for WeComChannel._on_ws_text quote parsing.

A quoted non-text message (or any payload where ``quote``/``quote.text``/
``quote.text.content`` is JSON ``null``) must not crash the text handler.
``dict.get(key, default)`` returns the stored ``None`` when the key is present
with a null value, so chaining ``.get``/``.strip`` on it raised
``AttributeError`` before the fix.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from app.channels.message_bus import MessageBus
from app.channels.wecom import WeComChannel


def _run(coro):
    """Run an async coroutine synchronously."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _channel() -> WeComChannel:
    ch = WeComChannel(bus=MessageBus(), config={})
    # 绕过真实的websocket发布路径，所以测试练
    # 习时只使用_on_ws_text中的帧分解逻辑。
    ch._publish_ws_inbound = AsyncMock()  # type: ignore[method-assign]
    return ch


class TestOnWsTextQuoteParsing:
    def test_quote_is_null_does_not_crash(self):
        ch = _channel()
        frame: dict[str, Any] = {"body": {"quote": None}}
        _run(ch._on_ws_text(frame))
        # 空文本和空引号 - > 处理器提前返回， 不发布。
        ch._publish_ws_inbound.assert_not_called()

    def test_quote_text_is_null_does_not_crash(self):
        ch = _channel()
        frame: dict[str, Any] = {"body": {"quote": {"text": None}}}
        _run(ch._on_ws_text(frame))
        ch._publish_ws_inbound.assert_not_called()

    def test_quote_content_is_null_does_not_crash(self):
        ch = _channel()
        frame: dict[str, Any] = {"body": {"quote": {"text": {"content": None}}}}
        _run(ch._on_ws_text(frame))
        ch._publish_ws_inbound.assert_not_called()

    def test_text_with_null_quote_still_publishes(self):
        # 这是崩溃固定目标: 一个真实的短信，它也带有一个 null
        # ``quote`` (e.g。引用一条非文本信息) AttributeError
        # 在达到之前 _publish_ws_inbound.
        ch = _channel()
        frame: dict[str, Any] = {"body": {"text": {"content": "hello"}, "quote": None}}
        _run(ch._on_ws_text(frame))
        ch._publish_ws_inbound.assert_called_once_with(frame, "hello")

    def test_text_and_valid_quote_are_combined(self):
        ch = _channel()
        frame: dict[str, Any] = {
            "body": {"text": {"content": "T"}, "quote": {"text": {"content": "Q"}}},
        }
        _run(ch._on_ws_text(frame))
        ch._publish_ws_inbound.assert_called_once_with(frame, "T\nQuote message: Q")
