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
from contextlib import asynccontextmanager
from contextvars import Context
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

from langgraph.errors import GraphRecursionError
from langgraph.types import Command, Overwrite
from sinopharm_extension_api.agent_runs import AGENT_RUNS_CONTEXT_KEY

from sinopharm.agents.goal_state import GoalEvaluation, GoalState
from sinopharm.agents.interaction_policy import RunInteractionPolicy, resolve_run_interaction_policy
from sinopharm.agents.middlewares.input_sanitization_middleware import neutralize_untrusted_tags
from sinopharm.config.app_config import AppConfig
from sinopharm.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY, BrowserRunPreferences
from sinopharm.config.database_config import CheckpointChannelMode
from sinopharm.constants import CONVERSATION_READER_CONTEXT_KEY, HR_DATABASE_READER_KEY, TOOL_RESULTS_DIRNAME
from sinopharm.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY, execution_scope
from sinopharm.mcp_scope import (
    THREAD_INCARNATION_CONTEXT_KEY,
)
from sinopharm.runtime.checkpoint_mode import (
    aensure_checkpoint_mode_compatible,
    inject_checkpoint_mode,
)
from sinopharm.runtime.checkpoint_state import (
    CheckpointStateAccessor,
)
from sinopharm.runtime.context_keys import (
    CHECKPOINT_AGENT_NAME_METADATA_KEY,
    CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
    DEFAULT_AGENT_NAME_METADATA_VALUE,
    PROJECT_CONTEXT_KEY,
)
from sinopharm.runtime.goal import (
    GoalEvaluationFormatError,
    GoalWriteConflict,
    _call_checkpointer_method,
    build_goal_state,
    compute_no_progress_count,
    create_goal_evaluator_model,
    evaluate_goal_completion,
    latest_visible_assistant_signature,
    make_goal_continuation_message,
    read_thread_goal,
    should_continue_goal,
    visible_conversation_signature,
)
from sinopharm.runtime.goal_progress import observe_goal_operations
from sinopharm.runtime.runs.stream_cleanup import close_agent_stream
from sinopharm.runtime.serialization import serialize
from sinopharm.runtime.stream_bridge import StreamBridge
from sinopharm.runtime.stream_modes import normalize_stream_modes, to_langgraph_stream_modes
from sinopharm.runtime.user_context import get_effective_user_id, resolve_runtime_user_id
from sinopharm.sandbox.lease import register_sandbox_prewarm_cleanup
from sinopharm.scheduler.runtime import SCHEDULER_CAPABILITY_CONTEXT_KEY, SchedulerRunCapability
from sinopharm.trace_context import SINOPHARM_TRACE_METADATA_KEY, ensure_trace_id
from sinopharm.tracing import inject_langfuse_metadata
from sinopharm.utils.assembly_io import run_assembly
from sinopharm.workspace_changes import capture_workspace_snapshot, get_changed_output_paths, record_workspace_changes
from sinopharm.workspace_changes.types import WorkspaceSnapshot

from .delivery_result import _DELIVERY_INCOMPLETE_ERROR as _DELIVERY_INCOMPLETE_ERROR
from .delivery_result import _RECURSION_CAPPED_LISTED_OUTPUTS as _RECURSION_CAPPED_LISTED_OUTPUTS
from .delivery_result import _delivery_content_with_outputs as _delivery_content_with_outputs
from .delivery_result import _delivery_error as _delivery_error
from .delivery_result import _empty_delivery_content as _empty_delivery_content
from .delivery_result import _presented_path_covers_output as _presented_path_covers_output
from .delivery_result import _recursion_capped_message as _recursion_capped_message
from .manager import RunManager, RunRecord, RunStartOutcome
from .naming import resolve_root_run_name
from .run_checkpoint import (
    _DELIVERY_RECEIPT_RETRY_DELAYS_SECONDS,
    _EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
    _capture_rollback_point,
    _checkpoint_id,
    _checkpoint_thread_lock,
    _ensure_finalizing_before_edit_failure,
    _ensure_interrupted_title,
    _is_edit_replay_run,
    _is_resume_command_input,
    _linearize_delta_checkpoint_resume,
    _persist_run_duration,
    _publish_restored_checkpoint_values,
    _rollback_to_pre_run_checkpoint,
)
from .run_checkpoint import RUN_MESSAGE_IDS_METADATA_KEY as RUN_MESSAGE_IDS_METADATA_KEY
from .run_checkpoint import CheckpointResumeRejected as CheckpointResumeRejected
from .run_checkpoint import RollbackPoint as RollbackPoint
from .run_checkpoint import _bump_channel_version as _bump_channel_version
from .run_checkpoint import _checkpoint_identity as _checkpoint_identity
from .run_checkpoint import _new_checkpoint_marker as _new_checkpoint_marker
from .run_checkpoint import persist_run_durations as persist_run_durations
from .run_checkpoint import persist_run_history_metadata as persist_run_history_metadata
from .run_checkpoint import valid_duration_entry as valid_duration_entry
from .run_checkpoint import valid_run_message_id_entry as valid_run_message_id_entry
from .run_goal import (
    _clear_completed_goal,
    _clear_scheduled_goal,
    _clear_stale_scheduled_goal,
    _ends_on_human_input_request,
    _goal_instance_matches,
    _GoalCompletionCandidate,
    _has_durable_goal_turn_receipt,
    _install_scheduled_goal,
    _materialized_checkpoint_messages,
    _persist_goal_evaluation,
    _reread_goal_and_checkpoint,
    _scheduled_goal_objective,
    _stand_down_reason,
)
from .run_goal import clear_recovered_scheduled_goal as clear_recovered_scheduled_goal
from .run_stream import (
    _SERVER_OWNED_RUNTIME_CONTEXT_KEYS,
    _build_seq_stamper,
    _collect_pre_existing_message_ids,
    _extract_llm_error_fallback_message,
    _LargeFileToolChunkBatcher,
    _lg_mode_to_sse_event,
    _MessageSeqStamper,
    _PartialAssistantResponseAccumulator,
    _publish_stream_item,
    _SubagentEventBuffer,
    _unpack_stream_item,
)
from .run_stream import _compose_sse_event as _compose_sse_event
from .run_stream import _message_id as _message_id
from .run_stream import _try_extract_from_message as _try_extract_from_message
from .schemas import RunStatus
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
        from sinopharm.extensions import EXTENSION_SNAPSHOT_CONTEXT_KEY

        internal_context_keys.add(EXTENSION_SNAPSHOT_CONTEXT_KEY)
    except Exception:
        pass
    try:
        from sinopharm_extension_api import EXTENSION_TASK_STORE_KEY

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


_DELIVERY_RECEIPT_FAILED_ERROR = "Artifact delivery verification failed: terminal delivery receipt could not be persisted"
_RECURSION_CAPPED_STOP_REASON = "recursion_capped"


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
        from sinopharm_extension_api import EXTENSION_TASK_STORE_KEY

        runtime_ctx[EXTENSION_TASK_STORE_KEY] = task_store
    # 发布运行的扩展快照， 因此在图执行( 任务代表
    # 团) 期间发送的工作会绑定同一代的线索智能体，
    # 而不是重读一个可能已被中跑替换的单通。 在
    # 调用器合并后写出， 当缺席时会跳出， 因为这个
    # 主机内部密钥的调用器提供值永远不会具有权威性。
    from sinopharm.extensions import EXTENSION_SNAPSHOT_CONTEXT_KEY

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
    # 增量快照在启动时被冻结。 ``None`` 表示"在这个过程中没有被冻结"(嵌入/测试)并解析了配置默认。
    checkpoint_snapshot_frequency: int | None = None
    # 持久同线受理后调用是活动， 在第一个检查点读取前。 失败与运行结果隔离。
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
    # 可配置参与主智能体选项合并和检查点持续。阅读能力只属于主机拥有的上下文。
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
        from sinopharm.agents.lead_agent.agent import unwrap_agent_graph
    except Exception:
        # 定制工厂必须保持工作， 即使导入主智能体组装类型失败。
        return agent_result
    return unwrap_agent_graph(agent_result)


def _assembled_model_name(agent_result: Any) -> str | None:
    """Return the selected model only for the trusted lead assembly result."""
    try:
        from sinopharm.agents.lead_agent.agent import LeadAgentAssembly
    except Exception:
        return None
    if isinstance(agent_result, LeadAgentAssembly):
        return agent_result.effective_model
    return None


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
    runtime_ctx[SINOPHARM_TRACE_METADATA_KEY] = trace_id
    incoming_metadata = config.get("metadata")
    # 取而代之的是变异通过: 这种映射可以和调用方的请求机构共享。
    merged_metadata = dict(incoming_metadata) if isinstance(incoming_metadata, dict) else {}
    merged_metadata[SINOPHARM_TRACE_METADATA_KEY] = trace_id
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


class _StepOutcome:
    # 多次续跑共享首个根图回退信息，取消或流关闭异常都不能丢失它。
    fallback: str | None = None


async def _stream_run_step(
    input_payload: Any,
    stream_config: RunnableConfig,
    *,
    outcome: _StepOutcome,
    requested_modes,
    thread_id,
    lg_modes,
    stream_subgraphs,
    agent,
    record,
    run_id,
    pre_existing_message_ids,
    seq_stamper,
    bridge,
    partial_assistant_response,
    subagent_events,
) -> None:
    """转发一次运行或续跑的流，保持文件消息合并和子图事件隔离。"""
    file_tool_chunk_batcher = _LargeFileToolChunkBatcher() if "messages-tuple" in requested_modes else None
    try:
        async with _checkpoint_thread_lock(thread_id):
            if len(lg_modes) == 1 and not stream_subgraphs:
                # 单模式且不含子图时，直接处理原始消息块。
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
                            # 自定义事件可能携带子任务数据，按下方规则处理。
                            outcome.fallback = outcome.fallback or _extract_llm_error_fallback_message(chunk, pre_existing_message_ids)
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
            # 多模式或包含子图时，先解析命名空间和流类型。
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
                        # 只有根图模型的错误影响本轮状态，子任务单独报告失败。
                        outcome.fallback = outcome.fallback or _extract_llm_error_fallback_message(chunk, pre_existing_message_ids)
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

    from sinopharm_extension_api import ExtensionData, TaskInfo

    from sinopharm.extensions import get_loaded_extensions
    from sinopharm.extensions.notify import (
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
    outcome = _StepOutcome()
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
            from sinopharm.runtime.journal import RunJournal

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

        # 将可取消的飞行前工作保留在后台任务的终端警卫之下，因此取消不能拖住一个待处理 RunRecord 或溪口用户。
        # 继续保留检查点投影和控制输入。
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
        from sinopharm.extensions import bind_agent_build_extensions
        from sinopharm.runtime.assembly_evidence import capture_assembly, project_assembly_evidence

        with bind_agent_build_extensions(extensions), capture_assembly():
            # 集合出舱: 智能体建筑再入
            # get_available_tools() 可能阻
            # 断 MCP 缓存初始化 —— 它不能拖
            # 住调用事件循环( 出 ) #5172).
            agent_result = await run_assembly(agent_factory, **agent_factory_kwargs)
            agent = _agent_graph(agent_result)
        from sinopharm.agents.lead_agent.agent import LeadAgentAssembly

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
                environment=os.environ.get("SINOPHARM_ENV") or os.environ.get("ENVIRONMENT"),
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
            await _stream_run_step(
                graph_input,
                initial_runnable_config,
                outcome=outcome,
                requested_modes=requested_modes,
                thread_id=thread_id,
                lg_modes=lg_modes,
                stream_subgraphs=stream_subgraphs,
                agent=agent,
                record=record,
                run_id=run_id,
                pre_existing_message_ids=pre_existing_message_ids,
                seq_stamper=seq_stamper,
                bridge=bridge,
                partial_assistant_response=partial_assistant_response,
                subagent_events=subagent_events,
            )
            while not record.abort_event.is_set() and not outcome.fallback and (journal is None or not journal.had_llm_error_fallback):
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
                await _stream_run_step(
                    continuation_input,
                    _continuation_runnable_config(),
                    outcome=outcome,
                    requested_modes=requested_modes,
                    thread_id=thread_id,
                    lg_modes=lg_modes,
                    stream_subgraphs=stream_subgraphs,
                    agent=agent,
                    record=record,
                    run_id=run_id,
                    pre_existing_message_ids=pre_existing_message_ids,
                    seq_stamper=seq_stamper,
                    bridge=bridge,
                    partial_assistant_response=partial_assistant_response,
                    subagent_events=subagent_events,
                )

        record.goal_verdict = final_goal_verdict

        # 8. 最后状况
        await _ensure_stream_producer_lease()
        if record.abort_event.is_set():
            await _finish_cancellation(record.abort_action)
        elif outcome.fallback or (journal is not None and journal.had_llm_error_fallback):
            error_msg = outcome.fallback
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
            # 看守中间的器件，通过剥取 tool_calls 邮票来硬地阻止跑步 stop_reason,以至 runtime.context 后台任务可以在跑步记录上露出:.
            #   loop_detection      -> "loop_capped"
            #   token_budget        -> "token_capped"
            #   safety_finish_reason -> "safety_capped"
            #   subagent_limit       -> "subagent_limit_capped"
            #   model_length_finish_reason -> "model_length_capped"
            #
            # 如果更多的卫士增长 stop_reason 语义，考虑一种出版/收集模式 e.g. 每个卫士中枢器件发布其封顶原因到专用 runtime.context 通道，而后台任务收集最重的/先/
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
                # 被围的后台任务把收据交给声称收货的同伴。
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

                # 永久运行行一直持续到其最终持续时间检查点年)。 对应的网关承认历史迁移来自永久行，而不是这个工作进程的已上演的终端状态。最终结束将让该迁移读取一段未完成的一生，并以此来竞争此作。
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
                        # 即便在限值收件回盘已用完之后， 仍要坚持真正的后台任务结果。 离开一行成功飞行会让租赁回收被改写为合成零收件的错误。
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
                # 只有确认的终端写作或所有权损失才以多工模式释放更新障碍，回通/取消的呼叫不能证明该工作进程已承诺其终端结果。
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
                        from sinopharm.agents.human_input import extract_unanswered_human_input_request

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
                            from sinopharm.runtime.events.terminal import confirm_terminal_event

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
                        from sinopharm.sandbox.lease import release_sandbox_execution_lease_async

                        await release_sandbox_execution_lease_async(runtime_ctx)
                    except Exception:
                        logger.warning("Failed to release sandbox execution lease for run %s", run_id, exc_info=True)
                    except BaseException as exc:
                        # release_async 在重新提出取消之前完成基础清理。 将中断时间推迟至后台任务也放弃了所有其他运行范围参考。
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
                    # 在终端后台任务任务本身可以收集之前，将图表和每台请求数据的参考文献都放入其中。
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

        # 注册后台任务仍然是业主，直到每个终端和资源清理都得到解决。绝不取消或解除这项任务。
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
            # 检查了第一:否则该站会读作缺失收据或花费评估员的调用，视最后一条消息的文本而定。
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
