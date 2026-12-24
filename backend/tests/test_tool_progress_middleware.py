"""Tests for ToolProgressMiddleware state machine (RFC #3177)."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.types import Command

from sinopharm.agents.middlewares.tool_progress_middleware import (
    ToolProgressMiddleware,
    is_near_duplicate,
    word_set,
)
from sinopharm.agents.middlewares.tool_result_meta import TOOL_META_KEY
from sinopharm.runtime.events.store.memory import MemoryRunEventStore
from sinopharm.runtime.journal import RunJournal

# ---------------------------------------------------------------------------
# 辅助函数


def _make_runtime(thread_id: str = "t1", run_id: str = "r1") -> MagicMock:
    rt = MagicMock()
    rt.context = {"thread_id": thread_id, "run_id": run_id}
    return rt


def _make_tool_request(tool_name: str = "web_search", *, runtime: MagicMock | None = None) -> SimpleNamespace:
    rt = runtime or _make_runtime()
    return SimpleNamespace(
        tool_call={"name": tool_name, "id": f"tc-{tool_name}"},
        runtime=rt,
    )


def _meta_kwargs(
    *,
    status: str = "success",
    error_type: str | None = None,
    recoverable_by_model: bool = True,
    recommended_next_action: str = "continue",
    source: str = "content_analysis",
) -> dict[str, object]:
    return {
        TOOL_META_KEY: {
            "status": status,
            "error_type": error_type,
            "recoverable_by_model": recoverable_by_model,
            "recommended_next_action": recommended_next_action,
            "source": source,
        }
    }


def _make_tool_message(
    content: str = "A" * 200,
    *,
    tool_name: str = "web_search",
    meta_kwargs: dict[str, object] | None = None,
) -> ToolMessage:
    return ToolMessage(
        content=content,
        tool_call_id=f"tc-{tool_name}",
        name=tool_name,
        status="success",
        additional_kwargs=meta_kwargs or _meta_kwargs(),
    )


def _make_non_recoverable_error_message(
    content: str = "Error: rate limited",
    *,
    tool_name: str = "web_search",
    error_type: str = "rate_limited",
    recommended_next_action: str = "summarize",
) -> ToolMessage:
    """Non-recoverable stagnation error (recoverable_by_model=False, non-stop).
    Unlike auth/config, these go through the stagnation counter, but should
    still reach BLOCKED because the model cannot fix them by retrying.
    """
    return ToolMessage(
        content=content,
        tool_call_id=f"tc-{tool_name}",
        name=tool_name,
        status="error",
        additional_kwargs=_meta_kwargs(
            status="error",
            error_type=error_type,
            recoverable_by_model=False,
            recommended_next_action=recommended_next_action,
        ),
    )


def _make_error_message(
    content: str = "Error: no results found",
    *,
    tool_name: str = "web_search",
    error_type: str = "no_results",
    recoverable_by_model: bool = True,
    recommended_next_action: str = "rewrite_query",
) -> ToolMessage:
    return ToolMessage(
        content=content,
        tool_call_id=f"tc-{tool_name}",
        name=tool_name,
        status="error",
        additional_kwargs=_meta_kwargs(
            status="error",
            error_type=error_type,
            recoverable_by_model=recoverable_by_model,
            recommended_next_action=recommended_next_action,
        ),
    )


def _make_model_request(messages: list, runtime: MagicMock) -> MagicMock:
    req = MagicMock()
    req.messages = list(messages)
    req.runtime = runtime

    def _override(**kw) -> MagicMock:
        updated = MagicMock()
        updated.messages = kw.get("messages", req.messages)
        updated.runtime = runtime
        updated.override = req.override
        return updated

    req.override = _override
    return req


def _make_mw(**kwargs) -> ToolProgressMiddleware:
    defaults = {
        "stagnation_threshold": 3,
        "warn_escalation_count": 2,
        "inject_assessment": True,
        "jaccard_threshold": 0.8,
        "min_words": 5,
    }
    defaults.update(kwargs)
    return ToolProgressMiddleware(**defaults)


# ---------------------------------------------------------------------------
# 单位测试 : word_set 财务报告和已审计财务报表 is_near_duplicate


def test_word_set_extracts_words_ge_3():
    ws = word_set("go quick brown fox")
    assert "go" not in ws
    assert "quick" in ws
    assert "brown" in ws
    assert "fox" in ws


def test_is_near_duplicate_above_threshold():
    ws1 = frozenset("quick brown fox jumps over lazy dog".split())
    ws2 = frozenset("quick brown fox jumps over lazy dog".split())
    assert is_near_duplicate(ws2, [ws1], threshold=0.8, min_words=5)


def test_is_near_duplicate_near_threshold():
    # ws1有8个字;ws2分享了其中7个字并增加了1个新字。
    # 相接=7, 结合=9 相接=7/9 相接=0.778 < 0.873 相接 NOT 重复。
    # ws3共享了全部8个原词并增加了1个新词。
    # 相接=8, 结合=9 相接=8/9 相接=0.889 相接0.8 相接 IS 相接。
    base = frozenset("alpha bravo charlie delta echo foxtrot golf hotel".split())
    nearly_below = frozenset("alpha bravo charlie delta echo foxtrot golf india".split())  # 7/9 ≈ 0.778
    nearly_above = frozenset("alpha bravo charlie delta echo foxtrot golf hotel india".split())  # 8/9 ≈ 0.889
    assert not is_near_duplicate(nearly_below, [base], threshold=0.8, min_words=5)
    assert is_near_duplicate(nearly_above, [base], threshold=0.8, min_words=5)


def test_is_near_duplicate_below_threshold():
    ws1 = frozenset("apple banana cherry delta echo".split())
    ws2 = frozenset("xray yankee zulu alpha bravo".split())
    assert not is_near_duplicate(ws2, [ws1], threshold=0.8, min_words=5)


def test_is_near_duplicate_too_short_skips_check():
    ws1 = frozenset("apple".split())
    ws2 = frozenset("apple".split())
    # min_words =5 但len == 1,所以不能重复
    assert not is_near_duplicate(ws2, [ws1], threshold=0.8, min_words=5)


# ---------------------------------------------------------------------------
# 情景1:正常呼叫 ~ 无提示，相位保持活动


def test_normal_call_no_hint_phase_active():
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    msg = _make_tool_message("A" * 300)

    def handler(_r):
        return msg

    result = mw.wrap_tool_call(req, handler)

    assert result is msg
    assert mw._phase_states["t1"]["web_search"].phase == "active"
    assert mw._phase_states["t1"]["web_search"].consecutive_problems == 0


# ---------------------------------------------------------------------------
# 情景2:连续 no_results ~ 提示注入，相相=警告


def test_repeated_no_results_reaches_warned():
    mw = _make_mw(stagnation_threshold=2)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    def handler(_r):
        return error_msg

    # stagnation_threshold =2,所以第二个问题叫提示被警告
    mw.wrap_tool_call(req, handler)
    mw.wrap_tool_call(req, handler)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "warned"
    assert state.consecutive_problems == 2

    # 提示应排入队列
    hints = mw._drain_pending(rt)
    assert len(hints) == 1
    assert "PROGRESS HINT" in hints[0]


# ---------------------------------------------------------------------------
# 设想3:不可弥补的错误升级警告 + 被封禁


def test_warned_to_blocked_after_escalation():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=2)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    # 不可还原错误 rate_limited:模型无法
    # 通过重试来修复，因此停滞会升级为 BLOCKED.
    error_msg = _make_non_recoverable_error_message()

    def handler(_r):
        return error_msg

    for _ in range(4):
        mw.wrap_tool_call(req, handler)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "blocked"
    assert state.block_reason is not None


# ---------------------------------------------------------------------------
# 情景4:被封杀的工具被前门拦截(手提器 NOT 呼叫)


def test_blocked_tool_is_intercepted_without_calling_handler():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    # 不可恢复错误:停滞升级为 BLOCKED,处理器从不被调用。
    error_msg = _make_non_recoverable_error_message()
    call_count = [0]

    def handler(r):
        call_count[0] += 1
        return error_msg

    # 2通调用 + 警告 + 1 + 被封禁
    for _ in range(3):
        mw.wrap_tool_call(req, handler)

    assert mw._phase_states["t1"]["web_search"].phase == "blocked"
    call_count_before = call_count[0]

    # 下次调用应该被截取
    result = mw.wrap_tool_call(req, handler)

    assert call_count[0] == call_count_before
    assert isinstance(result, ToolMessage)
    assert "[TOOL_BLOCKED]" in result.content


# ---------------------------------------------------------------------------
# 设想4b:可收回的错误从未升级到 BLOCKED —— WARNED 是终端


def test_recoverable_errors_stay_warned_indefinitely():
    # stagnation_threshold =2 warn_escalation_count
    # =1 → 3 将屏蔽无法恢复的错误，但可恢复的错误必须永远留在 WARNED 中。
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()  # recoverable_by_model=True

    def handler(_r):
        return error_msg

    # 10个调用——远远超过门槛+升级
    for _ in range(10):
        mw.wrap_tool_call(req, handler)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "warned", "recoverable errors must never escalate to BLOCKED"
    assert state.consecutive_problems == 10


def test_recoverable_error_re_injects_hint_past_escalation():
    # 在通过阈值+可恢复错误的缩放后，
    # 每个额外的问题呼叫仍应排队提示。
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1, inject_assessment=True)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    def handler(_r):
        return error_msg

    # 警告(呼叫2)和过去升级(呼叫3+)
    for _ in range(4):
        mw.wrap_tool_call(req, handler)

    # 从第二次调用开始，新增提示均应进入队列，容量上限为 _MAX_PENDING_PER_RUN=3。
    # QQ 2证明至少有一提示被排队* 在*升级区(呼叫3
    # +),而不仅仅是2号呼叫的初始 WARNED 提示。
    hints = mw._drain_pending(rt)
    assert len(hints) >= 2
    assert all("PROGRESS HINT" in h for h in hints)


# ---------------------------------------------------------------------------
# 情景5: 错误 – 立即被封禁(无警告相)


def test_auth_error_immediately_blocked():
    mw = _make_mw(stagnation_threshold=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    auth_msg = _make_error_message(
        error_type="auth",
        recoverable_by_model=False,
        recommended_next_action="stop",
    )

    def handler(_r):
        return auth_msg

    mw.wrap_tool_call(req, handler)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "blocked"
    assert "auth" in state.block_reason.lower() or "Authentication" in state.block_reason
    # consecutive_problems 必须1(不是0),即使是在即时的
    # 阻隔道上，因此诊断日志和未来的消费者在一次失败的呼叫后看到一致的非零计数。
    assert state.consecutive_problems == 1


# ---------------------------------------------------------------------------
# 情景6:问题后的有效结果重新调整为活动


def test_valid_result_after_problems_resets_to_active():
    mw = _make_mw(stagnation_threshold=3, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()
    good_msg = _make_tool_message("A" * 300)

    def handler_error(_r):
        return error_msg

    def handler_good(_r):
        return good_msg

    mw.wrap_tool_call(req, handler_error)
    mw.wrap_tool_call(req, handler_error)
    mw.wrap_tool_call(req, handler_error)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "warned"

    # 良好结果重排
    mw.wrap_tool_call(req, handler_good)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "active"
    assert state.consecutive_problems == 0


# ---------------------------------------------------------------------------
# 设想7:两种不同的工具具有独立的状态


def test_two_tools_have_independent_states():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    rt = _make_runtime()
    req_search = _make_tool_request("web_search", runtime=rt)
    req_read = _make_tool_request("read_file", runtime=rt)

    # 无法弥补的错误，因此 web_search 升级为 BLOCKED。
    error_search = _make_non_recoverable_error_message(tool_name="web_search")
    error_read = _make_error_message(tool_name="read_file")

    # 开车 web_search 至 BLOCKED (2 + 警告,1 + 被封锁)
    for _ in range(3):
        mw.wrap_tool_call(req_search, lambda r: error_search)

    assert mw._phase_states["t1"]["web_search"].phase == "blocked"

    # read_file 仍应活动——每个工具名称独立状态
    mw.wrap_tool_call(req_read, lambda r: error_read)
    assert mw._phase_states["t1"]["read_file"].phase == "active"


# ---------------------------------------------------------------------------
# 情景8:Jaccard近似重复的结果计为问题


def test_jaccard_near_duplicate_counts_as_problem():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5, jaccard_threshold=0.8, min_words=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)

    # 第一次呼叫: 内容独特(确定基线)
    words = "apple banana cherry delta echo foxtrot golf hotel india juliet"
    msg1 = _make_tool_message(words)
    mw.wrap_tool_call(req, lambda r: msg1)

    # 第二通调用:内容完全相同(Jaccard = 1.0) → 近似重复 → 问题计数上升
    msg2 = _make_tool_message(words)
    mw.wrap_tool_call(req, lambda r: msg2)

    state = mw._phase_states["t1"]["web_search"]
    assert state.consecutive_problems >= 1


# ---------------------------------------------------------------------------
# 情景9:不同的Jaccard内容确实 NOT 算作问题


def test_jaccard_different_content_not_a_problem():
    mw = _make_mw(stagnation_threshold=3, warn_escalation_count=5, jaccard_threshold=0.8, min_words=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)

    words1 = "apple banana cherry delta echo foxtrot golf hotel india juliet"
    words2 = "xray yankee zulu alpha bravo charlie sierra tango uniform victor"
    msg1 = _make_tool_message(words1)
    msg2 = _make_tool_message(words2)

    mw.wrap_tool_call(req, lambda r: msg1)
    mw.wrap_tool_call(req, lambda r: msg2)

    state = mw._phase_states["t1"]["web_search"]
    assert state.consecutive_problems == 0
    assert state.phase == "active"


# ---------------------------------------------------------------------------
# 情景9b:生产默认 min_words =10 跳过Jaccard,以获取短内容


def test_jaccard_skipped_when_content_below_production_min_words():
    """Production default min_words=10 must skip Jaccard for content with 6-9 unique words.

    _make_mw() uses min_words=5 to make most tests easier to set up.  This test
    uses the production default (min_words=10) to verify that short but repeated
    content does NOT count as a near-duplicate stagnation problem.
    """
    mw = ToolProgressMiddleware(
        stagnation_threshold=3,
        warn_escalation_count=2,
        jaccard_threshold=0.8,
        min_words=10,  # 生产默认
    )
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)

    # 7个独有词——上 min_words =5个，但低于出产 min_words =10个。
    # 使用 min_words = 10 的 Jacard 检查被跳过 ~ 从不出现问题 ~ 阶段仍然在活动。
    words = "apple banana cherry delta echo foxtrot golf"
    msg = _make_tool_message(words)

    for _ in range(5):
        mw.wrap_tool_call(req, lambda r: msg)

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "active", "7-word repeated content must not trigger stagnation with production min_words=10"
    assert state.consecutive_problems == 0


# ---------------------------------------------------------------------------
# 设想10: exempt_tools 没有跟踪


def test_exempt_tools_not_tracked():
    mw = _make_mw(stagnation_threshold=1, warn_escalation_count=1)
    rt = _make_runtime()
    req = _make_tool_request("ask_clarification", runtime=rt)
    error_msg = _make_error_message(tool_name="ask_clarification")

    def handler(_r):
        return error_msg

    for _ in range(5):
        mw.wrap_tool_call(req, handler)

    assert "ask_clarification" not in mw._phase_states.get("t1", {})


# ---------------------------------------------------------------------------
# 情景11: before_agent 清除先前运行中未提示的 stale


def test_before_agent_clears_stale_pending():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt_run1 = _make_runtime(thread_id="t1", run_id="old-run")
    rt_run2 = _make_runtime(thread_id="t1", run_id="new-run")
    req = _make_tool_request(runtime=rt_run1)
    error_msg = _make_error_message()

    # 给旧运行的提示
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    mw._drain_pending(rt_run1)
    # 手动重排以模拟待决状态
    mw._queue_assessment(rt_run1, "old hint")

    # before_agent 新跑的应该清除老跑的等待提示
    state_mock = MagicMock()
    mw.before_agent(state_mock, rt_run2)

    # 旧的待决应该都走了
    leftovers = mw._pending.get(("t1", "old-run"), [])
    assert leftovers == []


@pytest.mark.anyio
async def test_abefore_agent_clears_stale_pending():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt_run1 = _make_runtime(thread_id="t1", run_id="old-run")
    rt_run2 = _make_runtime(thread_id="t1", run_id="new-run")
    req = _make_tool_request(runtime=rt_run1)
    error_msg = _make_error_message()

    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw._drain_pending(rt_run1)
    mw._queue_assessment(rt_run1, "old hint")

    state_mock = MagicMock()
    await mw.abefore_agent(state_mock, rt_run2)

    leftovers = mw._pending.get(("t1", "old-run"), [])
    assert leftovers == []


def test_before_agent_preserves_current_run_hints():
    # _clear_stale_pending删除 thread_id 相匹配但 run_id 相异的密钥。
    # * 当前的* 运行的提示不得被拆迁。
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime(thread_id="t1", run_id="current-run")
    # _queue_assessment 通过检查来防止奇幻条目 _phase_states; 种子为会话所以下面的直通调用不是默默地被 L1 警卫。
    mw._phase_states["t1"] = {}
    mw._queue_assessment(rt, "current hint")

    state_mock = MagicMock()
    mw.before_agent(state_mock, rt)

    preserved = mw._pending.get(("t1", "current-run"), [])
    assert preserved == ["current hint"]


def test_before_agent_resets_blocked_states_for_new_run():
    """BLOCKED and WARNED tool states must both be cleared at the start of a new run.

    A tool BLOCKED in run R1 must not silently remain blocked in R2.
    A tool WARNED in R1 must not carry its consecutive_problems count into R2
    (the model has not seen the warning context, so it would be hard-blocked
    without ever receiving a hint in the current session).
    recent_word_sets must also be cleared so stale Jaccard windows don't cause
    false near-duplicate detections on the first success call of the new run.
    """
    mw = _make_mw(stagnation_threshold=1, warn_escalation_count=1)
    rt_run1 = _make_runtime(thread_id="t1", run_id="run-1")
    rt_run2 = _make_runtime(thread_id="t1", run_id="run-2")
    journal = MagicMock()
    rt_run2.context["__run_journal"] = journal
    req = _make_tool_request(runtime=rt_run1)

    # 通过认证错误(即时块，号: WARN 将工具驱动到 BLOCKED
    auth_msg = ToolMessage(
        content="Error: invalid api key",
        tool_call_id="tc-web_search",
        name="web_search",
        status="error",
        additional_kwargs=_meta_kwargs(
            status="error",
            error_type="auth",
            recoverable_by_model=False,
            recommended_next_action="stop",
        ),
    )
    mw.wrap_tool_call(req, lambda _r: auth_msg)
    assert mw._phase_states["t1"]["web_search"].phase == "blocked"

    # 模拟运行 2 的开始
    state_mock = MagicMock()
    mw.before_agent(state_mock, rt_run2)

    # _reset_run_states总是替换入位。它从来没有 None.
    tool_state = mw._phase_states.get("t1", {}).get("web_search")
    assert tool_state is not None
    assert tool_state.phase == "active"
    assert tool_state.consecutive_problems == 0
    assert tool_state.block_reason is None
    assert tool_state.recent_word_sets == ()
    journal.record_middleware.assert_called_once()
    reset = journal.record_middleware.call_args.kwargs
    assert reset["hook"] == "before_agent"
    assert reset["action"] == "reset"
    assert reset["changes"] == {
        "is_subagent": False,
        "agent_id": None,
        "tool_name": "web_search",
        "from_phase": "blocked",
        "to_phase": "active",
        "consecutive_problems": 0,
        "status": None,
        "error_type": None,
        "recoverable_by_model": None,
        "recommended_next_action": None,
        "threshold": None,
    }


def test_before_agent_resets_warned_states_for_new_run():
    """WARNED tool state must also be cleared by before_agent.

    A tool with phase='warned' and accumulated consecutive_problems at end of run R1
    must not carry that count into R2; the model has no warning context and would
    be hard-blocked after just a few calls without receiving a hint.
    """
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt_run1 = _make_runtime(thread_id="t1", run_id="run-1")
    rt_run2 = _make_runtime(thread_id="t1", run_id="run-2")
    journal = MagicMock()
    rt_run2.context["__run_journal"] = journal
    req = _make_tool_request(runtime=rt_run1)
    error_msg = _make_error_message()

    # 开车到 WARNED stagnation_threshold =2意味着2个问题-警告)
    mw.wrap_tool_call(req, lambda _r: error_msg)
    mw.wrap_tool_call(req, lambda _r: error_msg)
    assert mw._phase_states["t1"]["web_search"].phase == "warned"
    assert mw._phase_states["t1"]["web_search"].consecutive_problems == 2

    state_mock = MagicMock()
    mw.before_agent(state_mock, rt_run2)

    tool_state = mw._phase_states.get("t1", {}).get("web_search")
    assert tool_state is not None
    assert tool_state.phase == "active"
    assert tool_state.consecutive_problems == 0
    assert tool_state.recent_word_sets == ()
    assert journal.record_middleware.call_args.kwargs["action"] == "reset"
    assert journal.record_middleware.call_args.kwargs["changes"]["from_phase"] == "warned"


def test_before_agent_reset_recorder_does_not_hold_the_state_lock():
    """A slow reset recorder must not stall concurrent state access."""

    class DelayingResetRecorder:
        def __init__(self):
            self.reset_started = threading.Event()
            self.release_reset = threading.Event()

        def record_middleware(self, **kwargs):
            if kwargs["action"] == "reset":
                self.reset_started.set()
                self.release_reset.wait(timeout=30)

    mw = _make_mw(stagnation_threshold=1, warn_escalation_count=1)
    run_one = _make_runtime(thread_id="t1", run_id="run-1")
    request = _make_tool_request(runtime=run_one)
    blocked = ToolMessage(
        content="Error: invalid api key",
        tool_call_id="tc-web_search",
        name="web_search",
        status="error",
        additional_kwargs=_meta_kwargs(
            status="error",
            error_type="auth",
            recoverable_by_model=False,
            recommended_next_action="stop",
        ),
    )
    mw.wrap_tool_call(request, lambda _request: blocked)

    recorder = DelayingResetRecorder()
    run_two = _make_runtime(thread_id="t1", run_id="run-2")
    run_two.context["__run_journal"] = recorder

    with ThreadPoolExecutor(max_workers=2) as pool:
        reset_future = pool.submit(mw.before_agent, MagicMock(), run_two)
        assert recorder.reset_started.wait(timeout=5)
        state_future = pool.submit(mw._get_block_reason, run_two, "web_search")
        try:
            assert state_future.result(timeout=5) is None
        finally:
            recorder.release_reset.set()
        reset_future.result(timeout=5)


def test_before_agent_resets_active_state_consecutive_problems_and_word_sets():
    """ACTIVE tools with sub-threshold problems must also be cleaned at run boundaries.

    An ACTIVE tool (phase never left 'active') can exit a run with non-zero
    consecutive_problems and non-empty recent_word_sets.  If _reset_run_states only
    touched BLOCKED/WARNED tools, the counter from R1 would bleed into R2: a single
    problem on R2's first call could then trip WARNED against stale R1 context that
    the model has never seen.
    """
    # stagnation_threshold =3,所以两个错误保留了工具 ACTIVE.
    mw = _make_mw(stagnation_threshold=3, warn_escalation_count=5)
    rt_run1 = _make_runtime(thread_id="t1", run_id="run-1")
    rt_run2 = _make_runtime(thread_id="t1", run_id="run-2")
    req = _make_tool_request(runtime=rt_run1)

    # 两项成功—— recent_word_sets 增加了。
    success_a = _make_tool_message("alpha beta gamma delta epsilon zeta eta theta iota kappa")
    success_b = _make_tool_message("lambda mu nu xi omicron pi rho sigma tau upsilon phi chi")
    mw.wrap_tool_call(req, lambda _r: success_a)
    mw.wrap_tool_call(req, lambda _r: success_b)

    # 一条可收回的错误- consecutive_problems =1,相位停留 ACTIVE。
    error_msg = _make_error_message()
    mw.wrap_tool_call(req, lambda _r: error_msg)

    state_r1 = mw._phase_states.get("t1", {}).get("web_search")
    assert state_r1 is not None
    assert state_r1.phase == "active"
    assert state_r1.consecutive_problems == 1
    assert len(state_r1.recent_word_sets) > 0

    # 跑出2起:全跑出站必须清除。
    state_mock = MagicMock()
    mw.before_agent(state_mock, rt_run2)

    state_r2 = mw._phase_states.get("t1", {}).get("web_search")
    assert state_r2 is not None
    assert state_r2.phase == "active"
    assert state_r2.consecutive_problems == 0
    assert state_r2.recent_word_sets == ()


# ---------------------------------------------------------------------------
# 设想12: LRU 超过 max_tracked_threads 时的驱逐


def test_get_block_reason_does_not_create_phantom_entries():
    # _get_block_reason在操作者面前，每 wrap_tool_call 一个都召来。
    # 它不得插入一个空条目，用于新建会话(这可能会过早地驱
    # 逐另一个会话的 WARNED 状态通过 LRU ).
    mw = _make_mw(max_tracked_threads=2, stagnation_threshold=2)
    rt_a = _make_runtime(thread_id="thread-a")
    rt_b = _make_runtime(thread_id="thread-b")
    rt_c = _make_runtime(thread_id="thread-c")

    req_a = _make_tool_request(runtime=rt_a)
    error_msg = _make_error_message()

    # 驱动线程- a 到 WARNED 状态( 需要 2 个带有阈值的误差调用 = 2)。
    mw.wrap_tool_call(req_a, lambda r: error_msg)
    mw.wrap_tool_call(req_a, lambda r: error_msg)
    assert mw._phase_states["thread-a"]["web_search"].phase == "warned"

    # 驱动线 -b 所以它有真正的条目。
    req_b = _make_tool_request(runtime=rt_b)
    good_msg = _make_tool_message("A" * 300)
    mw.wrap_tool_call(req_b, lambda r: good_msg)
    assert "thread-b" in mw._phase_states

    # 现在线程-c作出它最先的呼叫。 max_tracked_threads
    # =2) 所以添加线程 -- c必须驱逐{thread-a, sree-b}
    # 中的一款——但驱逐必须只发生在_update_state_from_result
    # (写道),而不是_get_block_reason(读道先跑出).
    # 在 wrap_tool_call 完成后，两位幸存者应该是线
    # -b和线-c(线-a是最古老的，因为线-b最近才被访问到).
    req_c = _make_tool_request(tool_name="read_file", runtime=rt_c)
    mw.wrap_tool_call(req_c, lambda r: good_msg)

    # 线程- c 现在必须有一个真实的条目( 不是空的幽灵)。
    assert "thread-c" in mw._phase_states
    assert mw._phase_states["thread-c"].get("read_file") is not None

    # 不应存在超过 max_tracked_threads 条目。
    assert len(mw._phase_states) <= 2


def test_lru_eviction_of_oldest_thread():
    mw = _make_mw(max_tracked_threads=2)
    error_msg = _make_error_message()

    for i in range(3):
        rt = _make_runtime(thread_id=f"thread-{i}")
        req = _make_tool_request(runtime=rt)
        mw.wrap_tool_call(req, lambda r: error_msg)

    assert len(mw._phase_states) == 2
    # 线程-0应被拆出(最老);线程-1和线程-2仍保留
    assert "thread-0" not in mw._phase_states
    assert "thread-1" in mw._phase_states
    assert "thread-2" in mw._phase_states


def test_pending_evicted_with_phase_states_on_lru_overflow():
    """M1 regression: _pending keys for evicted threads must be cleaned up.

    When _phase_states evicts a thread via LRU, any pending hint entries
    for that thread must also be removed so _pending cannot grow unboundedly.
    """
    mw = _make_mw(max_tracked_threads=2, stagnation_threshold=2)
    error_msg = _make_error_message()

    # 线程-0:产生提示(reach WARNED ),因此它有一个待取的条目。
    rt0 = _make_runtime(thread_id="thread-0", run_id="run-0")
    req0 = _make_tool_request(runtime=rt0)
    mw.wrap_tool_call(req0, lambda r: error_msg)
    mw.wrap_tool_call(req0, lambda r: error_msg)
    # 校验线索 - 0 有个待决提示。
    assert len(mw._pending.get(("thread-0", "run-0"), [])) >= 1

    # 线段-1:占据第二槽。
    rt1 = _make_runtime(thread_id="thread-1", run_id="run-1")
    req1 = _make_tool_request(runtime=rt1)
    good_msg = _make_tool_message("A" * 300)
    mw.wrap_tool_call(req1, lambda r: good_msg)

    # 线条-2:加上这种力 LRU 将线条-0驱逐出。
    rt2 = _make_runtime(thread_id="thread-2", run_id="run-2")
    req2 = _make_tool_request(runtime=rt2)
    mw.wrap_tool_call(req2, lambda r: good_msg)

    # 线程 - 0 必须从 phase_states 中被删除。
    assert "thread-0" not in mw._phase_states

    # 线程-0的待取条目也必须去掉(不是记忆出漏。
    assert ("thread-0", "run-0") not in mw._pending, "_pending entry for evicted thread-0 should have been cleaned up"


# ---------------------------------------------------------------------------
# 通过 wrap_model_call 注射的提示


def test_hint_injected_into_model_call():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    # 触发提示
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    model_req = _make_model_request([], rt)
    captured_messages = []

    def model_handler(r):
        captured_messages.extend(r.messages)
        return MagicMock()

    mw.wrap_model_call(model_req, model_handler)

    assert any(isinstance(m, HumanMessage) for m in captured_messages)
    hint_msgs = [m for m in captured_messages if isinstance(m, HumanMessage)]
    assert any("PROGRESS HINT" in m.content for m in hint_msgs)


def test_partial_success_hint_is_specific_not_generic():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    partial_msg = ToolMessage(
        content="Here are some partial results from the search.",
        tool_call_id="tc-web_search",
        name="web_search",
        status="success",
        additional_kwargs=_meta_kwargs(
            status="partial_success",
            recommended_next_action="rewrite_query",
        ),
    )

    def handler(_r):
        return partial_msg

    mw.wrap_tool_call(req, handler)
    mw.wrap_tool_call(req, handler)

    hints = mw._drain_pending(rt)
    assert len(hints) == 1
    assert "incomplete results" in hints[0].lower()
    assert "not producing new information" not in hints[0]


def test_jaccard_near_dup_hint_is_specific_and_actionable():
    """Near-duplicate success hint must be specific (not generic fallback) and include action guidance.

    Before the fix, status='success'/error_type=None fell through to the generic fallback
    '[PROGRESS HINT] The tool is not producing new information.' with no action suffix
    (recommended_next_action='continue' was absent from action_map).  The fix adds a
    'success' key to the base dict and a 'continue' key to the action_map.
    """
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5, jaccard_threshold=0.8, min_words=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)

    # 初通召:种子有好独有的内容 recent_word_sets.
    words = "apple banana cherry delta echo foxtrot golf hotel india juliet"
    good_msg = _make_tool_message(words)
    mw.wrap_tool_call(req, lambda r: good_msg)

    # 第二和第三通调用:内容完全相同 – 近似重复 → stagnation_threshold =2 → WARNED.
    dup_msg = _make_tool_message(words)

    def handler(_r):
        return dup_msg

    mw.wrap_tool_call(req, handler)
    mw.wrap_tool_call(req, handler)

    hints = mw._drain_pending(rt)
    assert len(hints) == 1
    hint = hints[0]
    # 一定包含一个特定的近乎被打乱的信息，而不是通用的回退。
    assert "duplicate" in hint.lower(), f"expected 'duplicate' in hint, got: {hint!r}"
    # 必须有可采取行动的建议(出自 action_map ["续作"]).
    assert "rephras" in hint.lower() or "different" in hint.lower(), f"expected action guidance in hint, got: {hint!r}"


def test_no_hint_when_inject_assessment_disabled():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5, inject_assessment=False)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    hints = mw._drain_pending(rt)
    assert hints == []


def test_inject_hints_deduplicates_identical_hints():
    """L2: _inject_hints must deduplicate identical hint strings via dict.fromkeys.

    If the same hint text appears multiple times in the queue (e.g. two successive
    no_results errors produce identical hint strings), only one copy should be
    injected into the model message.
    """
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5, inject_assessment=True)
    rt = _make_runtime()

    # _queue_assessment 卫所防幽入。 种子会话因此下方的直通调用没有被 L1 卫所掉下。
    mw._phase_states["t1"] = {}
    # 手动排队两个相同的提示来模拟重复。
    mw._queue_assessment(rt, "[PROGRESS HINT] same hint text")
    mw._queue_assessment(rt, "[PROGRESS HINT] same hint text")

    model_req = _make_model_request([], rt)
    captured: list = []

    def model_handler(r):
        captured.extend(r.messages)
        return MagicMock()

    mw.wrap_model_call(model_req, model_handler)

    hint_msgs = [m for m in captured if isinstance(m, HumanMessage)]
    assert len(hint_msgs) == 1
    # 单个被注入的信息必须包含精确的提示一次。
    assert hint_msgs[0].content.count("[PROGRESS HINT] same hint text") == 1


# ---------------------------------------------------------------------------
# L1:_assess_and_transition 已经封锁的州号是幂等


def test_assess_and_transition_blocked_state_immediate_stop_is_idempotent():
    """L1: _assess_and_transition must handle an already-blocked state without error.

    The docstring states the immediate-block branch re-applies idempotently.
    This test verifies that re-entering with a blocked state + stop-action meta
    stays blocked and does not corrupt the block_reason.
    """
    from sinopharm.agents.middlewares.tool_progress_middleware import ToolPhaseState

    mw = _make_mw()
    blocked_state = ToolPhaseState(
        phase="blocked",
        consecutive_problems=5,
        block_reason="Authentication failure — this tool cannot be used.",
    )
    auth_meta_kwargs = _meta_kwargs(
        status="error",
        error_type="auth",
        recoverable_by_model=False,
        recommended_next_action="stop",
    )[TOOL_META_KEY]
    from sinopharm.agents.middlewares.tool_result_meta import ToolResultMeta

    auth_meta = ToolResultMeta(**auth_meta_kwargs)

    new_state, hint, transition = mw._assess_and_transition(blocked_state, auth_meta, "")

    assert new_state.phase == "blocked"
    assert new_state.block_reason is not None
    assert hint is None  # 立即块路径上没有提示
    assert transition is None


def test_assess_and_transition_blocked_state_non_stop_increments_count():
    """L1: A blocked state receiving a non-stop problem increments counter, stays blocked.

    Simulates a concurrent race where two threads both process results for the
    same tool: the second thread's _assess_and_transition receives a stale
    'blocked' snapshot.  The result must remain blocked.
    """
    from sinopharm.agents.middlewares.tool_progress_middleware import ToolPhaseState

    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    blocked_state = ToolPhaseState(
        phase="blocked",
        consecutive_problems=3,
        block_reason="Repeated rate-limiting — summarize current findings and proceed.",
    )
    rate_meta_kwargs = _meta_kwargs(
        status="error",
        error_type="rate_limited",
        recoverable_by_model=False,
        recommended_next_action="summarize",
    )[TOOL_META_KEY]
    from sinopharm.agents.middlewares.tool_result_meta import ToolResultMeta

    rate_meta = ToolResultMeta(**rate_meta_kwargs)

    new_state, _hint, transition = mw._assess_and_transition(blocked_state, rate_meta, "")

    # 必须保持被封锁状态(不得退步以警告或活动).
    assert new_state.phase == "blocked"
    # 计数器 NOT 必须加码:被封为终端，状态返回不变。
    assert new_state.consecutive_problems == 3
    assert transition is None


def test_assess_and_transition_blocked_recoverable_does_not_regress_to_warned():
    """L1: A blocked state with recoverable errors must not silently regress to warned.

    Before the fix, _assess_and_transition had no guard for already-blocked states.
    A recoverable error arriving on a blocked state (concurrent race) would take
    the `warned` branch because recoverable_by_model=True, demoting the phase from
    blocked back to warned. This test locks the fixed behavior.
    """
    from sinopharm.agents.middlewares.tool_progress_middleware import ToolPhaseState

    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    blocked_state = ToolPhaseState(
        phase="blocked",
        consecutive_problems=5,
        block_reason="Repeated no-results — rewrite your query or try a different tool.",
    )
    # 可回收 no_results 出错(通常只更正 WARN,绝不自行封堵)
    no_results_meta_kwargs = _meta_kwargs(
        status="error",
        error_type="no_results",
        recoverable_by_model=True,
        recommended_next_action="rewrite_query",
    )[TOOL_META_KEY]
    from sinopharm.agents.middlewares.tool_result_meta import ToolResultMeta

    no_results_meta = ToolResultMeta(**no_results_meta_kwargs)

    new_state, hint, transition = mw._assess_and_transition(blocked_state, no_results_meta, "")

    assert new_state.phase == "blocked", "blocked must not regress to warned even when the new error is recoverable"
    assert hint is None
    assert new_state is blocked_state  # 返回的对象完全相同( 无副本)
    assert transition is None


# ---------------------------------------------------------------------------
# 没有运行时属性的工具通过


def test_no_runtime_passthrough():
    mw = _make_mw()
    req = SimpleNamespace(tool_call={"name": "web_search", "id": "tc-1"})
    # 否运行时属性
    msg = _make_tool_message()

    def handler(_r):
        return msg

    result = mw.wrap_tool_call(req, handler)
    assert result is msg


# ---------------------------------------------------------------------------
# 命令结果没有改变


def test_command_result_passthrough():
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    cmd = Command(goto="some_node")

    def handler(_r):
        return cmd

    result = mw.wrap_tool_call(req, handler)
    assert result is cmd


# ---------------------------------------------------------------------------
# from_config round-trip


def test_from_config():
    from sinopharm.config.tool_progress_config import ToolProgressConfig

    cfg = ToolProgressConfig(
        enabled=True,
        stagnation_threshold=4,
        warn_escalation_count=3,
        jaccard_similarity_threshold=0.7,
        min_word_count_for_similarity=8,
    )
    mw = ToolProgressMiddleware.from_config(cfg)
    assert mw._stagnation_threshold == 4
    assert mw._warn_escalation == 3
    assert mw._jaccard_threshold == pytest.approx(0.7)
    assert mw._min_words == 8


def test_from_config_empty_exempt_tools_clears_exemptions():
    """Empty exempt_tools in config must produce an empty set, not the default fallback.

    H1 regression: `exempt_tools or {default}` would silently ignore an empty set
    because set() is falsy in Python. The fix uses `is not None` so an explicit
    empty set from config actually disables all exemptions.
    """
    from sinopharm.config.tool_progress_config import ToolProgressConfig

    cfg = ToolProgressConfig(enabled=True, exempt_tools=set())
    mw = ToolProgressMiddleware.from_config(cfg)
    assert mw._exempt_tools == set(), "empty exempt_tools in config must clear all exemptions, not fall back to defaults"


def test_exempt_tools_none_uses_defaults():
    """None exempt_tools in __init__ must use the built-in default set."""
    mw = ToolProgressMiddleware(exempt_tools=None)
    assert "ask_clarification" in mw._exempt_tools
    assert "write_todos" in mw._exempt_tools
    assert "present_files" in mw._exempt_tools


def test_from_config_default_exempt_tools_round_trip():
    """Default exempt_tools from config must match the __init__ default."""
    from sinopharm.config.tool_progress_config import ToolProgressConfig

    cfg = ToolProgressConfig(enabled=True)
    mw = ToolProgressMiddleware.from_config(cfg)
    assert mw._exempt_tools == {"ask_clarification", "write_todos", "present_files", "task"}


# ---------------------------------------------------------------------------
# 防御元解析: 错误的指令不能崩溃中间软件


def test_wrap_tool_call_malformed_meta_passthrough():
    """Malformed deerflow_tool_meta dict must not crash the middleware."""
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    bad_msg = ToolMessage(
        content="some content",
        tool_call_id="tc-web_search",
        name="web_search",
        status="success",
        additional_kwargs={TOOL_META_KEY: {"unexpected_field": True}},
    )

    def handler(_r):
        return bad_msg

    result = mw.wrap_tool_call(req, handler)

    assert result is bad_msg
    assert mw._phase_states.get("t1", {}).get("web_search") is None


def test_missing_meta_on_non_exempt_tool_emits_warning(caplog):
    """When deerflow_tool_meta is completely absent for a non-exempt tool,
    the middleware must emit a warning pointing to the likely ordering misconfiguration.
    """
    import logging

    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    no_meta_msg = ToolMessage(
        content="some content",
        tool_call_id="tc-web_search",
        name="web_search",
        status="success",
        additional_kwargs={},  # 完全没有 TOOL_META_KEY
    )

    with caplog.at_level(logging.WARNING, logger="sinopharm.agents.middlewares.tool_progress_middleware"):
        mw.wrap_tool_call(req, lambda _r: no_meta_msg)

    assert any("deerflow_tool_meta missing" in r.message for r in caplog.records), "Expected a warning about missing meta for non-exempt tool"


# ---------------------------------------------------------------------------
# Async 路径: awrap_tool_call 镜像同步路径


@pytest.mark.anyio
async def test_awrap_tool_call_normal_passthrough():
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    msg = _make_tool_message("A" * 300)

    result = await mw.awrap_tool_call(req, AsyncMock(return_value=msg))

    assert result is msg
    assert mw._phase_states["t1"]["web_search"].phase == "active"


@pytest.mark.anyio
async def test_awrap_tool_call_blocked_intercepted_without_calling_handler():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    # 不可恢复错误:停滞升级为 BLOCKED.
    error_msg = _make_non_recoverable_error_message()
    call_count = [0]

    async def handler(r):
        call_count[0] += 1
        return error_msg

    # 3个调用:2 + 警告,1 + 被封锁
    for _ in range(3):
        await mw.awrap_tool_call(req, handler)

    assert mw._phase_states["t1"]["web_search"].phase == "blocked"
    before = call_count[0]

    result = await mw.awrap_tool_call(req, handler)

    assert call_count[0] == before
    assert isinstance(result, ToolMessage)
    assert "[TOOL_BLOCKED]" in result.content


@pytest.mark.anyio
async def test_awrap_tool_call_auth_error_immediately_blocked():
    mw = _make_mw(stagnation_threshold=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    auth_msg = _make_error_message(
        error_type="auth",
        recoverable_by_model=False,
        recommended_next_action="stop",
    )

    await mw.awrap_tool_call(req, AsyncMock(return_value=auth_msg))

    state = mw._phase_states["t1"]["web_search"]
    assert state.phase == "blocked"
    assert state.block_reason is not None


@pytest.mark.anyio
async def test_awrap_tool_call_no_runtime_passthrough():
    mw = _make_mw()
    req = SimpleNamespace(tool_call={"name": "web_search", "id": "tc-1"})
    msg = _make_tool_message()

    result = await mw.awrap_tool_call(req, AsyncMock(return_value=msg))

    assert result is msg
    assert "t1" not in mw._phase_states


@pytest.mark.anyio
async def test_awrap_tool_call_command_result_passthrough():
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    cmd = Command(goto="some_node")

    result = await mw.awrap_tool_call(req, AsyncMock(return_value=cmd))

    assert result is cmd


@pytest.mark.anyio
async def test_awrap_tool_call_malformed_meta_passthrough():
    """Malformed deerflow_tool_meta dict must not crash the middleware."""
    mw = _make_mw()
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    bad_msg = ToolMessage(
        content="some content",
        tool_call_id="tc-web_search",
        name="web_search",
        status="success",
        additional_kwargs={TOOL_META_KEY: {"unexpected_field": True}},
    )

    result = await mw.awrap_tool_call(req, AsyncMock(return_value=bad_msg))

    assert result is bad_msg
    # 没有跟踪到状态——变形元未静默跳过
    assert mw._phase_states.get("t1", {}).get("web_search") is None


def test_hint_survives_a_failed_sync_model_call():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    model_req = _make_model_request([], rt)
    sent: list = []

    def flaky_handler(r):
        sent.append(r.messages)
        if len(sent) == 1:
            raise RuntimeError("503 Service Unavailable")
        return MagicMock()

    with pytest.raises(RuntimeError):
        mw.wrap_model_call(model_req, flaky_handler)
    mw.wrap_model_call(model_req, flaky_handler)

    assert [any(isinstance(m, HumanMessage) and "PROGRESS HINT" in m.content for m in messages) for messages in sent] == [True, True]


@pytest.mark.anyio
async def test_hint_survives_a_failed_model_call():
    """A call that raises is retried by LLMErrorHandlingMiddleware through this wrap; the hint must still be sent."""
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    model_req = _make_model_request([], rt)
    sent: list = []

    async def flaky_handler(r):
        sent.append(r.messages)
        if len(sent) == 1:
            raise RuntimeError("503 Service Unavailable")
        return MagicMock()

    with pytest.raises(RuntimeError):
        await mw.awrap_model_call(model_req, flaky_handler)
    await mw.awrap_model_call(model_req, flaky_handler)

    assert [any(isinstance(m, HumanMessage) and "PROGRESS HINT" in m.content for m in messages) for messages in sent] == [True, True]


@pytest.mark.anyio
async def test_awrap_model_call_drains_and_injects_hints():
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    # 通过同步路径触发提示( 状态机器共享)
    mw.wrap_tool_call(req, lambda r: error_msg)
    mw.wrap_tool_call(req, lambda r: error_msg)

    model_req = _make_model_request([], rt)
    captured: list = []

    async def model_handler(r):
        captured.extend(r.messages)
        return MagicMock()

    await mw.awrap_model_call(model_req, model_handler)

    hint_msgs = [m for m in captured if isinstance(m, HumanMessage)]
    assert any("PROGRESS HINT" in m.content for m in hint_msgs)


# ---------------------------------------------------------------------------
# 日志行为

_MW_LOGGER = "sinopharm.agents.middlewares.tool_progress_middleware"


def test_log_active_to_warned_emits_info(caplog):
    mw = _make_mw(stagnation_threshold=2)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    with caplog.at_level(logging.INFO, logger=_MW_LOGGER):
        mw.wrap_tool_call(req, lambda _r: error_msg)
        mw.wrap_tool_call(req, lambda _r: error_msg)

    info_records = [r for r in caplog.records if r.levelname == "INFO" and "WARNED" in r.message]
    assert len(info_records) == 1
    assert "web_search" in info_records[0].message


def test_log_immediate_block_emits_warning(caplog):
    mw = _make_mw(stagnation_threshold=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    auth_msg = _make_error_message(
        error_type="auth",
        recoverable_by_model=False,
        recommended_next_action="stop",
    )

    with caplog.at_level(logging.WARNING, logger=_MW_LOGGER):
        mw.wrap_tool_call(req, lambda _r: auth_msg)

    warning_records = [r for r in caplog.records if r.levelname == "WARNING" and "BLOCKED" in r.message]
    assert len(warning_records) == 1
    assert "web_search" in warning_records[0].message


def test_log_escalation_block_emits_warning(caplog):
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=2)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_non_recoverable_error_message()

    with caplog.at_level(logging.WARNING, logger=_MW_LOGGER):
        for _ in range(4):
            mw.wrap_tool_call(req, lambda _r: error_msg)

    warning_records = [r for r in caplog.records if r.levelname == "WARNING" and "BLOCKED" in r.message]
    assert len(warning_records) == 1


def test_log_blocked_call_intercepted_emits_info(caplog):
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=1)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_non_recoverable_error_message()

    for _ in range(3):
        mw.wrap_tool_call(req, lambda _r: error_msg)

    with caplog.at_level(logging.INFO, logger=_MW_LOGGER):
        mw.wrap_tool_call(req, lambda _r: error_msg)

    intercepted = [r for r in caplog.records if "intercepted" in r.message and "web_search" in r.message]
    assert len(intercepted) == 1


def test_log_warned_to_active_reset_emits_info(caplog):
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()
    good_msg = _make_tool_message("A" * 300)

    # 开车去 WARNED
    mw.wrap_tool_call(req, lambda _r: error_msg)
    mw.wrap_tool_call(req, lambda _r: error_msg)

    with caplog.at_level(logging.INFO, logger=_MW_LOGGER):
        mw.wrap_tool_call(req, lambda _r: good_msg)

    reset_records = [r for r in caplog.records if r.levelname == "INFO" and "ACTIVE" in r.message]
    assert len(reset_records) == 1
    assert "web_search" in reset_records[0].message


class TestToolProgressRunEvents:
    """Durable audit coverage for state-machine interventions.

    The tool result feed records what a tool returned, but it cannot prove that
    ToolProgressMiddleware crossed a phase boundary and changed later runtime
    behavior.  Persist exactly those phase transitions, without copying tool
    arguments or result content into the middleware event.
    """

    @staticmethod
    def _runtime_with_journal(journal):
        runtime = _make_runtime()
        runtime.context["__run_journal"] = journal
        return runtime

    def test_lead_warn_and_recover_transitions_are_recorded_without_result_content(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=2, warn_escalation_count=2)
        request = _make_tool_request(runtime=runtime)
        secret = "SENSITIVE_TOOL_RESULT_MUST_NOT_BE_PERSISTED"
        no_results = _make_error_message(content=f"Error: no results found {secret}")

        # 第一个问题仍然存在 ACTIVE;只
        # 有改变阶段的第二次呼吁才是持久的干预。
        assert middleware.wrap_tool_call(request, lambda _request: no_results) is no_results
        assert middleware.wrap_tool_call(request, lambda _request: no_results) is no_results

        journal.record_middleware.assert_called_once()
        warned = journal.record_middleware.call_args
        assert warned.kwargs["tag"] == "tool_progress"
        assert warned.kwargs["name"] == "ToolProgressMiddleware"
        assert warned.kwargs["hook"] == "wrap_tool_call"
        assert warned.kwargs["action"] == "warn"
        assert warned.kwargs["changes"] == {
            "is_subagent": False,
            "agent_id": None,
            "tool_name": "web_search",
            "from_phase": "active",
            "to_phase": "warned",
            "consecutive_problems": 2,
            "status": "error",
            "error_type": "no_results",
            "recoverable_by_model": True,
            "recommended_next_action": "rewrite_query",
            "threshold": 2,
        }
        assert secret not in repr(warned)
        assert "content" not in warned.kwargs["changes"]
        assert "args" not in warned.kwargs["changes"]

        recovered_result = _make_tool_message(
            "fresh evidence with enough distinct words to remain a useful result",
        )
        assert middleware.wrap_tool_call(request, lambda _request: recovered_result) is recovered_result

        assert journal.record_middleware.call_count == 2
        recovered = journal.record_middleware.call_args_list[-1]
        assert recovered.kwargs["action"] == "recover"
        assert recovered.kwargs["changes"] == {
            "is_subagent": False,
            "agent_id": None,
            "tool_name": "web_search",
            "from_phase": "warned",
            "to_phase": "active",
            "consecutive_problems": 0,
            "status": "success",
            "error_type": None,
            "recoverable_by_model": True,
            "recommended_next_action": "continue",
            "threshold": None,
        }

    @pytest.mark.anyio
    async def test_warn_transition_round_trips_through_run_journal(self):
        store = MemoryRunEventStore()
        journal = RunJournal("r1", "t1", store, flush_threshold=100)
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)

        middleware.wrap_tool_call(request, lambda _request: _make_error_message())
        await journal.flush()

        events = await store.list_events("t1", "r1")
        assert len(events) == 1
        assert events[0]["event_type"] == "middleware:tool_progress"
        assert events[0]["category"] == "middleware"
        assert events[0]["content"]["action"] == "warn"
        assert events[0]["content"]["changes"]["to_phase"] == "warned"

    def test_lead_immediate_block_transition_is_recorded(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=5)
        request = _make_tool_request(runtime=runtime)
        auth_error = _make_error_message(
            content="Error: invalid API key",
            error_type="auth",
            recoverable_by_model=False,
            recommended_next_action="stop",
        )

        assert middleware.wrap_tool_call(request, lambda _request: auth_error) is auth_error

        journal.record_middleware.assert_called_once()
        blocked = journal.record_middleware.call_args
        assert blocked.kwargs["tag"] == "tool_progress"
        assert blocked.kwargs["action"] == "block"
        assert blocked.kwargs["changes"] == {
            "is_subagent": False,
            "agent_id": None,
            "tool_name": "web_search",
            "from_phase": "active",
            "to_phase": "blocked",
            "consecutive_problems": 1,
            "status": "error",
            "error_type": "auth",
            "recoverable_by_model": False,
            "recommended_next_action": "stop",
            "threshold": None,
        }

    def test_zero_warn_escalation_still_records_active_to_warned(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1, warn_escalation_count=0)
        request = _make_tool_request(runtime=runtime)

        result = _make_error_message()
        assert middleware.wrap_tool_call(request, lambda _request: result) is result

        journal.record_middleware.assert_called_once()
        recorded = journal.record_middleware.call_args.kwargs
        assert recorded["action"] == "warn"
        assert recorded["changes"]["from_phase"] == "active"
        assert recorded["changes"]["to_phase"] == "warned"
        assert recorded["changes"]["threshold"] == 1

    def test_near_duplicate_warn_records_success_status(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)
        content = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda"
        result = _make_tool_message(content)

        middleware.wrap_tool_call(request, lambda _request: result)
        middleware.wrap_tool_call(request, lambda _request: result)

        recorded = journal.record_middleware.call_args.kwargs
        assert recorded["action"] == "warn"
        assert recorded["changes"]["status"] == "success"
        assert recorded["changes"]["error_type"] is None
        assert recorded["changes"]["recommended_next_action"] == "continue"

    def test_producer_supplied_meta_is_projected_onto_bounded_audit_values(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)
        secret = "PRIVATE_EXTENSION_VALUE_" * 50
        result = _make_tool_message(
            "ordinary result content",
            meta_kwargs=_meta_kwargs(
                status="error",
                error_type=secret,
                recoverable_by_model=secret,
                recommended_next_action=secret,
                source=secret,
            ),
        )

        assert middleware.wrap_tool_call(request, lambda _request: result) is result

        recorded = journal.record_middleware.call_args
        assert recorded.kwargs["changes"]["error_type"] == "unknown"
        assert recorded.kwargs["changes"]["recoverable_by_model"] is None
        assert recorded.kwargs["changes"]["recommended_next_action"] == "unknown"
        assert recorded.kwargs["changes"]["status"] == "error"
        assert secret not in repr(recorded)

    def test_recorder_failure_is_fail_open(self, caplog):
        journal = MagicMock()
        journal.record_middleware.side_effect = RuntimeError("event store unavailable")
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)
        no_results = _make_error_message()

        with caplog.at_level(logging.WARNING, logger=_MW_LOGGER):
            result = middleware.wrap_tool_call(request, lambda _request: no_results)

        assert result is no_results
        assert middleware._phase_states["t1"]["web_search"].phase == "warned"
        assert middleware._pending[("t1", "r1")]
        assert "Failed to record middleware:tool_progress event" in caplog.text

    def test_narrow_subagent_recorder_records_without_crossing_raw_journal(self):
        recorder = MagicMock()
        runtime = _make_runtime()
        runtime.context["__run_tool_progress_recorder"] = recorder
        runtime.context["agent_id"] = "general-purpose"
        assert "__run_journal" not in runtime.context
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)

        middleware.wrap_tool_call(request, lambda _request: _make_error_message())

        recorder.record_middleware.assert_called_once()
        recorded = recorder.record_middleware.call_args
        assert recorded.kwargs["tag"] == "tool_progress"
        assert recorded.kwargs["action"] == "warn"
        assert recorded.kwargs["changes"]["is_subagent"] is True
        assert recorded.kwargs["changes"]["agent_id"] == "general-purpose"

    def test_lead_attribution_ignores_caller_supplied_subagent_fields(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        runtime.context["is_subagent"] = True
        runtime.context["agent_id"] = "forged-agent"
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)

        middleware.wrap_tool_call(request, lambda _request: _make_error_message())

        recorded = journal.record_middleware.call_args
        assert recorded.kwargs["changes"]["is_subagent"] is False
        assert recorded.kwargs["changes"]["agent_id"] is None

    @pytest.mark.anyio
    async def test_async_transition_records_actual_hook(self):
        journal = MagicMock()
        runtime = self._runtime_with_journal(journal)
        middleware = _make_mw(stagnation_threshold=1)
        request = _make_tool_request(runtime=runtime)

        result = _make_error_message()
        assert await middleware.awrap_tool_call(request, AsyncMock(return_value=result)) is result

        journal.record_middleware.assert_called_once()
        assert journal.record_middleware.call_args.kwargs["hook"] == "awrap_tool_call"

    def test_slow_recorder_does_not_hold_the_state_lock(self):
        """A custom recorder cannot stall a second state-machine transition."""

        class DelayingRecorder:
            def __init__(self):
                self.warn_started = threading.Event()
                self.release_warn = threading.Event()
                self.block_seen = threading.Event()
                self.warn_timed_out = False

            def record_middleware(self, **kwargs):
                action = kwargs["action"]
                if action == "warn":
                    self.warn_started.set()
                    self.warn_timed_out = not self.release_warn.wait(timeout=5)
                elif action == "block":
                    self.block_seen.set()

        recorder = DelayingRecorder()
        runtime = self._runtime_with_journal(recorder)
        middleware = _make_mw(stagnation_threshold=1, warn_escalation_count=1)
        request = _make_tool_request(runtime=runtime)
        result = _make_non_recoverable_error_message()
        handlers_ready = threading.Barrier(2)

        def complete_tool(_request):
            handlers_ready.wait(timeout=5)
            return result

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(middleware.wrap_tool_call, request, complete_tool) for _ in range(2)]
            assert recorder.warn_started.wait(timeout=5)
            assert recorder.block_seen.wait(timeout=5)
            recorder.release_warn.set()
            results = [future.result(timeout=5) for future in futures]

        assert results == [result, result]
        assert recorder.warn_timed_out is False
        assert middleware._phase_states["t1"]["web_search"].phase == "blocked"


def test_log_hint_injection_emits_debug(caplog):
    mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5)
    rt = _make_runtime()
    req = _make_tool_request(runtime=rt)
    error_msg = _make_error_message()

    mw.wrap_tool_call(req, lambda _r: error_msg)
    mw.wrap_tool_call(req, lambda _r: error_msg)

    model_req = _make_model_request([], rt)
    with caplog.at_level(logging.DEBUG, logger=_MW_LOGGER):
        mw.wrap_model_call(model_req, lambda _r: MagicMock())

    debug_records = [r for r in caplog.records if r.levelname == "DEBUG" and "injecting" in r.message]
    assert len(debug_records) == 1
    assert "injecting 1 hint" in debug_records[0].message


# ---------------------------------------------------------------------------
# 共存: ToolProgressMiddleware + LoopDetectionMiddleware


def test_tool_progress_and_loop_detection_coexist_without_interfering():
    """ToolProgressMiddleware and LoopDetectionMiddleware operate on separate signals
    and must not interfere when both are active simultaneously.

    ToolProgressMiddleware (position 8): result-quality guard, fires after tool execution,
    tracks per-(thread, tool) stagnation, BLOCKs specific tools.
    LoopDetectionMiddleware (position 19): call-pattern guard, fires after model response,
    tracks repeated tool_call signatures, hard-stops the whole turn.

    Both can inject HumanMessage hints in the same model call; neither reads or writes
    the other's internal state.
    """
    from langchain_core.messages import AIMessage

    from sinopharm.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware

    tp_mw = _make_mw(stagnation_threshold=2, warn_escalation_count=5, inject_assessment=True)
    ld_mw = LoopDetectionMiddleware(warn_threshold=3, hard_limit=10)

    tp_rt = _make_runtime(thread_id="t1", run_id="r1")
    # LoopDetection 使用自己的运行时间/行走上下文
    ld_rt = _make_runtime(thread_id="ld-thread", run_id="ld-run")
    req = _make_tool_request(runtime=tp_rt)

    # -- -- 通过重复出错结果(结果质量信号)驱动 ToolProgress 至 WARNED -- --
    error_msg = _make_error_message()  # 可恢复错误， stagnation_threshold = 2
    tp_mw.wrap_tool_call(req, lambda _: error_msg)
    tp_mw.wrap_tool_call(req, lambda _: error_msg)

    assert tp_mw._phase_states["t1"]["web_search"].phase == "warned"
    tp_hints = list(tp_mw._pending.get(("t1", "r1"), []))
    assert len(tp_hints) == 1, "ToolProgress must queue exactly one hint at stagnation"

    # -- -- 驾驶 LoopDetection 至 WARNED 通过重复的AIMessage tool_calls (呼叫-平面信号) -- --
    repeated_call = [{"name": "web_search", "args": {"query": "q"}, "id": "tc-1"}]
    ld_state = {"messages": [AIMessage(content="", tool_calls=repeated_call)]}
    for _ in range(3):  # warn_threshold=3
        ld_mw._apply(ld_state, ld_rt)

    ld_warnings_live = ld_mw._pending_warnings.get(("ld-thread", "ld-run"), [])
    assert len(ld_warnings_live) >= 1, "LoopDetection must queue at least one warning"
    # 截取一份副本，以便最后的交叉污染检查将被冻结的基准
    # 与活状态进行比较——同一对象的比较总是 True.
    ld_warnings_snapshot = list(ld_warnings_live)

    # --- 验证两个中间器件之间的不交叉污染 -- --
    # ToolProgress 内部状态不可见 LoopDetection
    assert not hasattr(ld_mw, "_phase_states"), "LoopDetection must not have _phase_states"
    # LoopDetection 内态不可见 ToolProgress
    assert not hasattr(tp_mw, "_history"), "ToolProgress must not have _history"
    # LoopDetection 没有跟踪 ToolProgress 's 会话id
    assert "t1" not in ld_mw._history, "LoopDetection must not have entries for ToolProgress's thread"
    # ToolProgress 没有循环检测警告
    assert not any("LOOP" in h for h in tp_hints), "ToolProgress hints must not contain loop-detection text"

    # --- ToolProgress 提示注射独立于 LoopDetection -
    model_req = _make_model_request([], tp_rt)
    captured: list = []

    def capture_handler(r):
        captured.extend(r.messages)
        return MagicMock()

    tp_mw.wrap_model_call(model_req, capture_handler)
    injected = [m for m in captured if isinstance(m, HumanMessage)]
    assert len(injected) == 1, "ToolProgress must inject exactly one hint message"
    assert "PROGRESS HINT" in injected[0].content

    # 在 ToolProgress 排水后，它的排行会是空的。 LoopDetection 警告没有改变。
    # 将现场状态与模型调用前的快照相比较——同对象比
    # 较是微不足道的 True,不会发现意外的修改。
    assert tp_mw._pending.get(("t1", "r1"), []) == []
    assert ld_mw._pending_warnings.get(("ld-thread", "ld-run"), []) == ld_warnings_snapshot
