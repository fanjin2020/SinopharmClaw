"""Shared model-response classification helpers."""

from langchain_core.messages import AIMessage

from sinopharm.agents.middlewares.model_response import has_visible_content


def test_has_visible_content_reads_plain_string_content() -> None:
    assert has_visible_content(AIMessage(content="visible answer")) is True
    assert has_visible_content(AIMessage(content="   \n ")) is False
    assert has_visible_content(AIMessage(content=[])) is False


def test_has_visible_content_reads_text_and_output_text_blocks() -> None:
    message = AIMessage(content=[{"type": "text", "text": "visible answer"}])
    assert has_visible_content(message) is True
    message = AIMessage(content=[{"type": "output_text", "text": "visible answer"}])
    assert has_visible_content(message) is True


def test_has_visible_content_ignores_whitespace_only_and_textless_blocks() -> None:
    assert has_visible_content(AIMessage(content=[{"type": "text", "text": "  "}])) is False
    assert has_visible_content(AIMessage(content=[{"type": "text"}])) is False
    assert has_visible_content(AIMessage(content=[{"type": "text", "text": 42}])) is False
    assert has_visible_content(AIMessage(content=[{"type": "reasoning", "reasoning": "thinking"}])) is False


def test_has_visible_content_keeps_visible_text_around_an_unhashable_block_type() -> None:
    # `type: []` / `type: {}` 是从a提供方中合
    # 法的 JSON;通过等分法来测试类型跳过块而不用从中件链中提升
    # 出 TypeError (llm错误处理，终端响应，模型长度).
    message = AIMessage(content=[{"type": [], "text": "ignored"}, {"type": "text", "text": "visible answer"}])
    assert has_visible_content(message) is True


def test_has_visible_content_skips_unhashable_block_types_without_other_text() -> None:
    message = AIMessage(content=[{"type": {}, "text": "ignored"}])
    assert has_visible_content(message) is False
