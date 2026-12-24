"""Tests for the pure TUI view-state reducer.

The reducer is the testable heart of the TUI: a pure function mapping
(state, action) -> state, with no Textual / rendering dependency.
"""

import pytest

from sinopharm.tui.view_state import (
    AssistantDelta,
    AssistantError,
    ClearRows,
    RunEnded,
    RunStarted,
    SystemMessage,
    ThreadTitle,
    ToolResult,
    ToolStarted,
    UserSubmitted,
    initial_state,
    reduce,
)


def test_user_submitted_appends_user_row():
    state = reduce(initial_state(), UserSubmitted("hello world"))
    assert len(state.rows) == 1
    row = state.rows[0]
    assert row.kind == "user"
    assert row.text == "hello world"


def test_run_started_and_ended_toggle_streaming_and_store_usage():
    state = reduce(initial_state(), RunStarted())
    assert state.streaming is True

    usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    state = reduce(state, RunEnded(usage=usage))
    assert state.streaming is False
    assert state.usage == usage


def test_assistant_delta_creates_then_extends_same_id_row():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="Hel"))
    state = reduce(state, AssistantDelta(id="m1", text="lo"))
    assert len(state.rows) == 1
    assert state.rows[0].kind == "assistant"
    assert state.rows[0].text == "Hello"
    assert state.rows[0].id == "m1"


def test_assistant_delta_with_new_id_after_tool_creates_separate_row():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="thinking"))
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="read_file", args={"path": "a.py"}))
    state = reduce(state, ToolResult(tool_call_id="t1", content="ok", is_error=False))
    state = reduce(state, AssistantDelta(id="m2", text="done"))

    kinds = [r.kind for r in state.rows]
    assert kinds == ["assistant", "tool", "assistant"]
    assert state.rows[0].text == "thinking"
    assert state.rows[2].text == "done"


def test_tool_started_appends_running_row_and_result_marks_ok():
    state = initial_state()
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="read_file", args={"path": "x.py"}))
    assert state.rows[0].kind == "tool"
    assert state.rows[0].status == "running"
    assert state.rows[0].tool_name == "read_file"

    state = reduce(state, ToolResult(tool_call_id="t1", content="file body", is_error=False))
    assert state.rows[0].status == "ok"
    assert "file body" in state.rows[0].result


def test_tool_result_with_error_marks_error_status():
    state = initial_state()
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="bash", args={}))
    state = reduce(state, ToolResult(tool_call_id="t1", content="boom", is_error=True))
    assert state.rows[0].status == "error"


def test_tool_result_without_prior_started_creates_a_completed_row():
    # 防御:如果 tool_started 块被跳出/
    # 漏出，则工具结果块仍应作为已填好卡片出场而消失。
    state = initial_state()
    state = reduce(state, ToolResult(tool_call_id="ghost", content="x", is_error=False, tool_name="bash"))
    tools = [r for r in state.rows if r.kind == "tool"]
    assert len(tools) == 1
    assert tools[0].status == "ok"


def test_tool_result_without_call_id_is_ignored():
    state = reduce(initial_state(), ToolResult(tool_call_id="", content="x", is_error=False))
    assert state.rows == ()


# ---流线化: SinopharmClient.流线化只释放
# 出每个ID的增量文本(没有重发，重播转折或累积快照)和部
# 分工具调用块。 减员后会添加文本并去复制工具卡。 -- -


def test_assistant_delta_repeating_the_accumulated_text_appends():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="ha"))
    state = reduce(state, AssistantDelta(id="m1", text="ha"))
    assert [r.kind for r in state.rows] == ["assistant"]
    assert state.rows[0].text == "haha"


def test_assistant_delta_extending_the_accumulated_text_appends():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="1"))
    state = reduce(state, AssistantDelta(id="m1", text="10"))
    state = reduce(state, AssistantDelta(id="m1", text=" apples"))
    assert state.rows[0].text == "110 apples"


def test_streaming_id_tracks_the_message_receiving_deltas_this_turn():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="answer one"))
    state = reduce(state, RunEnded())
    assert state.streaming_id is None

    state = reduce(state, RunStarted())
    assert state.streaming_id is None  # 新转弯: 还没有积极流出
    state = reduce(state, AssistantDelta(id="m2", text="new content"))
    assert state.streaming_id == "m2"

    state = reduce(state, RunEnded())
    assert state.streaming_id is None


def test_assistant_delta_for_an_older_id_updates_that_row_in_place():
    state = initial_state()
    state = reduce(state, AssistantDelta(id="m1", text="First answer."))
    state = reduce(state, UserSubmitted("second question"))
    state = reduce(state, AssistantDelta(id="m2", text="Second answer."))
    state = reduce(state, AssistantDelta(id="m1", text=" (stopped)"))

    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert [a.text for a in assistants] == ["First answer. (stopped)", "Second answer."]


def test_tool_started_dedupes_by_call_id():
    state = initial_state()
    state = reduce(state, ToolStarted(tool_call_id="tc1", tool_name="bash", args={"cmd": "l"}))
    state = reduce(state, ToolStarted(tool_call_id="tc1", tool_name="bash", args={"cmd": "ls -la"}))
    tools = [r for r in state.rows if r.kind == "tool"]
    assert len(tools) == 1
    assert "ls -la" in tools[0].detail


def test_tool_started_with_empty_call_id_is_ignored():
    state = initial_state()
    state = reduce(state, ToolStarted(tool_call_id="", tool_name="", args={}))
    assert state.rows == ()


def test_tool_started_fills_name_on_a_later_chunk():
    state = initial_state()
    state = reduce(state, ToolStarted(tool_call_id="tc1", tool_name="", args={}))
    state = reduce(state, ToolStarted(tool_call_id="tc1", tool_name="web_search", args={"query": "x"}))
    tools = [r for r in state.rows if r.kind == "tool"]
    assert len(tools) == 1
    assert tools[0].tool_name == "web_search"
    assert tools[0].title == "Search"


def test_assistant_error_appends_error_row():
    state = reduce(initial_state(), AssistantError("model exploded"))
    assert state.rows[0].kind == "assistant"
    assert state.rows[0].error is True
    assert state.rows[0].text == "model exploded"


def test_system_message_appends_with_tone():
    state = reduce(initial_state(), SystemMessage("heads up", tone="error"))
    assert state.rows[0].kind == "system"
    assert state.rows[0].tone == "error"


def test_clear_rows_empties_transcript():
    state = initial_state()
    state = reduce(state, UserSubmitted("hi"))
    state = reduce(state, ClearRows())
    assert state.rows == ()


def test_clear_rows_preserves_title_and_resets_streaming_tracking():
    state = initial_state()
    state = reduce(state, ThreadTitle("Existing thread title"))
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="m1", text="partial"))

    state = reduce(state, ClearRows())

    assert state.rows == ()
    assert state.title == "Existing thread title"
    assert state.streaming_id is None
    assert state.streaming_anonymous_row_index is None


def test_reduce_is_pure_does_not_mutate_input_state():
    state = reduce(initial_state(), UserSubmitted("first"))
    before_len = len(state.rows)
    # 重新减小时， 绝不能改变先前的状态对象。
    _ = reduce(state, UserSubmitted("second"))
    assert len(state.rows) == before_len


# ---------------------------------------------------------------------------
# 三角洲在id键和匿名路径上都逐字附上，
# 即使有人重复，扩展或前缀了所累积的文本。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("message_id", ["m1", ""], ids=["id", "anonymous"])
@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param(["谢", "谢"], id="cjk-reduplication"),
        pytest.param(["go", "go"], id="repeated-token"),
        pytest.param(["ha", "ha", "!"], id="repeated-multichar-token"),
        pytest.param(["hel", "l", "o"], id="suffix-matching-tail"),
        pytest.param(["1", "10", " apples"], id="extends-accumulated"),
        pytest.param(["\n", "\n"], id="newline-split"),
        pytest.param(["Hello ", "world"], id="plain-append"),
        pytest.param(["**", "Note", "**", ": done"], id="markdown-bold-close"),
        pytest.param(["-", " a", "\n", "-", " b"], id="markdown-list-bullet"),
        pytest.param(["```", "py", "\nx = 1\n", "```"], id="markdown-fence-close"),
        pytest.param(["|", " a ", "|", " b ", "|"], id="markdown-table-pipe"),
    ],
)
def test_assistant_deltas_accumulate_verbatim(message_id, chunks):
    state = reduce(initial_state(), RunStarted())
    for chunk in chunks:
        state = reduce(state, AssistantDelta(id=message_id, text=chunk))
    state = reduce(state, RunEnded())

    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert [a.text for a in assistants] == ["".join(chunks)]


# ---------------------------------------------------------------------------
# 空/ 缺失- 助理 Dertas: 一些提供者/ 路径从未在每通卡的ID上盖
# 章( )runtime._as_str 强制将缺失的 ID 改为“ “ ”。
# 通过 id 匹配， 类似普通路径折叠 EVERY id-len 转换为哪
# 个id-len line 恰好先存在， 因为“ “ ” 是跨转弯共享的， 不
# 像一个真 id。 这些钉入固定 : 一个空的 id 总是按出 CURRENT
# 转弯(从不曾从更早的转弯中划出一行),同时仍然将多
# 个无ID的块合在一起，这些块合法地在一个转弯内到达。
# ---------------------------------------------------------------------------


def test_assistant_delta_empty_id_starts_new_row_per_turn_not_merged_with_prior_turn():
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="First turn answer."))
    state = reduce(state, RunEnded())

    state = reduce(state, UserSubmitted("second question"))
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="Second turn answer."))
    state = reduce(state, RunEnded())

    assistants = [r for r in state.rows if r.kind == "assistant"]
    # 前缀:两个都转出share id=",因此第二个折叠到第
    # 一个通过全通刻本的id扫描，完全失去"第一个转出答案".
    assert len(assistants) == 2
    assert assistants[0].text == "First turn answer."
    assert assistants[1].text == "Second turn answer."


def test_assistant_delta_empty_id_coalesces_multiple_chunks_within_same_turn():
    """An id-less provider still streams token by token; chunks within ONE
    turn must accumulate into a single row, not fragment into many."""
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="Hel"))
    state = reduce(state, AssistantDelta(id="", text="lo"))
    state = reduce(state, AssistantDelta(id="", text=" world"))
    state = reduce(state, RunEnded())

    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert len(assistants) == 1
    assert assistants[0].text == "Hello world"


def test_assistant_delta_empty_id_starts_fresh_row_after_interleaved_tool_call():
    """An empty id has no signal to distinguish "same message, paused for a
    tool call" from "a new message that happens to also be id-less" -- unlike
    a genuine id, which naturally changes across a tool round-trip (a new
    AIMessage gets a new id; see
    test_assistant_delta_with_new_id_after_tool_creates_separate_row). Once a
    tool card has been appended, the previous anonymous row is no longer the
    transcript tail, so the next empty-id delta must start a NEW row rather
    than reach backward past the tool card and silently prepend text that
    arrived after the tool ran."""
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="Let me check. "))
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="bash", args={}))
    state = reduce(state, ToolResult(tool_call_id="t1", content="ok", is_error=False))
    state = reduce(state, AssistantDelta(id="", text="Done."))
    state = reduce(state, RunEnded())

    kinds = [r.kind for r in state.rows]
    assert kinds == ["assistant", "tool", "assistant"]
    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert [a.text for a in assistants] == ["Let me check. ", "Done."]


def test_assistant_delta_empty_id_coalesces_consecutive_chunks_before_a_tool_call():
    """Multiple id-less chunks with NOTHING interleaved (the realistic
    per-token streaming case) still coalesce into one row up until a tool
    card breaks the streak."""
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="Let me "))
    state = reduce(state, AssistantDelta(id="", text="check. "))
    state = reduce(state, ToolStarted(tool_call_id="t1", tool_name="bash", args={}))
    state = reduce(state, ToolResult(tool_call_id="t1", content="ok", is_error=False))
    state = reduce(state, RunEnded())

    kinds = [r.kind for r in state.rows]
    assert kinds == ["assistant", "tool"]
    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert assistants[0].text == "Let me check. "


def test_assistant_delta_empty_id_does_not_disturb_legitimate_id_sequence():
    """A normal, non-empty id sequence must keep coalescing correctly even
    after the transcript has already seen an earlier, unrelated empty-id
    turn (proves the two code paths -- id-keyed vs. anonymous -- don't
    interfere with each other)."""
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="anonymous turn"))
    state = reduce(state, RunEnded())

    state = reduce(state, UserSubmitted("question"))
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="m1", text="Hel"))
    state = reduce(state, AssistantDelta(id="m1", text="lo"))
    state = reduce(state, RunEnded())

    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert [a.text for a in assistants] == ["anonymous turn", "Hello"]


def test_clear_rows_resets_anonymous_streaming_index():
    """A stale anonymous-row index must not resurrect after ClearRows."""
    state = initial_state()
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="before clear"))
    state = reduce(state, ClearRows())
    state = reduce(state, RunStarted())
    state = reduce(state, AssistantDelta(id="", text="after clear"))

    assistants = [r for r in state.rows if r.kind == "assistant"]
    assert len(assistants) == 1
    assert assistants[0].text == "after clear"
