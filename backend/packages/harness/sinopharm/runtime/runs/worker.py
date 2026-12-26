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


@dataclass(kw_only=True, repr=False, eq=False)
class _RunExecution:
    """单次运行的执行状态。实例只属于当前任务，终态提交和资源释放沿用同一份状态。"""

    bridge: StreamBridge
    run_manager: RunManager
    record: RunRecord
    ctx: RunContext
    agent_factory: Any
    graph_input: dict[str, Any] | Command | None
    config: dict
    thread_incarnation: str | None | object
    stream_modes: list[str] | None
    stream_subgraphs: bool
    interrupt_before: list[str] | Literal["*"] | None
    interrupt_after: list[str] | Literal["*"] | None
    knowledge_scope: dict[str, Any] | None

    def __post_init__(self) -> None:
        """固定本次运行的仓储和扩展快照，初始化所有可能在早退时访问的状态。"""
        self.checkpointer = self.ctx.checkpointer
        self.store = self.ctx.store
        self.event_store = self.ctx.event_store
        self.run_events_config = self.ctx.run_events_config
        self.thread_store = self.ctx.thread_store
        self.terminal_status_kwargs = {"persist": False} if self.event_store is not None else {}
        self.record.terminal_commit_pending = self.event_store is not None

        self.run_id = self.record.run_id
        self.thread_id = self.record.thread_id

        from sinopharm_extension_api import ExtensionData, TaskInfo

        from sinopharm.extensions import get_loaded_extensions

        self.extensions = self.ctx.extensions if self.ctx.extensions is not None else get_loaded_extensions()
        self.task_store: ExtensionData | None = None
        self.task_info: TaskInfo | None = None
        self.deferred_finalization_interrupt: BaseException | None = None
        self.pre_run_checkpoint_id: str | None = None
        self.pre_run_workspace_snapshot: WorkspaceSnapshot | None = None
        self.workspace_changes_user_id: str | None = None
        self.workspace_excluded_dir_names: frozenset[str] | None = None
        self.snapshot_capture_failed = True
        self.outcome = _StepOutcome()
        self.checkpoint_rollback_completed = False
        self.pre_existing_message_ids: set[str] = set()

        self.accessor: CheckpointStateAccessor | None = None
        self.rollback_point: RollbackPoint | None = None
        self.checkpoint_resume_rejected = False
        self.journal = None
        self.partial_assistant_response: _PartialAssistantResponseAccumulator | None = None
        self.seq_stamper: _MessageSeqStamper | None = None
        self.runtime_ctx: dict[str, Any] | None = None
        self.runtime: Any | None = None
        self.agent: Any | None = None
        self.runnable_configs: list[dict[str, Any]] = [self.config]
        self.goal_evaluator_model: Any | None = None
        self.delivery_content: dict[str, Any] | None = None
        self.goal_completion: _GoalCompletionCandidate | None = None
        self.scheduled_goal: GoalState | None = None
        self.final_goal_verdict: dict[str, Any] | None = None
        self.produced_output_paths: list[str] | None = None
        self.terminal_error_frame: dict[str, str] | None = None
        self.persist_completion = False
        self.evidence_execution_started = False
        self.completion_data: dict[str, Any] | None = None
        self.subagent_events: _SubagentEventBuffer | None = None
        self.started = False
        self.stream_producer_lease_started = False

    async def execute(self) -> None:
        """只有成功领取的任务进入执行阶段。早退、异常和取消都必须完成终态清理。"""
        try:
            await self._admit()
            if not self.started:
                return
            await self._begin_task()
            self._install_runtime()
            await self._assemble_agent()
            await self._restore_checkpoint()
            await self._stream()
            await self._commit_outcome()
        except asyncio.CancelledError:
            await self._finish_cancellation(self.record.abort_action)
        except Exception as exc:
            await self._record_failure(exc)
        finally:
            await self._drain_finalizer()

    async def _ensure_stream_producer_lease(self) -> None:
        """首次发布前获取生产者租约，重复调用不重入。"""
        if self.stream_producer_lease_started:
            return
        start_producer_lease = _declared_bridge_method(
            self.bridge,
            "start_producer_lease",
        )
        if start_producer_lease is None:
            return
        tracked = await start_producer_lease(self.run_id)
        if not tracked:
            return
        self.stream_producer_lease_started = True

    async def _finish_cancellation(
        self,
        action: str,
        *,
        restore_checkpoint: bool = True,
    ) -> None:
        """先标记收尾，再依据取消动作决定是否回滚检查点。"""
        if self.record.ownership_lost:
            return
        await self._ensure_stream_producer_lease()
        await self.run_manager.set_finalizing(self.run_id, True)
        if self.record.ownership_lost:
            return
        if action == "rollback":
            self.record.rollback_finalization_pending = self.run_manager.heartbeat_enabled and self.run_manager._store is not None
            await self.run_manager.set_status(
                self.run_id,
                RunStatus.error,
                error="Rolled back by user",
                **({"persist": False} if self.record.rollback_finalization_pending else self.terminal_status_kwargs),
            )
            if self.record.ownership_lost:
                return
            if not restore_checkpoint:
                return
            try:
                self.checkpoint_rollback_completed = await _rollback_to_pre_run_checkpoint(
                    accessor=self.accessor,
                    checkpointer=self.checkpointer,
                    thread_id=self.thread_id,
                    run_id=self.run_id,
                    rollback_point=self.rollback_point,
                    snapshot_capture_failed=self.snapshot_capture_failed,
                )
                logger.info(
                    "Run %s rolled back to pre-run checkpoint %s",
                    self.run_id,
                    self.pre_run_checkpoint_id,
                )
            except Exception:
                logger.warning(
                    "Run %s cancellation rollback failed",
                    self.run_id,
                    exc_info=True,
                )
        else:
            await self.run_manager.set_status(
                self.run_id,
                RunStatus.interrupted,
                **self.terminal_status_kwargs,
            )
            logger.info("Run %s was cancelled", self.run_id)

    async def _admit(self) -> None:
        """注册事件日志、等待同会话的前序任务结束，并原子领取执行权。"""
        normalized_stream_modes = normalize_stream_modes(self.stream_modes)
        self.requested_modes: set[str] = set(normalized_stream_modes)
        self.lg_modes = to_langgraph_stream_modes(normalized_stream_modes)
        if self.event_store is not None:
            from sinopharm.runtime.journal import RunJournal

            self.journal = RunJournal(
                run_id=self.run_id,
                thread_id=self.thread_id,
                event_store=self.event_store,
                track_token_usage=getattr(self.run_events_config, "track_token_usage", True),
                user_id=self.record.user_id,
                progress_reporter=lambda snapshot: self.run_manager.update_run_progress(self.run_id, **snapshot),
            )
            if "messages-tuple" in self.requested_modes:
                self.partial_assistant_response = _PartialAssistantResponseAccumulator()

        if isinstance(self.graph_input, dict) and self.ctx.mcp_task_repo is not None and self.record.user_id is not None:
            try:
                if self.thread_incarnation is _THREAD_INCARNATION_UNSET:
                    raise RuntimeError("MCP task projection requires a server-owned thread incarnation")
                assert self.thread_incarnation is None or isinstance(self.thread_incarnation, str)
                task_rows = await self.ctx.mcp_task_repo.list_by_thread(
                    self.thread_id,
                    user_id=self.record.user_id,
                    thread_incarnation=self.thread_incarnation,
                    limit=20,
                )
                self.graph_input = {
                    **self.graph_input,
                    "background_tasks": _project_background_tasks(task_rows),
                }
            except Exception:
                logger.warning("Run %s: failed to project MCP task state", self.run_id, exc_info=True)

        await self.run_manager.wait_for_prior_finalizing(
            self.thread_id,
            self.run_id,
            abort_event=self.record.abort_event,
        )

        start_outcome = await self.run_manager.try_start(self.run_id)
        if start_outcome is not RunStartOutcome.started:
            if self.record.abort_event.is_set():
                await self._finish_cancellation(
                    self.record.abort_action,
                    restore_checkpoint=False,
                )
            return
        self.started = True

        if self.ctx.on_run_admitted is not None:
            try:
                await self.ctx.on_run_admitted(self.record, self.config)
            except Exception:
                logger.warning("Run admission hook failed for %s (non-fatal)", self.run_id, exc_info=True)

    async def _begin_task(self) -> None:
        """在修改会话前捕获检查点和工作区状态，供回滚及增量确认使用。"""
        from sinopharm_extension_api import ExtensionData, TaskInfo

        from sinopharm.extensions.notify import lead_task_id, notify_task_start

        task_id = lead_task_id(self.run_id)
        if self.extensions.needs_task_store:
            self.task_store = ExtensionData(task_id)

        if self.extensions.has_task_lifecycle:
            self.task_info = TaskInfo(
                task_id=task_id,
                run_id=self.run_id,
                thread_id=self.thread_id,
                kind="lead",
                agent_name=self.record.assistant_id,
            )
            assert self.task_store is not None
            await notify_task_start(
                self.extensions,
                self.task_store,
                self.task_info,
                timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
            )

        if not self.record.ownership_lost and self.thread_store is not None:
            try:
                await self.thread_store.update_status(self.thread_id, "running")
            except Exception:
                logger.debug("Failed to update thread_meta status for %s (non-fatal)", self.thread_id)
        self.mode = self.ctx.checkpoint_channel_mode
        inject_checkpoint_mode(self.config, self.mode)
        self.checkpoint_config = {
            "configurable": {
                "thread_id": self.thread_id,
                "checkpoint_ns": "",
            }
        }
        if self.checkpointer is not None:
            await aensure_checkpoint_mode_compatible(
                self.checkpointer,
                self.checkpoint_config,
                self.mode,
            )
            configurable = self.config["configurable"]
            selected_configurable = {
                "thread_id": self.thread_id,
                "checkpoint_ns": configurable.get("checkpoint_ns", ""),
            }
            for selector_key in ("checkpoint_id", "checkpoint_map"):
                if selector_key in configurable:
                    selected_configurable[selector_key] = configurable[selector_key]
            selected_checkpoint_config = {
                "configurable": selected_configurable,
            }
            if selected_checkpoint_config != self.checkpoint_config:
                await aensure_checkpoint_mode_compatible(
                    self.checkpointer,
                    selected_checkpoint_config,
                    self.mode,
                )

        self.persist_completion = True

        if self.event_store is not None:
            self.workspace_changes_user_id = get_effective_user_id()
            self.workspace_excluded_dir_names = _workspace_excluded_dir_names(self.ctx.app_config)
            try:
                self.pre_run_workspace_snapshot = await capture_workspace_snapshot(
                    self.thread_id,
                    user_id=self.workspace_changes_user_id,
                    extra_excluded_dir_names=self.workspace_excluded_dir_names,
                )
            except Exception:
                logger.warning("Could not capture pre-run workspace snapshot for run %s", self.run_id, exc_info=True)

        await self.bridge.publish(
            self.run_id,
            "metadata",
            {
                "run_id": self.run_id,
                "thread_id": self.thread_id,
            },
        )

    def _install_runtime(self) -> None:
        """把可信的请求上下文和跟踪标识写入本次执行的配置。"""
        from langchain_core.runnables import RunnableConfig
        from langgraph.runtime import Runtime

        self.runtime_ctx = _build_runtime_context(
            self.thread_id,
            self.run_id,
            self.config.get("context"),
            self.ctx.app_config,
            self.task_store,
            self.extensions,
            self.ctx.conversation_reader,
            self.ctx.agent_runs,
            thread_incarnation=self.thread_incarnation,
            scheduler_capability=self.ctx.scheduler_capability,
            hr_database_reader=self.ctx.hr_database_reader,
            browser_preferences=self.ctx.browser_preferences,
        )
        register_sandbox_prewarm_cleanup(self.runtime_ctx)
        if "agent_name" in self.runtime_ctx:
            checkpoint_agent_name = self.runtime_ctx["agent_name"]
        else:
            configurable = self.config.get("configurable")
            checkpoint_agent_name = configurable.get("agent_name") if isinstance(configurable, dict) else None
        checkpoint_metadata = self.config.get("metadata")
        if not isinstance(checkpoint_metadata, dict):
            checkpoint_metadata = {}
            self.config["metadata"] = checkpoint_metadata
        checkpoint_metadata[CHECKPOINT_AGENT_NAME_METADATA_KEY] = DEFAULT_AGENT_NAME_METADATA_VALUE if checkpoint_agent_name is None else checkpoint_agent_name
        _pin_admission_project_context(self.config, self.runtime_ctx)
        if self.knowledge_scope is not None:
            self.runtime_ctx[KNOWLEDGE_SCOPE_RUNTIME_KEY] = execution_scope(self.knowledge_scope)
        self.trace_id = _bind_trace_id(self.config, self.runtime_ctx)
        if self.journal is not None:
            self.runtime_ctx["__run_journal"] = self.journal
        _install_runtime_context(self.config, self.runtime_ctx)
        self.runtime = Runtime(context=cast(Any, self.runtime_ctx), store=self.store)
        self.config.setdefault("configurable", {})["__pregel_runtime"] = self.runtime

        if self.journal is not None:
            self.config.setdefault("callbacks", []).append(self.journal)

        self.config.setdefault("run_name", resolve_root_run_name(self.config, self.record.assistant_id))
        self.initial_runnable_config = RunnableConfig(**self.config)
        self.runnable_configs.append(self.initial_runnable_config)

    def _continuation_runnable_config(self) -> dict[str, Any]:
        """续跑保留同一会话，但从最新的根检查点继续。"""
        from langchain_core.runnables import RunnableConfig

        continuation_config = dict(self.config)
        configurable = dict(continuation_config.get("configurable", {}) or {})
        configurable["checkpoint_ns"] = ""
        configurable.pop("checkpoint_id", None)
        configurable.pop("checkpoint_map", None)
        continuation_config["configurable"] = configurable
        continuation = RunnableConfig(**continuation_config)
        self.runnable_configs.append(continuation)
        return continuation

    async def _assemble_agent(self) -> None:
        """构建智能体并记录实际模型与装配证据。"""
        agent_factory_kwargs: dict[str, Any] = {"config": self.initial_runnable_config}
        if self.ctx.app_config is not None and _agent_factory_supports_app_config(self.agent_factory):
            agent_factory_kwargs["app_config"] = self.ctx.app_config
        from sinopharm.extensions import bind_agent_build_extensions
        from sinopharm.runtime.assembly_evidence import capture_assembly, project_assembly_evidence

        with bind_agent_build_extensions(self.extensions), capture_assembly():
            self.agent_result = await run_assembly(self.agent_factory, **agent_factory_kwargs)
            self.agent = _agent_graph(self.agent_result)
        from sinopharm.agents.lead_agent.agent import LeadAgentAssembly

        if isinstance(self.agent_result, LeadAgentAssembly):
            evidence = project_assembly_evidence(self.agent_result.descriptor, thread_id=self.thread_id, run_id=self.run_id)
            if evidence is not None:
                await self.run_manager.record_assembly_evidence(self.run_id, evidence)

        self.effective_model = _assembled_model_name(self.agent_result) or self.record.model_name
        for trace_config in (self.config, self.initial_runnable_config):
            inject_langfuse_metadata(
                trace_config,
                thread_id=self.thread_id,
                user_id=resolve_runtime_user_id(self.runtime),
                assistant_id=self.record.assistant_id,
                model_name=self.effective_model,
                environment=os.environ.get("SINOPHARM_ENV") or os.environ.get("ENVIRONMENT"),
                deerflow_trace_id=self.trace_id,
            )

        self.accessor = CheckpointStateAccessor.bind(
            self.agent,
            self.checkpointer,
            store=self.store,
            mode=self.mode,
        )

    async def _restore_checkpoint(self) -> None:
        """在会话锁内核对恢复点，保留原有消息和定时目标的归属。"""
        from langchain_core.runnables import RunnableConfig

        if self.checkpointer is not None:
            async with _checkpoint_thread_lock(self.thread_id):
                try:
                    self.rollback_point = await _capture_rollback_point(self.accessor, self.checkpointer, self.checkpoint_config)
                except Exception:
                    logger.warning("Could not capture pre-run checkpoint snapshot for run %s", self.run_id, exc_info=True)
                else:
                    self.snapshot_capture_failed = False
                if self.rollback_point is not None:
                    self.pre_run_checkpoint_id = self.rollback_point.config.get("configurable", {}).get("checkpoint_id")
                    self.pre_existing_message_ids = _collect_pre_existing_message_ids({"messages": list(self.rollback_point.messages)})

                resumed_messages = await _linearize_delta_checkpoint_resume(
                    accessor=self.accessor,
                    checkpointer=self.checkpointer,
                    config=self.config,
                    thread_id=self.thread_id,
                    run_id=self.run_id,
                    resume_command=self.graph_input is None or _is_resume_command_input(self.graph_input),
                )
            if resumed_messages is not None:
                self.pre_existing_message_ids = _collect_pre_existing_message_ids({"messages": list(resumed_messages)})
                self.initial_runnable_config = RunnableConfig(**self.config)
                self.runnable_configs.append(self.initial_runnable_config)

        self.runtime_ctx[CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY] = frozenset(self.pre_existing_message_ids)
        _install_runtime_context(self.config, self.runtime_ctx)

        scheduled_objective = _scheduled_goal_objective(self.record, self.ctx.scheduled_task_runtime)
        if scheduled_objective is not None:
            self.scheduled_goal = build_goal_state(scheduled_objective, now=canonical_run_created_at(self.record.created_at))
            self.record.scheduled_goal_cleanup_pending = True
            self.terminal_status_kwargs["persist"] = False
            try:
                await _install_scheduled_goal(checkpointer=self.checkpointer, accessor=self.accessor, thread_id=self.thread_id, goal=self.scheduled_goal)
            except GoalWriteConflict:
                self.scheduled_goal = None
                self.record.scheduled_goal_cleanup_pending = False
                if self.event_store is None:
                    self.terminal_status_kwargs.pop("persist", None)
                raise

        if self.scheduled_goal is None:
            await _clear_stale_scheduled_goal(record=self.record, run_manager=self.run_manager, bridge=self.bridge, checkpointer=self.checkpointer)

        configurable = self.config.get("configurable", {})
        selected_checkpoint_id = configurable.get("checkpoint_id")
        if self.checkpointer is not None and self.mode == "full" and isinstance(self.graph_input, dict) and isinstance(selected_checkpoint_id, str) and selected_checkpoint_id and not configurable.get("checkpoint_ns"):
            async with _checkpoint_thread_lock(self.thread_id):
                current = await self.accessor.aget(self.checkpoint_config)
                if _checkpoint_id(current) != selected_checkpoint_id:
                    current_values = getattr(current, "values", None) or {}
                    self.graph_input = dict(self.graph_input)
                    if self.graph_input.get("goal") is None:
                        self.graph_input["goal"] = Overwrite(copy.deepcopy(current_values.get("goal")))
                    self.graph_input["goal_outcome"] = None

        if self.effective_model and self.effective_model != self.record.model_name:
            await self.run_manager.update_model_name(self.record.run_id, self.effective_model)

        if self.checkpointer is not None:
            self.agent.checkpointer = self.checkpointer
        if self.store is not None:
            self.agent.store = self.store

        if self.interrupt_before:
            self.agent.interrupt_before_nodes = self.interrupt_before
        if self.interrupt_after:
            self.agent.interrupt_after_nodes = self.interrupt_after

        logger.info("Run %s: streaming with modes %s (requested: %s)", self.run_id, self.lg_modes, self.requested_modes)

    def _capture_goal_verdict(self, evaluated_goal: GoalState, evaluation: GoalEvaluation, stand_down_reason: str | None) -> None:
        """仅记录本次目标的评估，拒绝将已更换会话的结果标成成功。"""
        if self.scheduled_goal is not None and not _goal_instance_matches(self.scheduled_goal, evaluated_goal):
            return
        self.final_goal_verdict = dict(evaluation)
        self.final_goal_verdict["relied_on_assumption"] = bool(evaluation.get("relied_on_assumption", False)) if evaluation["satisfied"] else False
        self.final_goal_verdict["continuations"] = int(evaluated_goal.get("continuation_count", 0))
        if stand_down_reason:
            self.final_goal_verdict["stand_down_reason"] = stand_down_reason
            if stand_down_reason.startswith("thread_changed"):
                self.final_goal_verdict.update(satisfied=False, blocker="missing_evidence", relied_on_assumption=False)

    def _get_goal_evaluator_model(self) -> Any:
        """延迟装载评估模型，在同一轮续跑中复用。"""
        if self.goal_evaluator_model is None:
            self.goal_evaluator_model = create_goal_evaluator_model(
                model_name=self.record.model_name,
                app_config=self.ctx.app_config,
            )
        return self.goal_evaluator_model

    async def _stream(self) -> None:
        """首次执行和目标续跑共用超时预算，子任务事件写入同一次运行。"""
        self.subagent_events = _SubagentEventBuffer(self.event_store, self.thread_id, self.run_id)

        self.seq_stamper = _build_seq_stamper(self.event_store, self.thread_id, self.journal) if "values" in self.requested_modes else None

        if isinstance(self.runtime.context, dict):
            self.runtime.context.pop("stop_reason", None)

        timeout_seconds = self.ctx.browser_preferences.run_timeout_seconds if self.ctx.browser_preferences is not None else None
        async with _run_time_budget(timeout_seconds):
            self.evidence_execution_started = True
            await _stream_run_step(
                self.graph_input,
                self.initial_runnable_config,
                outcome=self.outcome,
                requested_modes=self.requested_modes,
                thread_id=self.thread_id,
                lg_modes=self.lg_modes,
                stream_subgraphs=self.stream_subgraphs,
                agent=self.agent,
                record=self.record,
                run_id=self.run_id,
                pre_existing_message_ids=self.pre_existing_message_ids,
                seq_stamper=self.seq_stamper,
                bridge=self.bridge,
                partial_assistant_response=self.partial_assistant_response,
                subagent_events=self.subagent_events,
            )
            while not self.record.abort_event.is_set() and not self.outcome.fallback and (self.journal is None or not self.journal.had_llm_error_fallback):
                continuation_input = await _prepare_goal_continuation_input(
                    bridge=self.bridge,
                    accessor=self.accessor,
                    checkpointer=self.checkpointer,
                    thread_id=self.thread_id,
                    run_id=self.run_id,
                    model_name=self.record.model_name,
                    app_config=self.ctx.app_config,
                    evaluator_model_factory=self._get_goal_evaluator_model,
                    abort_event=self.record.abort_event,
                    user_id=resolve_runtime_user_id(self.runtime),
                    deerflow_trace_id=self.trace_id,
                    task_store=self.task_store,
                    extensions=self.extensions,
                    run_stop_reason=self.runtime.context.get("stop_reason") if isinstance(self.runtime.context, dict) else None,
                    interaction_policy=resolve_run_interaction_policy(self.config),
                    expected_goal=self.scheduled_goal,
                    verdict_callback=self._capture_goal_verdict,
                    usage_callback=self.journal.record_external_llm_usage_records if self.journal is not None else None,
                )
                if isinstance(continuation_input, _GoalCompletionCandidate):
                    self.goal_completion = continuation_input
                    break
                if continuation_input is None or self.record.abort_event.is_set():
                    break
                await _stream_run_step(
                    continuation_input,
                    self._continuation_runnable_config(),
                    outcome=self.outcome,
                    requested_modes=self.requested_modes,
                    thread_id=self.thread_id,
                    lg_modes=self.lg_modes,
                    stream_subgraphs=self.stream_subgraphs,
                    agent=self.agent,
                    record=self.record,
                    run_id=self.run_id,
                    pre_existing_message_ids=self.pre_existing_message_ids,
                    seq_stamper=self.seq_stamper,
                    bridge=self.bridge,
                    partial_assistant_response=self.partial_assistant_response,
                    subagent_events=self.subagent_events,
                )

    async def _commit_outcome(self) -> None:
        """提交正常或降级结果。终态提交时再次检查是否有并发取消。"""
        self.record.goal_verdict = self.final_goal_verdict

        await self._ensure_stream_producer_lease()
        if self.record.abort_event.is_set():
            await self._finish_cancellation(self.record.abort_action)
        elif self.outcome.fallback or (self.journal is not None and self.journal.had_llm_error_fallback):
            error_msg = self.outcome.fallback
            if error_msg is None and self.journal is not None:
                error_msg = self.journal.llm_error_fallback_message
            error_msg = error_msg or "LLM provider failed after retries"
            await _ensure_finalizing_before_edit_failure(self.run_manager, self.record)
            self.cancel_action = await self.run_manager.set_status_if_not_cancelled(
                self.run_id,
                RunStatus.error,
                error=error_msg,
                **self.terminal_status_kwargs,
            )
            if self.cancel_action is not None:
                await self._finish_cancellation(self.cancel_action)
        else:
            runtime_context = self.runtime.context if isinstance(self.runtime.context, dict) else None
            stop_reason = runtime_context.get("stop_reason") if runtime_context is not None else None
            self.produced_output_paths = await _produced_output_paths(
                self.pre_run_workspace_snapshot,
                thread_id=self.thread_id,
                user_id=self.workspace_changes_user_id,
                extra_excluded_dir_names=self.workspace_excluded_dir_names,
            )
            self.delivery_content = _delivery_content_with_outputs(
                self.journal.get_delivery_content() if self.journal is not None else _empty_delivery_content(),
                self.produced_output_paths,
                pre_run_snapshot=self.pre_run_workspace_snapshot,
            )
            delivery_error = _delivery_error(self.delivery_content)
            self.cancel_action = await self.run_manager.set_status_if_not_cancelled(
                self.run_id,
                RunStatus.error if delivery_error else RunStatus.success,
                error=delivery_error,
                stop_reason=stop_reason,
                goal_verdict=self.record.goal_verdict,
                **self.terminal_status_kwargs,
            )
            if self.cancel_action is not None:
                await self._finish_cancellation(self.cancel_action)

    async def _record_failure(self, exc: Exception) -> None:
        """区分步数耗尽、恢复失败和普通错误，先记终态再发送错误帧。"""
        self.checkpoint_resume_rejected = isinstance(exc, CheckpointResumeRejected)
        error_msg = f"{exc}"
        stop_status_kwargs: dict[str, Any] = {}
        if isinstance(exc, GraphRecursionError) and self.evidence_execution_started:
            logger.warning("Run %s stopped at its step limit: %s", self.run_id, error_msg)
            self.produced_output_paths = await _produced_output_paths(
                self.pre_run_workspace_snapshot,
                thread_id=self.thread_id,
                user_id=self.workspace_changes_user_id,
                extra_excluded_dir_names=self.workspace_excluded_dir_names,
            )
            self.delivery_content = _delivery_content_with_outputs(
                self.journal.get_delivery_content() if self.journal is not None else _empty_delivery_content(),
                self.produced_output_paths,
                pre_run_snapshot=self.pre_run_workspace_snapshot,
            )
            error_msg = _recursion_capped_message(self.config.get("recursion_limit"), self.delivery_content, locale=self.runtime.context.get("locale"))
            if not self.record.abort_event.is_set():
                await _prepare_goal_continuation_input(
                    bridge=self.bridge,
                    accessor=self.accessor,
                    checkpointer=self.checkpointer,
                    thread_id=self.thread_id,
                    run_id=self.run_id,
                    model_name=self.record.model_name,
                    app_config=self.ctx.app_config,
                    abort_event=self.record.abort_event,
                    user_id=resolve_runtime_user_id(self.runtime),
                    deerflow_trace_id=self.trace_id,
                    task_store=self.task_store,
                    extensions=self.extensions,
                    run_stop_reason=_RECURSION_CAPPED_STOP_REASON,
                    interaction_policy=resolve_run_interaction_policy(self.config),
                    expected_goal=self.scheduled_goal,
                    verdict_callback=self._capture_goal_verdict,
                )
                self.record.goal_verdict = self.final_goal_verdict
            stop_status_kwargs = {"stop_reason": _RECURSION_CAPPED_STOP_REASON, "goal_verdict": self.record.goal_verdict}
        elif isinstance(exc, RunTimeLimitReached):
            if self.runtime.context.get("locale") == "zh-CN":
                error_msg = f"已达到单轮最长运行时间（{exc.seconds} 秒）。可在「设置 → 运行限制」调整后继续。"
            else:
                error_msg += " Adjust the limit in Settings → Run limits, then send a message to continue."
            logger.info("Run %s stopped after %d seconds", self.run_id, exc.seconds)
            stop_status_kwargs = {"stop_reason": "run_time_capped"}
        else:
            logger.exception("Run %s failed: %s", self.run_id, error_msg)
        await self._ensure_stream_producer_lease()
        await _ensure_finalizing_before_edit_failure(self.run_manager, self.record)
        self.cancel_action = await self.run_manager.set_status_if_not_cancelled(
            self.run_id,
            RunStatus.error,
            error=error_msg,
            **stop_status_kwargs,
            **self.terminal_status_kwargs,
        )
        if self.cancel_action is not None:
            await self._finish_cancellation(self.cancel_action, restore_checkpoint=not self.checkpoint_resume_rejected)
        elif not self.record.ownership_lost:
            error_frame = {
                "message": error_msg,
                "name": type(exc).__name__,
            }
            if self.record.status not in (RunStatus.pending, RunStatus.running) and getattr(self.record, "terminal_status_persisted", True):
                await self.bridge.publish(
                    self.run_id,
                    "error",
                    error_frame,
                )
            else:
                self.terminal_error_frame = error_frame

    async def _drain_finalizer(self) -> None:
        """将流租约转交给独立清理任务，宿主取消只中断非关键完成回调。"""
        self.completion_hook_task: asyncio.Task[None] | None = None
        self.host_interrupted = False

        def interrupt_completion_hook() -> None:
            self.host_interrupted = True
            if self.completion_hook_task is not None:
                self.completion_hook_task.cancel()

        finalizer = asyncio.create_task(self._finalize(), name=f"run-finalization-{self.run_id}")
        if self.stream_producer_lease_started:
            transfer_producer_lease = _declared_bridge_method(
                self.bridge,
                "transfer_producer_lease",
            )
            if transfer_producer_lease is not None:
                transfer_producer_lease(self.run_id, finalizer)
        await _drain_run_finalization(finalizer, on_host_cancel=interrupt_completion_hook)

    async def _finalize(self) -> None:
        """完成持久化后才能通知外部调用方，任一阶段失败都必须释放资源。"""
        try:
            await self._flush_progress()
            await self._commit_terminal_state()
            await self._update_thread()
            await self._notify_completion()
            await self._close_evidence()
        finally:
            await self._release_resources()

    async def _flush_progress(self) -> None:
        """检查所有权，恢复失败编辑、保存工作区变化并刷出最后一批事件。"""
        if self.record.ownership_lost:
            logger.warning(
                "Skipping durable finalization for run %s because this worker no longer owns its lease",
                self.run_id,
            )

        if not self.record.ownership_lost and _is_edit_replay_run(self.record) and self.record.status != RunStatus.success and not self.checkpoint_resume_rejected:
            if not self.record.finalizing:
                await self.run_manager.set_finalizing(self.run_id, True)
            try:
                if not self.checkpoint_rollback_completed:
                    self.checkpoint_rollback_completed = await _rollback_to_pre_run_checkpoint(
                        accessor=self.accessor,
                        checkpointer=self.checkpointer,
                        thread_id=self.thread_id,
                        run_id=self.run_id,
                        rollback_point=self.rollback_point,
                        snapshot_capture_failed=self.snapshot_capture_failed,
                    )
                if self.checkpoint_rollback_completed:
                    await _publish_restored_checkpoint_values(
                        bridge=self.bridge,
                        run_id=self.run_id,
                        accessor=self.accessor,
                        thread_id=self.thread_id,
                    )
                    logger.info("Run %s edit replay restored pre-run checkpoint %s", self.run_id, self.pre_run_checkpoint_id)
            except Exception:
                logger.warning("Run %s edit replay rollback failed", self.run_id, exc_info=True)

        if not self.record.ownership_lost and self.subagent_events is not None:
            await self.subagent_events.flush()

        if not self.record.ownership_lost and self.event_store is not None and self.pre_run_workspace_snapshot is not None:
            try:
                await record_workspace_changes(
                    self.event_store,
                    self.thread_id,
                    self.run_id,
                    self.pre_run_workspace_snapshot,
                    user_id=self.workspace_changes_user_id,
                    extra_excluded_dir_names=self.workspace_excluded_dir_names,
                )
            except Exception:
                logger.warning("Failed to record workspace changes for run %s", self.run_id, exc_info=True)

        if not self.record.ownership_lost and self.journal is not None:
            if self.record.status == RunStatus.interrupted and self.partial_assistant_response is not None:
                self.journal.record_interrupted_ai_responses(self.partial_assistant_response.messages())
            try:
                await self.journal.flush()
            except Exception:
                logger.warning("Failed to flush journal for run %s", self.run_id, exc_info=True)

            if self.delivery_content is None:
                if self.produced_output_paths is None:
                    self.produced_output_paths = await _produced_output_paths(self.pre_run_workspace_snapshot, thread_id=self.thread_id, user_id=self.workspace_changes_user_id, extra_excluded_dir_names=self.workspace_excluded_dir_names)
                self.delivery_content = _delivery_content_with_outputs(self.journal.get_delivery_content(), self.produced_output_paths, pre_run_snapshot=self.pre_run_workspace_snapshot)
            receipt_persisted = await _persist_delivery_receipt(self.event_store, thread_id=self.thread_id, run_id=self.run_id, content=self.delivery_content)
            if self.produced_output_paths and self.record.status == RunStatus.success and not receipt_persisted:
                await self.run_manager.set_status(self.run_id, RunStatus.error, error=_DELIVERY_RECEIPT_FAILED_ERROR, persist=False)

        if not self.record.ownership_lost and self.journal is not None and self.persist_completion:
            try:
                self.completion_data = self.journal.get_completion_data()
                await self.run_manager.update_finalizing_progress(self.run_id, **self.completion_data)
            except Exception:
                logger.warning("Failed to persist finalizing run progress for %s (non-fatal)", self.run_id, exc_info=True)

    async def _commit_terminal_state(self) -> None:
        """确认终态持久化与定时目标交付，保留回滚和撤销顺序。"""
        if self.started and not self.record.ownership_lost and self.checkpointer is not None and self.record.status == RunStatus.success:
            try:
                created = datetime.fromisoformat(self.record.created_at.replace("Z", "+00:00"))
                updated = datetime.fromisoformat(self.record.updated_at.replace("Z", "+00:00"))
                duration = max(0, int((updated - created).total_seconds()))
                await _persist_run_duration(checkpointer=self.checkpointer, thread_id=self.thread_id, run_id=self.run_id, duration_seconds=duration)
            except Exception:
                logger.debug("Failed to persist run duration for thread %s run %s (non-fatal)", self.thread_id, self.run_id)

        if self.scheduled_goal is not None and not self.record.ownership_lost and self.checkpointer is not None:
            if self.record.abort_event.is_set() and self.record.abort_action == "rollback" and not self.checkpoint_rollback_completed:
                await self._finish_cancellation("rollback")
            cleanup_task = asyncio.create_task(
                _clear_scheduled_goal(goal=self.scheduled_goal, record=self.record, run_manager=self.run_manager, bridge=self.bridge, checkpointer=self.checkpointer, owned_admission=True),
                name=f"scheduled-goal-cleanup-{self.run_id}",
            )
            try:
                self.deferred_finalization_interrupt = await _await_task_stop_after_host_cancellation(cleanup_task, self.deferred_finalization_interrupt)
            except Exception:
                logger.warning("Could not remove scheduled goal for run %s", self.run_id, exc_info=True)
                await self.run_manager.set_status(self.run_id, RunStatus.error, error="Scheduled goal cleanup failed", persist=False)

        if not self.record.ownership_lost and (self.event_store is not None or self.scheduled_goal is not None or self.record.rollback_finalization_pending):
            try:
                if self.record.abort_event.is_set():
                    if self.scheduled_goal is not None or self.record.status == RunStatus.success:
                        await self._finish_cancellation(self.record.abort_action, restore_checkpoint=not self.checkpoint_rollback_completed)
                    await self.run_manager.persist_current_status(self.run_id)
                else:
                    self.cancel_action = await self.run_manager.set_status_if_not_cancelled(self.run_id, self.record.status, error=self.record.error, stop_reason=self.record.stop_reason, goal_verdict=self.record.goal_verdict)
                    if self.cancel_action is not None:
                        await self._finish_cancellation(self.cancel_action)
                        await self.run_manager.persist_current_status(self.run_id)
            except Exception:
                logger.warning("Failed to persist terminal status for run %s after delivery receipt attempts", self.run_id, exc_info=True)
        if self.record.terminal_commit_pending and self.run_manager.can_release_terminal_barrier(self.record):
            self.record.terminal_commit_pending = False

        if not self.record.ownership_lost and self.journal is not None and self.persist_completion:
            try:
                self.completion_data = self.completion_data or self.journal.get_completion_data()
                await self.run_manager.update_run_completion(self.run_id, status=self.record.status.value, **self.completion_data)
            except Exception:
                logger.warning("Failed to persist run completion for %s (non-fatal)", self.run_id, exc_info=True)

        if self.scheduled_goal is not None and not self.record.ownership_lost:
            status_confirmed = await self.run_manager.persist_current_status(self.run_id)
            if not status_confirmed:
                await self.run_manager._mark_ownership_lost(self.record, reason="Scheduled run terminal status could not be confirmed after goal cleanup.", require_active=False)
            self.record.scheduled_goal_cleanup_pending = False

        if self.scheduled_goal is None and self.goal_completion is not None and self.record.status == RunStatus.success and not self.record.abort_event.is_set() and not self.record.ownership_lost:
            try:
                status_confirmed = await self.run_manager.persist_current_status(self.run_id)
                if status_confirmed:
                    await _clear_completed_goal(
                        candidate=self.goal_completion,
                        record=self.record,
                        run_manager=self.run_manager,
                        bridge=self.bridge,
                        accessor=self.accessor,
                        checkpointer=self.checkpointer,
                    )
            except Exception:
                logger.warning("Could not finalize satisfied goal for thread %s", self.thread_id, exc_info=True)

    async def _update_thread(self) -> None:
        """按已提交的运行结果更新会话、用量和回调所需状态。"""
        if self.started and not self.record.ownership_lost and self.checkpointer is not None and self.record.status == RunStatus.interrupted and not _is_edit_replay_run(self.record):
            try:
                await self.run_manager.wait_for_prior_finalizing(self.thread_id, self.run_id)
                if not await self.run_manager.has_later_started_run(self.thread_id, self.run_id):
                    await _ensure_interrupted_title(checkpointer=self.checkpointer, thread_id=self.thread_id, app_config=self.ctx.app_config, graph_input=self.graph_input)
            except Exception:
                logger.debug("Failed to generate interrupted title for thread %s (non-fatal)", self.thread_id)

        if self.started and not self.record.ownership_lost and self.checkpointer is not None and self.thread_store is not None:
            try:
                ckpt_config = {"configurable": {"thread_id": self.thread_id, "checkpoint_ns": ""}}
                ckpt_tuple = await self.checkpointer.aget_tuple(ckpt_config)
                if ckpt_tuple is not None:
                    ckpt = getattr(ckpt_tuple, "checkpoint", {}) or {}
                    title = ckpt.get("channel_values", {}).get("title")
                    if title:
                        await self.thread_store.update_display_name(self.thread_id, title)
            except Exception:
                logger.debug("Failed to sync title for thread %s (non-fatal)", self.thread_id)

        if self.started and not self.record.ownership_lost and self.thread_store is not None:
            try:
                final_status = "idle" if self.record.status == RunStatus.success else self.record.status.value
                await self.thread_store.update_status(self.thread_id, final_status)
            except Exception:
                logger.debug("Failed to update thread_meta status for %s (non-fatal)", self.thread_id)

        if self.started and not self.record.ownership_lost and self.accessor is not None and self.record.status == RunStatus.success and not self.record.abort_event.is_set() and self.record.human_input_request is None:
            try:
                from sinopharm.agents.human_input import extract_unanswered_human_input_request

                self.record.human_input_request = extract_unanswered_human_input_request(await _materialized_checkpoint_messages(self.accessor, self.thread_id))
            except Exception:
                logger.debug("Failed to inspect trailing human_input_request for run %s (non-fatal)", self.run_id, exc_info=True)

        if not self.record.ownership_lost and not getattr(self.record, "terminal_status_persisted", True):
            try:
                await self.run_manager.persist_current_status(self.run_id)
            except Exception:
                logger.warning("Failed to confirm terminal status for run %s before completion hook", self.run_id, exc_info=True)

    async def _notify_completion(self) -> None:
        """分开等待网关完成通知和扩展回调，暂存中断，交给清理流程处理。"""
        from sinopharm.extensions.notify import lead_task_outcome, notify_task_stop

        if not self.record.ownership_lost and getattr(self.record, "terminal_status_persisted", True) and self.ctx.on_run_completed is not None:
            try:

                async def invoke_completion_hook() -> None:
                    await self.ctx.on_run_completed(self.record)

                self.completion_hook_task = asyncio.create_task(invoke_completion_hook(), name=f"run-completion-hook-{self.run_id}")
                if self.host_interrupted:
                    await asyncio.sleep(0)
                    self.completion_hook_task.cancel()
                await self.completion_hook_task
            except Exception:
                logger.warning("Run completion hook failed for %s (non-fatal)", self.run_id, exc_info=True)
            except BaseException as exc:
                self.deferred_finalization_interrupt = _defer_finalization_interrupt(
                    self.deferred_finalization_interrupt,
                    exc,
                )
                logger.warning(
                    "Run completion hook interrupted for %s; completing finalization first",
                    self.run_id,
                )
            finally:
                self.completion_hook_task = None

        if self.task_info is not None and self.task_store is not None:
            task_stop = asyncio.create_task(
                notify_task_stop(
                    self.extensions,
                    self.task_store,
                    self.task_info,
                    lead_task_outcome(
                        aborted=(self.record.abort_event.is_set() or self.record.status == RunStatus.interrupted),
                        succeeded=self.record.status == RunStatus.success,
                    ),
                    timeout=_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS,
                ),
                name=f"extension-task-stop-{self.run_id}",
            )
            try:
                self.deferred_finalization_interrupt = await _await_task_stop_after_host_cancellation(
                    task_stop,
                    self.deferred_finalization_interrupt,
                )
            except Exception:
                logger.warning(
                    "Extension task-stop notification failed for run %s (non-fatal)",
                    self.run_id,
                    exc_info=True,
                )
            except BaseException as exc:
                self.deferred_finalization_interrupt = _defer_finalization_interrupt(
                    self.deferred_finalization_interrupt,
                    exc,
                )
                logger.warning(
                    "Extension task-stop notification interrupted for run %s; completing cleanup first",
                    self.run_id,
                )

    async def _close_evidence(self) -> None:
        """确认终态事件归属后再封存证据，无法确认时保留不完整标记。"""
        if not self.record.ownership_lost and self.journal is not None:
            self.evidence_failure = None
            try:

                async def confirm_terminal() -> None:
                    from sinopharm.runtime.events.terminal import confirm_terminal_event

                    status = self.run_manager.terminal_event_status(self.record)
                    if status is None:
                        self.evidence_failure = "Terminal event lacks an attributable final commit ACK"
                        raise RuntimeError(self.evidence_failure)
                    confirmation = await confirm_terminal_event(
                        self.event_store,
                        thread_id=self.thread_id,
                        run_id=self.run_id,
                        status=status,
                        user_id=self.record.user_id,
                        authorized=lambda: self.run_manager.terminal_event_status(self.record) == status,
                    )
                    if not confirmation.confirmed:
                        self.evidence_failure = f"Terminal event confirmation: {confirmation.value}."
                        raise RuntimeError(self.evidence_failure)

                evidence_receipt = await self.journal.finish_evidence(before_receipt=confirm_terminal)
                if evidence_receipt is not None:
                    if not self.evidence_execution_started:
                        self.evidence_failure = "Lead graph execution did not begin; producer coverage is partial."
                    elif not await self.run_manager.seal_completed_evidence(self.run_id, evidence_receipt):
                        self.evidence_failure = "The owning worker could not persist the journal seal."
            except BaseException as exc:
                self.evidence_failure = self.evidence_failure or f"Journal seal failed ({type(exc).__name__})."
                if not isinstance(exc, Exception):
                    self.deferred_finalization_interrupt = _defer_finalization_interrupt(self.deferred_finalization_interrupt, exc)
                logger.warning("Failed to seal completed-run evidence for %s (non-fatal)", self.run_id, exc_info=True)
            if self.evidence_failure is not None:
                try:
                    await self.run_manager.mark_evidence_partial(self.run_id, error=self.evidence_failure)
                except Exception:
                    logger.warning("Failed to persist partial evidence for %s (non-fatal)", self.run_id, exc_info=True)
                except BaseException as exc:
                    self.deferred_finalization_interrupt = _defer_finalization_interrupt(self.deferred_finalization_interrupt, exc)
                    logger.warning("Partial evidence persistence interrupted for %s; completing cleanup first", self.run_id)

        if self.record.finalizing:
            await self.run_manager.set_finalizing(self.run_id, False)

        terminal_stream_authorized = not self.record.ownership_lost and self.record.status not in (RunStatus.pending, RunStatus.running) and getattr(self.record, "terminal_status_persisted", True)
        if terminal_stream_authorized:
            if self.terminal_error_frame is not None:
                await self.bridge.publish(
                    self.run_id,
                    "error",
                    self.terminal_error_frame,
                )
            await self.bridge.publish_end(self.run_id)
        else:
            logger.warning(
                "Skipping stream end for run %s because its durable terminal status is unconfirmed",
                self.run_id,
            )

        if self.deferred_finalization_interrupt is not None:
            raise self.deferred_finalization_interrupt

    async def _release_resources(self) -> None:
        """依次关闭日志、流租约和沙箱，解除长期引用后再调度延迟清理。"""
        try:
            if self.journal is not None:
                try:
                    await self.journal.close(flush=not self.record.ownership_lost)
                except Exception:
                    logger.warning("Failed to close journal for run %s", self.run_id, exc_info=True)
        finally:
            if self.stream_producer_lease_started:
                try:
                    await self.bridge.finish_producer_lease(self.run_id)
                except Exception:
                    logger.warning(
                        "Failed to finish stream producer lease for run %s",
                        self.run_id,
                        exc_info=True,
                    )
            lease_cleanup_interrupt: BaseException | None = None
            try:
                from sinopharm.sandbox.lease import release_sandbox_execution_lease_async

                await release_sandbox_execution_lease_async(self.runtime_ctx)
            except Exception:
                logger.warning("Failed to release sandbox execution lease for run %s", self.run_id, exc_info=True)
            except BaseException as exc:
                lease_cleanup_interrupt = exc
                logger.warning(
                    "Sandbox execution lease cleanup was interrupted for run %s; completing local cleanup first",
                    self.run_id,
                )
            finally:
                _release_run_scoped_references(
                    self.runnable_configs,
                    self.runtime_ctx,
                    self.journal,
                )
            self.seq_stamper = None
            self.journal = None
            self.agent = None
            self.agent_result = None
            self.accessor = None
            self.runtime = None
            self.runtime_ctx = None
            self.rollback_point = None
            self.subagent_events = None
            self.goal_evaluator_model = None
            self.goal_completion = None
            self.task_store = None
            self.task_info = None
            self.pre_run_workspace_snapshot = None
            self.delivery_content = None
            self.produced_output_paths = None
            self.graph_input = {}

            self.record.scheduled_goal_cleanup_pending = False
            _create_contextless_task(self.bridge.cleanup(self.run_id, delay=60))
            _create_contextless_task(self.run_manager.cleanup(self.run_id))
            _schedule_terminal_cycle_collection()

            if lease_cleanup_interrupt is not None:
                raise lease_cleanup_interrupt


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
    """按原有后台任务接口执行并发布事件，每次调用创建独立的执行状态。"""
    await _RunExecution(
        bridge=bridge,
        run_manager=run_manager,
        record=record,
        ctx=ctx,
        agent_factory=agent_factory,
        graph_input=graph_input,
        config=config,
        thread_incarnation=thread_incarnation,
        stream_modes=stream_modes,
        stream_subgraphs=stream_subgraphs,
        interrupt_before=interrupt_before,
        interrupt_after=interrupt_after,
        knowledge_scope=knowledge_scope,
    ).execute()


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

_GOAL_RUN_HARD_STOP_REASONS = frozenset({"token_capped", "loop_capped"})
# 以错误结束运行， 然后再进行最后的回复: 目标没
# 有评估者呼叫就站了下来， 因为没有什么可判断的。
_GOAL_RUN_ERROR_STOP_REASONS = frozenset({_RECURSION_CAPPED_STOP_REASON})


@dataclass(kw_only=True, repr=False, eq=False)
class _GoalContinuation:
    """单次目标评估对应一份检查点证据。再次读取时必须仍是同一目标和对话。"""

    bridge: StreamBridge
    accessor: CheckpointStateAccessor
    checkpointer: Any
    thread_id: str
    run_id: str
    model_name: str | None
    app_config: AppConfig | None
    evaluator_model_factory: Any | None
    abort_event: asyncio.Event | None
    user_id: str | None
    deerflow_trace_id: str | None
    task_store: Any | None
    extensions: Any | None
    run_stop_reason: str | None
    interaction_policy: RunInteractionPolicy | None
    expected_goal: GoalState | None
    verdict_callback: Callable[[GoalState, GoalEvaluation, str | None], None] | None
    usage_callback: Callable[[list[dict[str, int | str | None]]], None] | None

    async def prepare(self) -> dict[str, Any] | _GoalCompletionCandidate | None:
        """缺少证据、收到取消、用户仍需确认时都不得继续调用模型。"""
        if self.checkpointer is None:
            return None
        if self.abort_event is not None and self.abort_event.is_set():
            return None

        try:
            goal = await read_thread_goal(self.checkpointer, self.thread_id)
        except Exception:
            logger.warning("Could not read goal for thread %s after run %s", self.thread_id, self.run_id, exc_info=True)
            return None
        if not goal or goal.get("status") != "active":
            return None
        if self.expected_goal is not None and not _goal_instance_matches(self.expected_goal, goal):
            return None

        messages = await self._read_evidence(goal)
        if messages is None:
            return None
        evaluation = await self._evaluate(goal, messages)
        if evaluation is None:
            return None
        return await self._decide(goal, evaluation)

    async def _persist(
        self,
        goal: GoalState,
        evaluation: GoalEvaluation,
        no_progress_count: int,
        *,
        stand_down_reason: str | None = None,
        continuation_count: int | None = None,
    ) -> GoalState | None:
        """仅对尚未被替换的目标保存评估，成功写入后再回调。"""
        updated = await _persist_goal_evaluation(
            bridge=self.bridge,
            checkpointer=self.checkpointer,
            thread_id=self.thread_id,
            run_id=self.run_id,
            goal=goal,
            evaluation=evaluation,
            no_progress_count=no_progress_count,
            continuation_count=continuation_count,
            stand_down_reason=stand_down_reason,
            evidence_signature=self.evidence_signature,
            operation_progress=self.operation_progress,
        )
        if updated is not None and self.verdict_callback is not None:
            self.verdict_callback(updated, evaluation, stand_down_reason)
        return updated

    async def _read_evidence(self, goal: GoalState) -> list[Any] | None:
        """固化评估前的会话签名。步数耗尽、待确认和缺少回执优先于模型判断。"""
        try:
            checkpoint_tuple = await _call_checkpointer_method(
                self.checkpointer,
                "aget_tuple",
                "get_tuple",
                {"configurable": {"thread_id": self.thread_id, "checkpoint_ns": ""}},
            )
            if checkpoint_tuple is None:
                return None
            self.checkpoint_id_before = _checkpoint_id(checkpoint_tuple)
            messages = await _materialized_checkpoint_messages(self.accessor, self.thread_id)
            self.conversation_signature_before = visible_conversation_signature(messages)
            self.evidence_signature = latest_visible_assistant_signature(messages)
            self.operation_progress = observe_goal_operations(goal, messages)

            if self.run_stop_reason in _GOAL_RUN_ERROR_STOP_REASONS:
                evaluation = GoalEvaluation(
                    satisfied=False,
                    blocker="run_failed",
                    reason="The run reached its step limit before finishing.",
                    evidence_summary="",
                )
                no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress)
                await self._persist(goal, evaluation, no_progress_count, stand_down_reason=self.run_stop_reason)
                return None

            if _ends_on_human_input_request(messages):
                evaluation = GoalEvaluation(
                    satisfied=False,
                    blocker="needs_user_input",
                    reason="The turn ended on a question to the user that has not been answered.",
                    evidence_summary="",
                )
                no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress)
                await self._persist(goal, evaluation, no_progress_count, stand_down_reason=_stand_down_reason(goal, evaluation, no_progress_count))
                return None

            if not _has_durable_goal_turn_receipt(checkpoint_tuple, messages):
                evaluation = GoalEvaluation(
                    satisfied=False,
                    blocker="run_failed",
                    reason="No durable assistant end-of-turn receipt was available.",
                    evidence_summary="",
                )
                no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress)
                await self._persist(goal, evaluation, no_progress_count, stand_down_reason="no_durable_end_of_turn")
                return None

            if self.abort_event is not None and self.abort_event.is_set():
                return None
        except Exception:
            logger.warning("Could not prepare goal evaluation for thread %s after run %s", self.thread_id, self.run_id, exc_info=True)
            return None
        return messages

    async def _evaluate(self, goal: GoalState, messages: list[Any]) -> GoalEvaluation | None:
        """格式错误最多重试一次，重试前检查中断、目标标识和会话快照。"""
        try:
            evaluator_model = self.evaluator_model_factory() if self.evaluator_model_factory is not None else None
            for attempt in range(2):
                try:
                    evaluation = await evaluate_goal_completion(
                        goal,
                        messages,
                        model=evaluator_model,
                        model_name=self.model_name,
                        app_config=self.app_config,
                        thread_id=self.thread_id,
                        user_id=self.user_id,
                        deerflow_trace_id=self.deerflow_trace_id,
                        task_store=self.task_store,
                        extensions=self.extensions,
                        interaction_policy=self.interaction_policy,
                        usage_callback=self.usage_callback,
                    )
                    break
                except GoalEvaluationFormatError:
                    if attempt:
                        raise
                    if self.abort_event is not None and self.abort_event.is_set():
                        return None
                    current_goal, current_checkpoint = await _reread_goal_and_checkpoint(self.checkpointer, self.thread_id)
                    if not _goal_instance_matches(goal, current_goal) or current_checkpoint is None:
                        return None
                    if _checkpoint_id(current_checkpoint) != self.checkpoint_id_before or visible_conversation_signature(await _materialized_checkpoint_messages(self.accessor, self.thread_id)) != self.conversation_signature_before:
                        return None
                    if self.abort_event is not None and self.abort_event.is_set():
                        return None
                    logger.info("Retrying one malformed goal evaluation for thread %s after run %s", self.thread_id, self.run_id)
        except Exception as exc:
            logger.warning("Goal evaluator failed for thread %s after run %s", self.thread_id, self.run_id, exc_info=True)
            if self.abort_event is not None and self.abort_event.is_set():
                return None
            evaluation = GoalEvaluation(
                satisfied=False,
                blocker="run_failed",
                reason=f"The goal evaluator did not return a verdict ({type(exc).__name__}).",
                evidence_summary="",
            )
            no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress)
            await self._persist(goal, evaluation, no_progress_count, stand_down_reason="evaluator_failed")
            return None
        return evaluation

    async def _decide(self, goal: GoalState, evaluation: GoalEvaluation) -> dict[str, Any] | _GoalCompletionCandidate | None:
        """评估期间消息或检查点有变化时，放弃当前判断，不得自动续跑。"""
        if self.abort_event is not None and self.abort_event.is_set():
            return None

        no_progress_count = compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress)

        try:
            current_goal, current_checkpoint_tuple = await _reread_goal_and_checkpoint(self.checkpointer, self.thread_id)
        except Exception:
            logger.warning("Could not re-check goal state for thread %s after evaluation", self.thread_id, exc_info=True)
            return None

        if not _goal_instance_matches(goal, current_goal) or current_checkpoint_tuple is None:
            return None

        checkpoint_changed = _checkpoint_id(current_checkpoint_tuple) != self.checkpoint_id_before
        messages_changed = visible_conversation_signature(await _materialized_checkpoint_messages(self.accessor, self.thread_id)) != self.conversation_signature_before
        if checkpoint_changed or messages_changed:
            await self._persist(current_goal, evaluation, no_progress_count, stand_down_reason="thread_changed_after_evaluation")
            return None

        if evaluation["satisfied"]:
            if self.verdict_callback is not None:
                self.verdict_callback(current_goal, evaluation, None)
            return _GoalCompletionCandidate(copy.deepcopy(current_goal), self.conversation_signature_before, evaluation)

        stand_down_reason = _stand_down_reason(goal, evaluation, no_progress_count)
        if stand_down_reason is None and self.run_stop_reason in _GOAL_RUN_HARD_STOP_REASONS:
            stand_down_reason = self.run_stop_reason
        if stand_down_reason is not None or not should_continue_goal(goal, evaluation, no_progress_count=no_progress_count):
            await self._persist(goal, evaluation, no_progress_count, stand_down_reason=stand_down_reason)
            return None

        return await self._queue(goal, evaluation, no_progress_count)

    async def _queue(self, goal: GoalState, evaluation: GoalEvaluation, no_progress_count: int) -> dict[str, Any] | None:
        """先脱敏，后登记续跑次数。返回执行输入前再次核验目标归属和最新消息。"""
        try:
            continuation_message = make_goal_continuation_message(goal, evaluation, pii_redaction=getattr(self.app_config, "pii_redaction", None))
        except Exception as exc:
            logger.warning("Could not redact the goal continuation for thread %s after run %s", self.thread_id, self.run_id, exc_info=True)
            evaluation = GoalEvaluation(
                satisfied=False,
                blocker="run_failed",
                reason=f"The goal continuation could not be redacted ({type(exc).__name__}).",
                evidence_summary="",
            )
            await self._persist(goal, evaluation, compute_no_progress_count(goal, evaluation, evidence_signature=self.evidence_signature, operation_progress=self.operation_progress), stand_down_reason="evaluator_failed")
            return None

        next_count = int(goal.get("continuation_count", 0)) + 1
        updated_goal = await self._persist(goal, evaluation, no_progress_count, continuation_count=next_count)
        if updated_goal is None:
            return None

        try:
            latest_goal, latest_checkpoint_tuple = await _reread_goal_and_checkpoint(self.checkpointer, self.thread_id)
        except Exception:
            logger.warning("Could not verify queued goal continuation for thread %s", self.thread_id, exc_info=True)
            return None
        if not _goal_instance_matches(updated_goal, latest_goal) or latest_checkpoint_tuple is None:
            return None
        if visible_conversation_signature(await _materialized_checkpoint_messages(self.accessor, self.thread_id)) != self.conversation_signature_before:
            await self._persist(
                latest_goal,
                evaluation,
                no_progress_count,
                stand_down_reason="thread_changed_before_continuation",
            )
            return None

        logger.info(
            "Run %s continuing thread %s for active goal (%d/%d)",
            self.run_id,
            self.thread_id,
            updated_goal.get("continuation_count", next_count),
            updated_goal.get("max_continuations", 0),
        )
        return {"messages": [continuation_message]}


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
    """评估是否结束或继续本轮任务，外部调用约定保持不变。"""
    return await _GoalContinuation(
        bridge=bridge,
        accessor=accessor,
        checkpointer=checkpointer,
        thread_id=thread_id,
        run_id=run_id,
        model_name=model_name,
        app_config=app_config,
        evaluator_model_factory=evaluator_model_factory,
        abort_event=abort_event,
        user_id=user_id,
        deerflow_trace_id=deerflow_trace_id,
        task_store=task_store,
        extensions=extensions,
        run_stop_reason=run_stop_reason,
        interaction_policy=interaction_policy,
        expected_goal=expected_goal,
        verdict_callback=verdict_callback,
        usage_callback=usage_callback,
    ).prepare()
