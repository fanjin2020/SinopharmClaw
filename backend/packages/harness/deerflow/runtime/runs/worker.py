"""Background agent execution.

Runs an agent graph inside an ``asyncio.Task``, publishing events to
a :class:`StreamBridge` as they are produced.

Uses ``graph.astream(stream_mode=[...])`` which gives correct full-state
snapshots for ``values`` mode, proper ``{node: writes}`` for ``updates``,
and ``(chunk, metadata)`` tuples for ``messages`` mode.

Note: ``events`` mode is rejected by the gateway — it requires
``graph.astream_events()`` which cannot simultaneously produce ``values``
snapshots.  The JS open-source LangGraph API server works around this via
internal checkpoint callbacks that are not exposed in the Python public API.
"""

from __future__ import annotations

import asyncio
import copy
import gc
import inspect
import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import Context
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any, Final, Literal, cast

from deerflow_extension_api.agent_runs import AGENT_RUNS_CONTEXT_KEY
from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.errors import GraphRecursionError
from langgraph.types import Command, Overwrite

from deerflow.agents.goal_state import GoalEvaluation, GoalState
from deerflow.agents.interaction_policy import RunInteractionPolicy, resolve_run_interaction_policy
from deerflow.agents.middlewares.input_sanitization_middleware import neutralize_untrusted_tags
from deerflow.config.app_config import AppConfig
from deerflow.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY, BrowserRunPreferences
from deerflow.config.database_config import CheckpointChannelMode
from deerflow.constants import CONVERSATION_READER_CONTEXT_KEY, HR_DATABASE_READER_KEY, TOOL_RESULTS_DIRNAME
from deerflow.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY, execution_scope
from deerflow.mcp_scope import (
    THREAD_INCARNATION_CONTEXT_KEY,
    THREAD_INCARNATION_METADATA_GUARD_KEY,
)
from deerflow.runtime.checkpoint_mode import (
    aensure_checkpoint_mode_compatible,
    inject_checkpoint_mode,
)
from deerflow.runtime.checkpoint_state import (
    CheckpointStateAccessor,
    build_state_mutation_graph,
    graph_reducer_channels,
    graph_state_schema,
    graph_writable_channels,
)
from deerflow.runtime.context_keys import (
    CHECKPOINT_AGENT_NAME_METADATA_KEY,
    CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
    DEFAULT_AGENT_NAME_METADATA_VALUE,
    PROJECT_CONTEXT_KEY,
    checkpoint_agent_binding_metadata,
)
from deerflow.runtime.events.message_identity import attach_message_seq, message_identity
from deerflow.runtime.goal import (
    DEFAULT_MAX_GOAL_CONTINUATIONS,
    DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS,
    GoalEvaluationFormatError,
    GoalWriteConflict,
    _call_checkpointer_method,
    _is_visible_message,
    _message_type,
    attach_goal_evaluation,
    build_goal_outcome,
    build_goal_state,
    compute_no_progress_count,
    create_goal_evaluator_model,
    evaluate_goal_completion,
    goal_thread_lock,
    latest_visible_assistant_message_id,
    latest_visible_assistant_signature,
    make_goal_continuation_message,
    read_thread_goal,
    should_continue_goal,
    visible_conversation_signature,
    write_thread_goal,
)
from deerflow.runtime.goal_progress import observe_goal_operations
from deerflow.runtime.keyed_lock import AsyncKeyedLockTable
from deerflow.runtime.runs.stream_cleanup import close_agent_stream
from deerflow.runtime.serialization import serialize
from deerflow.runtime.stream_bridge import StreamBridge
from deerflow.runtime.stream_modes import normalize_stream_modes, to_langgraph_stream_modes
from deerflow.runtime.user_context import get_current_user, get_effective_user_id, resolve_runtime_user_id
from deerflow.sandbox.lease import SANDBOX_SERVER_OWNED_CONTEXT_KEYS, register_sandbox_prewarm_cleanup
from deerflow.scheduler.runtime import SCHEDULER_CAPABILITY_CONTEXT_KEY, SchedulerRunCapability
from deerflow.trace_context import DEERFLOW_TRACE_METADATA_KEY, ensure_trace_id
from deerflow.tracing import inject_langfuse_metadata
from deerflow.utils.assembly_io import run_assembly
from deerflow.utils.messages import message_to_text
from deerflow.workspace_changes import capture_workspace_snapshot, get_changed_output_paths, record_workspace_changes
from deerflow.workspace_changes.types import WorkspaceSnapshot

from .manager import ConflictError, RunManager, RunRecord, RunStartOutcome
from .naming import resolve_root_run_name
from .schemas import RunStatus, ThreadOperationKind
from .store.base import canonical_run_created_at

logger = logging.getLogger(__name__)
_THREAD_INCARNATION_UNSET = object()
_MISSING_BRIDGE_METHOD = object()


def _declared_bridge_method(bridge: Any, name: str) -> Any | None:
    """Return a real bridge method without triggering dynamic mock attributes."""
    if inspect.getattr_static(bridge, name, _MISSING_BRIDGE_METHOD) is _MISSING_BRIDGE_METHOD:
        return None
    method = getattr(bridge, name, None)
    return method if callable(method) else None


def _log_cancelled_stream_close_failure(
    exc: asyncio.CancelledError,
    *,
    run_id: str,
    abort_requested: bool,
) -> None:
    close_failure = exc.__cause__
    if not isinstance(close_failure, Exception):
        return
    log = logger.warning if abort_requested else logger.debug
    message = "Could not close aborted agent stream for run %s" if abort_requested else "Could not close agent stream for run %s"
    log(
        message,
        run_id,
        exc_info=(type(close_failure), close_failure, close_failure.__traceback__),
    )


_checkpoint_locks = AsyncKeyedLockTable[str]()

# 完成 LangGraph 运行后，可以将回调背景和
# AsyncPregelLoop 实例留在无法到达的参考周期中。 这些
# 实例是可以收集的，但繁忙网关可能会比自动采集器重访这些循环的一
# 代 GC 更快地推动这些循环，从而产生上升后 GC 堆积层。
# 科阿莱斯终端的完整收藏所以循环有无限
# 的寿命而不支付停止世界的收藏每次运行。
_TERMINAL_CYCLE_COLLECTION_INTERVAL_SECONDS = 10.0
_TERMINAL_CYCLE_COLLECTION_INFO_THRESHOLD_SECONDS = 0.1
_terminal_cycle_collection_guard = threading.Lock()
_terminal_cycle_collection_last_at = time.monotonic()
_terminal_cycle_collection_scheduled_loops: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()


def _create_contextless_task(coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
    """Schedule terminal housekeeping without retaining the run's ContextVars."""
    return asyncio.create_task(coro, context=Context())


def _schedule_terminal_cycle_collection() -> None:
    """Coalesce full cyclic-GC passes after completed LangGraph runs."""
    loop = asyncio.get_running_loop()
    with _terminal_cycle_collection_guard:
        if loop in _terminal_cycle_collection_scheduled_loops:
            return
        elapsed = time.monotonic() - _terminal_cycle_collection_last_at
        delay = max(0.0, _TERMINAL_CYCLE_COLLECTION_INTERVAL_SECONDS - elapsed)
        _terminal_cycle_collection_scheduled_loops.add(loop)

    async def _collect() -> None:
        global _terminal_cycle_collection_last_at

        try:
            with _terminal_cycle_collection_guard:
                now = time.monotonic()
                if now - _terminal_cycle_collection_last_at < _TERMINAL_CYCLE_COLLECTION_INTERVAL_SECONDS:
                    return
                _terminal_cycle_collection_last_at = now

            started_at = time.perf_counter()
            # 不要同步运行一个堆积行走从事件-慢跑计时器。
            # CPython的收藏家仍然可以争夺 GIL,所以地
            # 表缓慢地经过下方，而不是声称这可以消除每一个停顿。
            collected = await loop.run_in_executor(None, gc.collect)
            duration = time.perf_counter() - started_at
            if duration >= _TERMINAL_CYCLE_COLLECTION_INFO_THRESHOLD_SECONDS:
                logger.info(
                    "Terminal cyclic GC collected %d object(s) in %.3f seconds",
                    collected,
                    duration,
                )
            else:
                logger.debug(
                    "Terminal cyclic GC collected %d object(s) in %.3f seconds",
                    collected,
                    duration,
                )
        finally:
            with _terminal_cycle_collection_guard:
                _terminal_cycle_collection_scheduled_loops.discard(loop)

    def _start_collection() -> None:
        _create_contextless_task(_collect())

    # 空白上下文使计时器本身无法保留已完成的运行。 循环
    # 拥有 TimerHandle; 编号 WeakSet
    # 永远不要让测试或短寿命的嵌入客户端事件循环存在。
    loop.call_later(delay, _start_collection, context=Context())


def _remove_callback(config: dict[str, Any], handler: Any) -> None:
    callbacks = config.get("callbacks")
    if isinstance(callbacks, list):
        callbacks[:] = [callback for callback in callbacks if callback is not handler]
        return
    remove_handler = getattr(callbacks, "remove_handler", None)
    if callable(remove_handler):
        try:
            remove_handler(handler)
        except Exception:
            logger.debug("could not detach terminal callback", exc_info=True)


def _release_run_scoped_references(
    configs: list[dict[str, Any]],
    runtime_context: dict[str, Any] | None,
    journal: Any | None,
) -> None:
    """Remove worker-owned graph references once durable finalization is done."""
    internal_context_keys = {
        "__run_journal",
        CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
        CONVERSATION_READER_CONTEXT_KEY,
        HR_DATABASE_READER_KEY,
        BROWSER_RUN_PREFERENCES_KEY,
        SCHEDULER_CAPABILITY_CONTEXT_KEY,
        AGENT_RUNS_CONTEXT_KEY,
    }
    try:
        from deerflow.extensions import EXTENSION_SNAPSHOT_CONTEXT_KEY

        internal_context_keys.add(EXTENSION_SNAPSHOT_CONTEXT_KEY)
    except Exception:
        pass
    try:
        from deerflow_extension_api import EXTENSION_TASK_STORE_KEY

        internal_context_keys.add(EXTENSION_TASK_STORE_KEY)
    except Exception:
        pass

    seen_configs: set[int] = set()
    handlers = [journal] if journal is not None else []
    for runnable_config in configs:
        if not isinstance(runnable_config, dict) or id(runnable_config) in seen_configs:
            continue
        seen_configs.add(id(runnable_config))
        configurable = runnable_config.get("configurable")
        if isinstance(configurable, dict):
            configurable.pop("__pregel_runtime", None)
            configurable.pop(CONVERSATION_READER_CONTEXT_KEY, None)
            configurable.pop(HR_DATABASE_READER_KEY, None)
            configurable.pop(BROWSER_RUN_PREFERENCES_KEY, None)
            configurable.pop(SCHEDULER_CAPABILITY_CONTEXT_KEY, None)
            configurable.pop(AGENT_RUNS_CONTEXT_KEY, None)
        context = runnable_config.get("context")
        if isinstance(context, dict):
            for key in internal_context_keys:
                context.pop(key, None)
        for handler in handlers:
            _remove_callback(runnable_config, handler)

    if isinstance(runtime_context, dict):
        for key in internal_context_keys:
            runtime_context.pop(key, None)


def _checkpoint_thread_lock(thread_id: str) -> AbstractAsyncContextManager[None]:
    """Serialize checkpoint mutations for one thread without blocking goal commands."""
    return _checkpoint_locks.hold(thread_id)


_DELIVERY_RECEIPT_RETRY_DELAYS_SECONDS = (0.1, 0.5)
_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS = 3.0


def _project_background_tasks(task_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build the bounded model-state projection without trusting display names."""
    return [
        {
            "task_id": row["id"],
            "task_name": neutralize_untrusted_tags(str(row["task_name"])),
            "status": row["status"],
            "updated_at": row["updated_at"],
        }
        for row in task_rows
    ]


async def _persist_delivery_receipt(
    event_store: Any,
    *,
    thread_id: str,
    run_id: str,
    content: dict[str, Any],
) -> bool:
    """Persist a terminal receipt with short bounded retries.

    The owning worker still knows the real terminal outcome and renews its
    lease while this coroutine runs. Retrying here handles transient event
    store failures without handing a successful run to orphan recovery, which
    cannot reconstruct either the terminal status or the detailed receipt.
    """
    attempts = len(_DELIVERY_RECEIPT_RETRY_DELAYS_SECONDS) + 1
    for attempt in range(attempts):
        try:
            await event_store.put_if_absent(
                thread_id=thread_id,
                run_id=run_id,
                event_type="run.delivery",
                category="outputs",
                content=content,
            )
            return True
        except Exception:
            if attempt == attempts - 1:
                logger.warning(
                    "Failed to persist delivery receipt for run %s after %d attempts; applying terminal delivery semantics without a receipt",
                    run_id,
                    attempts,
                    exc_info=True,
                )
                return False
            delay = _DELIVERY_RECEIPT_RETRY_DELAYS_SECONDS[attempt]
            logger.warning(
                "Failed to persist delivery receipt for run %s (attempt %d/%d); retrying in %.1fs",
                run_id,
                attempt + 1,
                attempts,
                delay,
                exc_info=True,
            )
            await asyncio.sleep(delay)

    return False  # pragma: no cover - loop always returns


_DELIVERY_INCOMPLETE_ERROR = "Artifact delivery incomplete: no produced output artifact was presented"
_DELIVERY_RECEIPT_FAILED_ERROR = "Artifact delivery verification failed: terminal delivery receipt could not be persisted"
_RECURSION_CAPPED_STOP_REASON = "recursion_capped"
_RECURSION_CAPPED_LISTED_OUTPUTS = 5


class RunTimeLimitReached(TimeoutError):
    def __init__(self, seconds: int):
        self.seconds = seconds
        super().__init__(f"The run reached its {seconds}-second time limit.")


@asynccontextmanager
async def _run_time_budget(seconds: int | None):
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            yield
    except TimeoutError as exc:
        if seconds is not None and deadline.expired():
            raise RunTimeLimitReached(seconds) from exc
        raise


def _recursion_capped_message(recursion_limit: object, delivery_content: dict[str, Any] | None, *, locale: str | None = None) -> str:
    """Say a run hit its step budget, listing outputs it created but never presented.

    LangGraph's own text points at a config key and a troubleshooting URL; users
    see it as an unexplained failure and assume the files they waited for are lost.
    """
    has_limit = isinstance(recursion_limit, int) and not isinstance(recursion_limit, bool)
    content = delivery_content or {}
    presented = set(content.get("matched_paths") or [])
    unpresented = [path for path in content.get("produced_paths") or [] if path not in presented]
    if locale == "zh-CN":
        limit = f"（{recursion_limit} 步）" if has_limit else ""
        message = f"已达到最大执行步数{limit}，本轮提前结束。"
        if unpresented:
            listed = "、".join(unpresented[:_RECURSION_CAPPED_LISTED_OUTPUTS])
            message += f"已生成但尚未展示的文件：{listed}。"
        return f"{message}可在「设置 → 运行限制」调整后继续。"
    limit = f" (recursion_limit={recursion_limit})" if has_limit else ""
    message = f"The run stopped at its step limit{limit} before finishing."
    if unpresented:
        listed = ", ".join(unpresented[:_RECURSION_CAPPED_LISTED_OUTPUTS])
        more = len(unpresented) - _RECURSION_CAPPED_LISTED_OUTPUTS
        message += f" Created but not presented: {listed}{f' and {more} more' if more > 0 else ''}."
    return f"{message} Send a message to continue."


def _empty_delivery_content() -> dict[str, Any]:
    return {"presented": 0, "paths": [], "by_tool": {}}


def _presented_path_covers_output(presented_path: str, produced_path: str) -> bool:
    presented_path = presented_path.rstrip("/")
    return bool(presented_path) and (produced_path == presented_path or produced_path.startswith(f"{presented_path}/"))


def _delivery_content_with_outputs(
    content: dict[str, Any],
    produced_paths: list[str],
    *,
    pre_run_snapshot: WorkspaceSnapshot | None = None,
) -> dict[str, Any]:
    """Attach a delivery verdict or explain why a truncated scan skipped it."""
    if not produced_paths:
        if pre_run_snapshot is not None and pre_run_snapshot.truncated:
            return {**content, "verification_skipped": "truncated_pre_run_snapshot"}
        return content

    presented_paths = content.get("by_tool", {}).get("present_files", [])
    matched_paths = [produced_path for produced_path in produced_paths if any(_presented_path_covers_output(presented_path, produced_path) for presented_path in presented_paths)]
    satisfied = bool(matched_paths)
    return {
        **content,
        "verification": {
            "source": "outputs_changed",
            "requirement": "present_files_matches_produced_output",
        },
        "produced_paths": produced_paths,
        "presented_paths": presented_paths,
        "matched_paths": matched_paths,
        "stage": "presented" if satisfied else ("mismatched" if presented_paths else "not_started"),
        "satisfied": satisfied,
    }


def _delivery_error(content: dict[str, Any]) -> str | None:
    """Return the terminal error when no changed output was presented."""
    if not content.get("produced_paths") or content.get("satisfied") is True:
        return None
    return _DELIVERY_INCOMPLETE_ERROR


def _workspace_excluded_dir_names(app_config: AppConfig | None) -> frozenset[str]:
    """Directory names workspace snapshots must skip for this deployment.

    The tool-output budget middleware externalizes oversized tool outputs into
    a storage subdir under outputs (default ``.tool-results``). Those files are
    process feedback referenced from the budget preview via ``read_file``, not
    deliverables: counting them as produced artifacts would fail run delivery
    verification for any run that externalized a tool output without also
    presenting a real artifact. The default name is excluded by the scanner
    itself; a custom ``tool_output.storage_subdir`` (a single-segment name,
    enforced by ``ToolOutputConfig`` so the scanner's dir-name pruning always
    matches) is threaded through the snapshot capture here so before/after
    diffs stay consistent.
    """
    storage_subdir = app_config.tool_output.storage_subdir if app_config is not None else TOOL_RESULTS_DIRNAME
    return frozenset({storage_subdir})


async def _produced_output_paths(
    before: WorkspaceSnapshot | None,
    *,
    thread_id: str,
    user_id: str | None,
    extra_excluded_dir_names: frozenset[str] | None = None,
) -> list[str]:
    """Detect regular output files created or modified by this run."""
    if before is None:
        return []
    try:
        after = await capture_workspace_snapshot(thread_id, user_id=user_id, include_text=False, extra_excluded_dir_names=extra_excluded_dir_names)
        return get_changed_output_paths(before, after)
    except Exception:
        logger.warning("Could not detect produced output artifacts for run thread %s", thread_id, exc_info=True)
        return []


# 保持此流政策与中件写授权集相分离。
_LARGE_FILE_TOOL_NAMES = frozenset({"str_replace", "write_file"})
_LARGE_FILE_TOOL_BATCH_SIZE = 32


@dataclass
class _PartialAssistantResponseAccumulator:
    """Collect root assistant text that was successfully streamed to clients."""

    text_by_id: dict[str, str] = field(default_factory=dict)

    def observe(self, chunk: Any) -> None:
        if not isinstance(chunk, tuple) or len(chunk) != 2:
            return
        message, _metadata = chunk
        if not isinstance(message, (AIMessage, AIMessageChunk)):
            return
        additional_kwargs = getattr(message, "additional_kwargs", None)
        if isinstance(additional_kwargs, Mapping) and additional_kwargs.get("hide_from_ui") is True:
            return
        message_id = getattr(message, "id", None)
        if not isinstance(message_id, str) or not message_id:
            return
        text = message_to_text(message, text_attribute_fallback=True)
        if not text:
            return
        self.text_by_id[message_id] = self.text_by_id.get(message_id, "") + text

    def messages(self) -> list[AIMessage]:
        return [AIMessage(id=message_id, content=text) for message_id, text in self.text_by_id.items() if text.strip()]


@dataclass
class _LargeFileToolChunkBatcher:
    """Batch file-body argument deltas to avoid quadratic browser parsing.

    Normal assistant text and non-file tool calls remain token-streamed. Large
    file arguments still update progressively, but in bounded batches instead
    of forcing the browser to reparse the growing JSON on every model token.
    """

    batch_size: int = _LARGE_FILE_TOOL_BATCH_SIZE
    tool_names: dict[tuple[str, str, str], str] = field(default_factory=dict)
    pending_identity: tuple[str, str, str] | None = None
    pending_message: Any | None = None
    pending_metadata: dict[str, Any] = field(default_factory=dict)
    pending_count: int = 0

    def push(self, chunk: Any) -> list[Any]:
        if not isinstance(chunk, tuple) or len(chunk) != 2:
            return [*self.flush(), chunk]

        message, metadata = chunk
        message_id = getattr(message, "id", None)
        tool_call_chunks = getattr(message, "tool_call_chunks", None)
        if not isinstance(message_id, str) or not message_id or not isinstance(tool_call_chunks, list) or len(tool_call_chunks) != 1:
            return [*self.flush(), chunk]

        tool_chunk = tool_call_chunks[0]
        if not isinstance(tool_chunk, dict):
            return [*self.flush(), chunk]
        index = tool_chunk.get("index")
        tool_call_id = tool_chunk.get("id")
        if isinstance(index, int):
            discriminator = f"index:{index}"
        elif isinstance(tool_call_id, str) and tool_call_id:
            discriminator = f"id:{tool_call_id}"
        else:
            discriminator = "single"
        raw_namespace = None
        if isinstance(metadata, dict):
            raw_namespace = metadata.get("langgraph_checkpoint_ns") or metadata.get("checkpoint_ns")
        namespace = raw_namespace if isinstance(raw_namespace, str) else ""
        identity = (namespace, message_id, discriminator)
        name_fragment = tool_chunk.get("name")
        tool_name = self.tool_names.get(identity, "")
        if tool_name not in _LARGE_FILE_TOOL_NAMES and isinstance(name_fragment, str) and name_fragment:
            tool_name += name_fragment
            if any(candidate.startswith(tool_name) for candidate in _LARGE_FILE_TOOL_NAMES):
                self.tool_names[identity] = tool_name
            else:
                self.tool_names.pop(identity, None)
        # 接击只从累积名称匹配后开始。 分出或不
        # 完整的名称片段会被每圆块切入到此为止。
        if tool_name not in _LARGE_FILE_TOOL_NAMES:
            return [*self.flush(), chunk]

        model_copy = getattr(message, "model_copy", None)
        if not callable(model_copy):
            return [*self.flush(), chunk]
        additional_kwargs = getattr(message, "additional_kwargs", None)
        sanitized_additional_kwargs = additional_kwargs
        if isinstance(additional_kwargs, dict) and ("function_call" in additional_kwargs or "tool_calls" in additional_kwargs):
            sanitized_additional_kwargs = {key: value for key, value in additional_kwargs.items() if key not in {"function_call", "tool_calls"}}
        has_non_tool_payload = bool(getattr(message, "content", None) or sanitized_additional_kwargs or getattr(message, "usage_metadata", None) or getattr(message, "response_metadata", None))
        outputs: list[Any] = []
        if self.pending_identity is not None and self.pending_identity != identity:
            outputs.extend(self.flush())
        if has_non_tool_payload:
            visible_message = model_copy(
                update={
                    "additional_kwargs": sanitized_additional_kwargs,
                    "invalid_tool_calls": [],
                    "tool_call_chunks": [],
                    "tool_calls": [],
                }
            )
            outputs.append((visible_message, metadata))

        tool_only_message = model_copy(
            update={
                "additional_kwargs": {},
                "content": "",
                "invalid_tool_calls": [],
                "response_metadata": {},
                "tool_calls": [],
                "usage_metadata": None,
            }
        )
        self.pending_identity = identity
        self.pending_message = tool_only_message if self.pending_message is None else self.pending_message + tool_only_message
        if isinstance(metadata, dict):
            self.pending_metadata.update(metadata)
        self.pending_count += 1
        if self.pending_count >= self.batch_size:
            outputs.extend(self.flush())
        return outputs

    def flush(self) -> list[Any]:
        if self.pending_message is None:
            return []
        chunk = (self.pending_message, self.pending_metadata)
        self.pending_identity = None
        self.pending_message = None
        self.pending_metadata = {}
        self.pending_count = 0
        return [chunk]

    def finish(self) -> list[Any]:
        """Flush and release identities at a values or end-of-stream boundary.

        A regular batch-size or interleaved-mode flush must retain identities
        because continuation chunks commonly omit the tool name.
        """
        chunks = self.flush()
        self.tool_names.clear()
        return chunks


# 运行时的密钥是工人直接拥有的。 调用者
# ``config['context']`` 中一个同名密钥被丢弃而不是合并:网关
# 条 ``__`` -prefixed密钥是
# build_run_config,但嵌入式的调用者没有这种过滤器，
# ``deerflow_trace_id`` 也没有它要抓住的前缀。
_SERVER_OWNED_RUNTIME_CONTEXT_KEYS: Final[frozenset[str]] = (
    frozenset(
        {
            CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
            DEERFLOW_TRACE_METADATA_KEY,
            CONVERSATION_READER_CONTEXT_KEY,
            HR_DATABASE_READER_KEY,
            BROWSER_RUN_PREFERENCES_KEY,
            SCHEDULER_CAPABILITY_CONTEXT_KEY,
            AGENT_RUNS_CONTEXT_KEY,
            THREAD_INCARNATION_CONTEXT_KEY,
            THREAD_INCARNATION_METADATA_GUARD_KEY,
            "is_subagent",
            "agent_id",
            "__run_loop_detection_recorder",
            "__run_tool_promotion_recorder",
            "__run_tool_progress_recorder",
            # 网关号机在录取时将跑道的项目快照钉在这个键下(Spec
            # §7.1);在 ``config['context']``
            # 中，一个呼叫器提供值绝对不能被合并(§12).
            PROJECT_CONTEXT_KEY,
            KNOWLEDGE_SCOPE_RUNTIME_KEY,
        }
    )
    | SANDBOX_SERVER_OWNED_CONTEXT_KEYS
)


def _build_runtime_context(
    thread_id: str,
    run_id: str,
    caller_context: Any | None,
    app_config: AppConfig | None = None,
    task_store: Any | None = None,
    extensions: Any | None = None,
    conversation_reader: Any | None = None,
    agent_runs: Any | None = None,
    *,
    thread_incarnation: str | None | object = _THREAD_INCARNATION_UNSET,
    scheduler_capability: SchedulerRunCapability | None = None,
    hr_database_reader: Any | None = None,
    browser_preferences: BrowserRunPreferences | None = None,
) -> dict[str, Any]:
    """Build the dict that becomes ``ToolRuntime.context`` for the run.

    Always includes ``thread_id`` and ``run_id``. Additional keys from the caller's
    ``config['context']`` (e.g. ``agent_name`` for the bootstrap flow — issue #2677)
    are merged in but never override ``thread_id``/``run_id`` or the server-owned
    keys in ``_SERVER_OWNED_RUNTIME_CONTEXT_KEYS``. The resolved ``AppConfig`` is
    added by the worker so tools can consume it without ambient global lookups.

    langgraph 1.1+ surfaces this as ``runtime.context`` via the parent runtime stored
    under ``config['configurable']['__pregel_runtime']`` — see
    ``langgraph.pregel.main`` where ``parent_runtime.merge(...)`` is invoked.
    """
    runtime_ctx: dict[str, Any] = {"thread_id": thread_id, "run_id": run_id}
    if thread_incarnation is not _THREAD_INCARNATION_UNSET:
        runtime_ctx[THREAD_INCARNATION_CONTEXT_KEY] = thread_incarnation
    if isinstance(caller_context, dict):
        for key, value in caller_context.items():
            if key in _SERVER_OWNED_RUNTIME_CONTEXT_KEYS:
                continue
            runtime_ctx.setdefault(key, value)
    if app_config is not None:
        runtime_ctx["app_config"] = app_config
    if agent_runs is not None:
        runtime_ctx[AGENT_RUNS_CONTEXT_KEY] = agent_runs
    if conversation_reader is not None:
        runtime_ctx[CONVERSATION_READER_CONTEXT_KEY] = conversation_reader
    if hr_database_reader is not None:
        runtime_ctx[HR_DATABASE_READER_KEY] = hr_database_reader
    if browser_preferences is not None:
        runtime_ctx[BROWSER_RUN_PREFERENCES_KEY] = browser_preferences
    if scheduler_capability is not None:
        runtime_ctx[SCHEDULER_CAPABILITY_CONTEXT_KEY] = scheduler_capability
    if task_store is not None:
        from deerflow_extension_api import EXTENSION_TASK_STORE_KEY

        runtime_ctx[EXTENSION_TASK_STORE_KEY] = task_store
    # 发布运行的扩展快照， 因此在图执行( 任务代表
    # 团) 期间发送的工作会绑定同一代的线索智能体，
    # 而不是重读一个可能已被中跑替换的单通。 在
    # 调用器合并后写出， 当缺席时会跳出， 因为这个
    # 主机内部密钥的调用器提供值永远不会具有权威性。
    from deerflow.extensions import EXTENSION_SNAPSHOT_CONTEXT_KEY

    if extensions is not None:
        runtime_ctx[EXTENSION_SNAPSHOT_CONTEXT_KEY] = extensions
    else:
        runtime_ctx.pop(EXTENSION_SNAPSHOT_CONTEXT_KEY, None)
    return runtime_ctx


def _pin_admission_project_context(config: dict, runtime_context: dict[str, Any]) -> None:
    """Re-inject the admission-pinned project snapshot into the runtime context.

    The Gateway resolves and stamps ``config['context'][PROJECT_CONTEXT_KEY]``
    after stripping client-supplied values at admission (``build_run_config``
    drops ``__``-prefixed context keys; the services pop-set covers both
    sections), so a value surviving to this point is server-authoritative.
    ``_build_runtime_context`` refuses server-owned keys from the caller
    merge, and ``_install_runtime_context`` treats the runtime context as the
    authoritative view — hoisting here is what lets middleware and tools read
    exactly the snapshot admission pinned.
    """
    caller_context = config.get("context")
    if isinstance(caller_context, dict) and PROJECT_CONTEXT_KEY in caller_context:
        runtime_context[PROJECT_CONTEXT_KEY] = caller_context[PROJECT_CONTEXT_KEY]


@dataclass(frozen=True)
class RunContext:
    """Infrastructure dependencies for a single agent run.

    Groups checkpointer, store, and persistence-related singletons so that
    ``run_agent`` (and any future callers) receive one object instead of a
    growing list of keyword arguments.
    """

    checkpointer: Any
    store: Any | None = field(default=None)
    event_store: Any | None = field(default=None)
    run_events_config: Any | None = field(default=None)
    thread_store: Any | None = field(default=None)
    mcp_task_repo: Any | None = field(default=None)
    app_config: AppConfig | None = field(default=None)
    extensions: Any | None = field(default=None)
    checkpoint_channel_mode: CheckpointChannelMode = "full"
    # 三角洲快照在启动时被冻结。 ``None`` 表示"在
    # 这个过程中没有被冻结"(嵌入/测试)并解析了配置默认。
    checkpoint_snapshot_frequency: int | None = None
    # 持久同线录取后调用是活动， 在第一个
    # 检查点读取前。 失败与运行结果隔离。
    on_run_admitted: Any | None = field(default=None)
    on_run_completed: Any | None = field(default=None)
    # 主机将这种能力绑定在一个运行的认证读取器和参考文献上。
    conversation_reader: Any | None = field(default=None)
    agent_runs: Any | None = field(default=None)
    scheduler_capability: SchedulerRunCapability | None = field(default=None)
    # 服务器选择的发生身份。 元数据单是从未激活过目标。
    scheduled_task_runtime: Mapping[str, Any] | None = field(default=None)
    hr_database_reader: Any | None = field(default=None)
    browser_preferences: BrowserRunPreferences | None = field(default=None)


def _install_runtime_context(config: dict, runtime_context: dict[str, Any]) -> None:
    # 可配置参与铅代理选项合并和检查点持
    # 续。阅读能力只属于主机拥有的上下文。
    configurable = config.get("configurable")
    if isinstance(configurable, dict):
        configurable.pop(CONVERSATION_READER_CONTEXT_KEY, None)
        configurable.pop(HR_DATABASE_READER_KEY, None)
        configurable.pop(BROWSER_RUN_PREFERENCES_KEY, None)
        configurable.pop(SCHEDULER_CAPABILITY_CONTEXT_KEY, None)
        configurable.pop(AGENT_RUNS_CONTEXT_KEY, None)
    existing_context = config.get("context")
    if isinstance(existing_context, dict):
        existing_context.setdefault("thread_id", runtime_context["thread_id"])
        existing_context.setdefault("run_id", runtime_context["run_id"])
        # 保持上下文视图的权威。从运行时上下文中，如果存在或删除
        # 其它内容，则嵌入式呼叫器无法在其中保存伪造的生命周期
        # 身份 ``config['context']`` 被拒
        # 绝之后 _build_runtime_context.
        for key in _SERVER_OWNED_RUNTIME_CONTEXT_KEYS:
            if key in runtime_context:
                existing_context[key] = runtime_context[key]
            else:
                existing_context.pop(key, None)
        if "app_config" in runtime_context:
            existing_context["app_config"] = runtime_context["app_config"]
        return

    config["context"] = dict(runtime_context)


def _compute_agent_factory_supports_app_config(agent_factory: Any) -> bool:
    try:
        return "app_config" in inspect.signature(agent_factory).parameters
    except (TypeError, ValueError):
        return False


@lru_cache(maxsize=128)
def _cached_agent_factory_supports_app_config(agent_factory: Any) -> bool:
    return _compute_agent_factory_supports_app_config(agent_factory)


def _agent_factory_supports_app_config(agent_factory: Any) -> bool:
    try:
        return _cached_agent_factory_supports_app_config(agent_factory)
    except TypeError:
        # 一些可调用的情况是无法查取的。要回到直接检查。
        return _compute_agent_factory_supports_app_config(agent_factory)


def _agent_graph(agent_result: Any) -> Any:
    """Unwrap the lead assembly, leaving any other factory result untouched."""
    try:
        from deerflow.agents.lead_agent.agent import unwrap_agent_graph
    except Exception:
        # 定制工厂必须保持工作，
        # 即使进口铅组装类型失败。
        return agent_result
    return unwrap_agent_graph(agent_result)


def _assembled_model_name(agent_result: Any) -> str | None:
    """Return the selected model only for the trusted lead assembly result."""
    try:
        from deerflow.agents.lead_agent.agent import LeadAgentAssembly
    except Exception:
        return None
    if isinstance(agent_result, LeadAgentAssembly):
        return agent_result.effective_model
    return None


class _SubagentEventBuffer:
    """Buffer subagent ``task_*`` step events and flush them in one locked batch (#3779).

    The live SSE bridge already forwards these events for real-time display; this
    additionally writes them so the subtask card's step history survives a reload.

    ``RunEventStore.put`` is documented as a low-frequency path — on Postgres each
    call opens its own transaction and takes a per-thread advisory lock. A deep
    subagent (``general-purpose`` runs up to ``max_turns=150``) emits hundreds of
    ``task_running`` steps on the hot stream loop, so persisting each with
    ``put()`` would serialize against the run's own message-batch writer. This
    accumulates recognized subagent events and writes them with ``put_batch``,
    which acquires the lock once per batch, honoring the store's contract.

    Best-effort: a missing store (run_events not configured) or an unrecognized
    chunk is a no-op, flush failures are logged but never propagate into the
    stream loop, and terminal ``subagent.end`` events flush eagerly so a completed
    subagent's step history is durable promptly rather than only at run end.
    """

    #:Flush)一旦这多起事件被缓冲，被捆绑记忆并
    # 重载后后缀:一出一出深子智能体而无需支付每步锁。
    FLUSH_THRESHOLD = 25

    def __init__(self, event_store: Any | None, thread_id: str, run_id: str) -> None:
        self._event_store = event_store
        self._thread_id = thread_id
        self._run_id = run_id
        self._pending: list[dict[str, Any]] = []

    async def add(self, chunk: Any) -> None:
        """Buffer one custom stream chunk; flush on a terminal event or threshold."""
        if self._event_store is None:
            return
        # 懒惰导入:在模块负载时导入 deerflow.subagents
        # 会触发其包件-init_(executor-智能体- task_tool
        # ),从 deerflow.subagents 和网关启动时会
        # 返回并陷入僵局。推迟到调用时间(在所有模块被装入之后)会打破该周期。
        from deerflow.subagents.step_events import subagent_run_event

        record = subagent_run_event(chunk)
        if record is None:
            return
        self._pending.append({"thread_id": self._thread_id, "run_id": self._run_id, **record})
        if record["event_type"] == "subagent.end" or len(self._pending) >= self.FLUSH_THRESHOLD:
            await self.flush()

    async def flush(self) -> None:
        """Persist buffered events in one ``put_batch`` call; swallow store errors."""
        if self._event_store is None or not self._pending:
            return
        batch = self._pending
        self._pending = []
        write_task = asyncio.create_task(self._event_store.put_batch(batch))
        cancellation: asyncio.CancelledError | None = None
        failure: Exception | None = None
        while True:
            try:
                await asyncio.shield(write_task)
                break
            except asyncio.CancelledError as exc:
                host_task = asyncio.current_task()
                if host_task is None or not host_task.cancelling():
                    # 商店任务本身被取消， 它没有确认耐
                    # 用性， 因此保留批次作为后期冲洗。
                    self._pending = batch + self._pending
                    raise
                if cancellation is None:
                    cancellation = exc
                while host_task.cancelling():
                    host_task.uncancel()
            except Exception as exc:
                failure = exc
                break

        if failure is not None:
            # 重缓存已失败的批次( 之前的任何事件排队), 因
            # 此一个瞬态存储错误不会默默地跳出子智能体步骤事件。
            self._pending = batch + self._pending
            logger.warning(
                "Run %s: failed to persist %d subagent step event(s)",
                self._run_id,
                len(batch),
                exc_info=(type(failure), failure, failure.__traceback__),
            )
        if cancellation is not None:
            raise cancellation


def _bind_trace_id(config: dict[str, Any], runtime_ctx: dict[str, Any]) -> str:
    """Record the current request trace id on the runtime context and metadata.

    The ContextVar is the only source. A ``deerflow_trace_id`` the caller sent
    in ``config["metadata"]`` is overwritten rather than read: honouring it
    would let the persisted run disagree with the ``X-Trace-Id`` and the log
    lines the same request already produced, which is the correlation the id
    exists to provide in the first place.

    The two destinations serve different purposes. ``runtime_ctx`` is the
    carrier across boundaries the ContextVar does not cross -- subagent
    delegation, the memory update running on a Timer/executor thread -- while
    ``config["metadata"]`` is persisted with the checkpoint and is what makes a
    finished run traceable after the fact.
    """
    trace_id = ensure_trace_id()
    runtime_ctx[DEERFLOW_TRACE_METADATA_KEY] = trace_id
    incoming_metadata = config.get("metadata")
    # 取而代之的是变异通过: 这种映
    # 射可以和呼叫者的请求机构共享。
    merged_metadata = dict(incoming_metadata) if isinstance(incoming_metadata, dict) else {}
    merged_metadata[DEERFLOW_TRACE_METADATA_KEY] = trace_id
    config["metadata"] = merged_metadata
    return trace_id


def _defer_finalization_interrupt(
    deferred: BaseException | None,
    interrupt: BaseException,
) -> BaseException:
    """Preserve the first interrupt while allowing terminal awaits to finish."""
    if isinstance(interrupt, asyncio.CancelledError):
        task = asyncio.current_task()
        if task is not None:
            while task.cancelling():
                task.uncancel()
    return deferred if deferred is not None else interrupt


async def _await_task_stop_after_host_cancellation(
    task: asyncio.Task[None],
    deferred: BaseException | None,
) -> BaseException | None:
    """Wait for one task-stop fan-out despite repeated host cancellation."""
    while True:
        try:
            await asyncio.shield(task)
            return deferred
        except asyncio.CancelledError as exc:
            host = asyncio.current_task()
            if host is None or not host.cancelling():
                # 粉丝出局任务本身被取消，而不是主机。
                raise
            deferred = _defer_finalization_interrupt(deferred, exc)


async def _drain_run_finalization(task: asyncio.Task[None], *, on_host_cancel: Callable[[], None] | None = None) -> None:
    """Retain ownership through repeated cancellation, including failed cleanup.

    The registered worker stays alive until its finalizer settles, keeping it
    visible to shutdown. There is deliberately no timeout: abandoning an owned
    write would let resource teardown race it. Backends must bound their own I/O.
    """
    deferred: BaseException | None = None
    while True:
        try:
            await asyncio.shield(task)
            break
        except asyncio.CancelledError as exc:
            host = asyncio.current_task()
            if host is None or not host.cancelling():
                if deferred is not None:
                    raise deferred from exc
                raise
            deferred = _defer_finalization_interrupt(deferred, exc)
            if on_host_cancel is not None:
                on_host_cancel()
        except BaseException as exc:
            if deferred is not None:
                raise deferred from exc
            raise
    if deferred is not None:
        raise deferred


async def run_agent(
    bridge: StreamBridge,
    run_manager: RunManager,
    record: RunRecord,
    *,
    ctx: RunContext,
    agent_factory: Any,
    graph_input: dict[str, Any] | Command | None,
    config: dict,
    thread_incarnation: str | None | object = _THREAD_INCARNATION_UNSET,
    stream_modes: list[str] | None = None,
    stream_subgraphs: bool = False,
    interrupt_before: list[str] | Literal["*"] | None = None,
    interrupt_after: list[str] | Literal["*"] | None = None,
    knowledge_scope: dict[str, Any] | None = None,
) -> None:
    """Execute an agent in the background, publishing events to *bridge*."""

    # 由 RunContext 提供的非包装基础设施依赖性。
    checkpointer = ctx.checkpointer
    store = ctx.store
    event_store = ctx.event_store
    run_events_config = ctx.run_events_config
    thread_store = ctx.thread_store
    terminal_status_kwargs = {"persist": False} if event_store is not None else {}
    # 分阶段终端状态只有在收到和写完之后才承诺;
    # 保持持续有效持久行的租约续约
    record.terminal_commit_pending = event_store is not None

    run_id = record.run_id
    thread_id = record.thread_id

    from deerflow_extension_api import ExtensionData, TaskInfo

    from deerflow.extensions import get_loaded_extensions
    from deerflow.extensions.notify import (
        lead_task_id,
        lead_task_outcome,
        notify_task_start,
        notify_task_stop,
    )

    extensions = ctx.extensions if ctx.extensions is not None else get_loaded_extensions()
    task_store: ExtensionData | None = None
    task_info: TaskInfo | None = None
    deferred_finalization_interrupt: BaseException | None = None
    pre_run_checkpoint_id: str | None = None
    pre_run_workspace_snapshot: WorkspaceSnapshot | None = None
    workspace_changes_user_id: str | None = None
    workspace_excluded_dir_names: frozenset[str] | None = None
    # 失败时拒绝访问直到一个预运行的抓取完成:在
    # 抓取之前或抓取期间提交的取消文件不会留下回
    # 滚点，并将其作为“the 会话没有预跑检查点
    # " 将删除一个活字会话's 检查点取消回滚
    snapshot_capture_failed = True
    llm_error_fallback_message: str | None = None
    checkpoint_rollback_completed = False
    # 信件 ID 检查 * 之前， * 此运行开始。 流循环使用此
    # 设置来掩盖 ``deerflow_error_fallback``
    # 属于先前的标记运行在同一条上会话没有它，一个 stale
    # 回退历史上的每一次比赛都会是会话作为 ``error``.
    pre_existing_message_ids: set[str] = set()

    # 被接入智能体图取取出器+被俘取了预跑
    # 回转点。被分配在试行块内，使最终回转
    # 道能将预跑检查点分叉出行(见下文).
    accessor: CheckpointStateAccessor | None = None
    rollback_point: RollbackPoint | None = None
    checkpoint_resume_rejected = False
    journal = None
    partial_assistant_response: _PartialAssistantResponseAccumulator | None = None
    seq_stamper: _MessageSeqStamper | None = None
    runtime_ctx: dict[str, Any] | None = None
    runtime: Any | None = None
    agent: Any | None = None
    runnable_configs: list[dict[str, Any]] = [config]
    goal_evaluator_model: Any | None = None
    delivery_content: dict[str, Any] | None = None
    goal_completion: _GoalCompletionCandidate | None = None
    scheduled_goal: GoalState | None = None
    final_goal_verdict: dict[str, Any] | None = None
    produced_output_paths: list[str] | None = None
    terminal_error_frame: dict[str, str] | None = None
    # 日记建造提前了飞行前，所以每一次终端运行都
    # 可以发出收据。 完成持续维持其先前的边界:
    # 在#4272之前，日记一直存在，直到飞行
    # 前成功，因此在等待时的早期检查点失败/取
    # 消没有将空完成快照写入 RunStore.
    persist_completion = False
    evidence_execution_started = False
    completion_data: dict[str, Any] | None = None
    # 缓冲子智能体步骤事件，用于分批的持久性#3779;一
    # 旦流出开始并在最后被冲入块中就分配。预先被绑入 None,
    # 所以即使流出开始前发生特例火灾，最终还是安全的。
    subagent_events: _SubagentEventBuffer | None = None
    started = False
    stream_producer_lease_started = False

    async def _ensure_stream_producer_lease() -> None:
        nonlocal stream_producer_lease_started
        if stream_producer_lease_started:
            return
        start_producer_lease = _declared_bridge_method(
            bridge,
            "start_producer_lease",
        )
        if start_producer_lease is None:
            return
        tracked = await start_producer_lease(run_id)
        if not tracked:
            # 注册失败，其标志倒转被确
            # 认保持历史保守的恢复行为。
            return
        stream_producer_lease_started = True

    async def _finish_cancellation(
        action: str,
        *,
        restore_checkpoint: bool = True,
    ) -> None:
        nonlocal checkpoint_rollback_completed
        if record.ownership_lost:
            return
        await _ensure_stream_producer_lease()
        await run_manager.set_finalizing(run_id, True)
        if record.ownership_lost:
            return
        if action == "rollback":
            record.rollback_finalization_pending = run_manager.heartbeat_enabled and run_manager._store is not None
            await run_manager.set_status(
                run_id,
                RunStatus.error,
                error="Rolled back by user",
                **({"persist": False} if record.rollback_finalization_pending else terminal_status_kwargs),
            )
            if record.ownership_lost:
                return
            if not restore_checkpoint:
                return
            try:
                checkpoint_rollback_completed = await _rollback_to_pre_run_checkpoint(
                    accessor=accessor,
                    checkpointer=checkpointer,
                    thread_id=thread_id,
                    run_id=run_id,
                    rollback_point=rollback_point,
                    snapshot_capture_failed=snapshot_capture_failed,
                )
                logger.info(
                    "Run %s rolled back to pre-run checkpoint %s",
                    run_id,
                    pre_run_checkpoint_id,
                )
            except Exception:
                logger.warning(
                    "Run %s cancellation rollback failed",
                    run_id,
                    exc_info=True,
                )
        else:
            await run_manager.set_status(
                run_id,
                RunStatus.interrupted,
                **terminal_status_kwargs,
            )
            logger.info("Run %s was cancelled", run_id)

    try:
        normalized_stream_modes = normalize_stream_modes(stream_modes)
        requested_modes: set[str] = set(normalized_stream_modes)
        lg_modes = to_langgraph_stream_modes(normalized_stream_modes)
        # 在任何可谬误或可取消的飞行前工作之前初始化已
        # 运行的日记。 每一次带有事件存储的终端运行
        # 都必须到达共享的终端，最终用一份日记
        # run.delivery 接收，包括检查点验证失
        # 败和注销，同时等待更早的运行完成最终的完成。
        if event_store is not None:
            from deerflow.runtime.journal import RunJournal

            journal = RunJournal(
                run_id=run_id,
                thread_id=thread_id,
                event_store=event_store,
                track_token_usage=getattr(run_events_config, "track_token_usage", True),
                user_id=record.user_id,
                progress_reporter=lambda snapshot: run_manager.update_run_progress(run_id, **snapshot),
            )
            if "messages-tuple" in requested_modes:
                partial_assistant_response = _PartialAssistantResponseAccumulator()

        # 将可取消的飞行前工作保留在工人的终端警卫之下，因此取
        # 消不能拖住一个待处理 RunRecord 或溪口用户。
        # 继续保留检查站投影和控制输入。
        if isinstance(graph_input, dict) and ctx.mcp_task_repo is not None and record.user_id is not None:
            try:
                if thread_incarnation is _THREAD_INCARNATION_UNSET:
                    raise RuntimeError("MCP task projection requires a server-owned thread incarnation")
                assert thread_incarnation is None or isinstance(thread_incarnation, str)
                task_rows = await ctx.mcp_task_repo.list_by_thread(
                    thread_id,
                    user_id=record.user_id,
                    thread_incarnation=thread_incarnation,
                    limit=20,
                )
                graph_input = {
                    **graph_input,
                    "background_tasks": _project_background_tasks(task_rows),
                }
            except Exception:
                logger.warning("Run %s: failed to project MCP task state", run_id, exc_info=True)

        await run_manager.wait_for_prior_finalizing(
            thread_id,
            run_id,
            abort_event=record.abort_event,
        )

        start_outcome = await run_manager.try_start(run_id)
        if start_outcome is not RunStartOutcome.started:
            if record.abort_event.is_set():
                await _finish_cancellation(
                    record.abort_action,
                    restore_checkpoint=False,
                )
            return
        started = True

        if ctx.on_run_admitted is not None:
            try:
                await ctx.on_run_admitted(record, config)
            except Exception:
                logger.warning("Run admission hook failed for %s (non-fatal)", run_id, exc_info=True)

        task_id = lead_task_id(run_id)
        if extensions.needs_task_store:
            task_store = ExtensionData(task_id)

        if extensions.has_task_lifecycle:
            task_info = TaskInfo(
                task_id=task_id,
                run_id=run_id,
                thread_id=thread_id,
                kind="lead",
                agent_name=record.assistant_id,
            )
            assert task_store is not None
            await notify_task_start(
                extensions,
                task_store,
                task_info,
                timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
            )

        if not record.ownership_lost and thread_store is not None:
            try:
                await thread_store.update_status(thread_id, "running")
            except Exception:
                logger.debug("Failed to update thread_meta status for %s (non-fatal)", thread_id)
        mode = ctx.checkpoint_channel_mode
        inject_checkpoint_mode(config, mode)
        checkpoint_config = {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
            }
        }
        if checkpointer is not None:
            await aensure_checkpoint_mode_compatible(
                checkpointer,
                checkpoint_config,
                mode,
            )
            configurable = config["configurable"]
            selected_configurable = {
                "thread_id": thread_id,
                "checkpoint_ns": configurable.get("checkpoint_ns", ""),
            }
            for selector_key in ("checkpoint_id", "checkpoint_map"):
                if selector_key in configurable:
                    selected_configurable[selector_key] = configurable[selector_key]
            selected_checkpoint_config = {
                "configurable": selected_configurable,
            }
            if selected_checkpoint_config != checkpoint_config:
                await aensure_checkpoint_mode_compatible(
                    checkpointer,
                    selected_checkpoint_config,
                    mode,
                )

        persist_completion = True

        if event_store is not None:
            workspace_changes_user_id = get_effective_user_id()
            # 一次解决一次每跑，所以预跑快
            # 照，后跑快递扫描，和工作空间-
            # 更改扫描都同意相同的排除集。
            workspace_excluded_dir_names = _workspace_excluded_dir_names(ctx.app_config)
            try:
                pre_run_workspace_snapshot = await capture_workspace_snapshot(
                    thread_id,
                    user_id=workspace_changes_user_id,
                    extra_excluded_dir_names=workspace_excluded_dir_names,
                )
            except Exception:
                logger.warning("Could not capture pre-run workspace snapshot for run %s", run_id, exc_info=True)

        # 2. 出版元数据- useStream 两者都需要 run_id AND thread_id
        await bridge.publish(
            run_id,
            "metadata",
            {
                "run_id": run_id,
                "thread_id": thread_id,
            },
        )

        # 3. 建造智能体
        from langchain_core.runnables import RunnableConfig
        from langgraph.runtime import Runtime

        # 插图运行时上下文，所以中间的软件和工具(通过 ToolRuntime.context)
        # 可以访问线程级数据。 langgraph-cli自动这样做。
        # 我们必须在这里手工这样做，因为我们通过图 ``agent.astream(config=...)``
        # 而不通过正 ``context=`` 参数。
        runtime_ctx = _build_runtime_context(
            thread_id,
            run_id,
            config.get("context"),
            ctx.app_config,
            task_store,
            extensions,
            ctx.conversation_reader,
            ctx.agent_runs,
            thread_incarnation=thread_incarnation,
            scheduler_capability=ctx.scheduler_capability,
            hr_database_reader=ctx.hr_database_reader,
            browser_preferences=ctx.browser_preferences,
        )
        register_sandbox_prewarm_cleanup(runtime_ctx)
        # 将运行生成的每个检查点绑定到有效智
        # 能体的状态。 手动收缩只使用此服务
        # 器覆盖的值来表示记忆政策。请求元数据
        # 不能伪造，明确的默认发送器可以区分
        # 新的默认检查点和未约束的遗留状态。
        if "agent_name" in runtime_ctx:
            checkpoint_agent_name = runtime_ctx["agent_name"]
        else:
            configurable = config.get("configurable")
            checkpoint_agent_name = configurable.get("agent_name") if isinstance(configurable, dict) else None
        checkpoint_metadata = config.get("metadata")
        if not isinstance(checkpoint_metadata, dict):
            checkpoint_metadata = {}
            config["metadata"] = checkpoint_metadata
        checkpoint_metadata[CHECKPOINT_AGENT_NAME_METADATA_KEY] = DEFAULT_AGENT_NAME_METADATA_VALUE if checkpoint_agent_name is None else checkpoint_agent_name
        _pin_admission_project_context(config, runtime_ctx)
        if knowledge_scope is not None:
            runtime_ctx[KNOWLEDGE_SCOPE_RUNTIME_KEY] = execution_scope(knowledge_scope)
        deerflow_trace_id = _bind_trace_id(config, runtime_ctx)
        # 以哨子键显示已运行的日记，使中件可以写入审计事件
        # e.g. SafetyFinishReasonMiddleware
        # 被压制的录制工具调用。 双下分数前
        # 缀标记为运行时-内部通道。用户代码不得依赖密钥名。
        if journal is not None:
            runtime_ctx["__run_journal"] = journal
        _install_runtime_context(config, runtime_ctx)
        runtime = Runtime(context=cast(Any, runtime_ctx), store=store)
        config.setdefault("configurable", {})["__pregel_runtime"] = runtime

        # 注射 RunJournal 作为 LangChain 回调处理器。
        # on_llm_end 捕捉到符用。 on_chain_start /末捕捉到生命周期。
        if journal is not None:
            config.setdefault("callbacks", []).append(journal)

        # 在运行时上下文安装后解决，这样上下文/
        # 可配置反映此运行实际执行的智能体名称。
        config.setdefault("run_name", resolve_root_run_name(config, record.assistant_id))
        initial_runnable_config = RunnableConfig(**config)
        runnable_configs.append(initial_runnable_config)

        def _continuation_runnable_config() -> RunnableConfig:
            continuation_config = dict(config)
            configurable = dict(continuation_config.get("configurable", {}) or {})
            configurable["checkpoint_ns"] = ""
            configurable.pop("checkpoint_id", None)
            configurable.pop("checkpoint_map", None)
            continuation_config["configurable"] = configurable
            continuation = RunnableConfig(**continuation_config)
            runnable_configs.append(continuation)
            return continuation

        agent_factory_kwargs: dict[str, Any] = {"config": initial_runnable_config}
        if ctx.app_config is not None and _agent_factory_supports_app_config(agent_factory):
            agent_factory_kwargs["app_config"] = ctx.app_config
        from deerflow.extensions import bind_agent_build_extensions
        from deerflow.runtime.assembly_evidence import capture_assembly, project_assembly_evidence

        with bind_agent_build_extensions(extensions), capture_assembly():
            # 集合出舱: 智能体建筑再入
            # get_available_tools() 可能阻
            # 断 MCP 缓存初始化 —— 它不能拖
            # 住调用事件循环( 出 ) #5172).
            agent_result = await run_assembly(agent_factory, **agent_factory_kwargs)
            agent = _agent_graph(agent_result)
        from deerflow.agents.lead_agent.agent import LeadAgentAssembly

        if isinstance(agent_result, LeadAgentAssembly):
            evidence = project_assembly_evidence(agent_result.descriptor, thread_id=thread_id, run_id=run_id)
            if evidence is not None:
                await run_manager.record_assembly_evidence(run_id, evidence)

        # 解析请求智能体和授权回落。 追踪运行
        # 的模型， 而不是最初要求的模型名称。
        effective_model = _assembled_model_name(agent_result) or record.model_name
        for trace_config in (config, initial_runnable_config):
            inject_langfuse_metadata(
                trace_config,
                thread_id=thread_id,
                user_id=resolve_runtime_user_id(runtime),
                assistant_id=record.assistant_id,
                model_name=effective_model,
                environment=os.environ.get("DEER_FLOW_ENV") or os.environ.get("ENVIRONMENT"),
                deerflow_trace_id=deerflow_trace_id,
            )

        accessor = CheckpointStateAccessor.bind(
            agent,
            checkpointer,
            store=store,
            mode=mode,
        )

        # 抓取运行前的回滚点( 实相状态 + 原始待发写), 在
        # 此之前， 运行后变换出会话。 Raw检查点 blobs
        # 无法重建 Delta- channel 消息检查点，
        # 省略 channel_values ), 因此， 滚
        # 动后叉通过图将运行前的行迹推到前面， 需要实现的信息。
        # 失败会禁用回滚: 恢复空或部
        # 分信件历史会默默地切换会话。
        if checkpointer is not None:
            # 先前的成功运行可能在其有效录入槽被放出
            # 后仍然持续持续时间元数据。 共享其检
            # 查点锁， 因此回滚快照和任何复写都是一
            # 个连续读取/ 写取序列， 相对于头部。
            async with _checkpoint_thread_lock(thread_id):
                try:
                    rollback_point = await _capture_rollback_point(accessor, checkpointer, checkpoint_config)
                except Exception:
                    logger.warning("Could not capture pre-run checkpoint snapshot for run %s", run_id, exc_info=True)
                else:
                    # 只有完成的捕获才能证明预运行状态是什么
                    # ``None`` 现在明确表示会话没
                    # 有检查点，因此回滚可能安全地重置为空。
                    snapshot_capture_failed = False
                if rollback_point is not None:
                    pre_run_checkpoint_id = rollback_point.config.get("configurable", {}).get("checkpoint_id")
                    pre_existing_message_ids = _collect_pre_existing_message_ids({"messages": list(rollback_point.messages)})

                # 从更古老的检查点恢复为分叉，三角地叉
                # 实现被废弃的兄弟姐妹的写作回状态#
                # 4458. 重写为线性头写 * 在*
                # 回滚点被捕获后，所以取消-回滚仍然恢
                # 复了真正的前跑出的头而不是回滚出头。
                resumed_messages = await _linearize_delta_checkpoint_resume(
                    accessor=accessor,
                    checkpointer=checkpointer,
                    config=config,
                    thread_id=thread_id,
                    run_id=run_id,
                    resume_command=graph_input is None or _is_resume_command_input(graph_input),
                )
            if resumed_messages is not None:
                # 现在的图从选定的状态开始，所
                # 以当前运行的信息边界是该状
                # 态，而不是我们抓取的回滚头。
                pre_existing_message_ids = _collect_pre_existing_message_ids({"messages": list(resumed_messages)})
                initial_runnable_config = RunnableConfig(**config)
                runnable_configs.append(initial_runnable_config)

        runtime_ctx[CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY] = frozenset(pre_existing_message_ids)
        _install_runtime_context(config, runtime_ctx)

        scheduled_objective = _scheduled_goal_objective(record, ctx.scheduled_task_runtime)
        if scheduled_objective is not None:
            # 承认写入前跟踪实例: 即使主机取消
            # 到中写，同步保存器的输入也会被耗尽。
            scheduled_goal = build_goal_state(scheduled_objective, now=canonical_run_created_at(record.created_at))
            record.scheduled_goal_cleanup_pending = True
            terminal_status_kwargs["persist"] = False
            try:
                await _install_scheduled_goal(checkpointer=checkpointer, accessor=accessor, thread_id=thread_id, goal=scheduled_goal)
            except GoalWriteConflict:
                # 在写入之前被拒绝。 即使一个平等的入球快
                # 照属于它的原作者， 也从未有过这样的跑步。
                scheduled_goal = None
                record.scheduled_goal_cleanup_pending = False
                if event_store is None:
                    terminal_status_kwargs.pop("persist", None)
                raise

        if scheduled_goal is None:
            await _clear_stale_scheduled_goal(record=record, run_manager=run_manager, bridge=bridge, checkpointer=checkpointer)

        # 完整模式重放会保留其历史信息分叉， 但所有者当
        # 前的目标和预算必须获胜。 在预定目标飞行前阅读后，
        # 无法重新使用输入来重现一个清理的发生目标。
        configurable = config.get("configurable", {})
        selected_checkpoint_id = configurable.get("checkpoint_id")
        if checkpointer is not None and mode == "full" and isinstance(graph_input, dict) and isinstance(selected_checkpoint_id, str) and selected_checkpoint_id and not configurable.get("checkpoint_ns"):
            async with _checkpoint_thread_lock(thread_id):
                current = await accessor.aget(checkpoint_config)
                if _checkpoint_id(current) != selected_checkpoint_id:
                    current_values = getattr(current, "values", None) or {}
                    graph_input = dict(graph_input)
                    if graph_input.get("goal") is None:
                        # merge_goal 忽略平原 None,包
                        # 括一个目标，即用户在被选中的转弯后清除或完成。
                        graph_input["goal"] = Overwrite(copy.deepcopy(current_values.get("goal")))
                    graph_input["goal_outcome"] = None

        # 坚持模型组装解决——当请求命名为无时默认，或者当请
        # 求的模型无法使用时默认为回退——所以所存储的
        # model_name 反映了实际使用的模型#3109.
        if effective_model and effective_model != record.model_name:
            await run_manager.update_model_name(record.run_id, effective_model)

        # 4. 附检查点存储器和存储
        if checkpointer is not None:
            agent.checkpointer = checkpointer
        if store is not None:
            agent.store = store

        # 5. 设置中断节点
        if interrupt_before:
            agent.interrupt_before_nodes = interrupt_before
        if interrupt_after:
            agent.interrupt_after_nodes = interrupt_after

        logger.info("Run %s: streaming with modes %s (requested: %s)", run_id, lg_modes, requested_modes)

        # 缓冲子智能体步骤事件，并分批地#3779持续，而不
        # 是在热流回路上每步一个低频放出(). 被缓冲的步
        # 子在最后的块中流出，因此也能够活过流产/例外路径。
        subagent_events = _SubagentEventBuffer(event_store, thread_id, run_id)

        def _get_goal_evaluator_model() -> Any:
            nonlocal goal_evaluator_model
            if goal_evaluator_model is None:
                goal_evaluator_model = create_goal_evaluator_model(
                    model_name=record.model_name,
                    app_config=ctx.app_config,
                )
            return goal_evaluator_model

        # 每跑一次就建成，而不是每_stream_once
        # 呼叫:目标继续再入溪流，否则将丢弃已解决的下游。
        seq_stamper = _build_seq_stamper(event_store, thread_id, journal) if "values" in requested_modes else None

        async def _stream_once(input_payload: Any, stream_config: RunnableConfig) -> None:
            nonlocal llm_error_fallback_message
            file_tool_chunk_batcher = _LargeFileToolChunkBatcher() if "messages-tuple" in requested_modes else None
            try:
                async with _checkpoint_thread_lock(thread_id):
                    if len(lg_modes) == 1 and not stream_subgraphs:
                        # 单一模式， 无子图: 流出生块
                        single_mode = lg_modes[0]
                        stream = agent.astream(input_payload, config=stream_config, stream_mode=single_mode)
                        broke_on_abort = False
                        try:
                            async for chunk in stream:
                                if record.abort_event.is_set():
                                    broke_on_abort = True
                                    logger.info("Run %s abort requested — stopping", run_id)
                                    break
                                if single_mode != "custom":
                                    # 自定义帧包含任务QQ事件，其请求数据可以持
                                    # 有授权子智能体的信息。参见下方多模式分支。
                                    llm_error_fallback_message = llm_error_fallback_message or _extract_llm_error_fallback_message(chunk, pre_existing_message_ids)
                                sse_event = _lg_mode_to_sse_event(single_mode)
                                single_payload = serialize(chunk, mode=single_mode)
                                if single_mode == "values" and seq_stamper is not None:
                                    single_payload = await seq_stamper.stamp(single_payload)
                                await bridge.publish(run_id, sse_event, single_payload)
                                if single_mode == "messages" and partial_assistant_response is not None:
                                    partial_assistant_response.observe(chunk)
                                if single_mode == "custom":
                                    await subagent_events.add(chunk)
                        finally:
                            close_error = sys.exception()
                            try:
                                await close_agent_stream(stream)
                            except asyncio.CancelledError as exc:
                                _log_cancelled_stream_close_failure(
                                    exc,
                                    run_id=run_id,
                                    abort_requested=broke_on_abort or record.abort_event.is_set(),
                                )
                                raise
                            except Exception:
                                abort_requested = broke_on_abort or record.abort_event.is_set()
                                if close_error is None and not abort_requested:
                                    raise
                                if abort_requested:
                                    logger.warning("Could not close aborted agent stream for run %s", run_id, exc_info=True)
                                else:
                                    logger.debug("Could not close agent stream for run %s", run_id, exc_info=True)
                        return
                    # 多种模式或子图:流出拖曳
                    stream = agent.astream(
                        input_payload,
                        config=stream_config,
                        stream_mode=lg_modes,
                        subgraphs=stream_subgraphs,
                    )
                    broke_on_abort = False
                    try:
                        async for item in stream:
                            if record.abort_event.is_set():
                                broke_on_abort = True
                                logger.info("Run %s abort requested — stopping", run_id)
                                break

                            mode, chunk, namespace = _unpack_stream_item(item, lg_modes, stream_subgraphs)
                            if mode is None:
                                continue

                            if not namespace and mode != "custom":
                                # 只有根图框可以决定母运行的错误回退:一个
                                # 被授权子智能体的被标记回退是执行者来映射
                                # task_failed,而不是这个运行',
                                # 这包括了孩子消息 task_running
                                # 自定义事件所携带的，这也是根子框架。
                                llm_error_fallback_message = llm_error_fallback_message or _extract_llm_error_fallback_message(chunk, pre_existing_message_ids)
                            await _publish_stream_item(
                                bridge=bridge,
                                run_id=run_id,
                                mode=mode,
                                chunk=chunk,
                                namespace=namespace,
                                file_tool_chunk_batcher=file_tool_chunk_batcher,
                                subagent_events=subagent_events,
                                seq_stamper=seq_stamper,
                            )
                            if not namespace and mode == "messages" and partial_assistant_response is not None:
                                partial_assistant_response.observe(chunk)
                    finally:
                        close_error = sys.exception()
                        try:
                            await close_agent_stream(stream)
                        except asyncio.CancelledError as exc:
                            _log_cancelled_stream_close_failure(
                                exc,
                                run_id=run_id,
                                abort_requested=broke_on_abort or record.abort_event.is_set(),
                            )
                            raise
                        except Exception:
                            abort_requested = broke_on_abort or record.abort_event.is_set()
                            if close_error is None and not abort_requested:
                                raise
                            if abort_requested:
                                logger.warning("Could not close aborted agent stream for run %s", run_id, exc_info=True)
                            else:
                                logger.debug("Could not close agent stream for run %s", run_id, exc_info=True)
            finally:
                stream_error = sys.exception()
                if file_tool_chunk_batcher is not None:
                    try:
                        for publish_chunk in file_tool_chunk_batcher.finish():
                            await bridge.publish(run_id, "messages", serialize(publish_chunk, mode="messages"))
                    except Exception:
                        if stream_error is None:
                            raise
                        logger.debug("Could not flush pending file-tool chunks for run %s", run_id, exc_info=True)

        # 7. 流出请求的转弯，然后可选择继续隐藏入球转弯。
        # 清除任何 stale stop_reason 在第一个(用户可见) 转弯前。
        # 继续转弯保留了用户转弯时的出站原因:在用户转弯
        # 期间 IS 打出出出站上限的出站跑，即使隐藏入
        # 球评价员在后半行完全彻底地转弯#4176审查。
        if isinstance(runtime.context, dict):
            runtime.context.pop("stop_reason", None)

        def capture_goal_verdict(evaluated_goal: GoalState, evaluation: GoalEvaluation, stand_down_reason: str | None) -> None:
            nonlocal final_goal_verdict
            if scheduled_goal is not None and not _goal_instance_matches(scheduled_goal, evaluated_goal):
                return
            final_goal_verdict = dict(evaluation)
            final_goal_verdict["relied_on_assumption"] = bool(evaluation.get("relied_on_assumption", False)) if evaluation["satisfied"] else False
            # 隐藏入球会让这次运行转弯。任务页显示计数。
            final_goal_verdict["continuations"] = int(evaluated_goal.get("continuation_count", 0))
            if stand_down_reason:
                final_goal_verdict["stand_down_reason"] = stand_down_reason
                if stand_down_reason.startswith("thread_changed"):
                    final_goal_verdict.update(satisfied=False, blocker="missing_evidence", relied_on_assumption=False)

        timeout_seconds = ctx.browser_preferences.run_timeout_seconds if ctx.browser_preferences is not None else None
        async with _run_time_budget(timeout_seconds):
            evidence_execution_started = True
            await _stream_once(graph_input, initial_runnable_config)
            while not record.abort_event.is_set() and not llm_error_fallback_message and (journal is None or not journal.had_llm_error_fallback):
                continuation_input = await _prepare_goal_continuation_input(
                    bridge=bridge,
                    accessor=accessor,
                    checkpointer=checkpointer,
                    thread_id=thread_id,
                    run_id=run_id,
                    model_name=record.model_name,
                    app_config=ctx.app_config,
                    evaluator_model_factory=_get_goal_evaluator_model,
                    abort_event=record.abort_event,
                    user_id=resolve_runtime_user_id(runtime),
                    deerflow_trace_id=deerflow_trace_id,
                    task_store=task_store,
                    extensions=extensions,
                    run_stop_reason=runtime.context.get("stop_reason") if isinstance(runtime.context, dict) else None,
                    interaction_policy=resolve_run_interaction_policy(config),
                    expected_goal=scheduled_goal,
                    verdict_callback=capture_goal_verdict,
                    usage_callback=journal.record_external_llm_usage_records if journal is not None else None,
                )
                if isinstance(continuation_input, _GoalCompletionCandidate):
                    goal_completion = continuation_input
                    break
                if continuation_input is None or record.abort_event.is_set():
                    break
                await _stream_once(continuation_input, _continuation_runnable_config())

        record.goal_verdict = final_goal_verdict

        # 8. 最后状况
        await _ensure_stream_producer_lease()
        if record.abort_event.is_set():
            await _finish_cancellation(record.abort_action)
        elif llm_error_fallback_message or (journal is not None and journal.had_llm_error_fallback):
            error_msg = llm_error_fallback_message
            if error_msg is None and journal is not None:
                error_msg = journal.llm_error_fallback_message
            error_msg = error_msg or "LLM provider failed after retries"
            await _ensure_finalizing_before_edit_failure(run_manager, record)
            cancel_action = await run_manager.set_status_if_not_cancelled(
                run_id,
                RunStatus.error,
                error=error_msg,
                **terminal_status_kwargs,
            )
            if cancel_action is not None:
                await _finish_cancellation(cancel_action)
        else:
            runtime_context = runtime.context if isinstance(runtime.context, dict) else None
            # 看守中间的器件，通过剥取 tool_calls 邮票
            # 来硬地阻止跑步 stop_reason,以至
            # runtime.context 工人可以在跑步记录上露出:.
            #   loop_detection      -> "loop_capped"
            #   token_budget        -> "token_capped"
            #   safety_finish_reason -> "safety_capped"
            #   subagent_limit       -> "subagent_limit_capped"
            #   model_length_finish_reason -> "model_length_capped"
            #
            # 如果更多的卫士增长 stop_reason 语
            # 义，考虑一种出版/收集模式 e.g. 每个卫士
            # 中枢器件发布其封顶原因到专用
            # runtime.context 频道，而工人收集最重的/先/
            # 所有原因)而不是每个卫士直接给同一把钥匙写作。
            stop_reason = runtime_context.get("stop_reason") if runtime_context is not None else None
            produced_output_paths = await _produced_output_paths(
                pre_run_workspace_snapshot,
                thread_id=thread_id,
                user_id=workspace_changes_user_id,
                extra_excluded_dir_names=workspace_excluded_dir_names,
            )
            delivery_content = _delivery_content_with_outputs(
                journal.get_delivery_content() if journal is not None else _empty_delivery_content(),
                produced_output_paths,
                pre_run_snapshot=pre_run_workspace_snapshot,
            )
            delivery_error = _delivery_error(delivery_content)
            cancel_action = await run_manager.set_status_if_not_cancelled(
                run_id,
                RunStatus.error if delivery_error else RunStatus.success,
                error=delivery_error,
                stop_reason=stop_reason,
                goal_verdict=record.goal_verdict,
                **terminal_status_kwargs,
            )
            if cancel_action is not None:
                await _finish_cancellation(cancel_action)

    except asyncio.CancelledError:
        await _finish_cancellation(record.abort_action)

    except Exception as exc:
        checkpoint_resume_rejected = isinstance(exc, CheckpointResumeRejected)
        error_msg = f"{exc}"
        stop_status_kwargs: dict[str, Any] = {}
        if isinstance(exc, GraphRecursionError) and evidence_execution_started:
            # 跑步耗尽了步入预算:预期停站，不是坠机。
            # 报告内容明确，说明从未提出的产出，在
            # 没有评价人员呼吁的情况下将目标搁置。
            logger.warning("Run %s stopped at its step limit: %s", run_id, error_msg)
            produced_output_paths = await _produced_output_paths(
                pre_run_workspace_snapshot,
                thread_id=thread_id,
                user_id=workspace_changes_user_id,
                extra_excluded_dir_names=workspace_excluded_dir_names,
            )
            delivery_content = _delivery_content_with_outputs(
                journal.get_delivery_content() if journal is not None else _empty_delivery_content(),
                produced_output_paths,
                pre_run_snapshot=pre_run_workspace_snapshot,
            )
            error_msg = _recursion_capped_message(config.get("recursion_limit"), delivery_content, locale=runtime.context.get("locale"))
            if not record.abort_event.is_set():
                await _prepare_goal_continuation_input(
                    bridge=bridge,
                    accessor=accessor,
                    checkpointer=checkpointer,
                    thread_id=thread_id,
                    run_id=run_id,
                    model_name=record.model_name,
                    app_config=ctx.app_config,
                    abort_event=record.abort_event,
                    user_id=resolve_runtime_user_id(runtime),
                    deerflow_trace_id=deerflow_trace_id,
                    task_store=task_store,
                    extensions=extensions,
                    run_stop_reason=_RECURSION_CAPPED_STOP_REASON,
                    interaction_policy=resolve_run_interaction_policy(config),
                    expected_goal=scheduled_goal,
                    verdict_callback=capture_goal_verdict,
                )
                record.goal_verdict = final_goal_verdict
            stop_status_kwargs = {"stop_reason": _RECURSION_CAPPED_STOP_REASON, "goal_verdict": record.goal_verdict}
        elif isinstance(exc, RunTimeLimitReached):
            if runtime.context.get("locale") == "zh-CN":
                error_msg = f"已达到单轮最长运行时间（{exc.seconds} 秒）。可在「设置 → 运行限制」调整后继续。"
            else:
                error_msg += " Adjust the limit in Settings → Run limits, then send a message to continue."
            logger.info("Run %s stopped after %d seconds", run_id, exc.seconds)
            stop_status_kwargs = {"stop_reason": "run_time_capped"}
        else:
            logger.exception("Run %s failed: %s", run_id, error_msg)
        await _ensure_stream_producer_lease()
        await _ensure_finalizing_before_edit_failure(run_manager, record)
        cancel_action = await run_manager.set_status_if_not_cancelled(
            run_id,
            RunStatus.error,
            error=error_msg,
            **stop_status_kwargs,
            **terminal_status_kwargs,
        )
        if cancel_action is not None:
            await _finish_cancellation(cancel_action, restore_checkpoint=not checkpoint_resume_rejected)
        elif not record.ownership_lost:
            error_frame = {
                "message": error_msg,
                "name": type(exc).__name__,
            }
            if record.status not in (RunStatus.pending, RunStatus.running) and getattr(record, "terminal_status_persisted", True):
                await bridge.publish(
                    run_id,
                    "error",
                    error_frame,
                )
            else:
                terminal_error_frame = error_frame

    finally:
        completion_hook_task: asyncio.Task[None] | None = None
        host_interrupted = False

        def interrupt_completion_hook() -> None:
            nonlocal host_interrupted
            host_interrupted = True
            if completion_hook_task is not None:
                completion_hook_task.cancel()

        async def finalize() -> None:
            nonlocal completion_hook_task
            nonlocal journal, seq_stamper
            nonlocal accessor, agent, agent_result, cancel_action, checkpoint_rollback_completed
            nonlocal completion_data, deferred_finalization_interrupt, delivery_content, goal_completion, goal_evaluator_model
            nonlocal graph_input, pre_run_workspace_snapshot, produced_output_paths, rollback_point, runtime
            nonlocal runtime_ctx, subagent_events, task_info, task_store, terminal_error_frame

            try:
                if record.ownership_lost:
                    logger.warning(
                        "Skipping durable finalization for run %s because this worker no longer owns its lease",
                        run_id,
                    )

                # 被否决的回执没有写入状态。 通过只包含
                # 状态的图表进行补偿本身会丢弃待发的发件。
                if not record.ownership_lost and _is_edit_replay_run(record) and record.status != RunStatus.success and not checkpoint_resume_rejected:
                    if not record.finalizing:
                        await run_manager.set_finalizing(run_id, True)
                    try:
                        if not checkpoint_rollback_completed:
                            checkpoint_rollback_completed = await _rollback_to_pre_run_checkpoint(
                                accessor=accessor,
                                checkpointer=checkpointer,
                                thread_id=thread_id,
                                run_id=run_id,
                                rollback_point=rollback_point,
                                snapshot_capture_failed=snapshot_capture_failed,
                            )
                        if checkpoint_rollback_completed:
                            await _publish_restored_checkpoint_values(
                                bridge=bridge,
                                run_id=run_id,
                                accessor=accessor,
                                thread_id=thread_id,
                            )
                            logger.info("Run %s edit replay restored pre-run checkpoint %s", run_id, pre_run_checkpoint_id)
                    except Exception:
                        logger.warning("Run %s edit replay rollback failed", run_id, exc_info=True)

                # 坚持任何子智能体步骤事件仍然被缓冲#3779—
                # —包括中止/例外路径，即流回环在自冲前已破裂。
                if not record.ownership_lost and subagent_events is not None:
                    await subagent_events.flush()

                if not record.ownership_lost and event_store is not None and pre_run_workspace_snapshot is not None:
                    try:
                        await record_workspace_changes(
                            event_store,
                            thread_id,
                            run_id,
                            pre_run_workspace_snapshot,
                            user_id=workspace_changes_user_id,
                            extra_excluded_dir_names=workspace_excluded_dir_names,
                        )
                    except Exception:
                        logger.warning("Failed to record workspace changes for run %s", run_id, exc_info=True)

                # 终端收件前的 Flush 缓冲日记事件。
                # 接收使用一个与回收共享的运行扫描幂等，
                # 然后该阶段的终端状态会持续。 这命令关闭
                # 崩溃窗口， 否则终端运行会超过接收时间。
                # 被围的工人把收据交给声称收货的同伴。
                if not record.ownership_lost and journal is not None:
                    if record.status == RunStatus.interrupted and partial_assistant_response is not None:
                        journal.record_interrupted_ai_responses(partial_assistant_response.messages())
                    try:
                        await journal.flush()
                    except Exception:
                        logger.warning("Failed to flush journal for run %s", run_id, exc_info=True)

                    if delivery_content is None:
                        if produced_output_paths is None:
                            produced_output_paths = await _produced_output_paths(pre_run_workspace_snapshot, thread_id=thread_id, user_id=workspace_changes_user_id, extra_excluded_dir_names=workspace_excluded_dir_names)
                        delivery_content = _delivery_content_with_outputs(journal.get_delivery_content(), produced_output_paths, pre_run_snapshot=pre_run_workspace_snapshot)
                    receipt_persisted = await _persist_delivery_receipt(event_store, thread_id=thread_id, run_id=run_id, content=delivery_content)
                    if produced_output_paths and record.status == RunStatus.success and not receipt_persisted:
                        await run_manager.set_status(run_id, RunStatus.error, error=_DELIVERY_RECEIPT_FAILED_ERROR, persist=False)

                if not record.ownership_lost and journal is not None and persist_completion:
                    try:
                        # 在不终止持久行的情况下推进最后的完
                        # 成字段和时间戳。该活动行继续通过
                        # 持续时间写入来围起对等检查点写作。
                        completion_data = journal.get_completion_data()
                        await run_manager.update_finalizing_progress(run_id, **completion_data)
                    except Exception:
                        logger.warning("Failed to persist finalizing run progress for %s (non-fatal)", run_id, exc_info=True)

                # 永久运行行一直持续到其最终持续时间检查点年)。
                # 对应的网关承认历史迁移来自永久行，而不
                # 是这个工人的已上演的终端状态。最终结束将让该
                # 迁移读取一段未完成的一生，并以此来竞争此作。
                if started and not record.ownership_lost and checkpointer is not None and record.status == RunStatus.success:
                    try:
                        created = datetime.fromisoformat(record.created_at.replace("Z", "+00:00"))
                        updated = datetime.fromisoformat(record.updated_at.replace("Z", "+00:00"))
                        # 匹配后传历史语义: turn_duration
                        # 是整数秒 RunRecord 的全寿命，包括
                        # 入会延迟。 Persist 0为次秒成功转会。
                        duration = max(0, int((updated - created).total_seconds()))
                        await _persist_run_duration(checkpointer=checkpointer, thread_id=thread_id, run_id=run_id, duration_seconds=duration)
                    except Exception:
                        logger.debug("Failed to persist run duration for thread %s run %s (non-fatal)", thread_id, run_id)

                if scheduled_goal is not None and not record.ownership_lost and checkpointer is not None:
                    if record.abort_event.is_set() and record.abort_action == "rollback" and not checkpoint_rollback_completed:
                        await _finish_cancellation("rollback")
                    # 已排定的目标是发生范围。 通过清理保持实际
                    # 运行的插槽活动， 以便同伴的下一个用户无法
                    # 继承此目标。 普通目标保留终端第一个清理。
                    cleanup_task = asyncio.create_task(
                        _clear_scheduled_goal(goal=scheduled_goal, record=record, run_manager=run_manager, bridge=bridge, checkpointer=checkpointer, owned_admission=True),
                        name=f"scheduled-goal-cleanup-{run_id}",
                    )
                    try:
                        deferred_finalization_interrupt = await _await_task_stop_after_host_cancellation(cleanup_task, deferred_finalization_interrupt)
                    except Exception:
                        logger.warning("Could not remove scheduled goal for run %s", run_id, exc_info=True)
                        await run_manager.set_status(run_id, RunStatus.error, error="Scheduled goal cleanup failed", persist=False)

                if not record.ownership_lost and (event_store is not None or scheduled_goal is not None or record.rollback_finalization_pending):
                    try:
                        # 即便在限值收件回盘已用完之后，
                        # 仍要坚持真正的工人结果。
                        # 离开一行成功飞行会让租赁回
                        # 收被改写为合成零收件的错误。
                        if record.abort_event.is_set():
                            if scheduled_goal is not None or record.status == RunStatus.success:
                                # 在收到或预定清理等待一等/一等
                                # 时，取消可能到达。 在作出任何
                                # 最终结果之前，将接受的行动应用
                                # 于仍处于阶段的成功，包括回滚。
                                await _finish_cancellation(record.abort_action, restore_checkpoint=not checkpoint_rollback_completed)
                            await run_manager.persist_current_status(run_id)
                        else:
                            cancel_action = await run_manager.set_status_if_not_cancelled(run_id, record.status, error=record.error, stop_reason=record.stop_reason, goal_verdict=record.goal_verdict)
                            if cancel_action is not None:
                                await _finish_cancellation(cancel_action)
                                await run_manager.persist_current_status(run_id)
                    except Exception:
                        logger.warning("Failed to persist terminal status for run %s after delivery receipt attempts", run_id, exc_info=True)
                # 只有确认的终端写作或所有权损失才以
                # 多工模式释放更新障碍，回通/取消的呼
                # 叫不能证明该工人已承诺其终端结果。
                if record.terminal_commit_pending and run_manager.can_release_terminal_barrier(record):
                    record.terminal_commit_pending = False

                if not record.ownership_lost and journal is not None and persist_completion:
                    try:
                        # 持久符号使用量+便利字段为 RunStore
                        completion_data = completion_data or journal.get_completion_data()
                        await run_manager.update_run_completion(run_id, status=record.status.value, **completion_data)
                    except Exception:
                        logger.warning("Failed to persist run completion for %s (non-fatal)", run_id, exc_info=True)

                if scheduled_goal is not None and not record.ownership_lost:
                    status_confirmed = await run_manager.persist_current_status(run_id)
                    if not status_confirmed:
                        await run_manager._mark_ownership_lost(record, reason="Scheduled run terminal status could not be confirmed after goal cleanup.", require_active=False)
                    # 晚取消仍能耗尽在清场后退场的
                    # 回放。 通过回放和真正的持久终
                    # 端确认，保留入场/心跳保护。
                    record.scheduled_goal_cleanup_pending = False

                # 在产物交付、收据的坚持和持久的注销仲
                # 裁结束之前，满意的评估员只是候选人。
                # 状态写入是单工模式下的最佳效果:在
                # 删除可回收目标状态前确认已有结果。
                if scheduled_goal is None and goal_completion is not None and record.status == RunStatus.success and not record.abort_event.is_set() and not record.ownership_lost:
                    try:
                        status_confirmed = await run_manager.persist_current_status(run_id)
                        if status_confirmed:
                            await _clear_completed_goal(
                                candidate=goal_completion,
                                record=record,
                                run_manager=run_manager,
                                bridge=bridge,
                                accessor=accessor,
                                checkpointer=checkpointer,
                            )
                    except Exception:
                        logger.warning("Could not finalize satisfied goal for thread %s", thread_id, exc_info=True)

                if started and not record.ownership_lost and checkpointer is not None and record.status == RunStatus.interrupted and not _is_edit_replay_run(record):
                    try:
                        await run_manager.wait_for_prior_finalizing(thread_id, run_id)
                        if not await run_manager.has_later_started_run(thread_id, run_id):
                            await _ensure_interrupted_title(checkpointer=checkpointer, thread_id=thread_id, app_config=ctx.app_config, graph_input=graph_input)
                    except Exception:
                        logger.debug("Failed to generate interrupted title for thread %s (non-fatal)", thread_id)

                # 将标题从检查点同步到 threads_meta. display_name
                if started and not record.ownership_lost and checkpointer is not None and thread_store is not None:
                    try:
                        ckpt_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
                        ckpt_tuple = await checkpointer.aget_tuple(ckpt_config)
                        if ckpt_tuple is not None:
                            ckpt = getattr(ckpt_tuple, "checkpoint", {}) or {}
                            title = ckpt.get("channel_values", {}).get("title")
                            if title:
                                await thread_store.update_display_name(thread_id, title)
                    except Exception:
                        logger.debug("Failed to sync title for thread %s (non-fatal)", thread_id)

                # 根据运行结果更新 threads_meta 状况
                if started and not record.ownership_lost and thread_store is not None:
                    try:
                        final_status = "idle" if record.status == RunStatus.success else record.status.value
                        await thread_store.update_status(thread_id, final_status)
                    except Exception:
                        logger.debug("Failed to update thread_meta status for %s (non-fatal)", thread_id)

                if started and not record.ownership_lost and accessor is not None and record.status == RunStatus.success and not record.abort_event.is_set() and record.human_input_request is None:
                    try:
                        from deerflow.agents.human_input import extract_unanswered_human_input_request

                        record.human_input_request = extract_unanswered_human_input_request(await _materialized_checkpoint_messages(accessor, thread_id))
                    except Exception:
                        logger.debug("Failed to inspect trailing human_input_request for run %s (non-fatal)", run_id, exc_info=True)

                if not record.ownership_lost and not getattr(record, "terminal_status_persisted", True):
                    try:
                        await run_manager.persist_current_status(run_id)
                    except Exception:
                        logger.warning("Failed to confirm terminal status for run %s before completion hook", run_id, exc_info=True)

                if not record.ownership_lost and getattr(record, "terminal_status_persisted", True) and ctx.on_run_completed is not None:
                    try:
                        # 保存钩活性，而不将取消转发给最
                        # 终确定者的持久写作或资源清理。
                        async def invoke_completion_hook() -> None:
                            await ctx.on_run_completed(record)

                        completion_hook_task = asyncio.create_task(invoke_completion_hook(), name=f"run-completion-hook-{run_id}")
                        if host_interrupted:
                            await asyncio.sleep(0)
                            completion_hook_task.cancel()
                        await completion_hook_task
                    except Exception:
                        logger.warning("Run completion hook failed for %s (non-fatal)", run_id, exc_info=True)
                    except BaseException as exc:
                        # 终端钩子不得让替换运行被阻
                        # 断或流出消费者无限期地等待。
                        deferred_finalization_interrupt = _defer_finalization_interrupt(
                            deferred_finalization_interrupt,
                            exc,
                        )
                        logger.warning(
                            "Run completion hook interrupted for %s; completing finalization first",
                            run_id,
                        )
                    finally:
                        completion_hook_task = None

                if task_info is not None and task_store is not None:
                    # 将最终的屏障保持到停止观察完成，因此同
                    # 线替换不能与这项任务的生命周期相重叠。
                    task_stop = asyncio.create_task(
                        notify_task_stop(
                            extensions,
                            task_store,
                            task_info,
                            lead_task_outcome(
                                aborted=(record.abort_event.is_set() or record.status == RunStatus.interrupted),
                                succeeded=record.status == RunStatus.success,
                            ),
                            timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
                        ),
                        name=f"extension-task-stop-{run_id}",
                    )
                    try:
                        deferred_finalization_interrupt = await _await_task_stop_after_host_cancellation(
                            task_stop,
                            deferred_finalization_interrupt,
                        )
                    except Exception:
                        logger.warning(
                            "Extension task-stop notification failed for run %s (non-fatal)",
                            run_id,
                            exc_info=True,
                        )
                    except BaseException as exc:
                        # 取消这里不能拖住最后的屏障，
                        # 或让溪流消费者等待终点。
                        deferred_finalization_interrupt = _defer_finalization_interrupt(
                            deferred_finalization_interrupt,
                            exc,
                        )
                        logger.warning(
                            "Extension task-stop notification interrupted for run %s; completing cleanup first",
                            run_id,
                        )
                if not record.ownership_lost and journal is not None:
                    evidence_failure = None
                    try:

                        async def confirm_terminal() -> None:
                            nonlocal evidence_failure
                            from deerflow.runtime.events.terminal import confirm_terminal_event

                            status = run_manager.terminal_event_status(record)
                            if status is None:
                                evidence_failure = "Terminal event lacks an attributable final commit ACK"
                                raise RuntimeError(evidence_failure)
                            confirmation = await confirm_terminal_event(
                                event_store,
                                thread_id=thread_id,
                                run_id=run_id,
                                status=status,
                                user_id=record.user_id,
                                authorized=lambda: run_manager.terminal_event_status(record) == status,
                            )
                            if not confirmation.confirmed:
                                evidence_failure = f"Terminal event confirmation: {confirmation.value}."
                                raise RuntimeError(evidence_failure)

                        evidence_receipt = await journal.finish_evidence(before_receipt=confirm_terminal)
                        if evidence_receipt is not None:
                            if not evidence_execution_started:
                                evidence_failure = "Lead graph execution did not begin; producer coverage is partial."
                            elif not await run_manager.seal_completed_evidence(run_id, evidence_receipt):
                                evidence_failure = "The owning worker could not persist the journal seal."
                    except BaseException as exc:
                        evidence_failure = evidence_failure or f"Journal seal failed ({type(exc).__name__})."
                        if not isinstance(exc, Exception):
                            deferred_finalization_interrupt = _defer_finalization_interrupt(deferred_finalization_interrupt, exc)
                        logger.warning("Failed to seal completed-run evidence for %s (non-fatal)", run_id, exc_info=True)
                    if evidence_failure is not None:
                        try:
                            await run_manager.mark_evidence_partial(run_id, error=evidence_failure)
                        except Exception:
                            logger.warning("Failed to persist partial evidence for %s (non-fatal)", run_id, exc_info=True)
                        except BaseException as exc:
                            deferred_finalization_interrupt = _defer_finalization_interrupt(deferred_finalization_interrupt, exc)
                            logger.warning("Partial evidence persistence interrupted for %s; completing cleanup first", run_id)

                if record.finalizing:
                    await run_manager.set_finalizing(run_id, False)

                terminal_stream_authorized = not record.ownership_lost and record.status not in (RunStatus.pending, RunStatus.running) and getattr(record, "terminal_status_persisted", True)
                if terminal_stream_authorized:
                    if terminal_error_frame is not None:
                        await bridge.publish(
                            run_id,
                            "error",
                            terminal_error_frame,
                        )
                    await bridge.publish_end(run_id)
                else:
                    logger.warning(
                        "Skipping stream end for run %s because its durable terminal status is unconfirmed",
                        run_id,
                    )

                if deferred_finalization_interrupt is not None:
                    raise deferred_finalization_interrupt
            finally:
                try:
                    if journal is not None:
                        try:
                            await journal.close(flush=not record.ownership_lost)
                        except Exception:
                            logger.warning("Failed to close journal for run %s", run_id, exc_info=True)
                finally:
                    if stream_producer_lease_started:
                        try:
                            await bridge.finish_producer_lease(run_id)
                        except Exception:
                            logger.warning(
                                "Failed to finish stream producer lease for run %s",
                                run_id,
                                exc_info=True,
                            )
                    lease_cleanup_interrupt: BaseException | None = None
                    try:
                        from deerflow.sandbox.lease import release_sandbox_execution_lease_async

                        await release_sandbox_execution_lease_async(runtime_ctx)
                    except Exception:
                        logger.warning("Failed to release sandbox execution lease for run %s", run_id, exc_info=True)
                    except BaseException as exc:
                        # release_async 在重新提出
                        # 取消之前完成基础清理。 将中断时间推
                        # 迟至工人也放弃了所有其他运行范围参考。
                        lease_cleanup_interrupt = exc
                        logger.warning(
                            "Sandbox execution lease cleanup was interrupted for run %s; completing local cleanup first",
                            run_id,
                        )
                    finally:
                        _release_run_scoped_references(
                            runnable_configs,
                            runtime_ctx,
                            journal,
                        )
                    # 在终端工人任务本身可以收集之前，将图
                    # 表和每台请求数据的参考文献都放入其中。
                    # 诊断回溯可以保留这个帧。 既释
                    # 放日记， 也释放关闭的印章回调。
                    seq_stamper = None
                    journal = None
                    agent = None
                    agent_result = None
                    accessor = None
                    runtime = None
                    runtime_ctx = None
                    rollback_point = None
                    subagent_events = None
                    goal_evaluator_model = None
                    goal_completion = None
                    task_store = None
                    task_info = None
                    pre_run_workspace_snapshot = None
                    delivery_content = None
                    produced_output_paths = None
                    graph_input = {}

                    # 能否持久地完成和最终出版可能取决于外
                    # 部后端，但当地内部管理必须始终运作。
                    record.scheduled_goal_cleanup_pending = False
                    _create_contextless_task(bridge.cleanup(run_id, delay=60))
                    # 保留本地加入/状态路径现有的5分
                    # 钟宽限期，然后发布终端记录，完
                    # 成任务并请求请求数据。 持久运行
                    # 历史仍然通过 RunStore.
                    _create_contextless_task(run_manager.cleanup(run_id))
                    _schedule_terminal_cycle_collection()

                    if lease_cleanup_interrupt is not None:
                        raise lease_cleanup_interrupt

        # 注册工人仍然是业主，直到每个终端和资源
        # 清理都得到解决。绝不取消或解除这项任务。
        finalizer = asyncio.create_task(finalize(), name=f"run-finalization-{run_id}")
        if stream_producer_lease_started:
            transfer_producer_lease = _declared_bridge_method(
                bridge,
                "transfer_producer_lease",
            )
            if transfer_producer_lease is not None:
                transfer_producer_lease(run_id, finalizer)
        await _drain_run_finalization(finalizer, on_host_cancel=interrupt_completion_hook)


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

_GOAL_RUN_HARD_STOP_REASONS = frozenset({"token_capped", "loop_capped"})
# 以错误结束运行， 然后再进行最后的回复: 目标没
# 有评估者呼叫就站了下来， 因为没有什么可判断的。
_GOAL_RUN_ERROR_STOP_REASONS = frozenset({_RECURSION_CAPPED_STOP_REASON})


@dataclass(frozen=True)
class _GoalCompletionCandidate:
    goal: GoalState
    conversation_signature: str
    evaluation: GoalEvaluation


def _scheduled_goal_objective(record: RunRecord, scheduled_runtime: Mapping[str, Any] | None) -> str | None:
    if scheduled_runtime is None or scheduled_runtime.get("goal_objective") is None:
        return None
    metadata = record.metadata or {}
    if not record.user_id or scheduled_runtime.get("user_id") != record.user_id or scheduled_runtime.get("task_id") != metadata.get("scheduled_task_id") or scheduled_runtime.get("occurrence_id") != metadata.get("scheduled_task_run_id"):
        raise ValueError("Scheduled goal authority does not match the admitted occurrence")
    objective = metadata.get("scheduled_goal_objective")
    if not isinstance(objective, str) or objective != scheduled_runtime.get("goal_objective"):
        raise ValueError("Scheduled goal snapshot does not match the admitted objective")
    return objective


async def _install_scheduled_goal(*, checkpointer: Any, accessor: CheckpointStateAccessor, thread_id: str, goal: GoalState) -> None:
    if checkpointer is None:
        raise RuntimeError("Scheduled goals require a checkpointer")
    async with goal_thread_lock(thread_id), _checkpoint_thread_lock(thread_id):
        checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
        if checkpoint is not None:
            if _read_checkpoint_goal(checkpoint) is not None or any(_is_visible_message(message) for message in await _materialized_checkpoint_messages(accessor, thread_id)):
                raise GoalWriteConflict("A scheduled goal requires a fresh conversation")
        await write_thread_goal(checkpointer, thread_id, goal, as_node="scheduled_goal", create_if_missing=True, expected_checkpoint_id=_checkpoint_id(checkpoint))


async def _clear_scheduled_goal(*, goal: GoalState, record: RunRecord, run_manager: RunManager, bridge: StreamBridge | None, checkpointer: Any, owned_admission: bool = False) -> None:
    """Release only this occurrence's goal under a real run/checkpoint slot."""
    try:
        reservation = _checkpoint_thread_lock(record.thread_id) if owned_admission else run_manager.reserve_thread_operation(record.thread_id, kind=ThreadOperationKind.checkpoint_write, user_id=record.user_id)
        async with goal_thread_lock(record.thread_id), reservation:
            if owned_admission and not await run_manager.owns_active_admission(record):
                return
            checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}})
            if checkpoint is None or not _goal_instance_matches(goal, _read_checkpoint_goal(checkpoint)) or record.ownership_lost:
                return
            values = await write_thread_goal(checkpointer, record.thread_id, None, as_node="scheduled_goal", expected_checkpoint_id=_checkpoint_id(checkpoint))
            if bridge is not None:
                await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
    except (GoalWriteConflict, ConflictError):
        return


async def clear_recovered_scheduled_goal(record: RunRecord, *, run_manager: RunManager, checkpointer: Any) -> None:
    """Clean an idle recovered occurrence; an admitted new run wins safely.

    Verify durable owner/thread/timestamp/objective identity before acquiring
    the existing checkpoint reservation. Busy threads defer to worker preflight.
    No ORM writer transaction spans a checkpointer write.
    """
    metadata = record.metadata or {}
    objective = metadata.get("scheduled_goal_objective")
    if checkpointer is None or not record.user_id or not isinstance(objective, str):
        return
    try:
        timestamp = canonical_run_created_at(record.created_at)
        expected = build_goal_state(objective, now=timestamp)
        source = await run_manager.scheduled_goal_source(record.thread_id, user_id=record.user_id, created_at=timestamp, objective=expected["objective"])
        if source is None or source.run_id != record.run_id:
            return
        await _clear_scheduled_goal(goal=expected, record=record, run_manager=run_manager, bridge=None, checkpointer=checkpointer)
    except Exception:
        logger.warning("Unable to remove recovered scheduled goal for run %s; preserving it for guarded worker preflight", record.run_id, exc_info=True)


async def _clear_stale_scheduled_goal(*, record: RunRecord, run_manager: RunManager, bridge: StreamBridge, checkpointer: Any) -> None:
    """Before a new turn, remove a provably terminal predecessor's goal only."""
    if checkpointer is None or not record.user_id:
        return
    async with goal_thread_lock(record.thread_id), _checkpoint_thread_lock(record.thread_id):
        checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}})
        current = _read_checkpoint_goal(checkpoint) if checkpoint is not None else None
        if current is None:
            return
        try:
            created_at = canonical_run_created_at(current.get("created_at", ""))
        except (TypeError, ValueError):
            return
        if current.get("created_at") != created_at:
            # 只有这种犬科代表由预定安装器发
            # 射。等效的用户时间戳不是出处。
            return
        try:
            source = await run_manager.scheduled_goal_source(record.thread_id, user_id=record.user_id, created_at=created_at, objective=current["objective"])
        except Exception as exc:
            # 闲置恢复可以推迟清理，但新运行不能继承一个
            # 未经验证的目标。 保留取消和检查点保持完整。
            raise RuntimeError("Scheduled goal recovery could not verify the existing goal's ownership. Agent execution did not start; the goal was preserved.") from exc
        if source is None or not await run_manager.owns_active_admission(record):
            return
        try:
            values = await write_thread_goal(checkpointer, record.thread_id, None, as_node="scheduled_goal_recovery", expected_checkpoint_id=_checkpoint_id(checkpoint))
            await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
        except GoalWriteConflict:
            return


async def _clear_completed_goal(
    *,
    candidate: _GoalCompletionCandidate,
    record: RunRecord,
    run_manager: RunManager,
    bridge: StreamBridge,
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
) -> None:
    """Clear only the evaluated goal after the run has successfully finalized."""
    try:
        # 终端状态已释放了运行的允许。 使用与其他运行
        # 外的作者检查点相同的持久保留。 已经承认新运行
        # 的对等方获胜， 即使它还没有写出任何检查点。
        async with (
            goal_thread_lock(record.thread_id),
            run_manager.reserve_thread_operation(record.thread_id, kind=ThreadOperationKind.checkpoint_write, user_id=record.user_id),
        ):
            checkpoint_tuple = await _call_checkpointer_method(
                checkpointer,
                "aget_tuple",
                "get_tuple",
                {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}},
            )
            if checkpoint_tuple is None:
                logger.debug("Skipping goal completion for run %s: checkpoint is unavailable", record.run_id)
                return
            # 完全平等是有意的:即使相同目标更新也必须赢得清理。
            if _read_checkpoint_goal(checkpoint_tuple) != candidate.goal:
                logger.debug("Skipping goal completion for run %s: goal snapshot changed", record.run_id)
                return
            messages = await _materialized_checkpoint_messages(accessor, record.thread_id)
            if visible_conversation_signature(messages) != candidate.conversation_signature:
                logger.debug("Skipping goal completion for run %s: visible conversation changed", record.run_id)
                return
            if record.status != RunStatus.success or record.abort_event.is_set() or record.ownership_lost:
                logger.debug(
                    "Skipping goal completion for run %s: status=%s, aborted=%s, ownership_lost=%s",
                    record.run_id,
                    record.status.value,
                    record.abort_event.is_set(),
                    record.ownership_lost,
                )
                return
            # 时间簿记可在评估后提前检查点。
            # 比较上面的入球/对话，然后警惕被打得呆呆地写作。
            # 所录入地同检查点为相分明，或有不相分。
            values = await write_thread_goal(
                checkpointer,
                record.thread_id,
                None,
                as_node="goal_evaluator",
                expected_checkpoint_id=_checkpoint_id(checkpoint_tuple),
                outcome=build_goal_outcome(candidate.goal, candidate.evaluation, reply_message_id=latest_visible_assistant_message_id(messages)),
            )
            await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
    except GoalWriteConflict:
        logger.debug("Skipping goal completion for run %s: checkpoint changed before the goal write", record.run_id)
        return
    except ConflictError:
        return


def _checkpoint_id(checkpoint_tuple: Any) -> str | None:
    config = getattr(checkpoint_tuple, "config", {}) or {}
    configurable = config.get("configurable", {}) if isinstance(config, dict) else {}
    checkpoint_id = configurable.get("checkpoint_id") if isinstance(configurable, dict) else None
    if isinstance(checkpoint_id, str):
        return checkpoint_id
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    if isinstance(checkpoint, dict) and isinstance(checkpoint.get("id"), str):
        return checkpoint["id"]
    return None


def _goal_instance_matches(left: GoalState | None, right: GoalState | None) -> bool:
    if not left or not right:
        return False
    same_status = left.get("status") == right.get("status") == "active"
    same_objective = left.get("objective") == right.get("objective")
    same_created_at = left.get("created_at") == right.get("created_at")
    return same_status and same_objective and same_created_at


async def _materialized_checkpoint_messages(accessor: CheckpointStateAccessor, thread_id: str) -> list[Any]:
    """Read ``messages`` through the mode-matched accessor.

    Raw ``channel_values`` reads see a sentinel in delta mode; only a
    materialized read reconstructs the list.  Raw checkpoint tuples remain
    valid for tuple-level metadata (checkpoint id, ``pending_writes``).
    """
    snapshot = await accessor.aget({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    values = getattr(snapshot, "values", None) or {}
    messages = values.get("messages") if isinstance(values, dict) else None
    return list(messages) if isinstance(messages, list) else []


def _read_checkpoint_goal(checkpoint_tuple: Any) -> GoalState | None:
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    channel_values = checkpoint.get("channel_values", {}) if isinstance(checkpoint, dict) else {}
    raw_goal = channel_values.get("goal") if isinstance(channel_values, dict) else None
    return copy.deepcopy(raw_goal) if isinstance(raw_goal, dict) else None


def _has_durable_goal_turn_receipt(checkpoint_tuple: Any, messages: list[Any]) -> bool:
    """Return true when a completed visible assistant turn is safely checkpointed.

    ``pending_writes`` is the durability signal: a ``CheckpointTuple`` carries no
    ``tasks`` field (those live on a ``StateSnapshot``), so the presence of any
    queued writes is what tells us the turn is still in flight.
    """
    if _checkpoint_id(checkpoint_tuple) is None:
        return False
    if getattr(checkpoint_tuple, "pending_writes", None):
        return False
    visible_messages = []
    for message in messages:
        if _is_visible_message(message) and message_to_text(message).strip():
            visible_messages.append(message)
    if not visible_messages:
        return False
    return _message_type(visible_messages[-1]) == "ai"


def _ends_on_human_input_request(messages: list[Any]) -> bool:
    """Return true when the turn ended on a Human Input Card the user has not answered.

    ``ask_clarification`` and the sandbox network prompt put the request in a
    ToolMessage artifact and end the graph there, so it sits in the trailing run of
    tool results. Continuing would tell the agent to keep going while the question is
    still open, so the evaluator is not asked.
    """
    for message in reversed(messages):
        if _message_type(message) != "tool":
            return False
        artifact = message.get("artifact") if isinstance(message, dict) else getattr(message, "artifact", None)
        human_input = artifact.get("human_input") if isinstance(artifact, Mapping) else None
        if isinstance(human_input, Mapping) and human_input.get("kind") == "human_input_request":
            return True
    return False


def _stand_down_reason(goal: GoalState, evaluation: GoalEvaluation, no_progress_count: int) -> str | None:
    if evaluation["satisfied"]:
        return None
    if evaluation["blocker"] != "goal_not_met_yet":
        return f"blocked:{evaluation['blocker']}"
    # 默认的盖子镜像 should_continue_goal
    # 因此两个出入口功能就一个没有这些字段的入球令达成一致。
    if int(goal.get("continuation_count", 0)) >= int(goal.get("max_continuations", DEFAULT_MAX_GOAL_CONTINUATIONS)):
        return "max_continuations_reached"
    if no_progress_count >= int(goal.get("max_no_progress_continuations", DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS)):
        return "no_progress_detected"
    return None


async def _persist_goal_evaluation(
    *,
    bridge: StreamBridge,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    goal: GoalState,
    evaluation: GoalEvaluation,
    no_progress_count: int,
    continuation_count: int | None = None,
    stand_down_reason: str | None = None,
    evidence_signature: str = "",
    operation_progress: dict[str, Any] | None = None,
) -> GoalState | None:
    try:
        async with goal_thread_lock(thread_id):
            checkpoint_tuple = await _call_checkpointer_method(
                checkpointer,
                "aget_tuple",
                "get_tuple",
                {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            )
            if checkpoint_tuple is None:
                return None
            current_goal = _read_checkpoint_goal(checkpoint_tuple)
            if current_goal is None or not _goal_instance_matches(goal, current_goal):
                return None
            # 防御: 从锁内新鲜的 current_goal 计算出
            # continuation_count。呼叫者从可能悬
            # 空的球门快照中计算出来。 赛车续作可能已经撞倒了计数。
            if continuation_count is not None:
                current_count = int(current_goal.get("continuation_count", 0))
                continuation_count = max(continuation_count, current_count + 1)
            expected_checkpoint_id = _checkpoint_id(checkpoint_tuple)
            updated_goal = attach_goal_evaluation(
                current_goal,
                evaluation,
                run_id=run_id,
                continuation_count=continuation_count,
                no_progress_count=no_progress_count,
                stand_down_reason=stand_down_reason,
                evidence_signature=evidence_signature,
                operation_progress=operation_progress,
            )
            values = await write_thread_goal(
                checkpointer,
                thread_id,
                updated_goal,
                as_node="goal_evaluator",
                expected_checkpoint_id=expected_checkpoint_id,
            )
        await bridge.publish(run_id, "values", serialize(values, mode="values"))
        return updated_goal
    except GoalWriteConflict:
        return None
    except Exception:
        logger.warning("Could not persist goal evaluation for thread %s", thread_id, exc_info=True)
        return None


async def _reread_goal_and_checkpoint(checkpointer: Any, thread_id: str) -> tuple[GoalState | None, Any]:
    """Re-read the goal and latest checkpoint together for a concurrency re-check."""
    goal = await read_thread_goal(checkpointer, thread_id)
    checkpoint_tuple = await _call_checkpointer_method(
        checkpointer,
        "aget_tuple",
        "get_tuple",
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
    )
    return goal, checkpoint_tuple


async def _prepare_goal_continuation_input(
    *,
    bridge: StreamBridge,
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    model_name: str | None,
    app_config: AppConfig | None,
    evaluator_model_factory: Any | None = None,
    abort_event: asyncio.Event | None = None,
    user_id: str | None = None,
    deerflow_trace_id: str | None = None,
    task_store: Any | None = None,
    extensions: Any | None = None,
    run_stop_reason: str | None = None,
    interaction_policy: RunInteractionPolicy | None = None,
    expected_goal: GoalState | None = None,
    verdict_callback: Callable[[GoalState, GoalEvaluation, str | None], None] | None = None,
    usage_callback: Callable[[list[dict[str, int | str | None]]], None] | None = None,
) -> dict[str, Any] | _GoalCompletionCandidate | None:
    """Return a continuation input or a completion candidate for finalization.

    NOTE: The re-reads below catch a racing user message or ``/goal clear``
    before we queue a continuation. Goal writes then serialize per thread and
    pass the checkpoint id they read from, so stale evaluator writes stand down
    instead of clobbering a newer goal change.
    """
    if checkpointer is None:
        return None
    if abort_event is not None and abort_event.is_set():
        return None

    try:
        goal = await read_thread_goal(checkpointer, thread_id)
    except Exception:
        logger.warning("Could not read goal for thread %s after run %s", thread_id, run_id, exc_info=True)
        return None
    if not goal or goal.get("status") != "active":
        return None
    if expected_goal is not None and not _goal_instance_matches(expected_goal, goal):
        return None

    async def _persist(
        goal: GoalState,
        evaluation: GoalEvaluation,
        no_progress_count: int,
        *,
        stand_down_reason: str | None = None,
        continuation_count: int | None = None,
    ) -> GoalState | None:
        """Record the evaluation against the still-current goal instance."""
        updated = await _persist_goal_evaluation(
            bridge=bridge,
            checkpointer=checkpointer,
            thread_id=thread_id,
            run_id=run_id,
            goal=goal,
            evaluation=evaluation,
            no_progress_count=no_progress_count,
            continuation_count=continuation_count,
            stand_down_reason=stand_down_reason,
            evidence_signature=evidence_signature,
            operation_progress=operation_progress,
        )
        if updated is not None and verdict_callback is not None:
            verdict_callback(updated, evaluation, stand_down_reason)
        return updated

    try:
        checkpoint_tuple = await _call_checkpointer_method(
            checkpointer,
            "aget_tuple",
            "get_tuple",
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        )
        if checkpoint_tuple is None:
            return None
        checkpoint_id_before = _checkpoint_id(checkpoint_tuple)
        messages = await _materialized_checkpoint_messages(accessor, thread_id)
        conversation_signature_before = visible_conversation_signature(messages)
        evidence_signature = latest_visible_assistant_signature(messages)
        operation_progress = observe_goal_operations(goal, messages)

        if run_stop_reason in _GOAL_RUN_ERROR_STOP_REASONS:
            # 检查了第一:否则该站会读作缺失收据或花费
            # 评估员的电话，视最后一条消息的文本而定。
            # 保持领先于评估部门: run_agent 的分级限用呼叫员通过
            # evaluator_model_factory 或 usage_callback.
            evaluation = GoalEvaluation(
                satisfied=False,
                blocker="run_failed",
                reason="The run reached its step limit before finishing.",
                evidence_summary="",
            )
            no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress)
            await _persist(goal, evaluation, no_progress_count, stand_down_reason=run_stop_reason)
            return None

        if _ends_on_human_input_request(messages):
            # 电话智能体询问用户。继续会让它
            # 继续运行，而问题仍在屏幕上打开。
            evaluation = GoalEvaluation(
                satisfied=False,
                blocker="needs_user_input",
                reason="The turn ended on a question to the user that has not been answered.",
                evidence_summary="",
            )
            no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress)
            await _persist(goal, evaluation, no_progress_count, stand_down_reason=_stand_down_reason(goal, evaluation, no_progress_count))
            return None

        if not _has_durable_goal_turn_receipt(checkpoint_tuple, messages):
            evaluation = GoalEvaluation(
                satisfied=False,
                blocker="run_failed",
                reason="No durable assistant end-of-turn receipt was available.",
                evidence_summary="",
            )
            no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress)
            await _persist(goal, evaluation, no_progress_count, stand_down_reason="no_durable_end_of_turn")
            return None

        if abort_event is not None and abort_event.is_set():
            return None
    except Exception:
        logger.warning("Could not prepare goal evaluation for thread %s after run %s", thread_id, run_id, exc_info=True)
        return None

    try:
        evaluator_model = evaluator_model_factory() if evaluator_model_factory is not None else None
        for attempt in range(2):
            try:
                evaluation = await evaluate_goal_completion(
                    goal,
                    messages,
                    model=evaluator_model,
                    model_name=model_name,
                    app_config=app_config,
                    thread_id=thread_id,
                    user_id=user_id,
                    deerflow_trace_id=deerflow_trace_id,
                    task_store=task_store,
                    extensions=extensions,
                    interaction_policy=interaction_policy,
                    usage_callback=usage_callback,
                )
                break
            except GoalEvaluationFormatError:
                if attempt:
                    raise
                if abort_event is not None and abort_event.is_set():
                    return None
                current_goal, current_checkpoint = await _reread_goal_and_checkpoint(checkpointer, thread_id)
                if not _goal_instance_matches(goal, current_goal) or current_checkpoint is None:
                    return None
                if _checkpoint_id(current_checkpoint) != checkpoint_id_before or visible_conversation_signature(await _materialized_checkpoint_messages(accessor, thread_id)) != conversation_signature_before:
                    return None
                if abort_event is not None and abort_event.is_set():
                    return None
                logger.info("Retrying one malformed goal evaluation for thread %s after run %s", thread_id, run_id)
    except Exception as exc:
        logger.warning("Goal evaluator failed for thread %s after run %s", thread_id, run_id, exc_info=True)
        if abort_event is not None and abort_event.is_set():
            return None
        # 记录失败， 如其它站点一样。 否则目标会保留先前运行
        # 的判断， 或者没有。 只有例外类型被存储: a 提
        # 供方错误消息可以携带请求细节， 并且追踪记录在上方。
        evaluation = GoalEvaluation(
            satisfied=False,
            blocker="run_failed",
            reason=f"The goal evaluator did not return a verdict ({type(exc).__name__}).",
            evidence_summary="",
        )
        no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress)
        await _persist(goal, evaluation, no_progress_count, stand_down_reason="evaluator_failed")
        return None
    if abort_event is not None and abort_event.is_set():
        return None

    no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress)

    # 重新检查评价员运行时，目标或可见的对话都没有改变—
    # —用户信息或 /goal 明确的赛跑评价必须获胜。
    try:
        current_goal, current_checkpoint_tuple = await _reread_goal_and_checkpoint(checkpointer, thread_id)
    except Exception:
        logger.warning("Could not re-check goal state for thread %s after evaluation", thread_id, exc_info=True)
        return None

    if not _goal_instance_matches(goal, current_goal) or current_checkpoint_tuple is None:
        return None

    checkpoint_changed = _checkpoint_id(current_checkpoint_tuple) != checkpoint_id_before
    messages_changed = visible_conversation_signature(await _materialized_checkpoint_messages(accessor, thread_id)) != conversation_signature_before
    if checkpoint_changed or messages_changed:
        await _persist(current_goal, evaluation, no_progress_count, stand_down_reason="thread_changed_after_evaluation")
        return None

    if evaluation["satisfied"]:
        if verdict_callback is not None:
            verdict_callback(current_goal, evaluation, None)
        return _GoalCompletionCandidate(copy.deepcopy(current_goal), conversation_signature_before, evaluation)

    stand_down_reason = _stand_down_reason(goal, evaluation, no_progress_count)
    if stand_down_reason is None and run_stop_reason in _GOAL_RUN_HARD_STOP_REASONS:
        # 两名警卫都保持安全状态穿过隐藏的弯道
        # 尊重硬站而不是重新进入同样的运行预算。
        stand_down_reason = run_stop_reason
    if stand_down_reason is not None or not should_continue_goal(goal, evaluation, no_progress_count=no_progress_count):
        await _persist(goal, evaluation, no_progress_count, stand_down_reason=stand_down_reason)
        return None

    # 被计算续作前已建:消息被重编为运行 pii_redaction
    # 下，而一个编辑错误会像评估员的重编错误那样
    # 失败检查，因此原始目标和理由从未发送，预算也没有用完。
    try:
        continuation_message = make_goal_continuation_message(goal, evaluation, pii_redaction=getattr(app_config, "pii_redaction", None))
    except Exception as exc:
        logger.warning("Could not redact the goal continuation for thread %s after run %s", thread_id, run_id, exc_info=True)
        # 只有例外类型被存储:错误消息可以引用文本。
        evaluation = GoalEvaluation(
            satisfied=False,
            blocker="run_failed",
            reason=f"The goal continuation could not be redacted ({type(exc).__name__}).",
            evidence_summary="",
        )
        await _persist(goal, evaluation, compute_no_progress_count(goal, evaluation, evidence_signature=evidence_signature, operation_progress=operation_progress), stand_down_reason="evaluator_failed")
        return None

    next_count = int(goal.get("continuation_count", 0)) + 1
    updated_goal = await _persist(goal, evaluation, no_progress_count, continuation_count=next_count)
    if updated_goal is None:
        return None

    # 最终的后卫:上面的坚持于检查点id上被撞倒了，所以
    # 只有可见的对话签名才有意义地检测出赛车用户在此转弯。
    try:
        latest_goal, latest_checkpoint_tuple = await _reread_goal_and_checkpoint(checkpointer, thread_id)
    except Exception:
        logger.warning("Could not verify queued goal continuation for thread %s", thread_id, exc_info=True)
        return None
    if not _goal_instance_matches(updated_goal, latest_goal) or latest_checkpoint_tuple is None:
        return None
    if visible_conversation_signature(await _materialized_checkpoint_messages(accessor, thread_id)) != conversation_signature_before:
        # 不许通过 continuation_count 此处:上面已写
        # 明， next_count. 重新通过 next_count
        # 将会使 _persist_goal_evaluation赛事警
        # 卫#4088将这一写作视为 "current_count" 撞
        # 倒后再加一个+1,默不作声地重复计算这一单一的继续尝试，以对抗
        # 继续预算，即使它被搁置，但仍未交付。
        # 它使已经承诺的数没有受到影响，与这
        # 个功能中所有其他的站点呼叫站点匹配。
        await _persist(
            latest_goal,
            evaluation,
            no_progress_count,
            stand_down_reason="thread_changed_before_continuation",
        )
        return None

    logger.info(
        "Run %s continuing thread %s for active goal (%d/%d)",
        run_id,
        thread_id,
        updated_goal.get("continuation_count", next_count),
        updated_goal.get("max_continuations", 0),
    )
    return {"messages": [continuation_message]}


def _is_edit_replay_run(record: RunRecord) -> bool:
    metadata = record.metadata or {}
    return metadata.get("replay_kind") == "edit"


async def _ensure_finalizing_before_edit_failure(run_manager: RunManager, record: RunRecord) -> None:
    if _is_edit_replay_run(record) and not record.finalizing:
        await run_manager.set_finalizing(record.run_id, True)


async def _publish_restored_checkpoint_values(
    *,
    bridge: StreamBridge,
    run_id: str,
    accessor: CheckpointStateAccessor | None,
    thread_id: str,
) -> None:
    if accessor is None:
        return
    snapshot = await accessor.aget({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    values = getattr(snapshot, "values", None)
    if isinstance(values, dict):
        await bridge.publish(run_id, "values", serialize(values, mode="values"))


@dataclass(frozen=True)
class RollbackPoint:
    """Materialized pre-run state used to restore the thread after cancellation.

    Raw checkpoint blobs cannot reconstruct Delta-channel messages (their
    checkpoints omit the materialized value), so rollback preserves those
    messages plus delta mode's materialized non-message state in addition to
    the raw pending writes.
    """

    config: dict[str, Any]
    state_values: dict[str, Any]
    messages: tuple[Any, ...]
    metadata: dict[str, Any]
    pending_writes: tuple[tuple[str, str, Any], ...]


async def _capture_rollback_point(
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
    read_config: dict[str, Any],
) -> RollbackPoint | None:
    """Materialize the pre-run checkpoint state and its raw pending writes.

    Returns ``None`` when the thread has no checkpoint yet; the caller keeps
    the existing delete/reset rollback contract for that case.
    """
    snapshot = await accessor.aget(read_config)
    snapshot_config = getattr(snapshot, "config", None) or {}
    configurable = snapshot_config.get("configurable") or {}
    if not configurable.get("checkpoint_id"):
        return None
    checkpoint_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", snapshot_config)
    raw_values = getattr(snapshot, "values", None) or {}
    messages = raw_values.get("messages") if isinstance(raw_values, dict) else None
    state_values = copy.deepcopy({key: value for key, value in raw_values.items() if key != "messages"}) if accessor.mode == "delta" and isinstance(raw_values, dict) else {}
    return RollbackPoint(
        config={
            "configurable": {
                "thread_id": configurable.get("thread_id"),
                "checkpoint_ns": configurable.get("checkpoint_ns") or "",
                "checkpoint_id": configurable.get("checkpoint_id"),
            }
        },
        state_values=state_values,
        messages=tuple(messages or ()),
        metadata=dict(getattr(snapshot, "metadata", None) or {}),
        pending_writes=tuple(getattr(checkpoint_tuple, "pending_writes", ()) or ()),
    )


def _complete_state_replacement_values(
    *,
    mutation_graph: Any,
    selected_values: dict[str, Any],
    current_values: dict[str, Any],
    run_id: str,
    operation: str,
) -> dict[str, Any]:
    """Build a whole-state replacement through the graph's effective schema."""
    writable_fields = graph_writable_channels(mutation_graph)
    reducer_fields = graph_reducer_channels(mutation_graph)
    if writable_fields is None or reducer_fields is None:
        raise RuntimeError(f"Run {run_id} could not inspect the state schema for {operation}")

    replacement_values: dict[str, Any] = {}
    for field_name in writable_fields:
        if field_name in selected_values:
            replacement = copy.deepcopy(selected_values[field_name])
        elif field_name in current_values:
            # LangGraph 没有公开的"未设置频道"更新。 新鲜
            # 频道在存在时会暴露其默认的策略(例如 [] / QQ);
            # 任择和无法构造的频道重设为 None.
            channel = mutation_graph.channels.get(field_name)
            replacement = copy.deepcopy(channel.get()) if channel is not None and channel.is_available() else None
        else:
            continue
        replacement_values[field_name] = Overwrite(replacement) if field_name in reducer_fields else replacement
    return replacement_values


def _is_resume_command_input(graph_input: Any) -> bool:
    """Identify requests that need to preserve interrupted execution position."""
    return isinstance(graph_input, Command) and graph_input.resume is not None


class CheckpointResumeRejected(RuntimeError):
    """Checkpoint preparation was rejected before any state write."""


async def _linearize_delta_checkpoint_resume(
    *,
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
    config: dict[str, Any],
    thread_id: str,
    run_id: str,
    resume_command: bool = False,
) -> list[Any] | None:
    """Replace a delta-mode checkpoint fork with an equivalent linear write.

    Resuming from an older checkpoint forks the lineage, and in ``delta`` mode
    the fork's state cannot be materialized correctly: the delta history walk
    collects **every** ``pending_writes`` entry stored on each on-path
    ancestor, but a shared parent also carries the writes of the sibling child
    that was abandoned. Those writes are replayed into the fork, so the run
    starts from a message list that still contains the answer it was supposed
    to replace — regenerating in a branched thread surfaced this as the old
    assistant message reappearing beside the new one after a reload (#4458).
    Reproduced on postgres, sqlite, and the in-memory saver; ``full`` mode is
    unaffected because its checkpoints carry complete ``channel_values`` and
    need no replay.

    The upstream contract (`BaseCheckpointSaver.get_delta_channel_history` and
    the savers overriding it) is where write-to-child ownership belongs, so
    this does not reimplement it. Instead the fork is expressed as what it
    means: materialize the requested checkpoint's state and write it with
    replace semantics on the **current head**, which has no other children,
    then run linearly. Every materialized channel is restored; channels that
    exist only on the newer head are reset to their schema default (or
    ``None`` when the channel has no constructible default). The abandoned
    turn stays in checkpoint history as the rewritten head's ancestry.

    The owner's current goal and continuation budget survive replay; the old
    achievement record cannot certify the new answer. Full mode applies that
    policy through the run input after scheduled-goal preflight instead.

    Returns the materialized messages when the resume was linearized, or
    ``None`` when there was nothing to do (full mode, no checkpoint selector,
    a non-root namespace, or a selector that already names the head). Failures
    propagate: silently falling back to the fork would persist the corrupted
    history this exists to prevent. The worker call site holds
    ``_checkpoint_thread_lock`` across rollback capture and this rewrite; do
    not reacquire that non-reentrant lock inside this helper.
    """
    if checkpointer is None or accessor.mode != "delta":
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    checkpoint_id = configurable.get("checkpoint_id")
    if not isinstance(checkpoint_id, str) or not checkpoint_id:
        return None
    if configurable.get("checkpoint_ns"):
        # 子图名空间有自己的行系。 网关只选择
        # 根检查点，所以留下其他任何未被触及。
        return None

    head_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    head = await accessor.aget(head_config)
    if _checkpoint_id(head) == checkpoint_id:
        # 选择头部已经是线性的——还没有兄弟会存在。
        return None

    source_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": checkpoint_id}}
    snapshot = await accessor.aget(source_config)
    values = getattr(snapshot, "values", None) or {}
    messages = values.get("messages") if isinstance(values, dict) else None
    if not isinstance(messages, list):
        raise RuntimeError(f"Run {run_id} could not materialize resume checkpoint {checkpoint_id}")
    # 等待发送无法在仅重写状态时幸存到任何输入形状。
    # 恢复命令还需要保留分支触发执行位置;
    # 新的输入可能重新生成这些节点。 请检查所选
    # 状态和将覆盖的头部。 合成输入项没有工作。
    for location, checkpoint_config, inspected_snapshot in (("selected", source_config, snapshot), ("head", head.config, head)):
        inspected_id = checkpoint_config["configurable"]["checkpoint_id"]
        checkpoint_tuple = await accessor.aget_tuple(checkpoint_config)
        if checkpoint_tuple is None:
            raise CheckpointResumeRejected(f"Run {run_id} could not inspect pending execution for {location} checkpoint {inspected_id} while resuming checkpoint {checkpoint_id}")
        pending_nodes = tuple(sorted(node for node in (getattr(inspected_snapshot, "next", None) or ()) if node != "__start__")) if resume_command else ()
        if (checkpoint_tuple.checkpoint.get("channel_values") or {}).get("__pregel_tasks") or pending_nodes:
            pending_detail = f" for {pending_nodes}" if pending_nodes else ""
            raise CheckpointResumeRejected(
                f"Run {run_id} cannot resume an older delta checkpoint {checkpoint_id}: the {location} checkpoint {inspected_id} has pending execution{pending_detail}. "
                "Resume pending work from the latest checkpoint; to regenerate completed work, submit new input from the latest checkpoint."
            )
    head_config["metadata"] = checkpoint_agent_binding_metadata(getattr(snapshot, "metadata", None))

    # 通过会话的有效计划写入， 这样每个应用程序和
    # 中间软件通道都可以被恢复。 缩小通道需要覆盖，
    # 以取代它们已经合并的值， 而不是再次合并。
    mutation_graph = build_state_mutation_graph("checkpoint_resume", accessor.mode, graph_state_schema(getattr(accessor, "graph", None)))
    selected_values = dict(values)
    head_values = getattr(head, "values", None) or {}
    head_values = dict(head_values) if isinstance(head_values, dict) else {}
    selected_values["goal"] = head_values.get("goal")
    selected_values["goal_outcome"] = None
    replacement_values = _complete_state_replacement_values(
        mutation_graph=mutation_graph,
        selected_values=selected_values,
        current_values=head_values,
        run_id=run_id,
        operation="checkpoint resume",
    )

    mutation_accessor = CheckpointStateAccessor.bind(mutation_graph, checkpointer, mode=accessor.mode)
    await mutation_accessor.aupdate(head_config, replacement_values, as_node="checkpoint_resume")
    configurable.pop("checkpoint_id", None)
    configurable.pop("checkpoint_map", None)
    logger.info("Run %s linearized a delta-mode resume of checkpoint %s onto thread %s", run_id, checkpoint_id, thread_id)
    return list(messages)


async def _rollback_to_pre_run_checkpoint(
    *,
    accessor: CheckpointStateAccessor | None,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    rollback_point: RollbackPoint | None,
    snapshot_capture_failed: bool,
) -> bool:
    """Restore the complete pre-run state and report whether it completed.

    Full mode forks the captured pre-run checkpoint and overwrites messages;
    all other channels inherit from that parent. Delta mode cannot safely fork
    once the cancelled path has attached writes to the same parent, so it
    replaces every captured channel on the current head instead. Both writes
    use a state-only mutation graph whose synthetic ``rollback_restore`` node
    finishes immediately and schedules no agent work.
    """
    if checkpointer is None:
        logger.info("Run %s rollback requested but no checkpointer is configured", run_id)
        return False

    if snapshot_capture_failed:
        logger.warning("Run %s rollback skipped: pre-run checkpoint capture failed", run_id)
        return False

    if rollback_point is None:
        await _call_checkpointer_method(checkpointer, "adelete_thread", "delete_thread", thread_id)
        logger.info("Run %s rollback reset thread %s to empty state", run_id, thread_id)
        return True

    configurable = rollback_point.config.get("configurable", {})
    if not configurable.get("checkpoint_id"):
        logger.warning("Run %s rollback skipped: pre-run checkpoint has no checkpoint id", run_id)
        return False

    if accessor is None:
        # 实际无法达到:一个回滚点只能通过绑
        # 定的接取器来捕捉。 保持故障关闭。
        logger.warning("Run %s rollback skipped: agent accessor unavailable", run_id)
        return False

    # 编译会话有效的计划，使中间由软件分解的通道能够生存
    # (基数 ThreadState 回退将静静地下降)
    # them).
    mutation_graph = build_state_mutation_graph("rollback_restore", accessor.mode, graph_state_schema(getattr(accessor, "graph", None)))
    mutation_accessor = CheckpointStateAccessor.bind(mutation_graph, checkpointer, mode=accessor.mode)
    if accessor.mode == "delta":
        # 三角洲回滚叉与检查点恢复一样有写自有问题:
        # 被捕获的父方现在从被取消的兄弟姐妹那里
        # 携带写自。 将当前头部的线性恢复到此位置。
        restore_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        current = await accessor.aget(restore_config)
        raw_current_values = getattr(current, "values", None) or {}
        current_values = dict(raw_current_values) if isinstance(raw_current_values, dict) else {}
        selected_values = copy.deepcopy(rollback_point.state_values)
        selected_values["messages"] = list(rollback_point.messages)
        replacement_values = _complete_state_replacement_values(
            mutation_graph=mutation_graph,
            selected_values=selected_values,
            current_values=current_values,
            run_id=run_id,
            operation="rollback",
        )
    else:
        restore_config = {
            **rollback_point.config,
            "configurable": dict(rollback_point.config.get("configurable", {})),
        }
        replacement_values = {"messages": Overwrite(list(rollback_point.messages))}

    restore_config["metadata"] = checkpoint_agent_binding_metadata(rollback_point.metadata)

    restored_config = await mutation_accessor.aupdate(
        restore_config,
        replacement_values,
        as_node="rollback_restore",
    )
    if not isinstance(restored_config, dict):
        raise RuntimeError(f"Run {run_id} rollback restore returned invalid config: expected dict")
    restored_configurable = restored_config.get("configurable", {})
    if not isinstance(restored_configurable, dict):
        raise RuntimeError(f"Run {run_id} rollback restore returned invalid config payload")
    restored_checkpoint_id = restored_configurable.get("checkpoint_id")
    if not restored_checkpoint_id:
        raise RuntimeError(f"Run {run_id} rollback restore did not return checkpoint_id")

    pending_writes = rollback_point.pending_writes
    if not pending_writes:
        return True

    writes_by_task: dict[str, list[tuple[str, Any]]] = {}
    for item in pending_writes:
        if not isinstance(item, (tuple, list)) or len(item) != 3:
            raise RuntimeError(f"Run {run_id} rollback failed: pending_write is not a 3-tuple: {item!r}")
        task_id, channel, value = item
        if not isinstance(channel, str):
            raise RuntimeError(f"Run {run_id} rollback failed: pending_write has non-string channel: task_id={task_id!r}, channel={channel!r}")
        writes_by_task.setdefault(str(task_id), []).append((channel, value))

    for task_id, writes in writes_by_task.items():
        await _call_checkpointer_method(
            checkpointer,
            "aput_writes",
            "put_writes",
            restored_config,
            writes,
            task_id=task_id,
        )
    return True


def _new_checkpoint_marker() -> dict[str, str]:
    marker = empty_checkpoint()
    return {"id": marker["id"], "ts": marker["ts"]}


def _bump_channel_version(checkpointer: Any, current_version: Any) -> Any:
    """Return a strictly-different next version for a checkpoint channel.

    DB-backed LangGraph savers (PostgresSaver / v4 SqliteSaver blob layout)
    persist channel blobs keyed by ``channel_versions[<channel>]``, so the
    new value MUST differ from the prior value. We delegate to the
    checkpointer's ``get_next_version`` when available — that is the canonical
    versioning scheme each saver picks (int, monotonic float, or
    UUID-shaped string). When the checkpointer doesn't expose it (or it
    returns ``None``/an unchanged value), fall back to a defensive bump that
    still guarantees inequality.
    """
    get_next_version = getattr(checkpointer, "get_next_version", None)
    if callable(get_next_version):
        try:
            next_version = get_next_version(current_version, None)
        except Exception:
            next_version = None
        if next_version is not None and next_version != current_version:
            return next_version
        # 掉到防守的起伏处

    if isinstance(current_version, bool):
        # ``bool`` 是 ``int`` 的子类。将
        # True/False 当作1/0,而不是加入布尔本身，它
        # 无论如何都会产生一整分，但通过一条让读者惊讶的路径。
        return int(current_version) + 1
    if isinstance(current_version, int):
        return current_version + 1
    if isinstance(current_version, float):
        # 匹配 LangGraph默认浮点数版本( monotonic grace)。
        return current_version + 1.0
    if isinstance(current_version, str):
        try:
            return str(int(current_version) + 1)
        except ValueError:
            return f"{current_version}.1"
    return 1


def _checkpoint_identity(ckpt_tuple: Any | None, checkpoint: dict[str, Any]) -> str | None:
    tuple_config = getattr(ckpt_tuple, "config", {}) or {}
    tuple_configurable = tuple_config.get("configurable", {}) if isinstance(tuple_config, dict) else {}
    if isinstance(tuple_configurable, dict):
        checkpoint_id = tuple_configurable.get("checkpoint_id")
        if isinstance(checkpoint_id, str) and checkpoint_id:
            return checkpoint_id
    checkpoint_id = checkpoint.get("id")
    return checkpoint_id if isinstance(checkpoint_id, str) and checkpoint_id else None


def _checkpoint_namespace(ckpt_tuple: Any | None) -> str:
    tuple_config = getattr(ckpt_tuple, "config", {}) or {}
    tuple_configurable = tuple_config.get("configurable", {}) if isinstance(tuple_config, dict) else {}
    checkpoint_ns = tuple_configurable.get("checkpoint_ns", "") if isinstance(tuple_configurable, dict) else ""
    return checkpoint_ns if isinstance(checkpoint_ns, str) else ""


def _graph_input_messages(graph_input: Any | None) -> list[Any]:
    if not isinstance(graph_input, dict):
        return []
    messages = graph_input.get("messages")
    if isinstance(messages, list):
        return messages
    if isinstance(messages, tuple):
        return list(messages)
    return []


def _title_generation_state(channel_values: dict[str, Any], graph_input: Any | None) -> dict[str, Any]:
    state = dict(channel_values)
    messages = state.get("messages")
    if not messages:
        fallback_messages = _graph_input_messages(graph_input)
        if fallback_messages:
            state["messages"] = fallback_messages
    return state


def valid_duration_entry(run_id: Any, duration_seconds: Any) -> bool:
    """Check that (run_id, duration_seconds) is a well-formed duration entry."""
    return isinstance(run_id, str) and bool(run_id) and isinstance(duration_seconds, int) and not isinstance(duration_seconds, bool)


RUN_MESSAGE_IDS_METADATA_KEY = "run_message_ids"


def valid_run_message_id_entry(message_id: Any, run_id: Any) -> bool:
    """Check that a persisted legacy message-to-run attribution is well formed."""
    return isinstance(message_id, str) and bool(message_id) and isinstance(run_id, str) and bool(run_id)


async def persist_run_history_metadata(
    *,
    checkpointer: Any,
    thread_id: str,
    durations: dict[str, int] | None = None,
    message_run_ids: dict[str, str] | None = None,
) -> bool:
    """Merge validated run history indexes into a metadata-only checkpoint.

    Durations accumulate so the history fast path can serve every known turn
    from the latest checkpoint. Legacy AI-message attributions are persisted
    alongside them for every audited AI ID, including boundary fallbacks whose
    event lookup was exhaustively empty. The full mapping is deliberate: it is
    both the exact-attribution cache and the negative-result coverage proof.
    While the materialized message set at the head remains unchanged, later
    reads query only uncached IDs. This metadata-only merge retains existing
    entries, so compaction timing or historical migration may leave stale IDs;
    reads ignore them because they only consult IDs in the materialized history.
    """
    duration_updates = {run_id: max(0, duration_seconds) for run_id, duration_seconds in (durations or {}).items() if valid_duration_entry(run_id, duration_seconds)}
    message_run_id_updates = {message_id: run_id for message_id, run_id in (message_run_ids or {}).items() if valid_run_message_id_entry(message_id, run_id)}
    if not duration_updates and not message_run_id_updates:
        return False

    ckpt_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    async with _checkpoint_thread_lock(thread_id):
        for _attempt in range(3):
            ckpt_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
            if ckpt_tuple is None:
                return False

            checkpoint = dict(getattr(ckpt_tuple, "checkpoint", {}) or {})
            metadata = dict(getattr(ckpt_tuple, "metadata", {}) or {})
            raw_run_durations = metadata.get("run_durations")
            run_durations = {key: value for key, value in raw_run_durations.items() if valid_duration_entry(key, value)} if isinstance(raw_run_durations, dict) else {}
            raw_message_run_ids = metadata.get(RUN_MESSAGE_IDS_METADATA_KEY)
            run_message_ids = {message_id: run_id for message_id, run_id in raw_message_run_ids.items() if valid_run_message_id_entry(message_id, run_id)} if isinstance(raw_message_run_ids, dict) else {}
            changed_durations = {run_id: duration for run_id, duration in duration_updates.items() if run_durations.get(run_id) != duration}
            changed_message_run_ids = {message_id: run_id for message_id, run_id in message_run_id_updates.items() if run_message_ids.get(message_id) != run_id}
            if not changed_durations and not changed_message_run_ids:
                return False

            run_durations.update(changed_durations)
            run_message_ids.update(changed_message_run_ids)
            parent_checkpoint_id = _checkpoint_identity(ckpt_tuple, checkpoint)
            latest_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
            latest_checkpoint = dict(getattr(latest_tuple, "checkpoint", {}) or {}) if latest_tuple is not None else {}
            if _checkpoint_identity(latest_tuple, latest_checkpoint) != parent_checkpoint_id:
                continue

            checkpoint.update(_new_checkpoint_marker())
            metadata["source"] = "update"
            prev_step = metadata.get("step")
            metadata["step"] = (prev_step + 1) if isinstance(prev_step, int) else 1
            metadata["run_durations"] = run_durations
            if run_message_ids:
                metadata[RUN_MESSAGE_IDS_METADATA_KEY] = run_message_ids
            else:
                metadata.pop(RUN_MESSAGE_IDS_METADATA_KEY, None)
            metadata["writes"] = {
                "runtime_run_duration": {
                    "run_ids": sorted(changed_durations),
                    "message_ids": sorted(changed_message_run_ids),
                }
            }

            checkpoint_ns = _checkpoint_namespace(ckpt_tuple)
            write_config = {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": parent_checkpoint_id,
                }
            }
            await _call_checkpointer_method(
                checkpointer,
                "aput",
                "put",
                write_config,
                checkpoint,
                metadata,
                {},
            )
            return True
    return False


async def persist_run_durations(
    *,
    checkpointer: Any,
    thread_id: str,
    durations: dict[str, int],
) -> bool:
    """Merge validated run durations into a metadata-only checkpoint."""
    return await persist_run_history_metadata(
        checkpointer=checkpointer,
        thread_id=thread_id,
        durations=durations,
    )


async def _persist_run_duration(
    *,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    duration_seconds: int,
) -> None:
    """Persist one completed run duration in the thread checkpoint metadata."""
    await persist_run_durations(
        checkpointer=checkpointer,
        thread_id=thread_id,
        durations={run_id: duration_seconds},
    )


async def _ensure_interrupted_title(*, checkpointer: Any, thread_id: str, app_config: AppConfig | None, graph_input: Any | None = None) -> str | None:
    """Persist a local fallback title for interrupted first-turn runs.

    Returns the title that is now persisted (existing or newly written), or
    ``None`` when no checkpoint is available or no title text can be derived.
    Idempotent: re-invoking against a checkpoint that already carries a title
    short-circuits without writing a new checkpoint.
    """
    from deerflow.agents.middlewares.title_middleware import TitleMiddleware

    middleware = TitleMiddleware(app_config=app_config) if app_config is not None else TitleMiddleware()
    ckpt_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    for _attempt in range(3):
        ckpt_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
        checkpoint = copy.deepcopy(getattr(ckpt_tuple, "checkpoint", {}) or {}) if ckpt_tuple is not None else empty_checkpoint()
        channel_values = dict(checkpoint.get("channel_values", {}) or {})
        existing_title = channel_values.get("title")
        if existing_title:
            return existing_title

        result = middleware._generate_title_result(_title_generation_state(channel_values, graph_input), allow_partial_exchange=True)
        title = result.get("title") if isinstance(result, dict) else None
        if not title:
            return None

        # ``empty_checkpoint()`` 每次都会创造出新鲜的id;只有真
        # 正的tuple携带一个足够稳定的身份来进行 Stale-snapshot 比较。
        base_identity = _checkpoint_identity(ckpt_tuple, checkpoint) if ckpt_tuple is not None else None
        latest_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
        latest_checkpoint = copy.deepcopy(getattr(latest_tuple, "checkpoint", {}) or {}) if latest_tuple is not None else empty_checkpoint()
        latest_identity = _checkpoint_identity(latest_tuple, latest_checkpoint) if latest_tuple is not None else None
        if base_identity is None:
            if latest_identity is not None:
                continue
        elif latest_identity != base_identity:
            continue

        checkpoint = latest_checkpoint
        channel_values = dict(checkpoint.get("channel_values", {}) or {})
        existing_title = channel_values.get("title")
        if existing_title:
            return existing_title

        channel_values["title"] = title
        marker = _new_checkpoint_marker()
        checkpoint.update({"id": marker["id"], "ts": marker["ts"], "channel_values": channel_values})

        # 弹出 ``channel_versions["title"]`` 并宣布这个凸起
        # ``new_versions`` 这么说 DB- 后援储蓄者(SqliteSaver v4 /
        # PostgresSaver)实际上坚持新的blob——那些被保护者所包围的地道 ``channel_values``
        # 从 ``put`` 并只为列表中的频道写入 blobs ``new_versions``。
        # 遗留的单表 sqlite 保护程序忽略了 ``new_versions`` 并插入
        # 快照使该路径适用两种存储布局。逻辑与同一文件的
        # _rollback_to_pre_run_checkpoint 对应。
        channel_versions = dict(checkpoint.get("channel_versions", {}) or {})
        next_title_version = _bump_channel_version(checkpointer, channel_versions.get("title"))
        channel_versions["title"] = next_title_version
        checkpoint["channel_versions"] = channel_versions

        metadata = dict(getattr(latest_tuple, "metadata", {}) or {})
        metadata["source"] = "update"
        prev_step = metadata.get("step")
        metadata["step"] = (prev_step + 1) if isinstance(prev_step, int) else 1
        metadata["writes"] = {"runtime_interrupt_title": {"title": title}}

        checkpoint_ns = _checkpoint_namespace(latest_tuple)
        # 父为检查点，此作由-无父为生
        # 的活字会断绝德尔塔-频道回放
        # 祖先(并截断全模历史行走).
        write_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": checkpoint_ns, "checkpoint_id": latest_identity}}
        await _call_checkpointer_method(
            checkpointer,
            "aput",
            "put",
            write_config,
            checkpoint,
            metadata,
            {"title": next_title_version},
        )
        return title

    return None


def _lg_mode_to_sse_event(mode: str) -> str:
    """Map LangGraph internal stream_mode name to SSE event name.

    LangGraph's ``astream(stream_mode="messages")`` produces message
    tuples.  The SSE protocol calls this ``messages-tuple`` when the
    client explicitly requests it, but the default SSE event name used
    by LangGraph Platform is simply ``"messages"``.
    """
    # 所有 LG 模式映射 1:1至 SSE 事件名称——"消息"保留"消息".
    return mode


def _error_fallback_message_from_metadata(metadata: dict[str, Any], content: Any) -> str:
    detail = metadata.get("error_detail")
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    reason = metadata.get("error_reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    if isinstance(content, str) and content.strip():
        return content.strip()[:2000]
    return "LLM provider failed after retries"


def _message_id(obj: Any) -> str | None:
    """Best-effort extraction of a stable message id from a message-like object."""
    msg_id = getattr(obj, "id", None)
    if isinstance(msg_id, str) and msg_id:
        return msg_id
    if isinstance(obj, dict):
        raw = obj.get("id")
        if isinstance(raw, str) and raw:
            return raw
    return None


def _try_extract_from_message(obj: Any, pre_existing_ids: set[str] | None = None) -> str | None:
    """Try to extract fallback marker from a single message object or dict.

    Messages whose id appears in ``pre_existing_ids`` are skipped — those are
    history checkpointed by a *prior* run on this thread and any fallback
    marker on them was already accounted for when that earlier run finished.
    Without this filter, a single past run that ended with a fallback marker
    would mark every subsequent run on the same thread as ``error``, because
    LangGraph replays the full message history through ``stream_mode="values"``.
    """
    if pre_existing_ids:
        msg_id = _message_id(obj)
        if msg_id is not None and msg_id in pre_existing_ids:
            return None

    additional_kwargs = getattr(obj, "additional_kwargs", None)
    if isinstance(additional_kwargs, dict) and additional_kwargs.get("deerflow_error_fallback"):
        return _error_fallback_message_from_metadata(additional_kwargs, getattr(obj, "content", None))

    if isinstance(obj, dict):
        nested_kwargs = obj.get("additional_kwargs")
        if isinstance(nested_kwargs, dict) and nested_kwargs.get("deerflow_error_fallback"):
            return _error_fallback_message_from_metadata(nested_kwargs, obj.get("content"))
    return None


def _extract_llm_error_fallback_message(value: Any, pre_existing_ids: set[str] | None = None) -> str | None:
    """Find LLM fallback markers in streamed LangGraph chunks.

    Error fallback messages returned by model-call middleware are not guaranteed
    to pass through LLM end callbacks, but they do appear in graph state chunks.

    Messages whose id appears in ``pre_existing_ids`` are ignored — they are
    history from prior runs on the same thread (LangGraph replays the full
    messages channel in ``stream_mode="values"`` chunks), and any error
    fallback in that history was already resolved when its run finished.
    """
    # 快道:由 stream_mode ="值"所
    # 出出出的巨大状态块具有顶级"消息"列表，只扫描
    # 该列表避免了昂贵的深度重现为大型状态地道克。
    if isinstance(value, dict):
        messages = value.get("messages")
        if isinstance(messages, (list, tuple)):
            for msg in messages:
                result = _try_extract_from_message(msg, pre_existing_ids)
                if result is not None:
                    return result
            # 回退标记附在消息通道 AI 的一条消息
            # 上。它永远不会出现在其它地方的值块中。
            return None
        # 没有顶级"消息"——这很可能是一个"更
        # 新"块(由节点名键入的小字节). 倒入
        # 深行走，对于这些有效载荷来说是便宜的。

    # 深行更新 / 消息 / tuple / 列表模式。
    # 有效载荷很小， 因此在此可以接受完全的重现。
    seen: set[int] = set()

    def walk(obj: Any) -> str | None:
        oid = id(obj)
        if oid in seen:
            return None
        seen.add(oid)

        result = _try_extract_from_message(obj, pre_existing_ids)
        if result is not None:
            return result

        if isinstance(obj, dict):
            for item in obj.values():
                result = walk(item)
                if result is not None:
                    return result
            return None

        if isinstance(obj, (list, tuple, set)):
            for item in obj:
                result = walk(item)
                if result is not None:
                    return result
        return None

    return walk(value)


def _collect_pre_existing_message_ids(values: Any) -> set[str]:
    """Collect stable message IDs from graph-materialized channel values."""
    if not isinstance(values, dict):
        return set()
    messages = values.get("messages")
    if not isinstance(messages, (list, tuple)):
        return set()
    return {message_id for message in messages if (message_id := _message_id(message)) is not None}


def _unpack_stream_item(
    item: Any,
    lg_modes: list[str],
    stream_subgraphs: bool,
) -> tuple[str | None, Any, tuple[str, ...]]:
    """Unpack a multi-mode or subgraph stream item into (mode, chunk, namespace).

    ``namespace`` is the subgraph namespace tuple LangGraph prefixes onto each
    frame when ``subgraphs=True``; it is empty for root-graph frames. Delegated
    subagent graphs inherit the parent's checkpoint namespace (see
    ``subagents/executor.py``), so their frames arrive here with a non-empty
    namespace and must not be mistaken for root frames.

    Returns ``(None, None, ())`` if the item cannot be parsed.
    """
    if stream_subgraphs:
        if isinstance(item, tuple) and len(item) == 3:
            ns, mode, chunk = item
            namespace = tuple(str(part) for part in ns) if isinstance(ns, (list, tuple)) else (str(ns),)
            return str(mode), chunk, namespace
        if isinstance(item, tuple) and len(item) == 2:
            mode, chunk = item
            return str(mode), chunk, ()
        return None, None, ()

    if isinstance(item, tuple) and len(item) == 2:
        mode, chunk = item
        return str(mode), chunk, ()

    # 回退: 第一种模式的单元输出
    return lg_modes[0] if lg_modes else None, item, ()


def _compose_sse_event(sse_event: str, namespace: tuple[str, ...]) -> str:
    """Namespace-qualified SSE event name, LangGraph Platform style.

    Root frames keep the bare event name; subgraph frames become
    ``mode|ns1|ns2`` so clients can tell them apart. The LangGraph SDK parses
    exactly this shape (``event.split("|").slice(1)``) and routes
    subagent-namespaced values away from the thread view.
    """
    if not namespace:
        return sse_event
    return "|".join((sse_event, *namespace))


#: 哨兵一代寻找身份还没有错过任何搜索。 在每一代人下面:
# 真实一代，所以它从来没有读作“已经在这个一代人那里要求”的。
_NEVER_LOOKED_UP = -1


def _NO_FEED_WRITES() -> int:  # noqa: N802 — a callable constant, not a class
    """Generation source for a path with no journal: the feed never moves."""
    return 0


class _MessageSeqStamper:
    """Attach each already-persisted message's feed seq to a ``values`` frame.

    A checkpoint carries no seq of its own and loses messages to summarization,
    so a client merging it with the seq-ordered thread feed cannot place a
    surviving old message once the feed's loaded page window no longer reaches
    back to it (#4666). The seq exists in the event store keyed by message
    identity; this carries it to the client and writes nothing back to the
    checkpoint.

    Cost is bounded to frames that introduce identities it has not resolved
    yet: a resolved seq is final (the feed's earliest-seq-wins rule), so it is
    never looked up twice, and in a real run the only frame that pays for a
    query is the one where compaction brings older messages back into view.

    A miss, unlike a hit, is only provisional. A message this run produces
    reaches a frame before ``RunJournal`` flushes it, so it legitimately misses
    and would stay unstamped for the whole run if that answer were kept — the
    long run that then rolls past the history page and compacts is exactly the
    case this stamper exists for. Misses are therefore re-asked, but only once
    the feed has actually gained rows, which *feed_generation* reports; frames
    alone never trigger a retry. A failed lookup is a miss under the same rule,
    so a transient store error costs one generation, not the run.

    An unstamped message needs no seq while it is still streaming: appending it
    at the tail is already its correct position.
    """

    __slots__ = ("_store", "_thread_id", "_user_id", "_seqs", "_missing", "_feed_generation")

    def __init__(self, event_store: Any, thread_id: str, *, feed_generation: Callable[[], int] | None = None) -> None:
        self._store = event_store
        self._thread_id = thread_id
        # 没有一代源(此路径上没有日记),没有任何信息可以
        # 报告一个种子写入，所以一个错失会被缓存而不再在
        # 每个帧被重新请求:一个常数读作"种子没有移动".
        self._feed_generation = feed_generation if feed_generation is not None else _NO_FEED_WRITES
        # 软解一次于构建时间，如工人的写道:一个从未继承过
        # auth上下文var e.g. ). 一个无主
        # 的预定任务)写行，编号为 user_id,因此由
        # 同名的ID来进行搜索过滤，被盖有-或根本不用-
        # 而不是由db商店严格的 AUTO 默认每帧提高。
        user = get_current_user()
        self._user_id: str | None = str(user.id) if user is not None else None
        self._seqs: dict[str, int] = {}
        # 身份 - > 种子生成器其最后一次浏览缺失。
        self._missing: dict[str, int] = {}

    async def stamp(self, payload: Any) -> Any:
        if self._store is None or not isinstance(payload, Mapping):
            return payload
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            return payload

        identities = [message_identity(m) if isinstance(m, Mapping) else None for m in messages]
        # 在搜索前读取， 永远不要读取: 写入中
        # 后， 就会通过错误记录的生成， 从而
        # 重新显示。 反向命令可以隐藏这样的写。
        generation = self._feed_generation()
        unresolved = {i for i in identities if i is not None and i not in self._seqs and self._missing.get(i, _NEVER_LOOKED_UP) != generation}
        if unresolved:
            try:
                found = await self._store.get_message_seqs(self._thread_id, sorted(unresolved), user_id=self._user_id)
            except Exception:
                # 定位是一种增强:一个没有后续的客户返
                # 回到自己的命令规则。 绝不会失败它。
                logger.warning("Failed to resolve message seqs for thread %s", self._thread_id, exc_info=True)
                found = {}
            self._seqs.update(found)
            self._missing.update(dict.fromkeys(unresolved - found.keys(), generation))

        stamped = [attach_message_seq(message, seq) if identity is not None and (seq := self._seqs.get(identity)) is not None else message for message, identity in zip(messages, identities, strict=True)]
        return {**payload, "messages": stamped}


def _build_seq_stamper(event_store: Any, thread_id: str, journal: Any) -> _MessageSeqStamper:
    """Build the run's stamper, reading feed writes from *journal*.

    The journal owns the writes that turn a lookup miss into a hit, so it is
    also what can tell the stamper that a cached miss is worth re-asking. A run
    without one has no writer to report, and the stamper falls back to keeping
    its misses.
    """
    return _MessageSeqStamper(
        event_store,
        thread_id,
        feed_generation=(lambda: journal.feed_generation) if journal is not None else None,
    )


async def _publish_stream_item(
    *,
    bridge: Any,
    run_id: str,
    mode: str,
    chunk: Any,
    namespace: tuple[str, ...],
    file_tool_chunk_batcher: Any,
    subagent_events: Any,
    seq_stamper: Any = None,
) -> None:
    """Publish one stream frame, preserving the subgraph namespace.

    A subgraph frame published under a bare event name impersonates the root
    graph: a delegated subagent's ``values`` snapshot then replaces the whole
    thread view in SDK clients and its token chunks flood the parent message
    stream (#4399). Subgraph frames therefore keep their namespace in the event
    name and bypass the root-only consumers (file-tool chunk batcher, subagent
    event persistence — task_* lifecycle events are root frames already).
    """
    sse_event = _compose_sse_event(_lg_mode_to_sse_event(mode), namespace)
    if namespace:
        await bridge.publish(run_id, sse_event, serialize(chunk, mode=mode))
        return
    if file_tool_chunk_batcher is not None and mode != "messages":
        pending_chunks = file_tool_chunk_batcher.finish() if mode == "values" else file_tool_chunk_batcher.flush()
        for publish_chunk in pending_chunks:
            await bridge.publish(run_id, "messages", serialize(publish_chunk, mode="messages"))
    chunks_to_publish = file_tool_chunk_batcher.push(chunk) if mode == "messages" and file_tool_chunk_batcher is not None else [chunk]
    for publish_chunk in chunks_to_publish:
        payload = serialize(publish_chunk, mode=mode)
        if mode == "values" and seq_stamper is not None:
            # 根帧仅: a 子智能体' s快照不属于此
            # 会话的种子命令(上面的命名空间分支返回)。
            payload = await seq_stamper.stamp(payload)
        await bridge.publish(run_id, sse_event, payload)
    if mode == "custom":
        await subagent_events.add(chunk)
