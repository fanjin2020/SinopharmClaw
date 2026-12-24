"""Tests for tool_result_meta normalization logic."""

from __future__ import annotations

import json
import os

import pytest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from sinopharm.agents.middlewares.tool_result_meta import (
    TOOL_META_KEY,
    TOOL_RESULT_ERROR_TYPES,
    ToolResultMeta,
    normalize_tool_message,
    normalize_tool_result,
    stamp_exception_meta,
)


def _make_msg(content: str, *, status: str = "success", kwargs: dict[str, object] | None = None) -> ToolMessage:
    return ToolMessage(
        content=content,
        tool_call_id="tc-1",
        name="test_tool",
        status=status,
        additional_kwargs=kwargs or {},
    )


def _meta(msg: ToolMessage) -> dict[str, object]:
    return msg.additional_kwargs[TOOL_META_KEY]


# ---------------------------------------------------------------------------
# 已加盖的邮件不是覆盖的


def test_existing_meta_is_preserved():
    existing = {"status": "success", "source": "custom"}
    msg = _make_msg("hello", kwargs={TOOL_META_KEY: existing})
    result = normalize_tool_message(msg)
    assert result.additional_kwargs[TOOL_META_KEY] is existing


@pytest.mark.parametrize("name", ["bash", "bash_tool"])
@pytest.mark.parametrize("content", ["\nExit Code: 1", "12 passed, 1 error\nExit Code: 7", "Command exited with code 3", "partial output\nExit Code: -9", "Command timed out\nExit Code: 124"])
def test_bash_nonzero_exit_marker_is_a_recoverable_error(name, content):
    msg = ToolMessage(content=content, tool_call_id="bash-1", name=name)
    normalize_tool_message(msg)
    assert _meta(msg) == {
        "status": "error",
        "error_type": "unknown",
        "recoverable_by_model": True,
        "recommended_next_action": "try_alternative",
        "source": "content_analysis",
    }


def test_bash_nonzero_exit_repairs_legacy_analysis_success_without_changing_producer_meta():
    legacy = {"status": "success", "source": "content_analysis"}
    msg = ToolMessage(content="\nExit Code: 1", tool_call_id="bash-1", name="bash", additional_kwargs={TOOL_META_KEY: legacy, "deerflow_tool_receipt": {"status": "success"}})
    normalize_tool_message(msg)
    assert _meta(msg)["status"] == "error"
    assert legacy == {"status": "success", "source": "content_analysis"}
    assert msg.additional_kwargs["deerflow_tool_receipt"]["status"] == "success"


@pytest.mark.parametrize("source", ["tool_return", "exception", "progress_middleware", "custom"])
def test_bash_nonzero_exit_preserves_explicit_producer_meta(source):
    existing = {"status": "success", "source": source}
    msg = ToolMessage(content="\nExit Code: 1", tool_call_id="bash-1", name="bash", additional_kwargs={TOOL_META_KEY: existing})
    assert _meta(normalize_tool_message(msg)) is existing


@pytest.mark.parametrize(
    "name,content",
    [
        ("bash", "ok\nExit Code: 0"),
        ("bash", "Command exited with code 0"),
        ("bash", "Exit Code: 1\nordinary final output"),
        ("bash", "validating error path: Command exited with code 3\n5 passed"),
        ("bash", "A document says Exit Code: 1"),
        ("read_file", "\nExit Code: 1"),
        ("web_fetch", "Command exited with code 3"),
    ],
)
def test_bash_exit_marker_does_not_classify_other_tool_content_or_prose(name, content):
    msg = ToolMessage(content=content, tool_call_id="call-1", name=name)
    assert _meta(normalize_tool_message(msg))["status"] == "success"


def test_bash_exit_status_does_not_classify_arbitrary_stdout_as_an_auth_error():
    msg = ToolMessage(content="Processed row 403\nExit Code: 1", tool_call_id="bash-1", name="bash")
    assert _meta(normalize_tool_message(msg))["error_type"] == "unknown"


@pytest.mark.skipif(os.name == "nt", reason="POSIX inert shell command")
@pytest.mark.parametrize(
    "command,output,status",
    [
        (": attempt-0; exit 1", "\nExit Code: 1", "error"),
        ("printf 'x\\n' | grep z", "\nExit Code: 1", "error"),
        ("printf 'x\\n' | grep z || true", "(no output)", "success"),
    ],
)
def test_native_bash_exit_is_stamped_before_receipt(monkeypatch, command, output, status):
    from types import SimpleNamespace

    from sinopharm.agents.middlewares.tool_error_handling_middleware import ToolErrorHandlingMiddleware
    from sinopharm.agents.middlewares.tool_receipt_middleware import ToolReceiptMiddleware
    from sinopharm.sandbox.local import local_sandbox

    monkeypatch.setattr(local_sandbox, "build_sandbox_env", lambda _injected: {"PATH": os.defpath})
    actual = local_sandbox.LocalSandbox("exit-status-probe").execute_command(command, timeout=5)
    assert actual == output
    request = SimpleNamespace(tool_call={"id": "bash-1", "name": "bash", "args": {"command": command}})
    errors = ToolErrorHandlingMiddleware()
    result = ToolReceiptMiddleware().wrap_tool_call(request, lambda req: errors.wrap_tool_call(req, lambda _: ToolMessage(content=actual, tool_call_id="bash-1", name="bash")))
    assert _meta(result)["status"] == status
    assert _meta(result)["recoverable_by_model"] is True
    assert result.additional_kwargs["deerflow_tool_receipt"]["status"] == status


# ---------------------------------------------------------------------------
# 错误前缀 tool_return 路径


@pytest.mark.parametrize(
    "snippet,expected_type",
    [
        ("Error: 401 unauthorized", "auth"),
        ("Error: permission denied for path", "permission"),
        ("Error: 429 rate limit exceeded", "rate_limited"),
        ("Error: connection timeout", "transient"),
        ("Error: tool not configured", "config"),
        ("Error: no results found for query", "no_results"),
        ("Error: file not found", "not_found"),
        ("Error: internal error 500", "internal"),
        ("Error: something completely unexpected happened", "unknown"),
    ],
)
def test_error_prefix_classification(snippet: str, expected_type: str):
    msg = _make_msg(snippet, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == expected_type
    assert m["error_type"] in TOOL_RESULT_ERROR_TYPES
    assert m["source"] == "tool_return"


def test_auth_error_is_unrecoverable_and_stop():
    msg = _make_msg("Error: invalid api key", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["recoverable_by_model"] is False
    assert m["recommended_next_action"] == "stop"


def test_no_api_key_is_config_not_auth():
    # 区分"缺""错""键"(配置)与"错"键"(自动):
    # - 认证规则关键字 : “ 无效的 api 密钥 ” (提供但被拒绝的密钥)
    # - 配置规则关键词:"没有api键"(键完全没有设置)
    # 这两个短语并不相重叠，所以规则顺序不影响这个特
    # 定的情况。 这个测试文件记录了语义区分——一个缺
    # 失 API 的密钥是一个配置问题，而不是认证失败。
    msg = _make_msg("Error: no api key configured", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["error_type"] == "config", "missing API key is a config issue, not auth"
    assert m["recommended_next_action"] == "stop"
    assert m["recoverable_by_model"] is False


def test_rate_limited_error_suggests_summarize():
    msg = _make_msg("Error: rate limited", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["recommended_next_action"] == "summarize"
    assert m["recoverable_by_model"] is False


def test_no_results_suggests_rewrite_query():
    msg = _make_msg("Error: no results found", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["recoverable_by_model"] is True
    assert m["recommended_next_action"] == "rewrite_query"


# ---------------------------------------------------------------------------
# 非标准错误路径( 状态=" error", 无" 错误:" 前缀)


def test_nonstd_error_status_classifies_from_content():
    # 返回状态="error"的工具，没有"Error:"前缀为 tool_return,并非例外。
    # 实际例外预先被标记为 stamp_exception_meta 并提前出站 normalize_tool_message。
    msg = _make_msg("ConnectionError: connection refused", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["source"] == "tool_return"
    assert m["error_type"] == "transient"


def test_nonstd_error_status_timeout_content():
    msg = _make_msg("timeout occurred", status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["source"] == "tool_return"
    assert m["error_type"] == "transient"


def test_nonstd_error_status_json_classifies_from_error_field():
    # 当状态="error"和内容为 JSON 时，分类必须只使用"
    # error"字段值——而不是"query"等其它字段中出现的关键词。
    content = '{"error": "api limit exceeded", "query": "connection test timeout"}'
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["source"] == "tool_return"
    # 查询中的"连接"和"超时"不得触发瞬间。出错字段"
    # api limit"与任何规则相去甚远 ~ 未知。
    assert m["error_type"] == "unknown"


def test_nonstd_error_status_json_no_error_key_is_unknown():
    # JSON,没有"error"密钥的 NOT 必须从其他字段值中分类。
    # 之前,{"消息":"连接拒绝"}会被传递到_classify_error_text,
    # 并通过"连接"与瞬间规则相匹配。现在的完整 JSON 被视作未知。
    content = '{"message": "connection refused"}'
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "unknown", "JSON dict with no 'error' key must resolve to unknown"


def test_nonstd_error_status_json_no_error_key_with_dangerous_field_is_unknown():
    # {' user_id ":401}以前触发的认证站。现在必须未知。
    content = '{"user_id": 401, "action": "login"}'
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "unknown"
    assert m["recommended_next_action"] != "stop", "spurious 401 in non-error field must not trigger stop"


def test_nonstd_error_status_non_json_content_still_classified():
    # 具有"error"状态的平正文字(不是 JSON ),仍须从内容中分类。
    content = "connection refused: remote host unreachable"
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "transient"


def test_json_error_field_dict_is_serialized_not_repr():
    # FastAPI-tyle:{"error": [{"loc":["body"],"msg":"缺少需要的
    # 字段"}}})' (")"(")会产生 Python repr 包含"缺少需要" → 配置 ~ stop.
    # json.dumps 出产一款不应出自虚假相配的清真 JSON 字符串。
    import json as _json

    error_val = [{"loc": ["body"], "msg": "missing required field"}]
    content = _json.dumps({"error": error_val})
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    # JSON - 串行化错误列表包含"缺少需要的字段",这是配置规则中的 IS.
    # 这是正确的分类(验证错误 IS 是一个配置类问题).
    # 关键要求是，我们是从错误字段值中进行分类，而不是再生噪声。
    assert m["error_type"] == "config"


def test_no_results_success_response_is_partial_success():
    # 返回状态="成功"且"未发现结果"内容的工具必须作为 partial_success
    # 处理，所以 ToolProgressMiddleware 可以检测停滞。
    for phrase in ("no results found", "No Content Found here", "no images found for query"):
        msg = _make_msg(phrase, status="success")
        result = normalize_tool_message(msg)
        m = _meta(result)
        assert m["status"] == "partial_success", f"expected partial_success for: {phrase!r}"
        assert m["recommended_next_action"] == "rewrite_query"


# ---------------------------------------------------------------------------
# 部分成功检测


def test_partial_markers_detected():
    for marker in ("partial results available", "limited results returned", "truncated output", "results may be incomplete"):
        msg = _make_msg(f"Here are some {marker} from the search.", status="success")
        result = normalize_tool_message(msg)
        m = _meta(result)
        assert m["status"] == "partial_success", f"expected partial_success for: {marker}"
        assert m["recommended_next_action"] == "rewrite_query"


def test_short_terse_success_is_not_partial():
    # "Ok"是 write_file / str_replace 等突变工具的有效而完全的成功响应。
    # partial_success 现在只被封入_PARTIAL_MARKERS上，而不是内容长度。
    msg = _make_msg("Ok.", status="success")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "success"
    assert m["source"] == "content_analysis"


def test_empty_content_is_not_partial():
    # 空内容没有部分标记，因此它会成功。
    msg = _make_msg("", status="success")
    result = normalize_tool_message(msg)
    m = _meta(result)
    # 空内容成功( 没有部分标记)
    assert m["status"] == "success"


# ---------------------------------------------------------------------------
# 成功路径


def test_substantial_content_is_success():
    content = "A" * 200
    msg = _make_msg(content, status="success")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "success"
    assert m["source"] == "content_analysis"
    assert m["recommended_next_action"] == "continue"
    assert m["error_type"] is None


# ---------------------------------------------------------------------------
# ToolResultMeta 数据级往返


def test_tool_result_meta_from_dict():
    msg = _make_msg("A" * 200)
    result = normalize_tool_message(msg)
    meta_dict = _meta(result)
    meta = ToolResultMeta(**meta_dict)
    assert meta.status == "success"
    assert meta.error_type is None
    assert meta.recommended_next_action == "continue"


# ---------------------------------------------------------------------------
# stamp_exception_meta


def test_stamp_exception_meta_classifies_from_exc_info_not_content():
    # 内容说"没有结果",但 exc_info 说"连接被拒绝"—— stamp_exception_meta
    # 必须使用 exc_info,产生瞬态，而不是 no_results.
    msg = _make_msg("Error: no results found", status="error")
    result = stamp_exception_meta(msg, "ConnectionError: connection refused")
    m = _meta(result)
    assert m["source"] == "exception"
    assert m["error_type"] == "transient"


def test_stamp_exception_meta_overwrites_existing_meta():
    pre_existing = {TOOL_META_KEY: {"source": "tool_return", "error_type": "unknown"}}
    msg = _make_msg("Error: no results found", status="error", kwargs=pre_existing)
    result = stamp_exception_meta(msg, "PermissionError: access denied")
    m = _meta(result)
    assert m["source"] == "exception"
    assert m["error_type"] == "permission"


def test_stamp_exception_meta_preserves_other_additional_kwargs():
    msg = _make_msg("irrelevant", status="error", kwargs={"subagent_status": "running"})
    result = stamp_exception_meta(msg, "TimeoutError: timed out")
    assert result.additional_kwargs["subagent_status"] == "running"
    assert TOOL_META_KEY in result.additional_kwargs


# ---------------------------------------------------------------------------
# normalize_tool_result 处理命令包装


def test_normalize_tool_result_passthrough_command():
    cmd = Command(goto="next_node")
    result = normalize_tool_result(cmd)
    assert result is cmd


def test_normalize_tool_result_stamps_tool_message():
    msg = _make_msg("A" * 200)
    result = normalize_tool_result(msg)
    assert isinstance(result, ToolMessage)
    assert TOOL_META_KEY in result.additional_kwargs


# ---------------------------------------------------------------------------
# JSON - 被包装出错的检测


def test_normalize_json_error_config_classified_as_error():
    content = '{"error": "BRAVE_SEARCH_API_KEY is not configured", "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "config"
    assert m["source"] == "tool_return"


def test_normalize_json_error_no_results_classified_correctly():
    content = '{"error": "No results found", "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "no_results"
    assert m["recoverable_by_model"] is True


def test_normalize_json_null_error_not_treated_as_error():
    content = '{"error": null, "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] != "error"


def test_normalize_json_no_error_key_not_treated_as_error():
    content = '{"results": [{"title": "page one", "url": "https://example.com/one", "content": "summary one"}], "total": 1}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "success"


def test_normalize_malformed_json_not_treated_as_error():
    content = '{"error": "broken json'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] != "error"


def test_normalize_json_error_with_leading_whitespace():
    content = '  {"error": "No results found", "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "no_results"


def test_normalize_json_numeric_error_classified_correctly():
    content = '{"error": 404, "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "not_found"


def test_normalize_json_zero_error_not_treated_as_error():
    content = '{"error": 0, "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] != "error"


def test_normalize_json_false_error_not_treated_as_error():
    content = '{"error": false, "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] != "error"


def test_normalize_json_boolean_true_error_classified_as_unknown():
    """Boolean True in the error field means 'an error occurred' and must be classified.

    str(True) = "True" which matches no keyword rule, so the result is error/unknown.
    This is intentional: a boolean True error is a real error with no further detail.
    """
    content = '{"error": true, "query": "test"}'
    msg = _make_msg(content)
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == "unknown"  # str ( True )=" True " 无关键词规则匹配
    assert m["recoverable_by_model"] is True
    assert m["recommended_next_action"] == "try_alternative"


# ---------------------------------------------------------------------------
# M2 回归:语义-零出错字符串必须被作为出错处理 NOT.


@pytest.mark.parametrize(
    "error_value",
    ["none", "None", "NONE", "null", "Null", "false", "False", "no", "ok", "success", "n/a", ""],
)
def test_normalize_json_semantic_zero_error_string_not_treated_as_error(error_value: str):
    """M2 regression: error field containing a conventional 'no-error' string must not trigger misclassification.

    Tools sometimes return {"error": "none", "results": [...]} on success.
    The string "none" is truthy in Python, so without this guard the message
    would have been classified as error (unknown), inflating stagnation counters.

    Note: the empty-string case ("") is handled by the falsy guard (`if not error: return None`)
    in _extract_json_error_text rather than by _SEMANTIC_ZERO_ERROR_STRINGS.  Both paths produce
    the same outcome (no misclassification), but the mechanism differs from the other cases here.
    """
    content = json.dumps({"error": error_value, "results": ["item1", "item2", "item3"]})
    msg = _make_msg(content, status="success")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] != "error", f'error="{error_value}" should not be treated as an error; got status={m["status"]!r}'


# ---------------------------------------------------------------------------
# 数字关键词字边界匹配 _match_keyword.


@pytest.mark.parametrize(
    "content, expected_error_type",
    [
        # 正:字边界上的数字编码 → 正确的分类
        ("Error: HTTP 500 Internal Server Error", "internal"),
        ("Error: returned status 500", "internal"),
        ("Error: 401 Unauthorized", "auth"),
        ("Error: 404 Not Found", "not_found"),
        # 负:嵌入于更长的符文中的数值代码 → 必须决心去"未知".
        # 使用准确的"未知"断言，这样任何意外吸收这些字符串的未来
        # 规则添加都会被捕获(一个广义的排除列表会错过新的匹配).
        ("Error: took 500ms to respond", "unknown"),
        ("Error: query returned 4010 rows", "unknown"),
        ("Error: batch 401A failed", "unknown"),
        ("Error: response contained 5000 items", "unknown"),
    ],
)
def test_numeric_keyword_word_boundary(content: str, expected_error_type: str):
    """Numeric HTTP codes must match only at word boundaries to avoid false positives.

    '500ms', '4010', '401A', '5000' must not trigger internal/auth/not_found rules.
    Negative cases assert exactly 'unknown' so future rule additions that accidentally
    absorb these strings are caught — a broad exclusion-list assertion would not be.
    """
    msg = _make_msg(content, status="error")
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["error_type"] == expected_error_type, f"{content!r} → expected {expected_error_type!r}, got {m['error_type']!r}"


# ---------------------------------------------------------------------------
# 结构化故障 subagent_status 起) (委托任务命令结果)
#


@pytest.mark.parametrize(
    "subagent_status",
    ["failed", "cancelled", "timed_out", "polling_timed_out"],
)
def test_subagent_failure_statuses_stamp_error(subagent_status: str):
    """Task failures leave ToolMessage.status=success and no Error: prefix."""
    msg = _make_msg(
        f"Task {subagent_status.replace('_', ' ')}. Result: boom",
        status="success",
        kwargs={"subagent_status": subagent_status, "subagent_error": "connection timeout"},
    )
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "error"
    assert m["source"] == "tool_return"
    assert m["error_type"] == "transient"
    assert result.additional_kwargs["subagent_status"] == subagent_status


def test_subagent_completed_still_content_analyzed():
    msg = _make_msg(
        "Task Succeeded. Result: ok",
        status="success",
        kwargs={"subagent_status": "completed"},
    )
    result = normalize_tool_message(msg)
    m = _meta(result)
    assert m["status"] == "success"


@pytest.mark.parametrize(
    "subagent_status",
    ["failed", "cancelled", "timed_out", "polling_timed_out"],
)
def test_normalize_tool_result_command_task_failures(subagent_status: str):
    msg = _make_msg(
        f"Task {subagent_status}. detail",
        status="success",
        kwargs={"subagent_status": subagent_status, "subagent_error": "Task failed"},
    )
    cmd = Command(update={"messages": [msg]})
    result = normalize_tool_result(cmd, tool_call_id="tc-1")
    assert isinstance(result, Command)
    stamped = result.update["messages"][0]
    assert _meta(stamped)["status"] == "error"
