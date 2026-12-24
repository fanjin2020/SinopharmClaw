import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.gateway.routers import suggestions
from sinopharm.trace_context import request_trace_context
from sinopharm.utils import oneshot_llm


@pytest.fixture(autouse=True)
def _clear_langfuse_env(monkeypatch):
    from sinopharm.config.tracing_config import reset_tracing_config

    for name in ("LANGFUSE_TRACING", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "DEER_FLOW_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    reset_tracing_config()
    # 这些测试绕行路径验证以进行剖析和追踪。模型输入通过 HTTP
    # test_suggestions_model_authorization 中进行。
    monkeypatch.setattr(suggestions, "get_current_user_from_request", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(suggestions, "authorize_model_use", lambda *_args, **_kwargs: None)
    yield
    reset_tracing_config()


def test_strip_markdown_code_fence_removes_wrapping():
    text = '```json\n["a"]\n```'
    assert suggestions._strip_markdown_code_fence(text) == '["a"]'


def test_strip_markdown_code_fence_no_fence_keeps_content():
    text = '  ["a"]  '
    assert suggestions._strip_markdown_code_fence(text) == '["a"]'


def test_parse_json_string_list_filters_invalid_items():
    text = '```json\n["a", " ", 1, "b"]\n```'
    assert suggestions._parse_json_string_list(text) == ["a", "b"]


def test_parse_json_string_list_rejects_non_list():
    text = '{"a": 1}'
    assert suggestions._parse_json_string_list(text) is None


def test_strip_think_blocks_removes_complete_block():
    text = "<think>\nreasoning here\n</think>\nanswer"
    assert suggestions._strip_think_blocks(text) == "answer"


def test_strip_think_blocks_is_case_insensitive():
    text = "<Think>reasoning</THINK>\nanswer"
    assert suggestions._strip_think_blocks(text) == "answer"


def test_strip_think_blocks_drops_unclosed_block():
    # 理由模型在 max_tokens 中截断，发出一个未关闭的 " 思考 "。
    text = "<think>\nreasoning that never finished because tokens ran out"
    assert suggestions._strip_think_blocks(text) == ""


def test_strip_think_blocks_keeps_text_without_think():
    text = '["a", "b"]'
    assert suggestions._strip_think_blocks(text) == '["a", "b"]'


def test_parse_json_string_list_ignores_brackets_inside_think_block():
    # MiniMax - M3 将其思维链缩入内容中的"想" /think "
    # reasoning_split "= false ",当该推理包含"['/'"时，
    # 旧的发现('') /rfind (''))逻辑抓住了错误的跨度并解析失败了。
    text = '<think>\nMaybe a list like ["x", "y"] could work. Let me craft 3.\n</think>\n["Q1", "Q2", "Q3"]'
    assert suggestions._parse_json_string_list(text) == ["Q1", "Q2", "Q3"]


def test_parse_json_string_list_strips_think_then_code_fence():
    text = '<think>reasoning</think>\n```json\n["Q1", "Q2"]\n```'
    assert suggestions._parse_json_string_list(text) == ["Q1", "Q2"]


def test_generate_suggestions_strips_inline_think_block(monkeypatch):
    # 端到端:模型返回思维内置后再取 JSON 阵列。
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="介绍深度学习"),
            suggestions.SuggestionMessage(role="assistant", content="深度学习是机器学习的分支。"),
        ],
        n=3,
        model_name=None,
    )
    content = '<think>\nThe user asked about deep learning. Options: maybe [1] frameworks, [2] math basics.\n</think>\n["深度学习和机器学习的区别？", "常用框架有哪些？", "需要什么数学基础？"]'
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=content))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["深度学习和机器学习的区别？", "常用框架有哪些？", "需要什么数学基础？"]


def test_format_conversation_formats_roles():
    messages = [
        suggestions.SuggestionMessage(role="User", content="Hi"),
        suggestions.SuggestionMessage(role="assistant", content="Hello"),
        suggestions.SuggestionMessage(role="system", content="note"),
    ]
    assert suggestions._format_conversation(messages) == "User: Hi\nAssistant: Hello\nsystem: note"


def test_generate_suggestions_parses_and_limits(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=3,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='```json\n["Q1", "Q2", "Q3", "Q4"]\n```'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # 绕行 require_permission 装饰(需要请求
    # + thread_store )——这些测试覆盖了解析逻辑。
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2", "Q3"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_respects_configured_max(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=4,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='["Q1", "Q2", "Q3", "Q4"]'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(
        suggestions.generate_suggestions.__wrapped__(
            "t1",
            req,
            request=None,
            config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True, max_suggestions=2)),
        )
    )

    assert result.suggestions == ["Q1", "Q2"]


def test_generate_suggestions_injects_sinopharm_trace_metadata_when_langfuse_enabled(monkeypatch):
    monkeypatch.setenv("LANGFUSE_TRACING", "true")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    from sinopharm.config.tracing_config import reset_tracing_config

    reset_tracing_config()
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=1,
        model_name="suggest-model",
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='["Q1"]'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    try:
        with request_trace_context("suggest-trace-1"):
            result = asyncio.run(suggestions.generate_suggestions.__wrapped__("thread-suggest", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))
    finally:
        reset_tracing_config()

    assert result.suggestions == ["Q1"]
    metadata = fake_model.ainvoke.await_args.kwargs["config"]["metadata"]
    assert metadata["deerflow_trace_id"] == "suggest-trace-1"
    assert metadata["langfuse_session_id"] == "thread-suggest"
    assert metadata["langfuse_trace_name"] == "suggest_agent"


def test_generate_suggestions_parses_list_block_content(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=[{"type": "text", "text": '```json\n["Q1", "Q2"]\n```'}]))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # 绕行 require_permission 装饰(需要请求
    # + thread_store )——这些测试覆盖了解析逻辑。
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_parses_output_text_block_content(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=[{"type": "output_text", "text": '```json\n["Q1", "Q2"]\n```'}]))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # 绕行 require_permission 装饰(需要请求
    # + thread_store )——这些测试覆盖了解析逻辑。
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_returns_empty_on_model_error(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[suggestions.SuggestionMessage(role="user", content="Hi")],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # 绕行 require_permission 装饰(需要请求
    # + thread_store )——这些测试覆盖了解析逻辑。
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == []


def test_generate_suggestions_returns_empty_when_disabled(monkeypatch):
    """Ensure suggestions are bypassed and returned an empty list when disabled in config."""
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=3,
        model_name=None,
    )

    mock_config = SimpleNamespace(suggestions=SimpleNamespace(enabled=False))

    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(side_effect=RuntimeError("Model should not be called."))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=mock_config))

    assert result.suggestions == []
    fake_model.ainvoke.assert_not_called()


def test_get_suggestions_config():
    """Ensure the GET /config endpoint correctly returns the boolean state."""

    # 启用时进行测试
    mock_config_true = SimpleNamespace(suggestions=SimpleNamespace(enabled=True))
    result_true = asyncio.run(suggestions.get_suggestions_config(config=mock_config_true))
    assert result_true.enabled is True
    assert result_true.max_suggestions == 3

    # 禁用时测试
    mock_config_false = SimpleNamespace(suggestions=SimpleNamespace(enabled=False, max_suggestions=4))
    result_false = asyncio.run(suggestions.get_suggestions_config(config=mock_config_false))
    assert result_false.enabled is False
    assert result_false.max_suggestions == 4
