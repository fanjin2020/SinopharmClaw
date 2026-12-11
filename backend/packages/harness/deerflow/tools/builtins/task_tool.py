"""Task tool for delegating work to subagents."""

import asyncio
import concurrent.futures
import logging
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from langchain.tools import InjectedToolCallId, tool
from langchain_core.callbacks import BaseCallbackManager
from langchain_core.messages import ToolMessage
from langgraph.config import get_stream_writer
from langgraph.types import Command

from deerflow.agents.middlewares.receipt_verification import verify_receipt_citations
from deerflow.authz.principal import normalize_authz_attributes
from deerflow.community.ragflow.sources import cited_source_artifact
from deerflow.config import get_app_config
from deerflow.extensions import resolve_run_extensions
from deerflow.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY, execution_scope
from deerflow.mcp_scope import (
    THREAD_INCARNATION_CONTEXT_KEY,
    THREAD_INCARNATION_METADATA_GUARD_KEY,
    runtime_thread_incarnation,
)
from deerflow.models.selection import authorize_selected_model
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.sandbox.security import LOCAL_BASH_SUBAGENT_DISABLED_MESSAGE, is_host_bash_allowed
from deerflow.subagents import SubagentExecutor, get_available_subagent_names, get_subagent_config
from deerflow.subagents.acceptance_checks import check_acceptance_criteria, render_acceptance_section
from deerflow.subagents.capacity import SubagentExecutionCapacity
from deerflow.subagents.config import resolve_subagent_model_name
from deerflow.subagents.context_snapshot import ParentContextSnapshot
from deerflow.subagents.executor import (
    SubagentStatus,
    cleanup_background_task,
    force_cleanup_background_task,
    get_background_task_result,
    request_cancel_background_task,
    run_on_isolated_subagent_loop,
)
from deerflow.subagents.status_contract import (
    SubagentStatusValue,
    SubagentStopReasonValue,
    format_subagent_result_message,
    make_subagent_additional_kwargs,
)
from deerflow.tools.sync import make_sync_tool_wrapper
from deerflow.tools.types import Runtime
from deerflow.trace_context import DEERFLOW_TRACE_METADATA_KEY, resolve_trace_id
from deerflow.utils.assembly_io import run_assembly
from deerflow.utils.custom_events import aemit_custom_event

if TYPE_CHECKING:
    from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

# 终端状态的波尔卡登斯在被中断的
# 无风和被推迟的登记清除器中等待。
_SUBAGENT_POLL_INTERVAL_SECONDS = 5.0

# 通用的超音速的倒风等待终端结果多久才能重新升级。 这
# 是故意短的宽限期，而不是整个 ``max_poll_count``
# 预算:a子智能体被堵在了一个长的模型
# /工具呼叫中，可能无法观察到合作取消整个执行暂停~
# 31分钟的默认时间，一个无关的传票人失败也绝不能拖延。
# 剩下的寿命周期由延后的清洁
# 剂在连续子智能体循环上进行。
_UNEXPECTED_EXIT_GRACE_SECONDS = 5.0

# 清除时， 困难的超时返回到主线上， 并且仍然保
# 留在孤立的回路上。 保留其终端结果用于此有限制
# 的用户尾窗口， 因此清除时发出的调用不会丢失。
_TERMINAL_USAGE_TAIL_POLLS = 12

# 哨兵在 ``_peek_subagent_result`` 登
# 记册条目存在但无法读取时返回(持久状态-查看/状态-对象失败)。
_STATUS_UNREADABLE = object()

_explicit_execution_capacity: ContextVar[SubagentExecutionCapacity | None] = ContextVar(
    "deerflow_explicit_subagent_execution_capacity",
    default=None,
)
_explicit_app_config: ContextVar[Any | None] = ContextVar(
    "deerflow_explicit_subagent_app_config",
    default=None,
)


def _record_middleware_on_parent_loop(journal: Any, kwargs: dict[str, Any]) -> None:
    """Run one subagent middleware-journal append on the journal owner's loop."""
    try:
        journal.record_middleware(**kwargs)
    except Exception:
        logger.warning("Failed to record subagent middleware event", exc_info=True)


class _ParentLoopMiddlewareRecorderProxy:
    """Forward narrowly scoped subagent middleware events to the parent loop.

    ``RunJournal`` owns parent-loop tasks and may wrap an event store backed by
    a loop-bound SQL pool. Subagents execute on a persistent isolated loop, so
    the journal object itself must never be called there.
    """

    def __init__(self, journal: Any, loop: asyncio.AbstractEventLoop) -> None:
        journal_owner_loop = getattr(journal, "_owner_loop", None)
        if isinstance(journal_owner_loop, asyncio.AbstractEventLoop) and journal_owner_loop is not loop:
            raise ValueError("subagent middleware recorder loop must match the RunJournal owner loop")
        self._journal = journal
        self._loop = loop
        self._state_lock = threading.Lock()
        self._closed = False
        self._claimed_tool_promotions: set[str] = set()

    def claim_tool_promotions(self, tool_names: list[str]) -> list[str]:
        """Atomically deduplicate promotions within this one child execution."""
        candidates = sorted(set(tool_names))
        with self._state_lock:
            if self._closed:
                return []
            claimed = [name for name in candidates if name not in self._claimed_tool_promotions]
            self._claimed_tool_promotions.update(claimed)
        return claimed

    def record_middleware(self, **kwargs: Any) -> None:
        with self._state_lock:
            if self._closed or self._loop.is_closed():
                logger.debug("Dropping subagent middleware event after parent loop shutdown")
                return
            try:
                self._loop.call_soon_threadsafe(
                    _record_middleware_on_parent_loop,
                    self._journal,
                    dict(kwargs),
                )
            except RuntimeError:
                # 环线可能接近 is_closed 和排行。
                logger.debug("Dropping subagent middleware event after parent loop shutdown")

    @property
    def is_closed(self) -> bool:
        """Whether the task-tool boundary has fenced new child events."""
        with self._state_lock:
            return self._closed

    async def aclose(self) -> None:
        """Fence late child events and drain every append accepted before it."""
        if asyncio.get_running_loop() is not self._loop:
            logger.warning("Cannot drain subagent middleware recorder from a non-owner loop")
            return
        with self._state_lock:
            self._closed = True
        if self._loop.is_closed():
            return
        # record_middleware 持有_state_lock通过
        # call_soon_threadsafe,所以所有被接受的回调都已经领先于此续作。
        await asyncio.sleep(0)


def _is_subagent_terminal(result: Any) -> bool:
    """Return whether a background subagent result is safe to clean up."""
    status = result.status
    terminal = getattr(status, "is_terminal", None)
    if isinstance(terminal, bool):
        return terminal
    return (
        getattr(status, "value", status)
        in {
            "completed",
            "failed",
            "cancelled",
            "timed_out",
        }
        or getattr(result, "completed_at", None) is not None
    )


def _peek_subagent_result(execution_id: str, *, trace_id: str) -> Any:
    """Read a registry entry without letting a broken status object raise.

    The generic-error unwind exists to handle poller failures caused by
    persistent status-lookup/status-object errors; finalization re-reading
    through the same failing accessor must not abort the unwind. Returns the
    entry when readable, ``None`` when it is gone (nothing left to clean),
    and ``_STATUS_UNREADABLE`` when it exists but cannot be read.
    """
    try:
        result = get_background_task_result(execution_id)
    except Exception:
        logger.warning(
            f"[trace={trace_id}] Background status lookup failed for execution {execution_id}",
            exc_info=True,
        )
        return _STATUS_UNREADABLE
    if result is None:
        return None
    try:
        _is_subagent_terminal(result)
    except Exception:
        logger.warning(
            f"[trace={trace_id}] Background status object unreadable for execution {execution_id}",
            exc_info=True,
        )
        return _STATUS_UNREADABLE
    return result


async def _await_subagent_terminal(execution_id: str, max_polls: int, *, trace_id: str = "", grace_seconds: float | None = None) -> Any:
    """Poll until the background subagent reaches a terminal status.

    Without ``grace_seconds`` the wait is bounded by ``max_polls`` polls (the
    cancellation unwind's contract). With it, the wait is additionally bounded
    by wall-clock time — the generic-error unwind must re-raise promptly
    instead of stalling the parent run for the full execution timeout. Never
    raises through a broken status accessor; propagates ``_STATUS_UNREADABLE``
    to the caller instead.
    """
    polls = 0
    deadline = None if grace_seconds is None else time.monotonic() + grace_seconds
    while True:
        result = _peek_subagent_result(execution_id, trace_id=trace_id)
        if result is None or result is _STATUS_UNREADABLE:
            return result
        if _is_subagent_terminal(result):
            return result
        if polls >= max_polls - 1:
            return None
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(_SUBAGENT_POLL_INTERVAL_SECONDS, remaining))
        else:
            await asyncio.sleep(_SUBAGENT_POLL_INTERVAL_SECONDS)
        polls += 1


async def _finalize_interrupted_subagent(
    runtime: Runtime,
    execution_id: str,
    trace_id: str,
    max_polls: int,
    *,
    grace_seconds: float | None = None,
) -> None:
    """Shared unwind for interrupted polling (cancellation or unexpected error).

    Wait (shielded, bounded by ``max_polls`` or ``grace_seconds``) for the
    subagent to reach a terminal state so the final token usage snapshot is
    reported to the parent RunJournal, then remove the registry entry.
    Terminal results are removed synchronously before re-raising; non-terminal
    and unreadable ones defer removal to the process-owned persistent subagent
    loop, which survives teardown of a short-lived caller loop (``asyncio.run``
    cancels caller-loop tasks — including any detached cleanup task — on exit).

    This function must never raise: it runs while an exception (the original
    poller failure or cancellation) is already in flight, and any error it
    raised would replace that exception and skip the cleanup attachment. A
    persistently unreadable status object therefore falls through to the
    deferred cleaner rather than propagating.
    """
    try:
        unreadable = False
        terminal_result = None
        try:
            waited = await asyncio.shield(_await_subagent_terminal(execution_id, max_polls, trace_id=trace_id, grace_seconds=grace_seconds))
            if waited is _STATUS_UNREADABLE:
                unreadable = True
            else:
                terminal_result = waited
        except asyncio.CancelledError:
            # 屏蔽的等待会在这里浮出一个外部取消。
            # 取消分支 REQUIRES 这个吸收
            # 器将中止在推迟清除附件之前的风。 通
            # 用的反光分支共享此帮助， 因此取消的降
            # 落在其宽度等待器内也被吸收。 该分支
            # 复检 task.cancelling ()取出后再取出出"
            # 倒风"和"倒出" CancelledError,因此节点仍
            # 以中断跑道而结束(参见倒风呼叫站址于 task_tool.
            pass

        # 报告所收集的子智能体，即使我们超时。
        final_result = terminal_result
        final_terminal = False
        if final_result is not None:
            final_terminal = _is_subagent_terminal(final_result)
        else:
            peek = _peek_subagent_result(execution_id, trace_id=trace_id)
            if peek is _STATUS_UNREADABLE:
                unreadable = True
            elif peek is not None:
                final_result = peek
                final_terminal = _is_subagent_terminal(peek)

        if unreadable:
            # 此条目存在但无法读取。 在此无法信任
            # 终端同步清理。 请附加延迟清除器，
            # 其最后手段强制移动无法读取的条目。
            _schedule_deferred_subagent_cleanup(runtime, execution_id, trace_id, max_polls)
            return

        if final_result is not None:
            _report_subagent_usage(runtime, final_result)
        if final_terminal:
            _supervise_terminal_usage_tail(
                runtime,
                execution_id,
                trace_id,
                max_polls,
                final_result,
            )
            cleanup_background_task(execution_id)
        else:
            _schedule_deferred_subagent_cleanup(runtime, execution_id, trace_id, max_polls)
    except Exception:
        logger.error(
            f"[trace={trace_id}] Interrupted-subagent finalization failed for execution {execution_id}",
            exc_info=True,
        )


def _deliver_final_usage_report(
    usage_recorder: Any,
    result: Any,
    report_loop: asyncio.AbstractEventLoop | None,
    *,
    execution_id: str,
) -> None:
    """Schedule the FINAL usage report onto the loop that owns the RunJournal.

    ``RunJournal`` is deliberately ``deerflow_loop_bound``: its accumulators
    are unlocked read-modify-write fields and ``_tokens_by_model`` is iterated
    by ``get_completion_data()``, so reporting from any other thread races the
    parent run's own journal writes (lost token updates, ``dictionary changed
    size during iteration``). ``report_loop`` is captured at unwind time, when
    the unwind paths still run on the parent run's loop. That loop is alive in
    every path that continues the run — the polling-timeout branch returns
    normally and a generic poller error becomes an error ``ToolMessage``, both
    handing control back to the lead agent — so ``call_soon_threadsafe``
    delivers the report on the journal's own loop, serialized with every other
    journal access. ``usage_recorder`` is likewise resolved at unwind time:
    the deferred cleaner must retain only the handler, not the whole
    ``runtime`` (whose journal and event store belong to the parent run and
    would be pinned for the cleaner's whole poll budget otherwise).

    A ``None`` recorder means this run has no journal at all — skip without
    touching any loop.

    On the synchronous ``asyncio.run`` path the loop may already be closed by
    the time the deferred cleaner reaches a terminal result. The report is
    then dropped on purpose: the run has finished and persisted its completion
    data, so nothing reads those counters back — recording into a dead run's
    journal would account nothing. This is the one path where a subagent's
    tail usage goes permanently unaccounted (the registry entry is removed
    right after, so the records exist nowhere else), so the drop is logged at
    info with the execution id and the record count. The report bypasses the
    snapshot's ``usage_reported`` flag so records accumulated after the
    snapshot are counted; the journal itself dedupes by ``source_run_id``.
    """
    if usage_recorder is None:
        logger.debug("Deferred final usage report for execution %s skipped: no usage recorder on this run", execution_id)
        return
    if report_loop is None:
        logger.info(
            "Dropping deferred final usage report for execution %s: no parent loop captured (%d usage records unaccounted)",
            execution_id,
            len(getattr(result, "token_usage_records", None) or []),
        )
        return
    try:
        # 羊肉(Lambda),不是平庸的论据: call_soon_threadsafe
        # 将关键词参数转发给循环机械(只有 ``context`` 是它自己
        # 的),所以通过它 ``final=True`` 提高 TypeError.
        report_loop.call_soon_threadsafe(lambda: _report_usage_records(usage_recorder, result, final=True))
    except Exception:
        # 循环在抓取和这个呼叫之间关闭，或者排行被否
        # 决——相同的降位理由和相同的信息级别能见度。
        # 合同中从未提出过:交货问题
        # 不得阻碍打电话者的登记去除。
        logger.info(
            "Dropping deferred final usage report for execution %s: parent loop closed before delivery (%d usage records unaccounted)",
            execution_id,
            len(getattr(result, "token_usage_records", None) or []),
        )


async def _deferred_cleanup_subagent_task(
    usage_recorder: Any,
    execution_id: str,
    trace_id: str,
    max_polls: int,
    *,
    report_loop: asyncio.AbstractEventLoop | None = None,
    terminal_result: Any | None = None,
) -> None:
    """Keep polling an interrupted subagent until it can be safely removed.

    Only the resolved usage recorder is retained (plus ids, the captured report
    loop, and an optional already-terminal result) — never the whole ``runtime``:
    the strongly-referenced cleanup task lives for up to the full poll budget,
    and through ``runtime`` it would pin the parent run's journal and event store
    for that entire window.

    On a terminal result, schedule the subagent's FINAL usage report (deltas
    since the unwind snapshot included) onto the parent run's loop BEFORE
    removing the entry, so the parent RunJournal sees everything the subagent
    collected — the scheduled callback holds its own reference to the result,
    so removal does not invalidate the pending report. When the entry exists
    but stays unreadable through the whole poll budget, force-remove it:
    cooperative cancellation was already requested, and a broken status
    object must not leak the entry forever.
    """
    cleanup_poll_count = 0
    while True:
        result = terminal_result
        if result is None:
            result = _peek_subagent_result(execution_id, trace_id=trace_id)
        if result is None:
            return
        if result is _STATUS_UNREADABLE:
            if cleanup_poll_count >= max_polls:
                logger.warning(f"[trace={trace_id}] Deferred cleanup for execution {execution_id}: status stayed unreadable after {cleanup_poll_count} polls, force-removing")
                force_cleanup_background_task(execution_id)
                return
        elif _is_subagent_terminal(result):
            execution_done = getattr(result, "execution_done_event", None)
            if isinstance(execution_done, threading.Event) and not execution_done.is_set():
                if cleanup_poll_count >= max_polls:
                    # 未绑定的呼叫者尚未要求删除登记。
                    # 监管者必须在栅栏打开时收割登记簿。
                    cleanup_background_task(execution_id)
                    logger.warning(f"[trace={trace_id}] Deferred cleanup for terminal execution {execution_id} timed out after {cleanup_poll_count} polls")
                    return
                await asyncio.sleep(_SUBAGENT_POLL_INTERVAL_SECONDS)
                cleanup_poll_count += 1
                continue
            # 合同中从未提出过:交货问题(封闭的母
            # 环)在内部记录，不得阻碍登记处的去除。
            _deliver_final_usage_report(usage_recorder, result, report_loop, execution_id=execution_id)
            cleanup_background_task(execution_id)
            return
        if cleanup_poll_count >= max_polls:
            logger.warning(f"[trace={trace_id}] Deferred cleanup for execution {execution_id} timed out after {cleanup_poll_count} polls")
            return
        await asyncio.sleep(_SUBAGENT_POLL_INTERVAL_SECONDS)
        cleanup_poll_count += 1


def _log_cleanup_failure(cleanup_task: asyncio.Task[None] | concurrent.futures.Future, *, trace_id: str, execution_id: str) -> None:
    if cleanup_task.cancelled():
        return

    exc = cleanup_task.exception()
    if exc is not None:
        logger.error(f"[trace={trace_id}] Deferred cleanup failed for execution {execution_id}: {exc}")


# 强烈引用预定的被推迟清理。 事件循环只保留对
# 任务的微弱引用， 所以一个没有参考的清理可以是
# 垃圾中波收集。 条目要么是主动任务( 调用器
# - 调用回退 ), 要么是同时的未来子智能体。
_deferred_cleanup_tasks: set[asyncio.Task[None] | concurrent.futures.Future] = set()


def bind_task_tool(
    execution_capacity: SubagentExecutionCapacity,
    *,
    app_config: "AppConfig | None" = None,
):
    """Return a task tool bound to one explicit SDK runtime capacity.

    The copied tool keeps the original name, description, and argument schema;
    its coroutine and sync func are wrapped around the bound coroutine.
    ``ContextVar`` keeps concurrent direct factories isolated while the
    resolved capacity is passed into the executor before work crosses to the
    persistent subagent event loop.
    """

    original_coroutine = task_tool.coroutine
    if original_coroutine is None:  # pragma: no cover - task_tool is async by contract
        raise RuntimeError("task tool has no async implementation")

    async def bound_coroutine(**kwargs):
        capacity_token = _explicit_execution_capacity.set(execution_capacity)
        config_token = _explicit_app_config.set(app_config)
        try:
            return await original_coroutine(**kwargs)
        finally:
            _explicit_app_config.reset(config_token)
            _explicit_execution_capacity.reset(capacity_token)

    # 源工具可能携带一个同步真菌绕行无约束的克罗通(由
    # _ensure_sync_invocable_tool设置),也可能完全没
    # 有。无论哪一种方式，副本的同步路径都必须通过被约束的克罗通。
    return task_tool.model_copy(
        update={
            "coroutine": bound_coroutine,
            "func": make_sync_tool_wrapper(bound_coroutine, task_tool.name),
        }
    )


def _schedule_deferred_subagent_cleanup(
    runtime: Runtime,
    execution_id: str,
    trace_id: str,
    max_polls: int,
    *,
    terminal_result: Any | None = None,
) -> asyncio.Task[None] | concurrent.futures.Future:
    """Schedule the deferred registry cleanup on the process-owned subagent loop.

    The persistent loop outlives the poller's own event loop, so the cleanup
    still runs when the poller exits under synchronous tool invocation, where
    ``asyncio.run()`` cancels caller-loop tasks at teardown before a detached
    ``asyncio.create_task`` could execute. If the persistent loop cannot be
    obtained, fall back to the caller loop rather than raising out of an
    unwind path that is already handling an error.
    """
    logger.debug(f"[trace={trace_id}] Scheduling deferred cleanup for execution {execution_id}")
    # 在此解析两个交叉滚动依赖， 以倒行道的回路 :
    # ,所以延迟的最终使用报告可以被送回拥有 RunJournal
    # (参见 ``_deliver_final_usage_report``
    # )的循环，使用记录器本身，因此
    # 清洁者只保留处理器，而不是将整张 ``runtime``
    # (journal+事件存储)用于其整个民意调查预算。
    try:
        report_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        report_loop = None
    usage_recorder = _find_usage_recorder(runtime)
    coro = _deferred_cleanup_subagent_task(
        usage_recorder,
        execution_id,
        trace_id,
        max_polls,
        report_loop=report_loop,
        terminal_result=terminal_result,
    )
    try:
        cleanup_handle = run_on_isolated_subagent_loop(coro)
    except Exception:
        # 持续回路可以在保留停机所有权时
        # 暂时被围住。保持对回路的清理。
        logger.warning(
            f"[trace={trace_id}] Persistent subagent loop unavailable for deferred cleanup of {execution_id}; falling back to the caller loop",
            exc_info=True,
        )
        try:
            cleanup_handle = asyncio.create_task(coro)
        except Exception:
            # 也没有呼叫器循环——关闭接线管，以免
            # 它被置之不理，让接线管的错误处理接管。
            coro.close()
            raise
    _deferred_cleanup_tasks.add(cleanup_handle)
    cleanup_handle.add_done_callback(_deferred_cleanup_tasks.discard)
    cleanup_handle.add_done_callback(lambda task: _log_cleanup_failure(task, trace_id=trace_id, execution_id=execution_id))
    return cleanup_handle


def _find_usage_recorder(runtime: Any) -> Any | None:
    """Find a callback handler with ``record_external_llm_usage_records`` in the runtime config.

    LangChain may pass ``config["callbacks"]`` in three different shapes:

    - ``None`` (no callbacks registered): no recorder.
    - A plain ``list[BaseCallbackHandler]``: iterate it directly.
    - A ``BaseCallbackManager`` instance (e.g. ``AsyncCallbackManager`` on async
      tool runs): managers are not iterable, so we unwrap ``.handlers`` first.

    Any other shape (e.g. a single handler object accidentally passed without a
    list wrapper) cannot be iterated safely; treat it as "no recorder" rather
    than raise.
    """
    if runtime is None:
        return None
    config = getattr(runtime, "config", None)
    if not isinstance(config, dict):
        return None
    callbacks = config.get("callbacks")
    if isinstance(callbacks, BaseCallbackManager):
        callbacks = callbacks.handlers
    if not callbacks:
        return None
    if not isinstance(callbacks, list):
        return None
    for cb in callbacks:
        if hasattr(cb, "record_external_llm_usage_records"):
            return cb
    return None


def _summarize_usage(records: list[dict] | None) -> dict | None:
    """Summarize token usage records into a compact dict for SSE events."""
    if not records:
        return None
    return {
        "input_tokens": sum(r.get("input_tokens", 0) or 0 for r in records),
        "output_tokens": sum(r.get("output_tokens", 0) or 0 for r in records),
        "total_tokens": sum(r.get("total_tokens", 0) or 0 for r in records),
    }


def _report_usage_records(recorder: Any, result: Any, *, final: bool = False) -> None:
    """Deliver usage records to a resolved recorder (flag-gated, never raises).

    Shared core of both report paths: the unwind reports directly with a
    runtime (resolving the recorder on the parent loop), while the deferred
    cleaner delivers onto the parent loop with the recorder resolved at
    unwind time — retaining only the handler, never the whole ``runtime``
    (which pins the run's journal and event store for the cleaner's whole
    poll budget otherwise).
    """
    if not final and getattr(result, "usage_reported", True):
        return
    records = getattr(result, "token_usage_records", None) or []
    if not records:
        return
    if recorder is None:
        logger.debug("No usage recorder found in runtime callbacks — subagent token usage not recorded")
        return
    try:
        recorder.record_external_llm_usage_records(records)
        result.usage_reported = True
    except Exception:
        logger.warning("Failed to report subagent token usage", exc_info=True)


def _report_subagent_usage(runtime: Any, result: Any, *, final: bool = False) -> None:
    """Report subagent token usage to the parent RunJournal, if available.

    Each subagent task's snapshot must be reported only once (guarded by
    usage_reported). The deferred cleaner's final report bypasses that flag
    via ``final=True``: records accumulated after the snapshot are still
    delivered, and the journal dedupes per ``source_run_id`` so nothing is
    double-counted. Both call sites run on the parent run's loop — directly
    from the poller, or via ``call_soon_threadsafe`` from the deferred
    cleaner — preserving the journal's ``deerflow_loop_bound`` contract.
    """
    _report_usage_records(_find_usage_recorder(runtime), result, final=final)


def _supervise_terminal_usage_tail(
    runtime: Any,
    execution_id: str,
    trace_id: str,
    max_polls: int,
    result: Any,
) -> None:
    """Deliver usage collected after a terminal outcome was published."""
    execution_done = getattr(result, "execution_done_event", None)
    if not isinstance(execution_done, threading.Event):
        return
    if execution_done.is_set():
        _report_subagent_usage(runtime, result, final=True)
        return
    _schedule_deferred_subagent_cleanup(
        runtime,
        execution_id,
        trace_id,
        max_polls,
        terminal_result=result,
    )


def _get_runtime_app_config(runtime: Any) -> "AppConfig | None":
    explicit = _explicit_app_config.get()
    if explicit is not None:
        return cast("AppConfig", explicit)
    context = getattr(runtime, "context", None)
    if isinstance(context, dict):
        app_config = context.get("app_config")
        if app_config is not None:
            return cast("AppConfig", app_config)
    return None


def _merge_skill_allowlists(parent: list[str] | None, child: list[str] | None) -> list[str] | None:
    """Return the effective subagent skill allowlist under the parent policy."""
    if parent is None:
        return child
    if child is None:
        return list(parent)

    parent_set = set(parent)
    return [skill for skill in child if skill in parent_set]


def _task_result_command(
    *,
    tool_call_id: str,
    status: SubagentStatusValue,
    result: str | None = None,
    error: str | None = None,
    stop_reason: SubagentStopReasonValue | None = None,
    model_name: str | None = None,
    usage: dict[str, int] | None = None,
    tool_receipts: list[dict] | None = None,
    source_messages: list[dict] | None = None,
    receipt_verdict: dict | None = None,
    acceptance_verdict: dict | None = None,
    knowledge_sources: list[dict] | None = None,
) -> Command:
    content, metadata_error = format_subagent_result_message(status, result=result, error=error, stop_reason=stop_reason)
    if acceptance_verdict is not None:
        # RFC #4651 PR4: 制成的清单载有可显示模型
        # 的结果文本。 元数据将分类账/法官的结构性判决纳入其中。
        content = f"{content}\n\n{render_acceptance_section(acceptance_verdict)}"
    artifact = cited_source_artifact(source_messages or [], content, include_omissions=True)
    if knowledge_sources:
        from deerflow.knowledge.sources import forward_sources

        content, unified_artifact = forward_sources(content, knowledge_sources)
        if artifact is None:
            artifact = unified_artifact
        else:
            # 为已有的历史和批量阅读器保留原生的RAGFlow信封。
            artifact = {**artifact, "retrieval_sources": unified_artifact["knowledge_sources"], "knowledge_sources_version": 1}
    return Command(
        update={
            "messages": [
                ToolMessage(
                    content=content,
                    tool_call_id=tool_call_id,
                    name="task",
                    artifact=artifact,
                    additional_kwargs=make_subagent_additional_kwargs(
                        status,
                        result=result,
                        error=metadata_error,
                        stop_reason=stop_reason,
                        model_name=model_name,
                        token_usage=usage,
                        tool_receipts=tool_receipts,
                        receipt_verdict=receipt_verdict,
                        acceptance_verdict=acceptance_verdict,
                    ),
                )
            ]
        }
    )


@tool("task", parse_docstring=True)
async def task_tool(
    runtime: Runtime,
    prompt: str,
    subagent_type: str,
    tool_call_id: Annotated[str, InjectedToolCallId],
    *,
    acceptance_criteria: list[str] | None = None,
    description: str = "",
    context_mode: Literal["isolated", "snapshot"] = "isolated",
    model_name: str | None = None,
) -> str | Command:
    """Delegate a bounded task to a specialized subagent in its own context.

    Delegate only when expected benefit clearly exceeds delegation overhead.
    Useful benefits are:
    - Material wall-clock savings from independent parallel work
    - Specialist tools, skills, models, or domain instructions
    - Context isolation for a bounded, unusually context-heavy investigation

    Built-in subagent types:
    - **general-purpose**: A capable agent for bounded exploration and action. Use
      when the assignment has clear specialist or context-isolation benefit, or is
      one of several independent, non-overlapping tasks that can actually run in
      parallel.
    - **bash**: Command execution specialist for running bash commands. This is only
      available when host bash is explicitly allowed or when using an isolated shell
      sandbox such as `AioSandboxProvider`. Use it only for a bounded shell workflow
      with clear context-isolation or independent-parallel benefit.
      Routine git, build, test, or deploy operations are not sufficient reason to delegate.

    Additional custom subagent types may be defined in config.yaml under
    `subagents.custom_agents`. Each custom type can have its own system prompt,
    tools, skills, model, and timeout configuration. If an unknown subagent_type
    is provided, the error message will list all available types.

    When to use this tool:
    - Independent tasks that materially reduce wall-clock time when run in parallel
    - A specialist subagent provides capability unavailable on the direct path
    - Bounded exploration that would otherwise displace important parent context

    When NOT to use this tool:
    - Merely because a task is complex, multi-step, verbose, or touches a large repo
    - Splitting dependent steps across parallel subagents; keep the chain together
      and delegate it as one bounded task only when specialist or context-isolation
      benefit clearly wins
    - Parallel work with overlapping files, shared mutable state, or external side effects
    - Tasks requiring user interaction or clarification

    Costs to include in the delegation decision:
    - Repeating the same repository discovery in multiple contexts
    - Coordination, verification, and synthesis of returned results
    - Any task the parent can complete more cheaply with direct tools

    Reading the result (subagent reports are SELF-REPORTS, not verified facts):
    - While receipt verification is enabled (the default; `verification.receipts_enabled`
      in config), the subagent is instructed to cite receipt ids `[rN]` from its
      execution record for every action claim and to attach a verifiable handle
      (absolute path, URL, ID, HTTP status) to every deliverable. In that
      configuration the delegation ledger cross-checks those citations; a
      completed report whose action claims carry no citation is flagged UNVERIFIED.
      When receipt verification is disabled, reports carry no receipt citations
      and no citation verdict — judge them by their verifiable handles alone.
    - A resolved citation means the cited call happened with the recorded status
      — it does not validate that the adjacent claim is correct. Before relying
      on a load-bearing claim, spot-check its verifiable handle yourself.
    - When you attach `acceptance_criteria`, the result includes a deterministic
      acceptance checklist: decidable criteria (`file:<path> exists|non-empty`,
      `file_written:<path>`, `tests_passed:<command>`) are checked in code
      against the shared thread workspace and the recorded bash executions, and
      every criterion that cannot be checked deterministically is marked
      UNVERIFIED — never silently passed. A `holds` leaf is execution evidence,
      not a guarantee that the deliverable is correct.
    - JSON deliverables can opt into `file:<path> json-valid`: validate complete UTF-8 JSON
      syntax up to 50,000 bytes, rejecting NaN/Infinity. Oversize files, incomplete reads,
      or parser resource limits return UNVERIFIED. No schema or business validation;
      .json files are not checked automatically.
    - CSV deliverables can opt into `file:<path> csv-columns:["id","name"]`: check the
      first UTF-8 header record (optional BOM), with exact required names and extra columns
      allowed. Empty/duplicate headers fail; incomplete or oversized headers are UNVERIFIED.
      The header budget is 50,000 bytes; data rows are not validated.
    - `completed` means execution ended, not task acceptance. Read each criterion
      and retain useful work. For `does not hold`, inspect the reason and repair
      or recheck only the unmet condition, reusing unaffected outputs.
      `UNVERIFIED` is missing evidence, not a failed condition: verify load-bearing
      criteria against actual artifacts or primary evidence; when confirmation
      is unavailable, preserve uncertainty. Handle both kinds in mixed results.
    - Reuse outputs with `holds` checks while spot-checking load-bearing claims
      beyond their scope. Without a checklist, inspect the self-report's handles.
      Any further delegation must name the missing condition and cover only
      remaining work. Do not repeat an unchanged attempt or restart the whole
      task. Stay within the remaining delegation and execution budget; when
      exhausted, deliver confirmed results with explicit gaps and uncertainty.

    Args:
        prompt: The task description for the subagent. Be specific and clear about what needs to be done.
        subagent_type: The type of subagent to use.
        acceptance_criteria: Optional list of completion requirements, handed to
            the subagent as untrusted data appended to its task input (never as
            system-prompt authority) and addressed one by one in its final
            report. Attach them when
            the outcome is objectively checkable; prefer the canonical forms
            `file:<path> exists`, `file:<path> non-empty`, `file_written:<path>`,
            and `tests_passed:<command>` — these are checked deterministically
            against the shared thread workspace and the recorded execution
            evidence when the subagent completes, while any other wording comes
            back marked UNVERIFIED. Example for a report-writing delegation:
            ["file:../outputs/report.md non-empty"]. Omit for open-ended
            exploration where no crisp acceptance condition exists.
            JSON example: ["file:../outputs/report.json json-valid"].
        description: Optional short (3-5 word) description of the task for logging/display.
        context_mode: Defaults to isolated (only the delegated prompt). Choose
            snapshot when relevant requirements or failed approaches are spread
            across the parent conversation: it adds retained history and its
            summary as background at dispatch time, increasing input tokens.
            The child keeps its own role/tools; later parent turns are not synced.
            Historical tool actions are not evidence of child completion.
        model_name: Optional configured model name for this child only. Omit to
            keep the subagent's configured/inherited model. Does not change the
            parent conversation or the saved subagent configuration.
    """
    if context_mode not in {"isolated", "snapshot"}:
        return _task_result_command(tool_call_id=tool_call_id, status="failed", error=f"Unknown context_mode '{context_mode}'. Use isolated or snapshot.")
    runtime_app_config = _get_runtime_app_config(runtime)
    metadata: dict = runtime.config.get("metadata", {}) if runtime is not None else {}
    allowed_subagents = metadata.get("allowed_subagents")
    if allowed_subagents is None:
        available_subagent_names = get_available_subagent_names(app_config=runtime_app_config) if runtime_app_config is not None else get_available_subagent_names()
    else:
        available_subagent_names = get_available_subagent_names(app_config=runtime_app_config, allowed_subagents=allowed_subagents) if runtime_app_config is not None else get_available_subagent_names(allowed_subagents=allowed_subagents)

    # 在通用登记册/政策会员大门从可见目录中过滤出
    # " 闪光 " 之前，保留专用沙盒政策指导。
    if subagent_type == "bash":
        host_bash_allowed = is_host_bash_allowed(runtime_app_config) if runtime_app_config is not None else is_host_bash_allowed()
        if not host_bash_allowed:
            return _task_result_command(
                tool_call_id=tool_call_id,
                status="failed",
                error=LOCAL_BASH_SUBAGENT_DISABLED_MESSAGE,
            )

    # 获取子智能体配置
    config = get_subagent_config(subagent_type, app_config=runtime_app_config) if runtime_app_config is not None else get_subagent_config(subagent_type)
    if config is None or subagent_type not in available_subagent_names:
        if available_subagent_names:
            available = ", ".join(available_subagent_names)
        elif allowed_subagents is not None:
            available = "none permitted by caller policy"
        else:
            available = "none"
        error = f"Unknown subagent type '{subagent_type}'. Available: {available}"
        return _task_result_command(
            tool_call_id=tool_call_id,
            status="failed",
            error=error,
        )
    # 被拒绝的代表团不得将保留的历史序列化。在代表
    # 团验证后，在儿童设置(包括工具加载)前抓取。
    context_snapshot = ParentContextSnapshot.from_state(runtime.state) if context_mode == "snapshot" and runtime is not None else None

    # 构建配置覆盖
    overrides: dict = {}

    # 技能由 SubagentExecutor 每会话(与 Codex 模式相匹配)加载:
    # 每一个子智能体都根据配置装入自己的技能，被注入作为对话项目。
    # 不再附 system_prompt 于此处。

    # 从运行时提取父上下文
    sandbox_state = None
    thread_data = None
    uploaded_files = None
    upload_state_available = False
    thread_id = None
    parent_model = None
    trace_id = None
    user_id = None
    deerflow_trace_id = None
    if runtime is not None:
        sandbox_state = runtime.state.get("sandbox")
        thread_data = runtime.state.get("thread_data")
        parent_uploaded_files = runtime.state.get("uploaded_files")
        if isinstance(parent_uploaded_files, list) and all(
            isinstance(entry, dict) and isinstance(entry.get("filename"), str) and bool(entry["filename"]) and Path(entry["filename"]).name == entry["filename"] for entry in parent_uploaded_files
        ):
            # 只有完整，经验证的边界才能安全排除同运行的
            # 文件。 SubagentExecutor
            # 在工作跨入孤立的事件循环之前同步地快照。
            uploaded_files = parent_uploaded_files
            upload_state_available = True
        thread_id = runtime.context.get("thread_id") if runtime.context else None
        if thread_id is None:
            thread_id = runtime.config.get("configurable", {}).get("thread_id")

        # 尝试从可配置的父模型中获取
        parent_model = metadata.get("model_name")

        # 获取或生成 trace_id 用于分布式跟踪
        trace_id = metadata.get("trace_id") or str(uuid.uuid4())[:8]

    # 获取 user_id 以进行追踪( 使用标准分辨率命令)
    user_id = resolve_runtime_user_id(runtime)

    # 支持认证运行时授权的上下文工具调用由 GuardrailMiddleware
    # 与领导者身份/归属相同智能体。来源于服务器侧
    # 上下文，由 inject_authenticated_user_context
    # (和 run_id 以经营者发誓， None
    # 缺席时( 4月1日)e.g内部的自动运行),所以护卫行为是
    # 没有这一点，角色意识政策就默默地错误地将任何工具调用
    # 委托给子智能体 user_role = None )。
    parent_context = runtime.context if runtime is not None else None
    parent_context = parent_context if isinstance(parent_context, dict) else {}
    requested_model = parent_context.get("subagent_model_name")
    if model_name is not None and requested_model is not None and model_name != requested_model:
        return _task_result_command(tool_call_id=tool_call_id, status="failed", error="The child model conflicts with the user's selection.")
    selected_model = model_name if model_name is not None else requested_model
    if selected_model is not None:
        resolved_config = runtime_app_config or await run_assembly(get_app_config)
        try:
            if not isinstance(selected_model, str) or not selected_model.strip():
                raise ValueError("A configured model name is required.")
            await run_assembly(authorize_selected_model, selected_model, context=parent_context, app_config=resolved_config)
        except ValueError as exc:
            return _task_result_command(tool_call_id=tool_call_id, status="failed", error=str(exc))
        runtime_app_config = resolved_config
        config = replace(config, model=selected_model)
    if parent_context.get(THREAD_INCARNATION_METADATA_GUARD_KEY) is True:
        runtime_thread_incarnation(runtime)
    user_role = parent_context.get("user_role")
    oauth_provider = parent_context.get("oauth_provider")
    oauth_id = parent_context.get("oauth_id")
    run_id = parent_context.get("run_id")
    # IM - 频道发送者身份: 分组聊天在发送者之间共享一个会话，因
    # 此授权的bash命令需要发送转弯 channel_user_id.
    channel_user_id = parent_context.get("channel_user_id")
    # 推进授权身份 : is_internal (收缩的口号)和 authz_attributes
    # (验证映射，复制) 这些都跟随相同的服务器侧出处。 user_role/oauth
    # ——见 inject_authenticated_user_context.
    is_internal = parent_context.get("is_internal") is True
    authz_attributes = normalize_authz_attributes(parent_context.get("authz_attributes"))
    # 运行的不可变速扩展快照，由运行的工人发布。 Stays
    # None 在路径外(嵌入客户端，独立 LangGraph
    # Server),执行者在此保留其进程- singleton 回退。
    run_extensions = resolve_run_extensions(parent_context)
    # 请求级别关联 id,不同于短 ``trace_id`` 上面
    # 的标签这个子智能体执行日志前缀。父运行时上下文具有权威性( E)
    # worker._bind_trace_id 总是充满它);
    # 环境回退涵盖在网关运行之外援引的工具。
    deerflow_trace_id = resolve_trace_id(parent_context.get(DEERFLOW_TRACE_METADATA_KEY))
    knowledge_scope = None
    if KNOWLEDGE_SCOPE_RUNTIME_KEY in parent_context:
        knowledge_scope = execution_scope(parent_context[KNOWLEDGE_SCOPE_RUNTIME_KEY])

    parent_available_skills = metadata.get("available_skills")
    if parent_available_skills is not None:
        overrides["skills"] = _merge_skill_allowlists(list(parent_available_skills), config.skills)

    if overrides:
        config = replace(config, **overrides)

    # 获取可用的工具(不包括防止巢穴的任
    # 务工具) Lazy导入来避免循环依赖
    from deerflow.tools import get_available_tools

    # 继承父智能体's tool_groups 所以，我们... 子智能体遵守同样的限制
    parent_tool_groups = metadata.get("tool_groups")
    resolved_app_config = runtime_app_config
    if config.model == "inherit" and parent_model is None and resolved_app_config is None:
        resolved_app_config = get_app_config()
    effective_model = resolve_subagent_model_name(config, parent_model, app_config=resolved_app_config)

    # 子智能体不应该启用子智能体工具( 防止递归巢穴
    # )。 普通任务子智能体接收到父当前运行的上传
    # 到下面的快照， 因此当该状态频道出现时， 历史上
    # 传发现是安全的。 没有频道的非标准呼叫者仍然会
    # 失败关闭， 而不是将当前上传错误的分类为历史。
    available_tools_kwargs = {
        "model_name": effective_model,
        "groups": parent_tool_groups,
        "subagent_enabled": False,
        "include_upload_tool": upload_state_available,
    }
    if metadata.get("mcp_plugins") is not None:
        available_tools_kwargs["mcp_plugins"] = metadata["mcp_plugins"]
    if resolved_app_config is not None:
        available_tools_kwargs["app_config"] = resolved_app_config
    # 集合出- loop: 工具组装可能屏蔽 MCP 缓存初始化，
    # 这不能拖住调用事件循环( issue #5172 )。
    if run_extensions is not None:
        available_tools_kwargs["extensions"] = run_extensions
    tools = await run_assembly(get_available_tools, **available_tools_kwargs)

    # 创建执行器
    executor_kwargs = {
        "config": config,
        "tools": tools,
        "parent_model": parent_model,
        "sandbox_state": sandbox_state,
        "thread_data": thread_data,
        "uploaded_files": uploaded_files,
        "thread_id": thread_id,
        "trace_id": trace_id,
        "user_id": user_id,
        "user_role": user_role,
        "oauth_provider": oauth_provider,
        "oauth_id": oauth_id,
        "run_id": run_id,
        "channel_user_id": channel_user_id,
        "is_internal": is_internal,
        "authz_attributes": authz_attributes,
        "deerflow_trace_id": deerflow_trace_id,
        "knowledge_scope": knowledge_scope,
        # RFC #4651 PR3: 将铅提供接受标准交给执行人，
        # 执行人将其附在子智能体任务 HumanMessage
        # 数据(由 InputSanitizationMiddleware)
        # . The 子智能体's SystemMessage
        # 只携带框架自有指针，所以标准文本永远不能获得
        # 系统-渠道对框架指示的权力。
        "acceptance_criteria": acceptance_criteria,
    }
    # 携带被主机抓取的生命周期，包括遗存 None,
    # 而未为缺失上下文或再读会话状态创造出后遗存范围。
    if THREAD_INCARNATION_CONTEXT_KEY in parent_context:
        executor_kwargs["thread_incarnation"] = parent_context[THREAD_INCARNATION_CONTEXT_KEY]
    if context_snapshot is not None:
        executor_kwargs["context_snapshot"] = context_snapshot
    middleware_recorder = None
    parent_journal = parent_context.get("__run_journal")
    if parent_journal is not None:
        # 任务工具运行在母运行的循环上。 只传递一个代理服务器
        # 跨越隔离- 助推边界， 因此中间软件持续性会通过拥
        # 有 RunJournal 及其事件存储的循环来传递。
        middleware_recorder = _ParentLoopMiddlewareRecorderProxy(
            parent_journal,
            asyncio.get_running_loop(),
        )
        executor_kwargs["loop_detection_recorder"] = middleware_recorder
        executor_kwargs["tool_promotion_recorder"] = middleware_recorder
        executor_kwargs["tool_progress_recorder"] = middleware_recorder
    if resolved_app_config is not None:
        executor_kwargs["app_config"] = resolved_app_config
    if run_extensions is not None:
        executor_kwargs["extensions"] = run_extensions
    explicit_capacity = _explicit_execution_capacity.get()
    if explicit_capacity is not None:
        executor_kwargs["execution_capacity"] = explicit_capacity
    executor = SubagentExecutor(**executor_kwargs)

    # 保留提供方工具调用 ID 用于流/消息关联，但使
    # 用服务器生成的执行 ID 用于全过程背景任务控制。
    execution_id = executor.execute_async(prompt, task_id=tool_call_id)

    # 后端的完成任务投票(需要 LLM 进行投票)
    poll_count = 0
    last_status = None
    last_message_count = 0  # 追踪我们已经发送过多少 AI 消息 Polling
    # 超时:执行超时+60s缓冲，每5s检查一次
    max_poll_count = (config.timeout_seconds + 60) // 5

    logger.info(f"[trace={trace_id}] Started background task {tool_call_id} (execution_id={execution_id}, subagent={subagent_type}, timeout={config.timeout_seconds}s, polling_limit={max_poll_count} polls)")

    writer = get_stream_writer()
    try:
        # 发送任务启动消息。 这是一个真实的等待点( 注
        # 册处理器运行于此), 因此它属于被监视区域 :
        # 发射失败必须采用与其他意外退出相同的合作-
        # 取消 + 推迟清理路径， 而不是泄露背景条目。
        await aemit_custom_event(
            {
                "type": "task_started",
                "task_id": tool_call_id,
                "description": description or prompt,
                "model_name": effective_model,
            },
            writer=writer,
        )

        while True:
            result = get_background_task_result(execution_id)

            if result is None:
                logger.error(f"[trace={trace_id}] Task {tool_call_id} execution {execution_id} not found in background tasks")
                await aemit_custom_event(
                    {"type": "task_failed", "task_id": tool_call_id, "error": "Task disappeared from background tasks"},
                    writer=writer,
                )
                cleanup_background_task(execution_id)
                error = f"Task {tool_call_id} disappeared from background tasks"
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="failed",
                    error=error,
                )

            # 调试的日志状态变化
            if result.status != last_status:
                logger.info(f"[trace={trace_id}] Task {tool_call_id} execution {execution_id} status: {result.status.value}")
                last_status = result.status

            # 收藏者会发布累积记录。 重复使用一个即时显
            # 示， 既用于直播进度， 也用于终端事件， 这
            # 样前端可以替换而不是添加其每个任务的总数。
            usage = _summarize_usage(getattr(result, "token_usage_records", None))

            # 请检查dext-dext-text=中的日期值 (帮助) 检查新消息 AI 并发送事件 task_running
            ai_messages = result.ai_messages or []
            current_message_count = len(ai_messages)
            if current_message_count > last_message_count:
                # 发送 task_running 每条新消息的事件
                for i in range(last_message_count, current_message_count):
                    message = ai_messages[i]
                    await aemit_custom_event(
                        {
                            "type": "task_running",
                            "task_id": tool_call_id,
                            "message": message,
                            "message_index": i + 1,  # 显示基于 1 的索引
                            "total_messages": current_message_count,
                            "usage": usage,
                            "model_name": effective_model,
                        },
                        writer=writer,
                    )
                    logger.info(f"[trace={trace_id}] Task {tool_call_id} sent message #{i + 1}/{current_message_count}")
                last_message_count = current_message_count

            # 检查任务是否完成、 失败或超时
            if result.status == SubagentStatus.COMPLETED:
                _report_subagent_usage(runtime, result)
                await aemit_custom_event(
                    {
                        "type": "task_completed",
                        "task_id": tool_call_id,
                        "result": result.result,
                        "usage": usage,
                        "model_name": effective_model,
                    },
                    writer=writer,
                )
                logger.info(f"[trace={trace_id}] Task {tool_call_id} completed after {poll_count} polls")
                cleanup_background_task(execution_id)
                # stop_reason 搭载了护栏盖 token_capped
                # / turn_capped,当跑步提前结束但仍产生最后答
                # 案——活活在 result_brief 如同一清二楚的成功。
                # RFC #4651 PR2: 一次对照收
                # 讫的收据核对报告[rN]的引文，这里——
                # 唯一持有完整(未刷)报告文本的点。None
                # 表示没有收获(receipts_enabled
                # =false:跳过，保留禁用
                # 完全在预部署 PR2。 空列表是真实收成
                # ( 0 印出电话), 并且仍然得到判决。
                receipts = getattr(result, "tool_receipts", None)
                receipt_verdict = verify_receipt_citations(result.result or "", receipts) if receipts is not None else None
                # RFC #4651 PR4:定型验收清单
                # 仅在代表团携带标准时运行。因为文件离开而
                # 卸载沙箱 IO 与引用检查一样被隔离的
                # 失败——一个检查器错误永远不会改变结果，
                # 结果只是在没有核对清单裁决的情况下返回。
                acceptance_verdict = None
                if acceptance_criteria:
                    try:
                        acceptance_verdict = await asyncio.to_thread(
                            check_acceptance_criteria,
                            acceptance_criteria,
                            runtime=runtime,
                            thread_data=thread_data,
                            bash_executions=getattr(result, "bash_executions", None),
                        )
                    except Exception:
                        logger.warning(f"[trace={trace_id}] Acceptance checklist failed for task {tool_call_id}; result flows back unchecked", exc_info=True)
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="completed",
                    result=result.result,
                    stop_reason=result.stop_reason,
                    model_name=effective_model,
                    usage=usage,
                    tool_receipts=receipts,
                    source_messages=getattr(result, "ai_messages", None),
                    receipt_verdict=receipt_verdict,
                    acceptance_verdict=acceptance_verdict,
                    knowledge_sources=getattr(result, "knowledge_sources", None),
                )
            elif result.status == SubagentStatus.FAILED:
                _report_subagent_usage(runtime, result)
                await aemit_custom_event(
                    {
                        "type": "task_failed",
                        "task_id": tool_call_id,
                        "error": result.error,
                        "usage": usage,
                        "model_name": effective_model,
                    },
                    writer=writer,
                )
                logger.error(f"[trace={trace_id}] Task {tool_call_id} failed: {result.error}")
                cleanup_background_task(execution_id)
                # 一次被盖住而无可用输出表面的转盘运行作为失败 +
                # stop_reason = turn_capped;
                # 盖注让主角从"中断子智能体"中分出"预算外".
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="failed",
                    error=result.error,
                    stop_reason=result.stop_reason,
                    model_name=effective_model,
                    usage=usage,
                    tool_receipts=getattr(result, "tool_receipts", None),
                    source_messages=getattr(result, "ai_messages", None),
                )
            elif result.status == SubagentStatus.CANCELLED:
                _report_subagent_usage(runtime, result)
                await aemit_custom_event(
                    {
                        "type": "task_cancelled",
                        "task_id": tool_call_id,
                        "error": result.error,
                        "usage": usage,
                        "model_name": effective_model,
                    },
                    writer=writer,
                )
                logger.info(f"[trace={trace_id}] Task {tool_call_id} cancelled: {result.error}")
                cleanup_background_task(execution_id)
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="cancelled",
                    error=result.error,
                    model_name=effective_model,
                    usage=usage,
                    tool_receipts=getattr(result, "tool_receipts", None),
                    source_messages=getattr(result, "ai_messages", None),
                )
            elif result.status == SubagentStatus.TIMED_OUT:
                _report_subagent_usage(runtime, result)
                await aemit_custom_event(
                    {
                        "type": "task_timed_out",
                        "task_id": tool_call_id,
                        "error": result.error,
                        "usage": usage,
                        "model_name": effective_model,
                    },
                    writer=writer,
                )
                logger.warning(f"[trace={trace_id}] Task {tool_call_id} timed out: {result.error}")
                _supervise_terminal_usage_tail(
                    runtime,
                    execution_id,
                    trace_id,
                    _TERMINAL_USAGE_TAIL_POLLS,
                    result,
                )
                cleanup_background_task(execution_id)
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="timed_out",
                    error=result.error,
                    model_name=effective_model,
                    usage=usage,
                    tool_receipts=getattr(result, "tool_receipts", None),
                    source_messages=getattr(result, "ai_messages", None),
                )

            # 还在跑，下次投票前再走
            await asyncio.sleep(5)
            poll_count += 1

            # 投票超时作为安全网(如果线程池出时无效)
            # 设定执行超时 + 60s 缓冲，在5s的
            # 民意调查间隔中捕获背景任务被卡住的边缘案例
            if poll_count > max_poll_count:
                timeout_minutes = config.timeout_seconds // 60
                logger.error(f"[trace={trace_id}] Task {tool_call_id} polling timed out after {poll_count} polls (should have been caught by thread pool timeout)")
                _report_subagent_usage(runtime, result)
                usage = _summarize_usage(getattr(result, "token_usage_records", None))
                await aemit_custom_event(
                    {
                        "type": "task_timed_out",
                        "task_id": tool_call_id,
                        "usage": usage,
                        "model_name": effective_model,
                    },
                    writer=writer,
                )
                # 任务可能仍在背景中运行。 Signal Cooperation
                # 取消并安排了被推迟的清理，以便在背景线程达到终端状
                # 态后将条目从 _background_tasks中移除。
                request_cancel_background_task(execution_id)
                _schedule_deferred_subagent_cleanup(runtime, execution_id, trace_id, max_poll_count)
                message = f"Task polling timed out after {timeout_minutes} minutes. This may indicate the background task is stuck. Status: {result.status.value}"
                return _task_result_command(
                    tool_call_id=tool_call_id,
                    status="polling_timed_out",
                    error=message,
                    model_name=effective_model,
                    usage=usage,
                    tool_receipts=getattr(result, "tool_receipts", None),
                    source_messages=getattr(result, "ai_messages", None),
                )
    except asyncio.CancelledError:
        # 信号背景子智能体会话以合作方式停止， 然后等待终端
        # 结果， 这样最后的符号使用快照会报告给父公司
        # RunJournal 父母的劳动者继续工作之前
        # get_completion_data() 此处的失败
        # 绝不能取代 CancelledError 已经飞了
        try:
            request_cancel_background_task(execution_id)
        except Exception:
            logger.warning(
                f"[trace={trace_id}] Failed to request cancellation for background task {execution_id} during unwind",
                exc_info=True,
            )
        await _finalize_interrupted_subagent(runtime, execution_id, trace_id, max_poll_count)
        raise
    except Exception:
        # 无法预料的传票器故障( 错误、 状态查看错误、
        # 写入失败，. )。 镜像取消的倒风: 合作停止子
        # 智能体， 报告其最终用途， 并删除注册项 —— 当
        # 它已经到达终端时同步删除， 否则通过延迟清理，
        # 固定在进程拥有的子智能体循环中， 从而将其删除。
        # 幸存 asyncio.run () 在同步
        # 工具路径上撕毁。未打开的风段以一个短的宽限
        # 期(而不是完全执行的超时)为界，绝不允许一
        # 个失败状态访问器或取消请求取代原来的例外。
        try:
            request_cancel_background_task(execution_id)
        except Exception:
            logger.warning(
                f"[trace={trace_id}] Failed to request cancellation for background task {execution_id} during unwind",
                exc_info=True,
            )
        await _finalize_interrupted_subagent(runtime, execution_id, trace_id, max_poll_count, grace_seconds=_UNEXPECTED_EXIT_GRACE_SECONDS)
        current_task = asyncio.current_task()
        if current_task is not None and current_task.cancelling():
            # 取消图节点在宽限期等待中着陆，被共享的倒风所
            # 吸收(它从未产生合同渔获量 CancelledError,
            # 因此推迟清理附件仍然运行)。
            # 以此来纪念它，而不是报告工具失败:节点必
            # 须作为中断跑道而结束，而不是失败工具调用。
            raise asyncio.CancelledError
        raise
    finally:
        if middleware_recorder is not None:
            await middleware_recorder.aclose()
