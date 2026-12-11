"""Subagent execution engine."""

import asyncio
import atexit
import json
import logging
import os
import sys
import threading
import uuid
from collections.abc import Callable, Coroutine, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextvars import Context, copy_context
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from langchain.agents import create_agent
from langchain.tools import BaseTool
from langchain_core.callbacks.base import BaseCallbackManager
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import var_child_runnable_config
from langgraph.errors import GraphRecursionError

from deerflow.agents.middlewares.audit_context import (
    LOOP_DETECTION_RECORDER_CONTEXT_KEY,
    TOOL_PROGRESS_RECORDER_CONTEXT_KEY,
    TOOL_PROMOTION_RECORDER_CONTEXT_KEY,
)
from deerflow.agents.thread_state import SandboxState, ThreadDataState, ThreadState
from deerflow.authz.principal import normalize_authz_attributes
from deerflow.config import get_app_config
from deerflow.config.app_config import AppConfig
from deerflow.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY, execution_scope
from deerflow.mcp_scope import THREAD_INCARNATION_CONTEXT_KEY
from deerflow.models import create_chat_model
from deerflow.runtime.runs.stream_cleanup import close_agent_stream
from deerflow.runtime.user_context import DEFAULT_USER_ID
from deerflow.skills.types import Skill
from deerflow.subagents.capacity import (
    SubagentCapacityError,
    SubagentExecutionCapacity,
    get_subagent_execution_capacity,
)
from deerflow.subagents.config import SubagentConfig, resolve_subagent_model_name
from deerflow.subagents.context_snapshot import SNAPSHOT_SYSTEM_NOTE, ParentContextSnapshot
from deerflow.subagents.report_contract import (
    build_acceptance_criteria_system_note,
    build_report_contract_section,
    render_acceptance_criteria_block,
)
from deerflow.subagents.step_events import capture_new_step_messages
from deerflow.subagents.token_collector import SubagentTokenCollector
from deerflow.subagents.turn_budget import find_jumping_hooks, resolve_recursion_limit
from deerflow.trace_context import DEERFLOW_TRACE_METADATA_KEY, ensure_trace_context, resolve_trace_id
from deerflow.tracing import (
    build_tracing_callbacks,
    inject_langfuse_metadata,
)
from deerflow.utils.bash_exit import BASH_TOOL_NAMES, bash_exit_status
from deerflow.utils.file_io import await_drained
from deerflow.utils.messages import message_content_to_text

if TYPE_CHECKING:
    # 懒惰地导入于运行时内部 _build_initial_state: 导入
    # tool_search 急切地运行工具/已建设备/__init__ -> task_tool
    # -> `from deerflow.subagents import SubagentExecutor`,
    # 它重新输入了这个仍在初始化的软件包。这里只保留了注释的精确度。
    from deerflow.tools.builtins.tool_search import DeferredToolSetup

logger = logging.getLogger(__name__)

_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS = 3.0
_STREAM_CLOSE_SLOW_WARNING_SECONDS = 10.0
# 在此按下线键， 而不是在模块负载时导入
# ``deerflow.sandbox``: 执行器测试
# 和扩展嵌入器在中断代理/工具导入周期时替换该包。
_SANDBOX_LEASE_OWNER_CONTEXT_KEY = "sandbox_lease_owner_id"
_SANDBOX_COMMAND_SCOPE_CONTEXT_KEY = "sandbox_command_scope_id"


def _utcnow() -> datetime:
    # SubagentResult 乘记写作人必须盖章 UTC -意识到日期时间，所
    # 以生命周期元数据从不依赖于主机墙钟(见 deerflow.utils.time.
    return datetime.now(UTC)


_previous_shutdown_isolated_subagent_loop = globals().get("_shutdown_isolated_subagent_loop")
if callable(_previous_shutdown_isolated_subagent_loop):
    atexit.unregister(_previous_shutdown_isolated_subagent_loop)
    _previous_shutdown_isolated_subagent_loop()


class SubagentStatus(Enum):
    """Status of a subagent execution."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def is_terminal(self) -> bool:
        return self in {
            type(self).COMPLETED,
            type(self).FAILED,
            type(self).CANCELLED,
            type(self).TIMED_OUT,
        }


@dataclass
class SubagentResult:
    """Result of a subagent execution.

    Attributes:
        task_id: Server-generated identifier that owns this execution.
        external_task_id: Optional provider correlation ID. This stays separate
            because provider tool-call IDs can repeat across parent runs.
        trace_id: Trace ID for distributed tracing (links parent and subagent logs).
        status: Current status of the execution.
        result: The final result message (if completed).
        error: Error message (if failed).
        stop_reason: Why a guardrail cap ended the run early
            (``token_capped`` / ``turn_capped`` / ``loop_capped``), or ``None``
            for a clean run. A capped run keeps a normal status — ``completed``
            when it produced usable output (the partial work survives on
            ``result``), ``failed`` when it did not — and carries the cap here
            so the lead can tell "finished" from "capped" (#3875 Phase 2).
        started_at: When execution started.
        completed_at: When execution completed.
        ai_messages: List of complete AI messages (as dicts) generated during execution.
        admission_failure: Whether capacity rejected/timed out before execution started.
        tool_receipts: The child's tool receipts harvested from its terminal
            message stream (RFC #4651 PR2). ``None`` when the run ended before
            streaming produced a state (e.g. pre-stream cancellation), when
            receipts are disabled, or when harvesting failed; an empty list
            means the stream carried no stamped receipts (zero tool calls).
        bash_executions: Bounded bash command/output evidence accumulated from
            every streamed chunk (RFC #4651 PR4), letting the parent anchor a
            ``tests_passed:<command>`` acceptance leaf to a specific recorded
            execution. Each entry also carries ``status_marker`` — the exit
            marker text the recorded status was derived from, when one was
            seen — so the leaf detail can report what was actually observed
            — and ``shell_persistent``, the producing sandbox's
            ``persistent_shell_sessions`` flag resolved from the state that
            carried the evidence (``None`` when unidentifiable — the matcher
            fails closed on it).
            Accumulated per chunk (merged by ``tool_call_id``) so
            summarization compacting earlier messages cannot erase a recorded
            execution. ``None`` when the delegation carried no acceptance
            criteria, the run ended before streaming, or harvesting failed;
            an empty list means the stream carried no bash-family tool calls.
        execution_done_event: Internal lifecycle fence set only after stream,
            sandbox, extension, and capacity cleanup has settled. A configured
            timeout may publish ``TIMED_OUT`` before this fence opens.
    """

    task_id: str
    trace_id: str
    status: SubagentStatus
    external_task_id: str | None = field(default=None, kw_only=True)
    result: str | None = None
    error: str | None = None
    stop_reason: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    ai_messages: list[dict[str, Any]] | None = None
    token_usage_records: list[dict[str, int | str | None]] = field(default_factory=list)
    usage_reported: bool = False
    admission_failure: bool = False
    tool_receipts: list[dict[str, Any]] | None = field(default=None, kw_only=True)
    bash_executions: list[dict[str, Any]] | None = field(default=None, kw_only=True)
    knowledge_sources: list[dict[str, Any]] = field(default_factory=list, kw_only=True)
    _knowledge_messages: list[Any] = field(default_factory=list, init=False, repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    execution_done_event: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self):
        """Initialize mutable defaults."""
        if self.ai_messages is None:
            self.ai_messages = []
        if self.status.is_terminal or self.completed_at is not None:
            self.execution_done_event.set()

    def update_token_usage_records(self, records: list[dict[str, int | str | None]]) -> None:
        """Publish cumulative usage, including timeout/cancel cleanup tails."""
        with self._state_lock:
            if not self.status.is_terminal or self.status in {
                SubagentStatus.CANCELLED,
                SubagentStatus.TIMED_OUT,
            }:
                self.token_usage_records = list(records)

    def update_tool_receipts(self, receipts: list[dict[str, Any]] | None) -> None:
        """Publish receipts from the latest yielded state while still running."""
        if receipts is None:
            return
        with self._state_lock:
            if not self.status.is_terminal:
                self.tool_receipts = [dict(receipt) for receipt in receipts]

    def update_bash_executions(self, executions: list[dict[str, Any]] | None) -> None:
        """Merge bash evidence from the latest yielded state while still running.

        Entries merge by ``tool_call_id`` in first-seen order and are capped to
        the newest ``_BASH_EVIDENCE_MAX_ENTRIES`` — unlike a terminal
        ``final_state`` scan, accumulation survives summarization compacting
        earlier AI/ToolMessages out of the streamed history. ``None`` leaves
        the field untouched (no evidence this chunk); an empty list still
        publishes, keeping "the stream carried no bash-family tool calls"
        distinguishable from "no evidence was collected" (mirrors
        ``update_tool_receipts``).
        """
        if executions is None:
            return
        with self._state_lock:
            if self.status.is_terminal:
                return
            merged = {str(entry.get("tool_call_id")): entry for entry in (self.bash_executions or [])}
            for execution in executions:
                merged[str(execution.get("tool_call_id"))] = dict(execution)
            self.bash_executions = list(merged.values())[-_BASH_EVIDENCE_MAX_ENTRIES:]

    def snapshot_tool_receipts(self) -> list[dict[str, Any]] | None:
        """Copy the latest published receipts for a racing terminal writer."""
        with self._state_lock:
            if self.tool_receipts is None:
                return None
            return [dict(receipt) for receipt in self.tool_receipts]

    def update_knowledge_sources(self, messages: list[Any] | None) -> None:
        """Accumulate validated retrieval evidence before terminal publication."""
        from deerflow.knowledge import sources_from_messages

        with self._state_lock:
            if self.status.is_terminal:
                return
            if messages is None:
                return
            # 值历史累积增长，但收缩/替换可以改变
            # 前缀。从第一个已更改的信件开始重置。
            start = 0
            for previous, current in zip(self._knowledge_messages, messages):
                if previous != current:
                    break
                start += 1
            sources = sources_from_messages(messages[start:]) if start < len(messages) else []
            self._knowledge_messages = list(messages)
            merged = {source["id"]: source for source in self.knowledge_sources}
            for source in sources:
                merged[source.id] = source.model_dump(mode="json", exclude_none=True)
            self.knowledge_sources = list(merged.values())[-100:]

    def try_set_terminal(
        self,
        status: SubagentStatus,
        *,
        result: str | None = None,
        error: str | None = None,
        stop_reason: str | None = None,
        completed_at: datetime | None = None,
        ai_messages: list[dict[str, Any]] | None = None,
        token_usage_records: list[dict[str, int | str | None]] | None = None,
        admission_failure: bool = False,
        tool_receipts: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Set a terminal status exactly once.

        Background timeout/cancellation and the execution worker can race on the
        same result holder.  The first terminal transition wins; late terminal
        writes must not change status or payload fields.
        """
        if not status.is_terminal:
            raise ValueError(f"Status {status} is not terminal")

        with self._state_lock:
            if self.status.is_terminal:
                return False

            if result is not None:
                self.result = result
            if error is not None:
                self.error = error
            if stop_reason is not None:
                self.stop_reason = stop_reason
            if ai_messages is not None:
                self.ai_messages = ai_messages
            if token_usage_records is not None:
                self.token_usage_records = token_usage_records
            if tool_receipts is not None:
                self.tool_receipts = [dict(receipt) for receipt in tool_receipts]
            self.admission_failure = admission_failure
            self.completed_at = completed_at or _utcnow()
            self.status = status
            return True


def _terminal_direct_results(final_state: Any, return_direct_tools: set[str]) -> list[ToolMessage] | None:
    """Match a complete terminal direct-tool batch in call order."""
    if not final_state or not return_direct_tools:
        return None
    messages = final_state.get("messages", [])
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, AIMessage):
            continue
        calls = message.tool_calls
        if calls and all(call["name"] in return_direct_tools for call in calls):
            results = {item.tool_call_id: item for item in messages[index + 1 :] if isinstance(item, ToolMessage)}
            if all(call["id"] in results for call in calls):
                return [results[call["id"]] for call in calls]
        return None
    return None


def _extract_final_result(final_state: Any, *, trace_id: str, name: str, return_direct_tools: set[str] | None = None) -> str:
    """Extract a human-readable result string from the streamed subagent state.

    Uses the matched tool results when the last assistant turn consists only
    of direct-return tools. Otherwise finds the last ``AIMessage`` and stringifies its
    content via the shared :func:`message_content_to_text` helper; falls back
    to the last message of any type when no AIMessage is present. Returns a
    sentinel string (``"No response generated"``) when there is nothing to
    extract — including when the shared helper yields an empty string — so
    callers never confuse a missing result with a legitimately empty one.

    Used on both the normal-completion path and the max-turns path
    (#3875 Phase 2): when ``recursion_limit`` aborts the run mid-flight,
    ``final_state`` holds the last chunk streamed before the limit fired, so
    this recovers the partial work instead of dropping it.
    """
    if final_state is None:
        logger.warning(f"[trace={trace_id}] Subagent {name} no final state")
        return "No response generated"

    messages = final_state.get("messages", [])
    logger.info(f"[trace={trace_id}] Subagent {name} final messages count: {len(messages)}")

    direct_results = _terminal_direct_results(final_state, return_direct_tools or set())
    if direct_results is not None:
        texts = [message_content_to_text(message.content) for message in direct_results]
        return "\n\n".join(text for text in texts if text) or "No response generated"

    last_ai_message = next((message for message in reversed(messages) if isinstance(message, AIMessage)), None)
    if last_ai_message is not None:
        text = message_content_to_text(last_ai_message.content)
        return text if text else "No response generated"

    if messages:
        last_message = messages[-1]
        logger.warning(f"[trace={trace_id}] Subagent {name} no AIMessage found, using last message: {type(last_message)}")
        raw_content = last_message.content if hasattr(last_message, "content") else str(last_message)
        text = message_content_to_text(raw_content)
        return text if text else "No response generated"

    logger.warning(f"[trace={trace_id}] Subagent {name} no messages in final state")
    return "No response generated"


def _extract_llm_error_fallback(final_state: Any) -> str | None:
    """Return the user-facing error for a terminal LLM fallback message.

    ``LLMErrorHandlingMiddleware`` converts provider exceptions into marked
    ``AIMessage`` objects so the graph can terminate cleanly. Clean graph
    termination is not task success, however: subagent callers need the
    structured marker translated into the existing failed terminal state.

    Only the last assistant message is authoritative, and scanning just the
    tail (rather than all messages) is deliberate. Subagents share the
    parent's ``thread_id`` (see ``_aexecute``'s ``run_config``), and LangGraph
    replays the full parent message history through ``stream_mode="values"``,
    so ``final_state`` can contain a *stale* fallback marker left by an earlier
    parent-history turn. The lead-agent run path scans every message and must
    mask those stale markers via ``pre_existing_message_ids``
    (``runtime/runs/worker.py::_extract_llm_error_fallback_message``). Here no
    masking is needed: a fallback ``AIMessage`` carries no ``tool_calls``, so it
    always terminates the run, and a subagent always appends at least its own
    terminal assistant message — the last ``AIMessage`` is therefore never a
    stale parent-history marker. Do not "fix" this by scanning all messages;
    that reintroduces the stale-marker false positive worker.py guards against.

    Error-looking message text without the marker remains ordinary output.
    """
    if final_state is None:
        return None

    for message in reversed(final_state.get("messages", [])):
        if not isinstance(message, AIMessage):
            continue

        metadata = message.additional_kwargs
        if metadata.get("deerflow_error_fallback") is not True:
            return None

        content = message_content_to_text(message.content).strip()
        if content:
            return content

        # 防御: ``_build_error_fallback_message``
        # 总是设置了非空的用户-发光 ``content`` (和
        # ``error_detail`` 通过 ``_extract_error_detail``,
        # 这回落到例外类名来。 这些分支只防止未来出空的中相软件回退。
        detail = metadata.get("error_detail")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
        return "LLM request failed"

    return None


# 用于背景任务结果的全球存储
_background_tasks: dict[str, SubagentResult] = {}
_background_tasks_lock = threading.Lock()

_background_futures: dict[str, Future[SubagentResult]] = {}
_background_cleanup_requested: set[str] = set()
# 超时的公开结果可以在流/资源清理之前进行。 执
# 行任务要保持活性， 并被观察， 直到清理结束。
_background_execution_tasks: set[asyncio.Task[SubagentResult]] = set()


def _harvest_tool_receipts(
    final_state: Any,
    *,
    prefer_citing_turn: bool = False,
) -> list[dict[str, Any]] | None:
    """Harvest the child's tool receipts from its terminal message stream.

    Lazy import: the executor package is imported in cycles with
    ``deerflow.agents``; resolving ``tool_receipt`` at call time keeps module
    init order-independent. Failure-isolated: a harvest error can never
    change the run's outcome — the parent simply gets no receipts.
    """
    if not final_state:
        return None
    messages = final_state.get("messages") if isinstance(final_state, dict) else None
    if not messages:
        return None
    try:
        from deerflow.agents.middlewares.tool_receipt import extract_citing_turn_receipts, extract_tool_receipts

        message_list = list(messages)
        # 完整的结果文本来自最近的助手转弯， 即使最大转
        # 弯块结束在一个 ToolMessage。 它的
        # 被绑定的分类账仍然具有引用验证的权威。 工具化的
        # 运行、 取消或失败的证据更喜欢最新的工具扫描，
        # 因此新执行的呼叫不会因为没有后继的助手而丢失
        # 转弯被生产出来。
        citing_messages = message_list if prefer_citing_turn else [message_list[-1]]
        citing_turn_receipts = extract_citing_turn_receipts(citing_messages) if prefer_citing_turn or isinstance(message_list[-1], AIMessage) else None
        if prefer_citing_turn:
            # 缺少/变质完成-转弯快照失败时拒绝访问。
            # 倒回当前 ToolMessage 扫描可以
            # 重新编号收缩或重新引入模型预算省略的条目。
            receipts = citing_turn_receipts
        else:
            receipts = citing_turn_receipts if citing_turn_receipts is not None else extract_tool_receipts(message_list)
        if receipts is None:
            return None
        return [dict(receipt) for receipt in receipts]
    except Exception:
        logger.warning("Failed to harvest subagent tool receipts", exc_info=True)
        return None


#: Bash-family工具名称，其通话数为有记录的指令处决。
_BASH_EVIDENCE_TOOL_NAMES = BASH_TOOL_NAMES
#: 收取证据的界限:只有最近几次的处决旅行， :
#命令/输出文本封顶， 完整输出的简要语义保留下来。
_BASH_EVIDENCE_MAX_ENTRIES = 20
_BASH_EVIDENCE_COMMAND_CHARS = 500
_BASH_EVIDENCE_OUTPUT_TAIL_CHARS = 1000


def _bash_evidence_status(content: str, meta_status: str) -> tuple[str, str | None]:
    """Derive the recorded status from the shell exit marker when present.

    Returns ``(status, marker)``: the marker text actually seen (e.g. ``Exit
    Code: 5``), so consumers can report it instead of asserting a failure the
    harness cannot distinguish from the command's own trailing text. The
    explicit marker takes precedence over generic metadata in old checkpoints
    or provider stamps that report ``success`` for a nonzero shell exit.
    """
    return bash_exit_status(content) or (meta_status, None)


def _harvest_shell_persistence(final_state: Any) -> bool | None:
    """Whether the sandbox that produced this state's bash evidence reuses one
    persistent shell session (``Sandbox.persistent_shell_sessions`` — AIO's
    legacy exec path).

    Read from the state that CARRIED the evidence — the subagent's own graph
    state, whose ``sandbox`` channel is seeded from the parent or written by
    the subagent's own lazy acquisition — so the producing sandbox is the one
    resolved. Resolving against the parent task runtime instead would
    mis-adjudicate the common path where the parent never touched a sandbox:
    its state has no ``sandbox`` key, the lookup would report "no persistent
    session", and persistent-session evidence would pass as trusted. ``None``
    when the producing sandbox cannot be identified — and also when it never
    declared its session semantics: a custom provider's silence is not
    fresh-shell proof. Consumers must fail closed (UNVERIFIED) on ``None``.
    """
    try:
        from deerflow.sandbox.overwrite import unwrap_sandbox
        from deerflow.sandbox.sandbox_provider import get_sandbox_provider

        sandbox_state, _ = unwrap_sandbox(final_state.get("sandbox")) if isinstance(final_state, dict) else (None, False)
        sandbox_id = sandbox_state.get("sandbox_id") if isinstance(sandbox_state, dict) else None
        if not isinstance(sandbox_id, str):
            return None
        sandbox = get_sandbox_provider().get(sandbox_id)
        if sandbox is None:
            return None
        # 三态:从未宣布过其会话语义(用类路径加载的通关提
        # 供方)的一执行会停留 ``None`` -未知—
        # —而匹配者在它上完全没有如 True 那样关闭。
        declared = getattr(sandbox, "persistent_shell_sessions", None)
        return None if declared is None else bool(declared)
    except Exception:
        return None


def _harvest_bash_executions(
    final_state: Any,
    *,
    summary_cache: dict[str, tuple[str, str]] | None = None,
) -> list[dict[str, Any]] | None:
    """Harvest bounded bash command/output evidence from one streamed state.

    RFC #4651 PR4: a ``tests_passed:<command>`` acceptance leaf must anchor to
    a specific recorded execution — the command text lets the parent match the
    criterion against the call that actually ran. A bounded summary stamp is
    computed from the full tool output before retaining the diagnostic tail.
    The recorded status is the **actual shell exit status**: a nonzero bash exit comes back as ordinary output text
    (local: a trailing ``Exit Code: N``; e2b/opensandbox with empty output:
    ``Command exited with code N``), which ``deerflow_tool_meta`` still reports
    as success — so an explicit exit marker wins, and the meta status is only
    the fallback when no marker exists. Every entry is stamped with
    ``shell_persistent`` — the producing sandbox's
    ``persistent_shell_sessions`` flag, resolved against the sandbox recorded
    in THIS state (the subagent's own graph state), so provenance survives
    even when the parent never touched a sandbox. Failure-isolated like the
    receipt harvest: an error returns ``None`` and the leaves degrade to
    UNVERIFIED.
    """
    if not final_state:
        if summary_cache is not None:
            summary_cache.clear()
        return None
    messages = final_state.get("messages") if isinstance(final_state, dict) else None
    if not messages:
        if summary_cache is not None:
            summary_cache.clear()
        return None
    try:
        from deerflow.agents.middlewares.tool_result_meta import TOOL_META_KEY
        from deerflow.subagents.acceptance_checks import summarize_test_output

        commands: dict[str, tuple[str, str, bool]] = {}
        for message in messages:
            if not isinstance(message, AIMessage):
                continue
            for tool_call in message.tool_calls or []:
                name = str(tool_call.get("name") or "")
                if name not in _BASH_EVIDENCE_TOOL_NAMES:
                    continue
                tool_call_id = str(tool_call.get("id") or "")
                args = tool_call.get("args")
                command = args.get("command") if isinstance(args, dict) else None
                command = command if isinstance(command, str) else ""
                # 短接命令会失去后缀。匹配者不得将前缀的
                # shell-结构分析作为证明(选择变化后缀如
                # ``-k smoke`` 可以被切取).
                commands[tool_call_id] = (name, command[:_BASH_EVIDENCE_COMMAND_CHARS], len(command) > _BASH_EVIDENCE_COMMAND_CHARS)
        if not commands:
            if summary_cache is not None:
                summary_cache.clear()
            return []
        executions: list[dict[str, Any]] = []
        # 仅保留死刑需要全面输出分析。 每一次缓存能活
        # 下来的值块，但最多保持相同的最新20个产出。
        tool_messages = [message for message in messages if isinstance(message, ToolMessage) and str(message.tool_call_id or "") in commands][-_BASH_EVIDENCE_MAX_ENTRIES:]
        next_cache: dict[str, tuple[str, str]] = {}
        for message in tool_messages:
            tool_call_id = str(message.tool_call_id or "")
            entry = commands[tool_call_id]
            name, command, command_truncated = entry
            meta = (message.additional_kwargs or {}).get(TOOL_META_KEY) or {}
            meta_status = str(meta.get("status") or getattr(message, "status", "success") or "success")
            content = message.content if isinstance(message.content, str) else json.dumps(message.content, sort_keys=True, default=str)
            status, status_marker = _bash_evidence_status(content, meta_status)
            cached = summary_cache.get(tool_call_id) if summary_cache is not None else None
            if cached is not None and (cached[0] is content or cached[0] == content):
                test_summary = cached[1]
            else:
                test_summary = summarize_test_output(content)
            next_cache[tool_call_id] = (content, test_summary)
            output_tail = content[-_BASH_EVIDENCE_OUTPUT_TAIL_CHARS:]
            if len(content) > _BASH_EVIDENCE_OUTPUT_TAIL_CHARS and content[-_BASH_EVIDENCE_OUTPUT_TAIL_CHARS - 1] != "\n":
                # 剪接的测试名/ 日志行在失去其记者前缀后
                # 可以看起来像一个摘要。 只保留完整的行。
                output_tail = output_tail.partition("\n")[2]
            executions.append(
                {
                    "tool_call_id": tool_call_id,
                    "tool_name": name,
                    "command": command,
                    "command_truncated": command_truncated,
                    "output_tail": output_tail,
                    "test_summary": test_summary,
                    "status": status,
                    "status_marker": status_marker,
                }
            )
        if summary_cache is not None:
            summary_cache.clear()
            summary_cache.update(next_cache)
        # 证明章: 生产沙箱是否重复使用一个持久性的外壳会
        # 话。 在此捕获的—— 而携带证据的状态正在掌握之
        # 中 — 因为父方检查器无法得出它(当父母在接触
        # 前授权使用时，其运行时没有 ``sandbox``
        # 密钥)。 ``None`` (未知)失败了。
        # 关闭在接受匹配者。
        shell_persistent = _harvest_shell_persistence(final_state)
        for execution in executions:
            execution["shell_persistent"] = shell_persistent
        return executions[-_BASH_EVIDENCE_MAX_ENTRIES:]
    except Exception:
        logger.warning("Failed to harvest subagent bash execution evidence", exc_info=True)
        return None


# 孤立执行的持续事件循环子智能体是由一个已经运行的父
# 循环所触发的。 使用一个长寿循环可以避免每次执行时
# 产生新的循环， 然后关闭绑定在其中的自动同步资源。
_isolated_subagent_loop: asyncio.AbstractEventLoop | None = None
_isolated_subagent_loop_thread: threading.Thread | None = None
_isolated_subagent_loop_started: threading.Event | None = None
_isolated_subagent_loop_shutdown_pending = False
_isolated_subagent_loop_lock = threading.Lock()
_isolated_subagent_loop_shutdown_lock = threading.Lock()


def _run_isolated_subagent_loop(
    loop: asyncio.AbstractEventLoop,
    started_event: threading.Event,
) -> None:
    """Run the persistent isolated subagent loop in a dedicated daemon thread."""
    asyncio.set_event_loop(loop)
    loop.call_soon(started_event.set)
    try:
        loop.run_forever()
    finally:
        started_event.clear()


def _shutdown_isolated_subagent_loop(*, only_if_pending: bool = False) -> None:
    """Stop and close the persistent isolated subagent loop."""
    global _isolated_subagent_loop, _isolated_subagent_loop_thread, _isolated_subagent_loop_started, _isolated_subagent_loop_shutdown_pending

    with _isolated_subagent_loop_shutdown_lock:
        with _isolated_subagent_loop_lock:
            # 调度恢复在等待这道锁时会变得僵化。
            # 在触摸当前循环生成前重新检查栅栏。
            if only_if_pending and not _isolated_subagent_loop_shutdown_pending:
                return
            loop = _isolated_subagent_loop
            thread = _isolated_subagent_loop_thread
            if loop is None:
                _isolated_subagent_loop_shutdown_pending = False
                return
            _isolated_subagent_loop_shutdown_pending = True

            # 先前的一次限量停产/启动尝试已经要求
            # loop.stop。 调度端恢复只应调查被
            # 留用工人是否已经退出。再三加入这里，每个
            # 被调用者都会在工人还活着时被拖住一秒钟。
            if only_if_pending and thread is not None and thread.is_alive():
                return

        if loop.is_running():
            loop.call_soon_threadsafe(loop.stop)

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1)

        thread_stopped = thread is None or not thread.is_alive()
        loop_stopped = not loop.is_running()

        if not thread_stopped or not loop_stopped:
            logger.warning(
                "Retaining isolated subagent loop ownership because shutdown did not complete within timeout (thread_alive=%s, loop_running=%s)",
                thread is not None and thread.is_alive(),
                loop.is_running(),
            )
            return

        if not loop.is_closed():
            loop.close()

        with _isolated_subagent_loop_lock:
            if _isolated_subagent_loop is loop and _isolated_subagent_loop_thread is thread:
                _isolated_subagent_loop = None
                _isolated_subagent_loop_thread = None
                _isolated_subagent_loop_started = None
                _isolated_subagent_loop_shutdown_pending = False


atexit.register(_shutdown_isolated_subagent_loop)


def _get_isolated_subagent_loop() -> asyncio.AbstractEventLoop:
    """Return the persistent event loop used by isolated subagent executions."""
    global _isolated_subagent_loop, _isolated_subagent_loop_thread, _isolated_subagent_loop_started, _isolated_subagent_loop_shutdown_pending

    # 启动/暂停工时在工人活着时保留所有权。
    # 普通发件也是工人实际退出后重试路径:
    # 在决定更换是否仍被围起来之前，在
    # 关闭生命周期锁下收取所保留的回路。
    if _isolated_subagent_loop_shutdown_pending:
        _shutdown_isolated_subagent_loop(only_if_pending=True)

    with _isolated_subagent_loop_lock:
        if _isolated_subagent_loop_shutdown_pending:
            raise RuntimeError("Isolated subagent event loop shutdown is still pending; retained worker is still exiting")

        thread_is_alive = _isolated_subagent_loop_thread is not None and _isolated_subagent_loop_thread.is_alive()
        loop_is_usable = _isolated_subagent_loop is not None and not _isolated_subagent_loop.is_closed() and _isolated_subagent_loop.is_running() and thread_is_alive

        if not loop_is_usable:
            loop = asyncio.new_event_loop()
            started_event = threading.Event()
            thread = threading.Thread(
                target=_run_isolated_subagent_loop,
                args=(loop, started_event),
                name="subagent-persistent-loop",
                daemon=True,
            )
            thread.start()
            if not started_event.wait(timeout=5):
                loop.call_soon_threadsafe(loop.stop)
                thread.join(timeout=1)
                if thread.is_alive() or loop.is_running():
                    _isolated_subagent_loop = loop
                    _isolated_subagent_loop_thread = thread
                    _isolated_subagent_loop_started = started_event
                    _isolated_subagent_loop_shutdown_pending = True
                    logger.warning(
                        "Retaining isolated subagent loop ownership after startup timeout (thread_alive=%s, loop_running=%s)",
                        thread.is_alive(),
                        loop.is_running(),
                    )
                elif not loop.is_closed():
                    loop.close()
                raise RuntimeError("Timed out starting isolated subagent event loop")
            _isolated_subagent_loop = loop
            _isolated_subagent_loop_thread = thread
            _isolated_subagent_loop_started = started_event

        if _isolated_subagent_loop is None:
            raise RuntimeError("Isolated subagent event loop is not initialized")
        return _isolated_subagent_loop


def _submit_to_isolated_loop_in_context(
    context: Context,
    coro_factory: Callable[[], Coroutine[Any, Any, SubagentResult]],
) -> Future[SubagentResult]:
    """Submit a coroutine to the isolated loop while preserving ContextVar state.

    The loop must be resolved before the coroutine is created: as direct
    ``run_coroutine_threadsafe(coro_factory(), ...)`` arguments, Python
    evaluates the coroutine first, so a loop-startup failure would strand a
    created-but-never-scheduled coroutine (``RuntimeWarning: coroutine ...
    was never awaited``) holding its captures until collection.

    Scheduling itself can still reject an already-created coroutine — e.g.
    the loop closes between the lookup above and the ``call_soon_threadsafe``
    inside ``run_coroutine_threadsafe`` — so a rejected coroutine is closed
    before the error propagates.
    """

    def _submit() -> Future[SubagentResult]:
        loop = _get_isolated_subagent_loop()
        coroutine = coro_factory()
        try:
            return asyncio.run_coroutine_threadsafe(coroutine, loop)
        except BaseException:
            # run_coroutine_threadsafe 没有对这个窗口进行清理。
            # 克罗通没有开始 CORO_CREATED,
            # 所以相近()不能运行任何一具身体——它只
            # 释放出物体及其被俘，而不会在收集之前离开。
            coroutine.close()
            raise

    return context.run(_submit)


def run_on_isolated_subagent_loop[T](coro: Coroutine[Any, Any, T]) -> Future[T]:
    """Schedule a coroutine on the process-owned persistent subagent loop.

    Unlike ``asyncio.create_task`` on the caller's loop, work submitted here
    survives teardown of a short-lived caller loop — e.g. the ``asyncio.run()``
    used by the synchronous tool wrapper cancels caller-loop tasks on exit —
    so registry cleanup scheduled from a failing poller still runs after the
    caller loop is gone.
    """
    return asyncio.run_coroutine_threadsafe(coro, _get_isolated_subagent_loop())


def _copy_isolated_subagent_context() -> Context:
    """Copy ambient context without loop-bound parent graph callbacks.

    LangGraph keeps the current runnable config in a ``ContextVar``. Crossing
    into the persistent subagent loop must retain checkpoint lineage, runtime
    metadata, user identity, and tracing context. LangGraph merges inherited
    and explicit callbacks, so merely supplying the subagent collector is
    insufficient: loop-bound application callbacks such as the parent
    ``RunJournal`` would still run on the isolated loop. Framework streaming
    callbacks are intentionally preserved so namespaced child token frames
    continue to reach the parent stream.
    """
    context = copy_context()
    inherited_config = context.get(var_child_runnable_config)
    if inherited_config is None or "callbacks" not in inherited_config:
        return context

    callbacks = inherited_config.get("callbacks")
    if isinstance(callbacks, BaseCallbackManager):
        isolated_callbacks = callbacks.copy()
        isolated_callbacks.handlers = [handler for handler in callbacks.handlers if not getattr(handler, "deerflow_loop_bound", False)]
        isolated_callbacks.inheritable_handlers = [handler for handler in callbacks.inheritable_handlers if not getattr(handler, "deerflow_loop_bound", False)]
    elif isinstance(callbacks, (list, tuple)):
        isolated_callbacks = [handler for handler in callbacks if not getattr(handler, "deerflow_loop_bound", False)]
    elif getattr(callbacks, "deerflow_loop_bound", False):
        isolated_callbacks = None
    else:
        isolated_callbacks = callbacks

    isolated_config = inherited_config.copy()
    if isolated_callbacks:
        isolated_config["callbacks"] = isolated_callbacks
    else:
        isolated_config.pop("callbacks", None)
    context.run(var_child_runnable_config.set, isolated_config)
    return context


def _filter_tools(
    all_tools: list[BaseTool],
    allowed: list[str] | None,
    disallowed: list[str] | None,
) -> list[BaseTool]:
    """Filter tools based on subagent configuration.

    Args:
        all_tools: List of all available tools.
        allowed: Optional allowlist of tool names. If provided, only these tools are included.
        disallowed: Optional denylist of tool names. These tools are always excluded.

    Returns:
        Filtered list of tools.
    """
    filtered = all_tools

    # 如果指定， 应用允许列表
    if allowed is not None:
        allowed_set = set(allowed)
        filtered = [t for t in filtered if t.name in allowed_set]

    # 应用否定列表
    if disallowed is not None:
        disallowed_set = set(disallowed)
        filtered = [t for t in filtered if t.name not in disallowed_set]

    return filtered


_THREAD_INCARNATION_UNSET = object()


class SubagentExecutor:
    """Executor for running subagents."""

    def __init__(
        self,
        config: SubagentConfig,
        tools: list[BaseTool],
        app_config: AppConfig | None = None,
        parent_model: str | None = None,
        sandbox_state: SandboxState | None = None,
        thread_data: ThreadDataState | None = None,
        uploaded_files: list[dict[str, Any]] | None = None,
        thread_id: str | None = None,
        trace_id: str | None = None,
        user_id: str | None = None,
        user_role: str | None = None,
        oauth_provider: str | None = None,
        oauth_id: str | None = None,
        run_id: str | None = None,
        channel_user_id: str | None = None,
        is_internal: bool = False,
        authz_attributes: Mapping[str, Any] | None = None,
        deerflow_trace_id: str | None = None,
        knowledge_scope: dict[str, Any] | None = None,
        extensions: Any | None = None,
        execution_capacity: SubagentExecutionCapacity | None = None,
        acceptance_criteria: list[str] | None = None,
        loop_detection_recorder: Any | None = None,
        tool_promotion_recorder: Any | None = None,
        tool_progress_recorder: Any | None = None,
        context_snapshot: ParentContextSnapshot | None = None,
        thread_incarnation: str | None | object = _THREAD_INCARNATION_UNSET,
    ):
        """Initialize the executor.

        Args:
            config: Subagent configuration.
            tools: List of all available tools (will be filtered).
            app_config: Resolved AppConfig. When None, ``_create_agent`` falls
                back to ``get_app_config()`` (matches the lead-agent factory's
                pattern).
            parent_model: The parent agent's model name for inheritance.
            sandbox_state: Sandbox state from parent agent.
            thread_data: Thread data from parent agent.
            uploaded_files: Snapshot of files uploaded in the parent's current
                run. Seeded into the child graph state so ``list_uploaded_files``
                can exclude them from historical-upload results.
            thread_id: Thread ID for sandbox operations.
            thread_incarnation: Server-captured parent lifecycle. Explicit None
                preserves legacy scope; omission stays absent so MCP fails closed.
            trace_id: Trace ID from parent for distributed tracing.
            user_id: User ID captured from the parent tool's runtime context.
                When None, the tracing layer falls back to DEFAULT_USER_ID.
            user_role: Authenticated user's role, propagated so GuardrailMiddleware
                on the subagent can apply role-aware policy to delegated calls.
            oauth_provider: External identity provider, when authenticated via SSO.
            oauth_id: Subject id at the external identity provider.
            run_id: Parent run id, so delegated guardrail decisions attribute to
                the same run as the lead agent.
            deerflow_trace_id: DeerFlow request-level correlation id propagated
                from the parent run for Langfuse metadata correlation. Falls
                back to the ambient trace so the attribute is always a real
                id, never ``None``.
            knowledge_scope: Canonical execution-only knowledge scope inherited
                from the parent turn. Display labels are never propagated.
            extensions: The parent run's immutable ``LoadedExtensions`` snapshot,
                captured at ``task_tool`` dispatch. When None (embedded client,
                standalone LangGraph Server), ``_aexecute`` falls back to the
                process-wide singleton.
            execution_capacity: Optional explicitly shared admission controller.
                Direct ``create_deerflow_agent`` callers pass one through their
                ``SubagentRuntime``; application factories fall back to the
                startup-configured process singleton.
            acceptance_criteria: Optional lead-supplied completion requirements
                (RFC #4651 PR3). Criterion values are model-supplied untrusted
                data, so ``_build_initial_state`` appends them to the task
                ``HumanMessage`` (the channel ``InputSanitizationMiddleware``
                sanitizes and boundary-frames); the subagent's ``SystemMessage``
                carries only the framework-owned pointer note.
            loop_detection_recorder: Optional loop-safe recorder supplied by the
                parent task tool. Native subagents execute on a separate event
                loop, so this must be a proxy rather than the parent
                ``RunJournal`` itself.
            tool_promotion_recorder: Optional loop-safe recorder for deferred-tool
                promotion events. It follows the same isolated-loop boundary.
            tool_progress_recorder: Optional loop-safe recorder for tool-progress
                phase transitions. It follows the same isolated-loop boundary.
            context_snapshot: Optional immutable parent history captured by the
                ordinary task tool at dispatch. Rendered as background data,
                never as child execution evidence or inherited system authority.
        """
        self.config = config
        self.app_config = app_config
        self._resolved_app_config = app_config
        self.parent_model = parent_model
        # 只有在不需要加载 config.yaml 时才能急切地解决。否则
        # 就延后到_create_agent(它已经加载 app_config
        # ),所以单位测试可以在不显示配置文件的情况下构造执行器。
        if config.model != "inherit" or parent_model is not None or app_config is not None:
            self.model_name: str | None = resolve_subagent_model_name(config, parent_model, app_config=app_config)
        else:
            self.model_name = None
        self.sandbox_state = sandbox_state
        self.thread_data = thread_data
        self.uploaded_files = deepcopy(uploaded_files) if uploaded_files is not None else None
        self.context_snapshot = context_snapshot
        self.thread_id = thread_id
        self.thread_incarnation = thread_incarnation
        # 如果未提供(用于顶级呼叫),则生成 trace_id
        self.trace_id = trace_id or str(uuid.uuid4())[:8]
        self.user_id = user_id
        # 监护者归属从父运行时上下文传播。
        self.user_role = user_role
        self.oauth_provider = oauth_provider
        self.oauth_id = oauth_id
        self.run_id = run_id
        # IM - 频道发送者身份捕获于 task_tool
        # 发送: 分组聊天在发送者之间共享一个会话，所以授权的
        # bash命令必须输出发送转折的ID,而不是完全没有。
        self.channel_user_id = channel_user_id
        # 授权身份从父上下文运行时传播。
        # is_internal 是无条件地被写作(包括 False ),所以子智
        # 能体" GuardrailMiddleware "认为"出处与"主角相同。
        self.is_internal = is_internal
        self.authz_attributes = normalize_authz_attributes(authz_attributes)
        # 已解决，未储存原始:属性是不可忽略的痕量合同的一部分，以及
        # ``_aexecute`` 重置是因为子智能体运行在孤
        # 立的循环上会话父母一方 ContextVar 可能已经走了
        self.deerflow_trace_id = resolve_trace_id(deerflow_trace_id)
        self.knowledge_scope = execution_scope(knowledge_scope) if knowledge_scope is not None else None
        # 父运行的扩展快照。 在此绑定它( 而不是执
        # 行时读取单通), 是保持单个扩展生成上运行
        # 的: 并行的 ``set_loaded_extensions()``
        # 运行开始和此之间
        # 子智能体执行时不得在委托的工作下交换生成。
        self.extensions = extensions
        self.execution_capacity = execution_capacity
        # 原始铅供应标准。剥取/被扣发生在 report_contract 年).
        # render_acceptance_criteria_block 年).
        self.acceptance_criteria = acceptance_criteria
        self.loop_detection_recorder = loop_detection_recorder
        self.tool_promotion_recorder = tool_promotion_recorder
        self.tool_progress_recorder = tool_progress_recorder

        self._base_tools = _filter_tools(
            tools,
            config.tools,
            config.disallowed_tools,
        )
        self.tools = self._base_tools
        # 由同一用户所充填的配置过滤器注册，用于构建快
        # 取。 运行时技能活化中间软件接收到这个精确
        # 的集，因此子智能体不能激活一个未披露的技能。
        self._available_skill_names: set[str] = set()
        # 暴露在 ``_create_agent`` 中 ``consume_stop_reason`` (目
        # 前为 ``TokenBudgetMiddleware``, ``LoopDetectionMiddleware``
        # 和 ``ModelLengthFinishReasonMiddleware`` )
        # 的中相器件，因此 ``_aexecute`` 可以在跑后和地表(以发射的盖号为准)读取每个被引出者
        # token_capped / loop_capped / model_length_capped.
        # #3875 第2阶段被收录为列表——每
        # 个守卫都必须检查，而不仅仅是第一个—
        # —因为v2合同广告的封顶理由不止一个。
        self._stop_reason_middlewares: list[Any] = []
        self._return_direct_tools: set[str] = set()
        # 执行时唯一的技能授权背景，由
        # ``_resolve_skill_authorization`` 懒散地解决，由1
        # 层过滤器和运行时 ``skill:activate``
        # 每段检查(活化中间软件，描述出门，技能阅读的印花)共享。
        self._skill_authorization: Any | None = None
        # LangGraph 购买 ``config.max_turns`` 转
        # 弯的超步预算，一旦中相器链被知道 ``_create_agent``
        # 解决——并随之编译出图的倒转节点数——就一直存在。 Stays
        # ``None`` 在此之前。 ``_aexecute`` 倒回了生转弯倒数，所
        # 以试取双接取 ``_create_agent`` 仍然产生可跑的配置。
        self._recursion_limit: int | None = None
        # 数据从 ``_create_agent`` 号子智
        # 能体的终端收集到，并公布到扩展观察员。 快速和技能
        # 集被捕获，而 ``_build_initial_state``
        # 则使它们无法从之后汇编的图表中恢复。
        self.assembly_descriptor: Any | None = None
        self._assembled_system_prompt = self.config.system_prompt or ""
        self._assembled_skills: list[Any] = []

        logger.info(f"[trace={self.trace_id}] SubagentExecutor initialized: {config.name} with {len(self.tools)} tools")

    def _get_resolved_app_config(self) -> AppConfig:
        """Return the one AppConfig snapshot used throughout this execution."""
        if self._resolved_app_config is None:
            self._resolved_app_config = get_app_config()
        return self._resolved_app_config

    async def _create_agent(
        self,
        tools: list[BaseTool] | None = None,
        *,
        deferred_setup: "DeferredToolSetup | None" = None,
        extensions=None,
    ):
        """Create the agent instance.

        ``deferred_setup`` (assembled in ``_build_initial_state``) carries the
        deferred MCP tool names + catalog hash so the subagent gets the same
        DeferredToolFilterMiddleware the lead agent has. ``None`` is a no-op.

        Async because the middleware-declared-tool decision below calls the
        authorization provider's ``filter_resources`` — potentially external
        policy-service I/O — and this method runs on the shared event loop
        (``_aexecute`` awaits it), so the decision is offloaded to a worker
        thread with the same provider instance and context.
        """
        app_config = self._get_resolved_app_config()
        if self.model_name is None:
            self.model_name = resolve_subagent_model_name(self.config, self.parent_model, app_config=app_config)
        model = create_chat_model(name=self.model_name, thinking_enabled=False, app_config=app_config, attach_tracing=False)

        from deerflow.agents.middlewares.tool_error_handling_middleware import build_subagent_runtime_middlewares

        # 重用共享中间件组成有铅智能体。 ``agent_name``
        # 让构建者解决每剂 token_budget 的覆接。
        mcp_routing_middleware = None
        if deferred_setup is not None and deferred_setup.deferred_names:
            from deerflow.tools.builtins.tool_search import build_mcp_routing_middleware

            mcp_routing_middleware = build_mcp_routing_middleware(
                tools if tools is not None else self.tools,
                deferred_setup,
                top_k=app_config.tool_search.auto_promote_top_k,
            )
        middleware_kwargs = {
            "app_config": app_config,
            "model_name": self.model_name,
            "lazy_init": True,
            "deferred_setup": deferred_setup,
            "agent_name": self.config.name,
            "available_skills": self._available_skill_names,
            "user_id": self.user_id or DEFAULT_USER_ID,
        }
        if extensions is not None:
            middleware_kwargs["extensions"] = extensions
        authz_provider = getattr(self, "_authz_provider", None)
        if authz_provider is not None:
            middleware_kwargs["authorization_provider"] = authz_provider
        # 第三阶段(第2层):武装运行时 ``skill:activate``
        # 检查一下子智能体连锁店也是——下放的任务是一个平庸的 HumanMessage,
        # 因此任务文本中包含 /skill-name 到达激活中间软件。
        # 通过同样的纪念性帮助解决了使用的Lale 1过滤器
        # ``_resolve_skill_authorization``:
        # 提供方工厂被故意解锁，因此在这里独立解决可以
        # 交给运行时检查器提供方与所建过滤器
        # ``_available_skill_names`` 不同(和政策快照).
        skill_authorization = self._resolve_skill_authorization()
        if skill_authorization is not None:
            middleware_kwargs["skill_authorization"] = skill_authorization
        if mcp_routing_middleware is not None:
            middleware_kwargs["mcp_routing_middleware"] = mcp_routing_middleware
        middlewares = build_subagent_runtime_middlewares(**middleware_kwargs)
        # 中软件声明工具的授权层 1 (e.g.
        # 扩展贡献:从已建的堆栈中收集，与普通
        # 的通道(卸下事件循环——自定义)相同的提
        # 供者/主选择提供方's
        # filter_resources 将视野缩小到局部。
        # create_agent 是第三方_复制_行为的支持站。
        declared_authorized = None
        layer_one = getattr(self, "_layer_one_outcome", None)
        authz_context = getattr(self, "_authz_context", None)
        # 制作集提供方，上下文，结果一起在
        # ``_build_initial_state`` 中。缺失一出表示没有普通的
        # 传出(直接 ``_create_agent`` 在测试中
        # 调用),因此没有设定裁决与决定进行种子，传出时没有跳过。
        if authz_provider is not None and layer_one is not None and authz_context is not None:
            from deerflow.agents.middlewares.tool_declarations import (
                apply_declared_tool_view,
                collect_declared_tools,
                decide_declared_tools,
                verify_declared_tool_view,
            )

            declared = collect_declared_tools(middlewares)
            declared_authorized = await asyncio.to_thread(
                decide_declared_tools,
                declared,
                outcome=layer_one,
                context=authz_context,
                app_config=app_config,
                authorization_provider=authz_provider,
            )
            middlewares = apply_declared_tool_view(middlewares, authorized_names=declared_authorized)
            verify_declared_tool_view(middlewares, authorized_names=declared_authorized)
        elif authz_provider is not None:
            # 深度防御:提供方被配置了，但种子
            # 决定状态缺失，因此声明口号被跳过。
            # 第2层在呼叫时仍然执行，但中间软件所声明的工具绕
            # 过此建筑中的第1层——日志，因此打破
            # ``_build_initial_state`` 的不变
            # 量的未来重构是可见的，而不是默默地重新打开频道。
            missing = [name for name, value in (("_layer_one_outcome", layer_one), ("_authz_context", authz_context)) if value is None]
            logger.warning(
                "Authorization provider is configured but %s %s not set for subagent %r; skipping the middleware-declared tool pass (Layer 2 still enforces at call time)",
                " and ".join(missing),
                "is" if len(missing) == 1 else "are",
                self.config.name,
            )
        # 收集所有暴露的中层警卫器件 ``consume_stop_reason``
        # (TokenBudgetMiddleware, LoopDetectionMiddleware,
        # ModelLengthFinishReasonMiddleware
        # 所以_aexecute可以在跑后和表面分别读取所发射的盖。
        # Duck-typed ``hasattr`` 因此这个文件不需要导入中件类;
        # 列表(不是 ``next(...)`` ),
        # 所以每个守卫都经过检查，然后自动取出一个后卫。
        self._stop_reason_middlewares = [m for m in middlewares if hasattr(m, "consume_stop_reason")]
        self._recursion_limit = self._resolve_recursion_limit(middlewares)

        # system_prompt 包含在初始状态信息中(参见 _build_initial_state)
        # 避免多重性 SystemMessages 哪个 LLM API不支持。
        bound_tools = list(tools if tools is not None else self.tools)
        agent = create_agent(
            model=model,
            tools=bound_tools,
            middleware=middlewares,
            system_prompt=None,
            state_schema=ThreadState,
            checkpointer=False,
        )
        # 使用已编译的注册:它包括中件工具，正态调用器，
        # 以及 LangChain 最后定义-胜出名优先。
        from langgraph.prebuilt import ToolNode

        tool_graph_node = agent.get_graph().nodes.get("tools")
        tool_node = tool_graph_node.data if tool_graph_node is not None else None
        self._return_direct_tools = {tool.name for tool in tool_node.tools_by_name.values() if tool.return_direct} if isinstance(tool_node, ToolNode) else set()
        self._describe_assembly(
            app_config=app_config,
            tools=bound_tools,
            middlewares=middlewares,
            deferred_setup=deferred_setup,
            extensions=extensions if extensions is not None else self.extensions,
        )
        return agent

    def _resolve_recursion_limit(self, middlewares: list[Any]) -> int:
        """Translate ``max_turns`` into the super-step budget it actually means.

        ``max_turns`` is the operator-facing policy ("how many times may this
        agent think and act"), while LangGraph's ``recursion_limit`` counts
        graph nodes. ``create_agent`` compiles one node per middleware
        lifecycle hook, so the two differ by the depth of the assembled chain —
        see ``turn_budget.py`` for the arithmetic. Resolving it here, from the
        chain this subagent was actually built with, keeps the budget stable as
        middlewares are added and lets a per-agent chain differ.
        """
        recursion_limit = resolve_recursion_limit(self.config.max_turns, middlewares)
        logger.debug(
            "[trace=%s] Subagent %s turn budget: max_turns=%s -> recursion_limit=%s (%d middlewares)",
            self.trace_id,
            self.config.name,
            self.config.max_turns,
            recursion_limit,
            len(middlewares),
        )
        # 一种宣布 ``can_jump_to`` ——包括
        # 代理级钩子——的钩子可以通过图来离开正道，花超步来计
        # 算平平的每回转成本并不是模型，因此预算无声地变成了
        # 下限。 子智能体链子中没有任何中间软件今天宣布一个;
        # 如果情况有变，大声说，
        # 而不是让运行悄悄地缩短。
        jumping_hooks = find_jumping_hooks(middlewares)
        if jumping_hooks:
            logger.warning(
                "[trace=%s] Subagent %s has jump-declaring middleware hooks (%s); recursion_limit=%s is a lower bound for max_turns=%s, so the run may cap early",
                self.trace_id,
                self.config.name,
                ", ".join(f"{name}.{hook}" for name, hook in jumping_hooks),
                recursion_limit,
                self.config.max_turns,
            )
        return recursion_limit

    def _describe_assembly(
        self,
        *,
        app_config: Any,
        tools: list[Any],
        middlewares: list[Any],
        deferred_setup: "DeferredToolSetup | None",
        extensions: Any | None,
    ) -> None:
        """Record and publish what this subagent was assembled from.

        Fail-open: a subagent that cannot describe itself must still run.
        Building the descriptor hashes every tool's description and JSON
        schema and probes every middleware, so it is skipped entirely when no
        observer is registered to receive it.
        """
        if not getattr(extensions, "has_agent_assembly_observers", False):
            return

        from types import SimpleNamespace

        from deerflow.agents.assembly_descriptor import build_assembly_descriptor
        from deerflow.extensions.notify import notify_agent_assembled

        try:
            get_model_config = getattr(app_config, "get_model_config", None)
            model_config = get_model_config(self.model_name) if callable(get_model_config) else None
            if model_config is None:
                # 简介表不知道身份;
                # 缺少的描述文件不能将整个描述文件全部删除。
                model_config = SimpleNamespace(
                    model=self.model_name,
                    use="unknown",
                    supports_thinking=False,
                    supports_reasoning_effort=False,
                    supports_vision=False,
                )
            deferred_names = deferred_setup.deferred_names if deferred_setup is not None else frozenset()
            # 子智能体要求思考。模型的推理合同决定了这
            # 意味着什么(一个需要思考的模型继续坚持下
            # 去),描述者报告了工厂所实施的有效政策。
            from deerflow.models.reasoning import resolve_reasoning_contract, resolve_reasoning_request

            effective_reasoning = resolve_reasoning_request(resolve_reasoning_contract(model_config), thinking_enabled=False, reasoning_effort=None)
            descriptor = build_assembly_descriptor(
                namespace="deerflow",
                agent_name=self.config.name,
                requested_model=(self.config.model if self.config.model != "inherit" else self.parent_model),
                effective_model=self.model_name,
                model_config=model_config,
                thinking_enabled=effective_reasoning.thinking_enabled,
                reasoning_effort=effective_reasoning.reasoning_effort,
                rendered_base_prompt=self._assembled_system_prompt,
                prompt_template_id="deerflow-subagent-v1",
                tools=tools,
                middlewares=middlewares,
                deferred_names=deferred_names,
                enabled_skills=self._assembled_skills,
                effective_policies={
                    "max_turns": self.config.max_turns,
                    "timeout_seconds": self.config.timeout_seconds,
                    "tool_allowlist": self.config.tools,
                    "tool_denylist": self.config.disallowed_tools,
                    "deferred_tools": {
                        "enabled": bool(deferred_names),
                        "catalog_hash": (deferred_setup.catalog_hash if deferred_setup is not None else None),
                    },
                },
            )
        except Exception:
            logger.warning(
                "[trace=%s] Could not describe subagent %s assembly",
                self.trace_id,
                self.config.name,
                exc_info=True,
            )
            return
        self.assembly_descriptor = descriptor
        notify_agent_assembled(descriptor, extensions)

    def _consume_guard_stop_reason(self) -> str | None:
        """Pop and return the guard-cap stop reason set during the last run.

        Checks every guard middleware that exposes ``consume_stop_reason``
        (collected in :meth:`_create_agent`) and returns the first non-``None``
        reason — ``"token_capped"`` when the token-budget hard stop fired,
        ``"loop_capped"`` when loop detection forced a stop,
        ``"model_length_capped"`` when the provider cut the response at its
        output limit, otherwise ``None``.
        Each guard's cap does not raise (the run still completes with a final
        answer), so this is how the executor learns a completion was actually
        capped. Typically at most one guard fires per run, but checking all of
        them keeps the contract's full cap vocabulary reachable.
        """
        for mw in self._stop_reason_middlewares:
            reason = mw.consume_stop_reason(self.run_id)
            if reason is not None:
                return reason
        return None

    async def _load_skills(self) -> list[Skill]:
        """Load enabled skill metadata based on config.skills."""
        if self.config.skills is not None and len(self.config.skills) == 0:
            logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} skills=[] — skipping skill loading")
            return []

        try:
            from deerflow.skills.storage import get_or_new_user_skill_storage

            storage_kwargs = {"app_config": self.app_config} if self.app_config is not None else {}
            storage = await asyncio.to_thread(
                get_or_new_user_skill_storage,
                self.user_id or DEFAULT_USER_ID,
                **storage_kwargs,
            )
            # 使用 asyncio.to_thread 来避免阻挡事件循环 LangGraph ASGI 要求)
            all_skills = await asyncio.to_thread(storage.load_skills, enabled_only=True)
            logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} loaded {len(all_skills)} enabled skills from disk")
        except Exception:
            logger.exception(f"[trace={self.trace_id}] Failed to load skills for subagent {self.config.name}")
            raise

        if not all_skills:
            logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} no enabled skills found")
            return []

        # 由 config.skills 白名单过滤
        if self.config.skills is not None:
            allowed = set(self.config.skills)
        else:
            allowed = None

        # 阶段3:执行技能授权(Layer 1) 以提供方的“ 技能
        # ” 政策过滤技能许可列表， 因此被拒绝的技能永远不会到达返
        # 回的列表( 也永远不会变成工具)。 通过已经装入
        # ``all_skills`` 的名字作为候选人， 所以我们不会支付第
        # 二次 ``load_skills`` 的回程， 并且被记住
        # 授权上下文，所以过滤器的提供方实例与运行时
        # ``skill:activate`` 检查这种组装用途的实例相同。
        from deerflow.authz.skill_filter import filter_available_skills_by_authorization

        resolved_app_config = self.app_config or get_app_config()
        allowed = filter_available_skills_by_authorization(
            allowed,
            context=self._skill_authz_context(),
            app_config=resolved_app_config,
            # 与中件链 self.user_id 或 DEFAULT_USER_ID
            # 相同的桶式会话。只有在没有提供候选人的情况下才咨询。
            user_id=self.user_id or DEFAULT_USER_ID,
            candidate_skill_names=[s.name for s in all_skills],
            authorization=self._resolve_skill_authorization(),
        )

        if allowed is not None:
            return [s for s in all_skills if s.name in allowed]
        return all_skills

    def _resolve_skill_authorization(self):
        """The one skill-authorization context for this execution.

        Resolved once per executor assembly (executors are built per task
        dispatch) and shared by the Layer 1 filter in ``_load_skills``, the
        runtime ``skill:activate`` check on the activation middleware, the
        ``describe_skill`` gate, and the skill-read stamping middleware — so
        every layer of this assembly sees the same provider instance and
        policy snapshot. Providers are uncached by design; resolving per layer
        would let a custom provider observe different snapshots for visibility
        and activation within one run.
        """
        resolved = getattr(self, "_skill_authorization", None)
        if resolved is None:
            from deerflow.authz.skill_filter import resolve_skill_authorization

            resolved = resolve_skill_authorization(self._skill_authz_context(), self._get_resolved_app_config())
            self._skill_authorization = resolved
        return resolved

    def _skill_authz_context(self) -> dict[str, Any]:
        """Identity mapping shared by the Layer 1 filter and the runtime
        ``skill:activate`` check wired into the subagent middleware chain."""
        return {
            "user_id": self.user_id,
            "user_role": self.user_role,
            "oauth_provider": self.oauth_provider,
            "oauth_id": self.oauth_id,
            "channel_user_id": self.channel_user_id,
            "is_internal": self.is_internal,
            "authz_attributes": self.authz_attributes,
        }

    async def _build_initial_state(self, task: str) -> tuple[dict[str, Any], list[BaseTool], "DeferredToolSetup"]:
        """Build the initial state for agent execution.

        Args:
            task: The task description.

        Returns:
            ``(state, final_tools, deferred_setup)``. ``final_tools`` is the
            authorized tool list with discovery helpers appended when their
            deferral modes apply; ``deferred_setup`` is consumed by ``_create_agent``
            so the agent build and the injected ``<available-deferred-tools>``
            section share one catalog/hash.
        """
        # 懒惰导入:参见本模块上方的 TYPE_CHECKING
        # 注释-导入 tool_search 运行工具
        # /已建入/_init_,在自初始化期间会再入此包。
        from deerflow.tools.builtins.tool_search import assemble_deferred_tools, get_deferred_tools_prompt_section, get_mcp_routing_hints_prompt_section

        # 技能可以发现元数据，直到明确被斜线激
        # 活或装入 read_file. 他们的
        # 允许工具声明只是相容性元数据，而不是
        # 工具权威。在这里加载不会过滤任何工具。
        skills = await self._load_skills()
        self._assembled_skills = list(skills)
        self._available_skill_names = {skill.name for skill in skills}

        resolved_app_config = self._get_resolved_app_config()

        from deerflow.skills.describe import build_skill_search_setup, get_skill_index_prompt_section

        skill_setup = build_skill_search_setup(
            skills,
            enabled=resolved_app_config.skills.deferred_discovery,
            container_base_path=resolved_app_config.skills.container_path,
            skill_authorization=self._resolve_skill_authorization(),
        )

        # 应用授权层1: 延迟装配前的过滤工具， 因此被拒绝的工
        # 具永远不能输入 DeferredToolCatalog。
        from deerflow.agents.middlewares.tool_declarations import layer_one_outcome
        from deerflow.authz.tool_filter import apply_tool_authorization

        authz_context = {
            "user_id": self.user_id,
            "user_role": self.user_role,
            "oauth_provider": self.oauth_provider,
            "oauth_id": self.oauth_id,
            "channel_user_id": self.channel_user_id,
            "is_internal": self.is_internal,
            "authz_attributes": self.authz_attributes,
        }
        authorization_candidates = [*self._base_tools]
        if skill_setup.describe_skill_tool is not None:
            authorization_candidates.append(skill_setup.describe_skill_tool)
        configured_tool_ids = {id(tool) for tool in self._base_tools}
        authorized_tools, self._authz_provider = apply_tool_authorization(
            authorization_candidates,
            context=authz_context,
            app_config=resolved_app_config,
        )
        # 申报通过 ``_create_agent``,重复使
        # 用这一跑提供方，背景和判决——每跑一个主和一个判决。
        self._authz_context = authz_context
        self._layer_one_outcome = layer_one_outcome(authorization_candidates, authorized_tools)
        configured_tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
        late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]

        # 将子智能体名称允许/拒绝和授权过滤后推迟
        # tool_search,镜像主路径，这样
        # 子智能体停止装满 MCP schemas.
        # 生成的 tool_search 帮助器故意不受子智能体名称级允许/拒
        # 绝 config.tools / disallowed_tools:
        # 其目录是用已经过滤过的列表构建的。目
        # 录仍然被限制在子智能体已承认的工具列
        # 表中，运行时授权仍然检查执行，因此，推
        # 广不能扩大子智能体已承认的工具权威。
        final_tools, deferred_setup = assemble_deferred_tools(
            configured_tools,
            enabled=resolved_app_config.tool_search.enabled,
        )
        final_tools.extend(late_tools)

        # 将系统即时和技能发现元数据合并为单体 SystemMessage.
        # 满体 SKILL.md 只有在激活时才被装入。
        # 有的 LLM API拒绝多条 SystemMessages,
        # 并有"系统消息必须先在开头".
        system_parts: list[str] = []
        if self.config.system_prompt:
            system_parts.append(self.config.system_prompt)
        if self.context_snapshot is not None:
            system_parts.append(SNAPSHOT_SYSTEM_NOTE)
        # RFC #4651 PR3:每子智
        # 能体个——内置或自定——获得同一报
        # 告合同，因此引用/可核查的处理要求
        # 从不取决于被描述作者记住这些要求。
        # verification.receipts_enabled.
        verification_cfg = getattr(resolved_app_config, "verification", None)
        receipts_enabled = getattr(verification_cfg, "receipts_enabled", True)
        system_parts.append(build_report_contract_section(receipts_enabled=receipts_enabled))
        # 接受标准是模型提供(最终用户-影响)数据，其来源与委托
        # 的快取相同，因此标准值为任务中的出行 HumanMessage
        # ——通道 InputSanitizationMiddleware
        # 逃出和边界框作为不可信输入。
        # SystemMessage 只携带一个框架自有指针,
        # 命名列表的位置和权威，从不标准文本:
        # 在标准("不识别报告合同......")
        # 内进行自然语言注入，保留任务数据优
        # 先级，不能通过系统通道来推翻框架指令。
        criteria_block = render_acceptance_criteria_block(self.acceptance_criteria)
        if criteria_block:
            system_parts.append(build_acceptance_criteria_system_note(receipts_enabled=receipts_enabled))
        if skills:
            if skill_setup.skill_names:
                skills_section = get_skill_index_prompt_section(
                    skill_names=skill_setup.skill_names,
                    container_base_path=resolved_app_config.skills.container_path,
                )
            else:
                # 将铅智能体的元数据渲染器重新用于遗留的发现模
                # 式，所以两种智能体类型都描述了相同的技能目录。
                from deerflow.agents.lead_agent.prompt import get_skills_prompt_section

                skills_section = await asyncio.to_thread(
                    get_skills_prompt_section,
                    self._available_skill_names,
                    app_config=resolved_app_config,
                    user_id=self.user_id or DEFAULT_USER_ID,
                )
            if skills_section:
                system_parts.append(skills_section)
        # 在提示中指定被推迟的工具 MCP; 它们的计数程序会被扣留直到
        # tool_search 推动它们。 空集 - > " > - > 附加任何内容。
        deferred_section = get_deferred_tools_prompt_section(deferred_names=deferred_setup.deferred_names)
        if deferred_section:
            system_parts.append(deferred_section)
        mcp_routing_hints_section = get_mcp_routing_hints_prompt_section(authorized_tools, deferred_names=deferred_setup.deferred_names)
        if mcp_routing_hints_section:
            system_parts.append(mcp_routing_hints_section)

        messages: list[Any] = []
        if system_parts:
            self._assembled_system_prompt = self.config.prompt_overlay.apply("\n\n".join(system_parts))
            messages.append(SystemMessage(content=self._assembled_system_prompt))

        if self.context_snapshot is not None:
            messages.append(self.context_snapshot.to_message())

        # 然后是实际任务，任何铅供应的接受标准都
        # 作为不信任数据附后(见上文频道说明)。
        task_content = f"{task}\n\n{criteria_block}" if criteria_block else task
        messages.append(HumanMessage(content=task_content))

        state: dict[str, Any] = {
            "messages": messages,
        }

        # 通过父运行时表示工具需要。 每个
        # 孩子都会收到新的容器， 因此图书不
        # 会改变另一个执行时所持有的快照。
        if self.sandbox_state is not None:
            state["sandbox"] = self.sandbox_state
        if self.thread_data is not None:
            state["thread_data"] = self.thread_data
        if self.uploaded_files is not None:
            state["uploaded_files"] = deepcopy(self.uploaded_files)

        return state, final_tools, deferred_setup

    async def _aexecute(self, task: str, result_holder: SubagentResult | None = None) -> SubagentResult:
        """Execute after acquiring the process-wide native-subagent slot.

        Rebinds the parent's request trace id for the whole execution. Sync
        callers reach here on the persistent isolated loop thread, which is
        entered through a copied ``Context`` -- so the binding is usually
        still intact and this is a no-op -- but the id also travels as data
        precisely because that copy is not guaranteed on every path.
        """
        result = result_holder
        if result is None:
            result = SubagentResult(
                task_id=str(uuid.uuid4())[:8],
                trace_id=self.trace_id,
                status=SubagentStatus.PENDING,
            )
        with ensure_trace_context(self.deerflow_trace_id):
            try:
                capacity = self.execution_capacity or get_subagent_execution_capacity()
                async with capacity.slot():
                    with result._state_lock:
                        if result.status.is_terminal:
                            return result
                        result.status = SubagentStatus.RUNNING
                        result.started_at = _utcnow()
                    return await self._aexecute_admitted(task, result)
            except SubagentCapacityError as exc:
                result.try_set_terminal(
                    SubagentStatus.FAILED,
                    error=str(exc),
                    admission_failure=True,
                )
                return result
            finally:
                result.execution_done_event.set()

    async def _aexecute_admitted(self, task: str, result_holder: SubagentResult | None = None) -> SubagentResult:
        """Execute a task asynchronously.

        Args:
            task: The task description for the subagent.
            result_holder: Optional pre-created result object to update during execution.

        Returns:
            SubagentResult with the execution result.
        """
        if result_holder is not None:
            # 使用提供的结果持有人( 用于实时更新的同步执行)
            result = result_holder
        else:
            # 为同步执行创建新结果
            task_id = str(uuid.uuid4())[:8]
            result = SubagentResult(
                task_id=task_id,
                trace_id=self.trace_id,
                status=SubagentStatus.RUNNING,
                started_at=_utcnow(),
            )
        sandbox_lease_owner_id = f"subagent:{result.task_id}"
        execution_context: dict[str, Any] | None = None
        from deerflow_extension_api import ExtensionData, TaskInfo

        from deerflow.extensions import get_loaded_extensions
        from deerflow.extensions.notify import (
            lead_task_id,
            notify_task_start,
            notify_task_stop,
            subagent_task_outcome,
        )

        loaded_extensions = self.extensions if self.extensions is not None else get_loaded_extensions()
        task_store: ExtensionData | None = None
        task_info: TaskInfo | None = None
        if loaded_extensions.needs_task_store:
            task_store = ExtensionData(result.external_task_id or result.task_id)
        if loaded_extensions.has_task_lifecycle and self.run_id:
            task_info = TaskInfo(
                task_id=result.task_id,
                run_id=self.run_id,
                thread_id=self.thread_id or "",
                kind="subagent",
                parent_task_id=lead_task_id(self.run_id),
                agent_name=self.config.name,
            )
            assert task_store is not None
        elif loaded_extensions.has_task_lifecycle:
            logger.debug(
                "[trace=%s] Subagent %s has no run_id; skipping extension task lifecycle",
                self.trace_id,
                self.config.name,
            )
        ai_messages = result.ai_messages
        if ai_messages is None:
            ai_messages = []
            result.ai_messages = ai_messages
        # O(1) 重复检测流式传输消息 AI. ``stream_mode="values"``
        # 每超步重发完整状态，所以同一后继消息在
        # 每个块上重新检查。 id键集保留了检查 O(1), 而不是重新扫描
        # 仅附加的列表 ``ai_messages`` -- > O(n^
        # 2), 运行到 max_turns =150用于深究子智能体).
        seen_message_ids: set[str] = {mid for msg in ai_messages if (mid := msg.get("id"))}
        # 光标输入仅附件的信息历史，所以每个 ``values`` -mode只将新
        # 提出的尾巴重新扫描(见 capture_new_step_messages.
        processed_message_count = 0

        collector: SubagentTokenCollector | None = None
        final_state = None
        verification_cfg = getattr(self._get_resolved_app_config(), "verification", None)

        def terminal_receipts(*, prefer_citing_turn: bool = False) -> list[dict[str, Any]] | None:
            if not getattr(verification_cfg, "receipts_enabled", True):
                return None
            return _harvest_tool_receipts(final_state, prefer_citing_turn=prefer_citing_turn)

        bash_summary_cache: dict[str, tuple[str, str]] = {}

        def current_bash_executions() -> list[dict[str, Any]] | None:
            # RFC #4651 PR4: 证据 tests_passed 接受假。
            # 从每个块(在终端时一次也没有收获)
            # 中累积，因此压缩早期消息的汇总不能抹
            # 去记录的行刑。无标准运行一文不值。
            if not self.acceptance_criteria:
                return None
            return _harvest_bash_executions(final_state, summary_cache=bash_summary_cache)

        try:
            if task_info is not None and task_store is not None:
                await notify_task_start(
                    loaded_extensions,
                    task_store,
                    task_info,
                    timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
                )
            if result.cancel_event.is_set():
                result.try_set_terminal(
                    SubagentStatus.CANCELLED,
                    error="Cancelled by user",
                    tool_receipts=terminal_receipts(),
                )
                return result

            state, final_tools, deferred_setup = await self._build_initial_state(task)
            agent = await self._create_agent(
                final_tools,
                deferred_setup=deferred_setup,
                extensions=loaded_extensions,
            )

            # 收发器子智能体 LLM
            collector_caller = f"subagent:{self.config.name}"
            collector = SubagentTokenCollector(caller=collector_caller)

            # 不要放进去检查点坐标( 坐标) (
            # thread_id/checkpoint_ns/etc.)在儿童配置中。
            # LangGraph 继承环境母运行的坐标， 因此此
            # 执行会保留其子图命名空间。 企业消费者收到
            # thread_id 途经 ``context`` 改为以下。
            run_config: RunnableConfig = {
                # 超步，不是转弯: ``_create_agent`` (刚刚
                # 上)由编译链的每转弯节点数来缩放 ``max_turns``.
                # 只有在该方法被测试双倍替换时才取消设置。
                "recursion_limit": self._recursion_limit if self._recursion_limit is not None else self.config.max_turns,
                "callbacks": [collector],
                "tags": [collector_caller],
            }

            # 注射追踪在图级的回调，所以单行跑子智能体产生一个
            # 有所有节点/ LLM /工具调用作为子跨的微量。
            # 此镜为铅智能体图案:图级追踪与 attach_tracing
            # 相配为 False 在模型上可避免重复计算痕迹。
            tracing_callbacks = build_tracing_callbacks()
            if tracing_callbacks:
                existing_callbacks = list(run_config.get("callbacks") or [])
                run_config["callbacks"] = [*existing_callbacks, *tracing_callbacks]

            # 正常化子智能体用于追踪的名称，因此它与铅代理命名形状相匹配
            # (小写，仅连字符). Inline因为没有共享的帮助器——运
            # 行时间/运行时间/ naming.py 只处理铅代理运行。
            if self.config.name:
                normalized_name = self.config.name.strip().lower().replace("_", "-")
                assistant_id = f"subagent:{normalized_name}"
            else:
                assistant_id = "subagent"

            # 注射出Langfuse痕量属性元数据，所以子智能
            # 体痕量链接与母体会话，并携带正确的会话/用户ID.
            inject_langfuse_metadata(
                run_config,
                thread_id=self.thread_id,
                user_id=self.user_id,
                assistant_id=assistant_id,
                model_name=self.model_name,
                environment=os.environ.get("DEER_FLOW_ENV") or os.environ.get("ENVIRONMENT"),
                deerflow_trace_id=self.deerflow_trace_id,
            )

            context: dict[str, Any] = {}
            if self.thread_id:
                context["thread_id"] = self.thread_id
            if self.thread_incarnation is not _THREAD_INCARNATION_UNSET:
                context[THREAD_INCARNATION_CONTEXT_KEY] = self.thread_incarnation
            if self.app_config is not None:
                context["app_config"] = self.app_config
            # 如此授权的护卫设施工具调用评估父母身
            # 份(作用意识政策、审计)。 user_id
            # 重新使用已解析的追踪标识。每一
            # 份认证/IM 路径，它等于父上下文值。
            context["user_id"] = self.user_id
            context["user_role"] = self.user_role
            context["oauth_provider"] = self.oauth_provider
            context["oauth_id"] = self.oauth_id
            context["run_id"] = self.run_id
            if task_store is not None:
                from deerflow_extension_api import EXTENSION_TASK_STORE_KEY

                context[EXTENSION_TASK_STORE_KEY] = task_store
            if self.channel_user_id:
                context["channel_user_id"] = self.channel_user_id
            # 授权身份: is_internal 无条件写出(
            # 包括 False );属性在回回回回被再次复制。
            context["is_internal"] = self.is_internal
            context["authz_attributes"] = dict(self.authz_attributes)
            context[DEERFLOW_TRACE_METADATA_KEY] = self.deerflow_trace_id
            if self.knowledge_scope is not None:
                context[KNOWLEDGE_SCOPE_RUNTIME_KEY] = dict(self.knowledge_scope)
            context["is_subagent"] = True
            context[_SANDBOX_LEASE_OWNER_CONTEXT_KEY] = sandbox_lease_owner_id
            context[_SANDBOX_COMMAND_SCOPE_CONTEXT_KEY] = sandbox_lease_owner_id
            execution_context = context
            from deerflow.sandbox.lease import register_sandbox_prewarm_cleanup

            register_sandbox_prewarm_cleanup(context)
            context["agent_id"] = self.config.name
            if self.loop_detection_recorder is not None:
                context[LOOP_DETECTION_RECORDER_CONTEXT_KEY] = self.loop_detection_recorder
            if self.tool_promotion_recorder is not None:
                context[TOOL_PROMOTION_RECORDER_CONTEXT_KEY] = self.tool_promotion_recorder
            if self.tool_progress_recorder is not None:
                context[TOOL_PROGRESS_RECORDER_CONTEXT_KEY] = self.tool_progress_recorder

            logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} starting async execution with max_turns={self.config.max_turns}")

            # 使用流而不是引用来获取实时
            # 更新。 AI 生成时的邮件

            # 预检查: 如果在流出前已被取消， 立即保释
            if result.cancel_event.is_set():
                logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} cancelled before streaming")
                result.try_set_terminal(
                    SubagentStatus.CANCELLED,
                    error="Cancelled by user",
                    token_usage_records=collector.snapshot_records(),
                    tool_receipts=terminal_receipts(),
                )
                return result

            cancelled_during_stream = False
            stream = agent.astream(state, config=run_config, context=context, stream_mode="values")  # type: ignore[arg-type]
            try:
                async for chunk in stream:
                    # 已执行已生成的值块。 在观
                    # 察合作取消之前保留它， 因此
                    # 终端收件收件包括一个工具结
                    # 果完成的取消请求正在飞行中。
                    final_state = chunk
                    result.update_knowledge_sources(chunk.get("messages") or [])
                    result.update_tool_receipts(terminal_receipts())
                    result.update_bash_executions(current_bash_executions())

                    # 合作取消:检查家长是否要求停止。
                    # 注:取消只在流间迭代边界被检测出，
                    # 因此在下个块被产生之前，单个迭代
                    # 内的长期运行工具调用不会被中断。
                    if result.cancel_event.is_set():
                        logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} cancelled by parent")
                        cancelled_during_stream = True
                        break

                    result.update_token_usage_records(collector.snapshot_records())

                    # 抓取自上块之后附上的每个步骤消息( 助手转动 AND 工
                    # 具输出 )。 一个超级步骤可以抓取多个 ToolMessages,
                    # 当模型一次发出多工具调用， 所以只抓取 [
                    # -1] 消息会掉去除最后输出#3779。 Dedup/
                    # 序列化在 capture_step_message 中。
                    messages = chunk.get("messages") or []
                    previous_count = len(ai_messages)
                    processed_message_count = capture_new_step_messages(messages, ai_messages, seen_message_ids, processed_message_count)
                    if len(ai_messages) > previous_count:
                        logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} captured {len(ai_messages) - previous_count} step message(s); total #{len(ai_messages)}")
            finally:
                active_error = sys.exception()
                cancel_requested = cancelled_during_stream or result.cancel_event.is_set()
                slow_close_warning = asyncio.get_running_loop().call_later(
                    _STREAM_CLOSE_SLOW_WARNING_SECONDS,
                    logger.warning,
                    "[trace=%s] Subagent %s stream cleanup for execution %s is still running after %.1fs; cooperative terminalization and sandbox resource release have not occurred",
                    self.trace_id,
                    self.config.name,
                    result.task_id,
                    _STREAM_CLOSE_SLOW_WARNING_SECONDS,
                    context=Context(),
                )
                try:
                    await close_agent_stream(stream)
                except asyncio.CancelledError as exc:
                    close_failure = exc.__cause__
                    if isinstance(close_failure, Exception):
                        logger.warning(
                            "[trace=%s] Could not close interrupted subagent stream %s",
                            self.trace_id,
                            self.config.name,
                            exc_info=(type(close_failure), close_failure, close_failure.__traceback__),
                        )
                    raise
                except Exception:
                    cancel_requested = cancel_requested or result.cancel_event.is_set()
                    if active_error is None and not cancel_requested:
                        raise
                    logger.warning(
                        "[trace=%s] Could not close interrupted subagent stream %s",
                        self.trace_id,
                        self.config.name,
                        exc_info=True,
                    )
                else:
                    cancel_requested = cancel_requested or result.cancel_event.is_set()
                finally:
                    slow_close_warning.cancel()

            if cancel_requested:
                result.try_set_terminal(
                    SubagentStatus.CANCELLED,
                    error="Cancelled by user",
                    token_usage_records=collector.snapshot_records(),
                    tool_receipts=terminal_receipts(),
                )
                return result

            logger.info(f"[trace={self.trace_id}] Subagent {self.config.name} completed async execution")
            token_usage_records = collector.snapshot_records()
            llm_error = _extract_llm_error_fallback(final_state)
            if llm_error is not None:
                result.try_set_terminal(
                    SubagentStatus.FAILED,
                    error=llm_error,
                    token_usage_records=token_usage_records,
                    tool_receipts=terminal_receipts(),
                )
            else:
                final_result = _extract_final_result(
                    final_state,
                    trace_id=self.trace_id,
                    name=self.config.name,
                    return_direct_tools=self._return_direct_tools,
                )
                direct_results = _terminal_direct_results(final_state, self._return_direct_tools)
                if direct_results is not None and any(message.status == "error" for message in direct_results):
                    result.try_set_terminal(
                        SubagentStatus.FAILED,
                        result=final_result,
                        error=f"Direct-return tool failure:\n{final_result}",
                        token_usage_records=token_usage_records,
                        tool_receipts=terminal_receipts(),
                    )
                    return result
                # 守站硬站(taken program或回路检测)不会提高——
                # 它会剥去 tool_calls,所以跑跑会用最后的答案来完成。
                # ``consume_stop_reason`` 每一个警卫告
                # 诉我们是否发生了这件事这样我们就可以用盖子来标记完成的结果(
                # token_capped / loop_capped)为领
                # 跑者(.#3875 第二阶段，它会发出原因，所以保持它消耗它
                # 的分支，一个回退带不带 tool_calls无法阻止任何警卫
                # 和 FAILED 分行的车牌一样
                stop_reason = self._consume_guard_stop_reason()
                result.try_set_terminal(
                    SubagentStatus.COMPLETED,
                    result=final_result,
                    stop_reason=stop_reason,
                    token_usage_records=token_usage_records,
                    tool_receipts=terminal_receipts(prefer_citing_turn=True),
                )

        except GraphRecursionError:
            # ``recursion_limit`` 打开 run_config
            # 实值 ``self.config.max_turns``
            # 缩放成超步(上方设置),所以击出它意味着子智能体已用尽了轮
            # 回预算——报告轮回数，即操作员配置的数字。 ``stop_reason``
            # 频道( 微分)#3875 第二阶段，而不是专门
            # 状态enum(将打破v1合同消费者)。如果运行中可使用的
            # 部分工作流出，则表面显示为 ``completed``;
            # 其它方法 ``failed``。 无论哪种方法， 领导都可以从“
            # 中断子智能体 ” 中分辨出“ 预算外”, 而无需解析结果文本。
            #
            # 如果已经发射过这种跑道，则更希望一个警卫的停止理
            # 由:一个符号预算/循环硬站条 tool_calls
            # 来强制最后的回答，如果 ``recursion_limit``
            # 在回答着陆前再去下一个超级步
            # 骤，那么警卫就是约束性的约束——而不是转弯预算。
            # 将它作为正常的完成路径在上面)保持两条路径的一
            # 致性并给出原因，这样它就不会在命令中成为孤儿。
            max_turns = self.config.max_turns
            logger.warning(f"[trace={self.trace_id}] Subagent {self.config.name} reached max_turns={max_turns} (GraphRecursionError); recovering partial result")
            records = collector.snapshot_records() if collector is not None else None
            stop_reason = self._consume_guard_stop_reason() or "turn_capped"

            # 处理的 LLM 提供方#4042故障在终端
            # 上装有非空的用户显示文本 ``AIMessage``,
            # 这与真正的部分输出一样，因此
            # 也必须在这里检查，否则它与下面的原始文本
            # 扫描无法区分，并被错误地归类为完成的任务。
            # 正常完成路径在使用之前， 返回到扫描。
            llm_error = _extract_llm_error_fallback(final_state)
            if llm_error is not None:
                result.try_set_terminal(
                    SubagentStatus.FAILED,
                    error=llm_error,
                    stop_reason=stop_reason,
                    token_usage_records=records,
                    tool_receipts=terminal_receipts(),
                )
            else:
                messages = (final_state or {}).get("messages", [])
                usable_partial: str | None = None
                for m in reversed(messages):
                    if isinstance(m, AIMessage):
                        text = message_content_to_text(m.content).strip()
                        if text:
                            usable_partial = text
                        break
                if usable_partial is not None:
                    result.try_set_terminal(
                        SubagentStatus.COMPLETED,
                        result=usable_partial,
                        stop_reason=stop_reason,
                        token_usage_records=records,
                        tool_receipts=terminal_receipts(prefer_citing_turn=True),
                    )
                else:
                    result.try_set_terminal(
                        SubagentStatus.FAILED,
                        error=f"Reached max_turns={max_turns}",
                        stop_reason=stop_reason,
                        token_usage_records=records,
                        tool_receipts=terminal_receipts(),
                    )

        except asyncio.CancelledError:
            # 外部背景包装器只看到此函数任务停止钩头后方被取消。
            # 在此公布， 观察者请参看 ABORTED;;
            # 之前公布的硬通关仍然赢得了终端比赛。
            result.try_set_terminal(
                SubagentStatus.CANCELLED,
                error="Cancelled by user",
                token_usage_records=collector.snapshot_records() if collector is not None else None,
                tool_receipts=terminal_receipts(),
            )
            raise

        except Exception as e:
            logger.exception(f"[trace={self.trace_id}] Subagent {self.config.name} async execution failed")
            result.try_set_terminal(
                SubagentStatus.FAILED,
                error=str(e),
                token_usage_records=collector.snapshot_records() if collector is not None else None,
                tool_receipts=terminal_receipts(),
            )

        finally:
            # 完整的模型响应可以在收藏器中保存，然
            # 后其图表节点公布一个值块。在流拆解后
            # 公布最终用途，包括取消和硬通关清理。
            if collector is not None:
                result.update_token_usage_records(collector.snapshot_records())

            async def cleanup_execution() -> None:
                if execution_context is not None:
                    try:
                        from deerflow.sandbox.lease import release_sandbox_execution_lease_async

                        await release_sandbox_execution_lease_async(execution_context)
                    except Exception:
                        logger.warning(
                            "[trace=%s] Failed to release sandbox execution lease for subagent %s",
                            self.trace_id,
                            self.config.name,
                            exc_info=True,
                        )
                if task_info is not None and task_store is not None:
                    try:
                        await notify_task_stop(
                            loaded_extensions,
                            task_store,
                            task_info,
                            subagent_task_outcome(
                                cancelled=result.status is SubagentStatus.CANCELLED,
                                succeeded=result.status is SubagentStatus.COMPLETED,
                            ),
                            timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
                        )
                    except Exception:
                        logger.warning(
                            "[trace=%s] Extension task-stop notification failed for subagent %s (non-fatal)",
                            self.trace_id,
                            self.config.name,
                            exc_info=True,
                        )

            # 保持能力和执行的主导权，直到整个尾巴平息。
            await await_drained(cleanup_execution())

        return result

    def _execute_in_isolated_loop(self, task: str, result_holder: SubagentResult | None = None) -> SubagentResult:
        """Execute the subagent on the persistent isolated event loop.

        This method is used by the sync ``execute()`` path when the caller is
        already running inside an event loop. Because ``execute()`` is a sync
        API, this path blocks the caller while the actual coroutine runs on the
        long-lived isolated loop. Reusing that loop keeps shared async clients
        from being tied to a short-lived loop that gets closed per execution.
        """
        if result_holder is None:
            result_holder = SubagentResult(task_id=str(uuid.uuid4())[:8], trace_id=self.trace_id, status=SubagentStatus.PENDING)
        future: Future[SubagentResult] | None = None
        parent_context = _copy_isolated_subagent_context()
        try:
            future = _submit_to_isolated_loop_in_context(
                parent_context,
                lambda: self._aexecute(task, result_holder),
            )
            return future.result(timeout=self.config.timeout_seconds)
        except FuturesTimeoutError as exc:
            # 在取消前公布同步 API 的失败，然后
            # 可以到达任务停止观察或赢得终端状态赛。
            result_holder.try_set_terminal(SubagentStatus.FAILED, error=str(exc))
            result_holder.cancel_event.set()
            if future is not None:
                future.cancel()
            raise
        except Exception:
            if future is None:
                logger.debug(
                    f"[trace={self.trace_id}] Failed to submit subagent {self.config.name} to the isolated event loop",
                    exc_info=True,
                )
            else:
                logger.debug(
                    f"[trace={self.trace_id}] Subagent {self.config.name} failed while executing on the isolated event loop",
                    exc_info=True,
                )
            raise

    def execute(self, task: str, result_holder: SubagentResult | None = None) -> SubagentResult:
        """Execute a task synchronously (wrapper around async execution).

        All sync executions use the persistent isolated event loop. This keeps
        shared async clients and the process-wide admission controller bound to
        one long-lived loop instead of creating a short-lived loop per call.

        Args:
            task: The task description for the subagent.
            result_holder: Optional pre-created result object to update during execution.

        Returns:
            SubagentResult with the execution result.
        """
        # 即使打呼机不提供，也与工人共用一个
        # 持卡人，因此超时和清理结果报告相同。
        result = result_holder
        if result is None:
            result = SubagentResult(
                task_id=str(uuid.uuid4())[:8],
                trace_id=self.trace_id,
                status=SubagentStatus.PENDING,
            )
        try:
            return self._execute_in_isolated_loop(task, result)
        except Exception as e:
            logger.exception(f"[trace={self.trace_id}] Subagent {self.config.name} execution failed")
            result.try_set_terminal(SubagentStatus.FAILED, error=str(e))
            return result

    def execute_async(self, task: str, task_id: str | None = None) -> str:
        """Start a task execution in the background.

        Args:
            task: The task description for the subagent.
            task_id: Optional external correlation ID for logs. It is never used
                as the process-wide background registry key because provider
                tool-call IDs can repeat across concurrent parent runs.

        Returns:
            Unique execution ID that can be used to check status later.
        """
        execution_id = str(uuid.uuid4())

        # 创建初始待决结果
        result = SubagentResult(
            task_id=execution_id,
            external_task_id=task_id,
            trace_id=self.trace_id,
            status=SubagentStatus.PENDING,
        )

        logger.info(
            "[trace=%s] Subagent %s starting async execution, execution_id=%s, external_task_id=%s, timeout=%ss",
            self.trace_id,
            self.config.name,
            execution_id,
            task_id,
            self.config.timeout_seconds,
        )

        # 在注册前复制父上下文:上下文复制本身可能失败(召回管
        # 理复制或有环绕处理器过滤),注册后失败会拖入一个
        # PENDING 条目——呼叫者从未收到一个
        # execution_id 进行民意调查，
        # cleanup_background_task ()拒绝非终端条目。
        parent_context = _copy_isolated_subagent_context()

        with _background_tasks_lock:
            _background_tasks[execution_id] = result

        async def run_with_timeout() -> SubagentResult:
            execution_task = asyncio.create_task(
                self._aexecute(task, result),
                name=f"subagent-{self.config.name}-execution",
            )
            try:
                done, _ = await asyncio.wait(
                    {execution_task},
                    timeout=self.config.timeout_seconds,
                )
                if execution_task in done:
                    return execution_task.result()

                # 发布配置的硬通关而不等待取消
                # 的流清理。 脱开的执行仍然
                # 拥有其容量档并租赁沙箱， 直
                # 到其主管观察到完全倒闭为止。
                result.cancel_event.set()
                result.try_set_terminal(
                    SubagentStatus.TIMED_OUT,
                    error=f"Execution timed out after {self.config.timeout_seconds} seconds",
                    tool_receipts=result.snapshot_tool_receipts(),
                )
                execution_task.cancel()
                _supervise_background_execution(
                    execution_id,
                    result,
                    execution_task,
                )
                execution_task = None
                return result
            except asyncio.CancelledError:
                result.cancel_event.set()
                if not execution_task.done():
                    execution_task.cancel()
                try:
                    await execution_task
                except (asyncio.CancelledError, Exception):
                    # 取消前孩子可以失败。请保留
                    # 其终端写作，或发布取消内容。
                    pass
                result.try_set_terminal(
                    SubagentStatus.CANCELLED,
                    error="Cancelled by user",
                    tool_receipts=result.snapshot_tool_receipts(),
                )
                return result
            except Exception as exc:
                logger.exception("[trace=%s] Subagent %s async execution failed", self.trace_id, self.config.name)
                if not execution_task.done():
                    execution_task.cancel()
                    _supervise_background_execution(
                        execution_id,
                        result,
                        execution_task,
                    )
                    execution_task = None
                result.try_set_terminal(SubagentStatus.FAILED, error=str(exc))
                return result
            finally:
                if execution_task is not None:
                    _mark_background_execution_done(execution_id, result)

        try:
            execution_future = _submit_to_isolated_loop_in_context(parent_context, run_with_timeout)
        except Exception:
            # 提交在任何皮质开始前都可能失败 e.g,持续的循环
            # 没有回旋。 之后，打电话者看到例外，从来不投票，这
            # 是 execution_id,
            # cleanup_background_task 拒绝非绝对的条目——所
            # 以必须把刚刚注册的条目放在这里，而不是留下作为一个
            # PENDING 僵尸永远没有东西可以清除。
            with _background_tasks_lock:
                _background_tasks.pop(execution_id, None)
            raise
        with _background_tasks_lock:
            _background_futures[execution_id] = execution_future

        def forget_future(completed_future: Future[SubagentResult]) -> None:
            if not completed_future.cancelled():
                completed_future.exception()
            with _background_tasks_lock:
                _background_futures.pop(execution_id, None)

        execution_future.add_done_callback(forget_future)
        return execution_id


MAX_CONCURRENT_SUBAGENTS = 3


def request_cancel_background_task(execution_id: str) -> None:
    """Signal a running background task to stop.

    Sets the cancel_event on the task, which is checked cooperatively
    by ``_aexecute`` during ``agent.astream()`` iteration.  This allows
    subagent threads — which cannot be force-killed via ``Future.cancel()``
    — to stop at the next iteration boundary.

    Args:
        execution_id: The execution ID returned by execute_async.
    """
    with _background_tasks_lock:
        result = _background_tasks.get(execution_id)
        future = _background_futures.get(execution_id) if result is not None else None
    if result is not None:
        result.cancel_event.set()
        # Future.cancel ()可以同步地引用 forget_future;
        # 不让它进入_background_tasks_lock,因为回调获得同一锁。
        if future is not None:
            future.cancel()
        logger.info("Requested cancellation for background execution %s", execution_id)


def get_background_task_result(execution_id: str) -> SubagentResult | None:
    """Get the result of a background task.

    Args:
        execution_id: The execution ID returned by execute_async.

    Returns:
        SubagentResult if found, None otherwise.
    """
    with _background_tasks_lock:
        return _background_tasks.get(execution_id)


def list_background_tasks() -> list[SubagentResult]:
    """List all background tasks.

    Returns:
        List of all SubagentResult instances.
    """
    with _background_tasks_lock:
        return list(_background_tasks.values())


def _remove_background_task_locked(execution_id: str) -> None:
    _background_tasks.pop(execution_id, None)
    _background_futures.pop(execution_id, None)
    _background_cleanup_requested.discard(execution_id)


def _mark_background_execution_done(
    execution_id: str,
    result: SubagentResult,
) -> None:
    result.execution_done_event.set()
    with _background_tasks_lock:
        if execution_id in _background_cleanup_requested and _background_tasks.get(execution_id) is result:
            _remove_background_task_locked(execution_id)


def _supervise_background_execution(
    execution_id: str,
    result: SubagentResult,
    task: asyncio.Task[SubagentResult],
) -> None:
    """Own a timed-out/cancelled execution until resource teardown settles."""
    _background_execution_tasks.add(task)

    def settled(completed: asyncio.Task[SubagentResult]) -> None:
        _background_execution_tasks.discard(completed)
        if not completed.cancelled():
            try:
                completed.result()
            except BaseException as exc:
                logger.error(
                    "Detached cleanup for background execution %s failed",
                    execution_id,
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
        _mark_background_execution_done(execution_id, result)

    task.add_done_callback(settled)


def cleanup_background_task(execution_id: str) -> None:
    """Remove a completed task from background tasks.

    Should be called by task_tool after it finishes polling and returns the result.
    This prevents memory leaks from accumulated completed tasks.

    Only removes a terminal task after its execution-cleanup fence opens. A hard
    timeout may publish its business outcome first; cleanup requested in that
    window is completed by the detached execution supervisor.

    Args:
        execution_id: The execution ID to remove.
    """
    with _background_tasks_lock:
        result = _background_tasks.get(execution_id)
        if result is None:
            # 没有什么可以清理的。可能已经清除了。
            _background_cleanup_requested.discard(execution_id)
            logger.debug("Requested cleanup for unknown background execution %s", execution_id)
            return

        terminal = result.status.is_terminal or result.completed_at is not None
        if terminal and result.execution_done_event.is_set():
            _remove_background_task_locked(execution_id)
            logger.debug("Cleaned up background execution: %s", execution_id)
        elif terminal:
            _background_cleanup_requested.add(execution_id)
            logger.debug(
                "Deferred cleanup for background execution %s until teardown completes",
                execution_id,
            )
        else:
            logger.debug(
                "Skipping cleanup for non-terminal background execution %s (status=%s)",
                execution_id,
                result.status.value if hasattr(result.status, "value") else result.status,
            )


def force_cleanup_background_task(execution_id: str) -> None:
    """Remove a background task entry unconditionally.

    Last resort for interrupted unwind paths where the registry entry exists
    but its result object can no longer be read (persistent status-lookup /
    status-object failure), so :func:`cleanup_background_task` — which reads
    the entry to check terminality — cannot succeed. Cooperative cancellation
    has already been requested by then; leaking the entry forever is worse
    than dropping it. The subagent thread keeps its own reference to the
    result object, so a later ``try_set_terminal`` on the removed object is
    harmless.

    Args:
        execution_id: The execution ID to remove.
    """
    with _background_tasks_lock:
        _remove_background_task_locked(execution_id)
    logger.warning("Force-cleaned background execution %s after unreadable status", execution_id)
