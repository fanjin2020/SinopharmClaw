"""Smoke tests for the pure Rich renderers — they must render without error
and include the expected text."""

from rich.console import Console

from sinopharm.tui.render import render_header, render_status, render_transcript
from sinopharm.tui.view_state import (
    AssistantDelta,
    RunEnded,
    RunStarted,
    SystemMessage,
    ToolResult,
    ToolStarted,
    UserSubmitted,
    initial_state,
    reduce,
)


def _render_to_text(renderable) -> str:
    console = Console(width=100, no_color=True)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get()


def test_render_empty_transcript_shows_hint():
    out = _render_to_text(render_transcript(initial_state()))
    assert "Type a message" in out


def test_render_transcript_includes_all_row_kinds():
    state = initial_state()
    state = reduce(state, UserSubmitted("hello there"))
    state = reduce(state, AssistantDelta(id="m1", text="hi back"))
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="read_file", args={"path": "a.py"}))
    state = reduce(state, ToolResult(tool_call_id="t1", content="file body", is_error=False))
    state = reduce(state, SystemMessage("a note"))

    out = _render_to_text(render_transcript(state))
    assert "hello there" in out
    assert "hi back" in out
    assert "Read" in out and "a.py" in out
    assert "file body" in out
    assert "a note" in out


def test_finalized_assistant_renders_markdown():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="**bold** text\n\n## A Heading\n\n- item one"))
    out = _render_to_text(render_transcript(state))
    # Markdown被渲染出:语法标记被消耗，内容被保留。
    assert "bold" in out
    assert "**bold**" not in out
    assert "A Heading" in out
    assert "## A Heading" not in out
    assert "item one" in out


def test_actively_streaming_assistant_stays_plain():
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="m1", text="**partial heading ##"))
    out = _render_to_text(render_transcript(state))
    # 流行 NOT 必须被标记下-降(避免回流跳跃).
    assert "**partial heading ##" in out


def test_prior_message_stays_markdown_when_a_followup_run_starts():
    # 倒退:必须发出后续信息 NOT 返回对原始文本的最终标记下
    # 解答。 RunStarted 而新答案的第一个三角洲，前
    # 一个答案是最后一个助手行——它必须仍然被渲染为"马克下".
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="**bold answer**"))
    state = reduce(state, RunEnded())
    state = reduce(state, UserSubmitted("follow up"))
    state = reduce(state, RunStarted())  # 还没有新答案

    out = _render_to_text(render_transcript(state))
    assert "**bold answer**" not in out  # 仍然被击落
    assert "bold answer" in out


def test_only_the_actively_streaming_message_is_plain():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="**done**"))
    state = reduce(state, RunEnded())
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="m2", text="**streaming now"))

    out = _render_to_text(render_transcript(state))
    assert "**streaming now" in out  # 活动 m2 保持平整
    assert "**done**" not in out  # 最终确定 m1 保持平地
    assert "done" in out


def test_render_status_ready_and_working():
    ready = _render_to_text(render_status(initial_state(), model="gpt", thread_label="new"))
    assert "ready" in ready

    state = reduce(initial_state(), RunStarted())
    working = _render_to_text(render_status(state, model="gpt", thread_label="new", spinner="*"))
    assert "working" in working


def test_render_status_shows_token_usage():
    state = reduce(initial_state(), RunEnded(usage={"total_tokens": 42}))
    out = _render_to_text(render_status(state, model="gpt", thread_label="t1"))
    assert "42 tok" in out


def test_render_header_includes_model_and_cwd():
    out = _render_to_text(render_header(model="claude", thread_label="new", cwd="/tmp/proj", skills=3))
    assert "Sinopharm" in out
    assert "claude" in out
    assert "/tmp/proj" in out
