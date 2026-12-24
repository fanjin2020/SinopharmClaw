"""Tests for the head500 + tail500 message truncation in format_conversation_for_update."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from sinopharm.agents.memory.backends.deermem.deermem.core.prompt import format_conversation_for_update


def test_long_message_keeps_head_and_tail_drops_middle() -> None:
    # 600个头字字符+400个中段+600个尾巴=1600个( >1000->截取).
    long_content = "H" * 600 + "M" * 400 + "T" * 600
    result = format_conversation_for_update([HumanMessage(content=long_content)])

    assert "[truncated]" in result
    # 最初的500名和最后的500名角色幸存。
    assert "H" * 500 in result
    assert "T" * 500 in result
    # 中间的街区被放弃了。
    assert "M" * 400 not in result


def test_message_under_threshold_is_not_truncated() -> None:
    result = format_conversation_for_update([HumanMessage(content="a short message")])
    assert "[truncated]" not in result
    assert "a short message" in result


def test_message_exactly_1000_chars_is_not_truncated() -> None:
    # 守卫严格来说大于1000,所以1000个字符通过整个。
    result = format_conversation_for_update([HumanMessage(content="x" * 1000)])
    assert "[truncated]" not in result


def test_message_1001_chars_is_truncated() -> None:
    result = format_conversation_for_update([HumanMessage(content="x" * 1001)])
    assert "[truncated]" in result


def test_truncation_then_html_escape_preserves_head_marker() -> None:
    # 领先的“ <b>”必须是 HTML- 断后
    # 逃出(防弹),头被保存到500Char边界。
    long_content = "<b>" + "y" * 1500
    result = format_conversation_for_update([HumanMessage(content=long_content)])
    assert "&lt;b&gt;" in result
    assert "[truncated]" in result


def test_truncation_applies_to_ai_messages_too() -> None:
    long_content = "A" * 700 + "B" * 700
    result = format_conversation_for_update([AIMessage(content=long_content)])
    assert "[truncated]" in result
    assert "A" * 500 in result
    assert "B" * 500 in result
