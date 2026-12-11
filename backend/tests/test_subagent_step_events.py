"""Tests for the pure subagent step-payload builder (issue #3779).

``build_subagent_step`` turns a captured subagent message dict (the
``model_dump()`` of an AIMessage or ToolMessage) into the compact,
serializable step payload that is both streamed (``task_running``) and
persisted (``subagent.step`` run events). It is a pure function so it can
be unit-tested without the executor/graph.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deerflow.subagents.step_events import (
    SUBAGENT_EVENT_CATEGORY,
    SUBAGENT_STEP_MAX_CHARS,
    build_subagent_step,
    capture_new_step_messages,
    capture_step_message,
    subagent_run_event,
    truncate_step_text,
)


def test_ai_message_becomes_ai_step_with_tool_calls():
    message = {
        "type": "ai",
        "id": "ai-1",
        "content": "Let me search the web.",
        "tool_calls": [
            {"name": "web_search", "args": {"query": "deerflow"}, "id": "call_1", "type": "tool_call"},
        ],
    }

    step = build_subagent_step(message, task_id="call_task", message_index=1)

    assert step["task_id"] == "call_task"
    assert step["message_index"] == 1
    assert step["kind"] == "ai"
    assert step["text"] == "Let me search the web."
    assert step["truncated"] is False
    assert step["tool_calls"] == [{"name": "web_search", "args": {"query": "deerflow"}}]
    assert "tool_name" not in step


def test_tool_message_becomes_tool_step_with_output():
    message = {
        "type": "tool",
        "id": "tool-1",
        "name": "web_search",
        "tool_call_id": "call_1",
        "content": "Result: DeerFlow is a LangGraph super-agent.",
    }

    step = build_subagent_step(message, task_id="call_task", message_index=2)

    assert step["kind"] == "tool"
    assert step["tool_name"] == "web_search"
    assert step["text"] == "Result: DeerFlow is a LangGraph super-agent."
    assert step["truncated"] is False
    assert "tool_calls" not in step


def test_long_tool_output_is_truncated_and_flagged():
    big = "x" * (SUBAGENT_STEP_MAX_CHARS + 500)
    message = {"type": "tool", "name": "read_file", "content": big}

    step = build_subagent_step(message, task_id="t", message_index=3, max_chars=SUBAGENT_STEP_MAX_CHARS)

    assert step["truncated"] is True
    assert len(step["text"]) == SUBAGENT_STEP_MAX_CHARS


def test_list_content_blocks_are_flattened_to_text():
    message = {
        "type": "ai",
        "content": [
            {"type": "text", "text": "first"},
            {"type": "text", "text": "second"},
        ],
        "tool_calls": [],
    }

    step = build_subagent_step(message, task_id="t", message_index=1)

    assert "first" in step["text"]
    assert "second" in step["text"]
    assert step["tool_calls"] == []


def test_ai_text_is_also_truncated():
    big = "y" * (SUBAGENT_STEP_MAX_CHARS + 10)
    message = {"type": "ai", "content": big, "tool_calls": []}

    step = build_subagent_step(message, task_id="t", message_index=1, max_chars=SUBAGENT_STEP_MAX_CHARS)

    assert step["truncated"] is True
    assert len(step["text"]) == SUBAGENT_STEP_MAX_CHARS


def test_truncate_step_text_helper():
    assert truncate_step_text("abc", 10) == ("abc", False)
    assert truncate_step_text("abcdef", 3) == ("abc", True)


def test_capture_ai_message_appends_dict():
    captured: list[dict] = []
    seen: set[str] = set()

    appended = capture_step_message(AIMessage(content="hi", id="ai-1"), captured, seen)

    assert appended is True
    assert len(captured) == 1
    assert captured[0]["type"] == "ai"


def test_capture_tool_message_is_now_captured():
    # 递回#3779:工具输出 ToolMessage
    # 曾经被丢出，所以"每一步所出"从未到 UI /店。
    captured: list[dict] = []
    seen: set[str] = set()

    appended = capture_step_message(
        ToolMessage(content="search results", tool_call_id="call_1", name="web_search", id="tool-1"),
        captured,
        seen,
    )

    assert appended is True
    assert captured[0]["type"] == "tool"
    assert captured[0]["name"] == "web_search"


def test_capture_dedupes_by_id():
    captured: list[dict] = []
    seen: set[str] = set()
    msg = AIMessage(content="hi", id="ai-1")

    assert capture_step_message(msg, captured, seen) is True
    assert capture_step_message(msg, captured, seen) is False
    assert len(captured) == 1


def test_capture_ignores_human_message():
    captured: list[dict] = []
    seen: set[str] = set()

    appended = capture_step_message(HumanMessage(content="user input", id="h-1"), captured, seen)

    assert appended is False
    assert captured == []


def test_none_content_flattens_to_empty_string():
    # 仅取用工具 AI 转弯可以携带内容= None;必须作""(不是字面" None
    # ),相匹配的共用 message_content_to_text 后卫。
    message = {"type": "ai", "content": None, "tool_calls": []}

    step = build_subagent_step(message, task_id="t", message_index=1)

    assert step["text"] == ""


def test_ai_step_caps_large_tool_call_args():
    # 退后#3779: build_subagent_step 被封 `text`,但抄
    # 了 `tool_calls[].args`,所以一个 write_file /bash
    # 的接通带一个大请求数据的电话产生了一个无界的坚持行。 args现在也必须被封。
    big_payload = "F" * (SUBAGENT_STEP_MAX_CHARS + 4096)
    message = {
        "type": "ai",
        "content": "writing the file",
        "tool_calls": [
            {"name": "write_file", "args": {"path": "/mnt/out.txt", "content": big_payload}},
        ],
    }

    step = build_subagent_step(message, task_id="t", message_index=1, max_chars=SUBAGENT_STEP_MAX_CHARS)

    call = step["tool_calls"][0]
    assert call["name"] == "write_file"
    assert call["args_truncated"] is True
    # 序列化的词组以文本字段使用的同名封顶为界。
    assert isinstance(call["args"], str)
    assert len(call["args"]) == SUBAGENT_STEP_MAX_CHARS


def test_ai_step_keeps_small_tool_call_args_structured():
    message = {
        "type": "ai",
        "content": "searching",
        "tool_calls": [{"name": "web_search", "args": {"query": "deerflow"}}],
    }

    step = build_subagent_step(message, task_id="t", message_index=1)

    call = step["tool_calls"][0]
    assert call["args"] == {"query": "deerflow"}
    assert "args_truncated" not in call


def test_capture_new_step_messages_captures_full_multi_tool_tail():
    # 递回#3779:单个超步可以附加几个 ToolMessages (多工具转弯
    # 时每工具调用一个). Capture only messages [-1].
    # 全部都掉了， 尾部走动必须捕捉到所有新消息。
    captured: list[dict] = []
    seen: set[str] = set()

    # 春克一:人+一相声请求3 工具调用。
    chunk1 = [
        HumanMessage(content="do work", id="h-1"),
        AIMessage(content="running tools", id="ai-1"),
    ]
    processed = capture_new_step_messages(chunk1, captured, seen, 0)
    assert processed == 2
    assert [c["id"] for c in captured] == ["ai-1"]

    # 春克2:值-模子重出整个历史加3个新
    # ToolMessages,附加在一个超步。
    chunk2 = chunk1 + [
        ToolMessage(content="r1", tool_call_id="c1", name="web_search", id="tool-1"),
        ToolMessage(content="r2", tool_call_id="c2", name="read_file", id="tool-2"),
        ToolMessage(content="r3", tool_call_id="c3", name="web_search", id="tool-3"),
    ]
    processed = capture_new_step_messages(chunk2, captured, seen, processed)

    assert processed == 5
    # 所有三种工具产出都得以存活，而不仅仅是最后一种。
    assert [c["id"] for c in captured] == ["ai-1", "tool-1", "tool-2", "tool-3"]


def test_capture_new_step_messages_is_noop_on_values_reyield():
    # stream_mode ="值"以不变长
    # 度再发同一条后导消息。再处理不得重复捕获。
    captured: list[dict] = []
    seen: set[str] = set()
    messages = [AIMessage(content="hi", id="ai-1")]

    processed = capture_new_step_messages(messages, captured, seen, 0)
    assert processed == 1
    # 同样的列表递回( 无增长) —— 光标已经到尾端。
    processed = capture_new_step_messages(messages, captured, seen, processed)
    assert processed == 1
    assert len(captured) == 1


def test_capture_new_step_messages_handles_history_contraction():
    # 重回#3875阶段3: DeerFlowSummarizationMiddleware
    # 重写通过 RemoveMessage
    # (id= REMOVE_ALL_MESSAGES )的信
    # 息通道，它缩小了我们所跟踪光标下方的len(消息),没有收缩重
    # 置，每一步后 AFTER 会降压到完全超过已停用光标时为止。
    #
    # 忠于真正的中件:收缩将摘要放入 SEPARATE
    # ``summary_text`` 状态键——收
    # 缩后的訊息通道只持有被保存的最近尾巴(已见消息),
    # NOT 合成摘要AIMessage。所以收缩
    # 块是已经见的尾巴，由id去除。真正的回归覆盖是:
    # POST - 共通增长仍然被俘。
    captured: list[dict] = []
    seen: set[str] = set()

    # 预相:正常生长的转会抓住了3个步骤(cursor~4).
    ai1 = AIMessage(content="searching", id="ai-1")
    tool1 = ToolMessage(content="r1", tool_call_id="c1", name="web_search", id="tool-1")
    ai2 = AIMessage(content="done turn", id="ai-2")
    before = [HumanMessage(content="do research", id="h-1"), ai1, tool1, ai2]
    processed = capture_new_step_messages(before, captured, seen, 0)
    assert processed == 4
    assert [c["id"] for c in captured] == ["ai-1", "tool-1", "ai-2"]

    # 压缩重写频道只保留了尾巴(ai2)——长度从4个下降到1个，
    # 低于光标下。 ai2已经看到，所以解开后它就成了不开放。没有
    # 发布出新的步骤。 (摘要本身就生活在其中) summary_text
    # 绝不是可征服的使者， step_events.py
    # INVARIANT.)
    compacted = [ai2]
    processed = capture_new_step_messages(compacted, captured, seen, processed)
    assert processed == 1
    assert [c["id"] for c in captured] == ["ai-1", "tool-1", "ai-2"]  # unchanged

    # 后相接增长: 保存后后有新的转动附加。 这是固定目标中的bug
    # —— 不重置， processed_count 保持为 4,
    # 总计 (3) 从未超过它， 工具 2/ai-3 被默地丢出。
    tool2 = ToolMessage(content="r2", tool_call_id="c2", name="read_file", id="tool-2")
    ai3 = AIMessage(content="final answer", id="ai-3")
    after = [ai2, tool2, ai3]
    processed = capture_new_step_messages(after, captured, seen, processed)
    assert processed == 3
    assert [c["id"] for c in captured] == ["ai-1", "tool-1", "ai-2", "tool-2", "ai-3"]


def test_run_event_for_task_started():
    record = subagent_run_event({"type": "task_started", "task_id": "call_1", "description": "research X"})

    assert record["event_type"] == "subagent.start"
    assert record["category"] == SUBAGENT_EVENT_CATEGORY
    assert record["metadata"]["task_id"] == "call_1"
    assert record["content"]["description"] == "research X"


def test_run_event_for_task_running_carries_step_payload():
    chunk = {
        "type": "task_running",
        "task_id": "call_1",
        "message": {"type": "tool", "name": "web_search", "content": "results"},
        "message_index": 2,
    }

    record = subagent_run_event(chunk)

    assert record["event_type"] == "subagent.step"
    assert record["category"] == SUBAGENT_EVENT_CATEGORY
    assert record["metadata"] == {"task_id": "call_1", "message_index": 2}
    assert record["content"] == build_subagent_step(chunk["message"], task_id="call_1", message_index=2)


def test_run_event_for_terminal_status():
    record = subagent_run_event(
        {
            "type": "task_completed",
            "task_id": "call_1",
            "result": "done",
            "model_name": "claude-3-7-sonnet",
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        }
    )

    assert record["event_type"] == "subagent.end"
    assert record["content"]["status"] == "completed"
    assert record["content"]["result"] == "done"
    assert record["content"]["model_name"] == "claude-3-7-sonnet"
    assert record["content"]["usage"]["total_tokens"] == 120

    failed = subagent_run_event({"type": "task_failed", "task_id": "call_1", "error": "boom"})
    assert failed["content"]["status"] == "failed"
    assert failed["content"]["error"] == "boom"


def test_run_event_terminal_result_is_truncated():
    big = "z" * (SUBAGENT_STEP_MAX_CHARS + 100)
    record = subagent_run_event({"type": "task_completed", "task_id": "c1", "result": big})

    assert len(record["content"]["result"]) == SUBAGENT_STEP_MAX_CHARS
    assert record["content"]["result_truncated"] is True


def test_run_event_ignores_non_task_chunks():
    assert subagent_run_event({"type": "something_else"}) is None
    assert subagent_run_event({"no_type": True}) is None
    assert subagent_run_event("not-a-dict") is None
