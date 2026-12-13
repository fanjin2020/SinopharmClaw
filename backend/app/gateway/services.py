"""Run lifecycle service layer.

Centralizes the business logic for creating runs, formatting SSE
frames, and consuming stream bridge events.  Router modules
(``thread_runs``, ``runs``) are thin HTTP handlers that delegate here.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from deerflow_extension_api import PROVENANCE_KEYS
from fastapi import HTTPException, Request
from langchain_core.messages import BaseMessage, ChatMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import convert_to_messages
from langgraph.types import Command

from app.gateway.auth_disabled import AUTH_DISABLED_USER_ID, AUTH_SOURCE_INTERNAL, AUTH_SOURCE_SESSION, get_auth_disabled_user, is_auth_disabled
from app.gateway.authz import require_cancel_permission_if, resolve_route_permissions
from app.gateway.deps import get_checkpointer, get_local_provider, get_run_context, get_run_manager, get_stream_bridge
from app.gateway.internal_auth import (
    INTERNAL_OWNER_USER_ID_HEADER_NAME,
    INTERNAL_SYSTEM_ROLE,
    get_internal_user,
    get_trusted_internal_owner_user_id,
)
from app.gateway.knowledge_scope_admission import admit_message_knowledge_scope
from app.gateway.run_models import RunCreateRequest
from app.gateway.run_origin import resolve_request_origin
from app.gateway.utils import sanitize_log_param
from app.mcp_tasks.errors import PermanentNotificationError
from deerflow.agents.human_input import read_human_input_response
from deerflow.agents.interaction_policy import resolve_run_interaction_policy
from deerflow.agents.language import ui_locale
from deerflow.agents.middlewares.dynamic_context_middleware import _DYNAMIC_CONTEXT_REMINDER_KEY, _REMINDER_DATE_KEY
from deerflow.agents.middlewares.input_sanitization_middleware import frame_untrusted_text
from deerflow.agents.middlewares.message_utils import _SUMMARY_MESSAGE_NAME, is_genuine_user_message
from deerflow.agents.middlewares.skill_usage import SKILL_USAGE_KEY, SKILL_USAGES_KEY
from deerflow.agents.middlewares.tool_output_budget_middleware import TOOL_OUTPUT_BLOB_KEY
from deerflow.agents.middlewares.tool_receipt import TOOL_RECEIPT_KEY, TOOL_RECEIPT_LEDGER_KEY
from deerflow.agents.middlewares.tool_transform_meta import TOOL_TRANSFORMS_KEY
from deerflow.agents.middlewares.view_image_middleware import _IMAGE_CONTEXT_MESSAGE_MARKER_KEY
from deerflow.config.agents_config import AssignedAgentUnavailable, assigned_agent_id
from deerflow.config.agents_config import load_runnable_agent_config as load_agent_config
from deerflow.config.app_config import get_app_config
from deerflow.config.browser_run_preferences import BrowserRunPreferences
from deerflow.config.database_config import resolve_checkpoint_graph_cache_max
from deerflow.constants import HR_DATABASE_READER_KEY
from deerflow.knowledge_scope import KNOWLEDGE_SCOPE_KEY, KNOWLEDGE_SCOPE_RUNTIME_KEY
from deerflow.mcp_scope import (
    THREAD_INCARNATION_METADATA_GUARD_KEY,
    is_valid_thread_incarnation,
)
from deerflow.projects.context import PROJECT_CONTEXT_MESSAGE_MARKER, resolve_project_context
from deerflow.runtime import (
    END_SENTINEL,
    HEARTBEAT_SENTINEL,
    ORPHAN_RECOVERY_STOP_REASON,
    CheckpointStateAccessor,
    ConflictError,
    DisconnectMode,
    RunContext,
    RunIdempotencyKeyMismatch,
    RunIdempotencyUnsupported,
    RunManager,
    RunRecord,
    RunStatus,
    StreamBridge,
    StreamGap,
    StreamProducerLeaseState,
    ThreadOperationKind,
    UnsupportedStrategyError,
    build_state_mutation_graph,
    run_agent,
)
from deerflow.runtime.checkpoint_mode import (
    INTERNAL_CHECKPOINT_MODE_KEY,
    CheckpointModeMismatchError,
    checkpoint_tuple_uses_delta,
    inject_checkpoint_mode,
)
from deerflow.runtime.checkpoint_state import graph_state_schema
from deerflow.runtime.client_context import sanitize_client_context
from deerflow.runtime.context_keys import PROJECT_CONTEXT_KEY
from deerflow.runtime.events.message_identity import MESSAGE_SEQ_KEY
from deerflow.runtime.goal import goal_thread_lock
from deerflow.runtime.journal import build_checkpoint_history_seed_events
from deerflow.runtime.keyed_lock import KeyedLockTable
from deerflow.runtime.run_origin import DEERFLOW_ORIGIN_KEY, make_origin
from deerflow.runtime.runs.naming import resolve_root_run_name
from deerflow.runtime.runs.schemas import EVIDENCE_ORIGINS
from deerflow.runtime.secret_context import (
    LegacyRunMetadataSecretError,
    redact_config_secrets,
    validate_run_metadata_secrets,
)
from deerflow.runtime.stream_modes import normalize_stream_modes
from deerflow.runtime.user_context import reset_current_user, set_current_user
from deerflow.sandbox.lease import SANDBOX_SERVER_OWNED_CONTEXT_KEYS
from deerflow.scheduler.runtime import scheduler_tools_enabled
from deerflow.scheduler.schedules import validate_timezone
from deerflow.subagents.status_contract import SUBAGENT_ACCEPTANCE_VERDICT_KEY, SUBAGENT_RECEIPT_VERDICT_KEY, SUBAGENT_TOOL_RECEIPTS_KEY
from deerflow.trace_context import DEERFLOW_TRACE_METADATA_KEY, ensure_trace_context, ensure_trace_id
from deerflow.utils.assembly_io import run_assembly
from deerflow.utils.file_io import await_drained
from deerflow.utils.goal_objective import normalize_goal_objective
from deerflow.utils.messages import ORIGINAL_USER_CONTENT_KEY, UNTRUSTED_INPUT_KEY
from deerflow.utils.thread_id import validate_thread_id

logger = logging.getLogger(__name__)

_MISSING_BRIDGE_METHOD = object()


def _declared_bridge_method(bridge: Any, name: str) -> Any | None:
    """Return a real bridge method without triggering dynamic mock attributes."""
    if inspect.getattr_static(bridge, name, _MISSING_BRIDGE_METHOD) is _MISSING_BRIDGE_METHOD:
        return None
    method = getattr(bridge, name, None)
    return method if callable(method) else None


class BusyThreadConflict(HTTPException):
    """A retryable run-manager admission conflict exposed as HTTP 409."""

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=409, detail=detail)


@asynccontextmanager
async def reserve_checkpoint_write(
    request: Request,
    thread_id: str,
    *,
    user_id: str | None = None,
) -> AsyncIterator[None]:
    """Serialize an out-of-run checkpoint writer against all thread operations."""
    run_manager = get_run_manager(request)
    async with goal_thread_lock(thread_id):
        async with run_manager.reserve_thread_operation(
            thread_id,
            kind=ThreadOperationKind.checkpoint_write,
            user_id=user_id,
        ):
            yield


_TERMINAL_RUN_STATUSES = {
    RunStatus.success,
    RunStatus.error,
    RunStatus.timeout,
    RunStatus.interrupted,
}
_TERMINAL_STREAM_RECOVERED = "recovered"
_TERMINAL_STREAM_PRODUCER_EXPIRED = "producer_expired"

_THREAD_METADATA_SETUP_TIMEOUT_SECONDS = 5.0

# 预定的发射信息元数据将立即发出:任务、运行和用户语言部分(指示、
# 停止条件、注释),运行会话显示的是而不是启动的文本，一份跨语种合同
# (合同/ scheduled_goal_notes_contract.json
# " scheduled_origin_key )。
SCHEDULED_ORIGIN_KEY = "deerflow_scheduled_origin"

_SERVER_OWNED_MESSAGE_METADATA_KEYS = (
    frozenset(
        {
            # 只有调度器的内部发射才能
            # 将信息标为预定运行的快取。
            SCHEDULED_ORIGIN_KEY,
            _DYNAMIC_CONTEXT_REMINDER_KEY,
            _REMINDER_DATE_KEY,
            _IMAGE_CONTEXT_MESSAGE_MARKER_KEY,
            KNOWLEDGE_SCOPE_RUNTIME_KEY,
            TOOL_RECEIPT_KEY,
            TOOL_RECEIPT_LEDGER_KEY,
            TOOL_OUTPUT_BLOB_KEY,
            TOOL_TRANSFORMS_KEY,
            SKILL_USAGE_KEY,
            SKILL_USAGES_KEY,
            # 附加到一个值框被序列化时，仅用于显示顺序。
            # 背着它再播放的电文会将一个线程镜后刻入
            # 检查点，叉子再再播种并再发#4380.
            MESSAGE_SEQ_KEY,
            # 瞬态工程-文本请求信件标记( spec `12) :
            # 由客户端提供的副本绝不能活到运行中，
            # 因为制作者会将信息当作自己的信息。
            PROJECT_CONTEXT_MESSAGE_MARKER,
            SUBAGENT_TOOL_RECEIPTS_KEY,
            SUBAGENT_RECEIPT_VERDICT_KEY,
            SUBAGENT_ACCEPTANCE_VERDICT_KEY,
            UNTRUSTED_INPUT_KEY,
        }
    )
    | PROVENANCE_KEYS
)


# ---------------------------------------------------------------------------
# SSE formatting
# ---------------------------------------------------------------------------


def format_sse(event: str, data: Any, *, event_id: str | None = None) -> str:
    """Format a single SSE frame.

    Field order: ``event:`` -> ``data:`` -> ``id:`` (optional) -> blank line.
    This matches the LangGraph Platform wire format consumed by the
    ``useStream`` React hook and the Python ``langgraph-sdk`` SSE decoder.
    """
    payload = json.dumps(data, default=str, ensure_ascii=False)
    parts = [f"event: {event}", f"data: {payload}"]
    if event_id:
        parts.append(f"id: {event_id}")
    parts.append("")
    parts.append("")
    return "\n".join(parts)


def _run_is_terminal(record: RunRecord) -> bool:
    return record.status in _TERMINAL_RUN_STATUSES


def _consume_task_result(task: asyncio.Task) -> None:
    """Retrieve a detached task's exception without propagating cancellation."""
    if not task.cancelled():
        task.exception()


def _log_thread_metadata_task_result(task: asyncio.Task, *, thread_id: str) -> None:
    """Log detached metadata setup failures while ignoring cancellation."""
    if task.cancelled():
        return
    try:
        task.result()
    except asyncio.CancelledError:
        return
    except Exception:
        logger.warning(
            "Failed to ensure thread_meta for %s after worker detached (non-fatal)",
            sanitize_log_param(thread_id),
            exc_info=True,
        )


async def _ensure_thread_metadata(
    run_ctx: RunContext,
    record: RunRecord,
    *,
    owner_user_id: str | None,
    require_existing_thread: bool = False,
) -> dict[str, Any]:
    """Ensure an admitted run's thread exists without delaying task attachment."""
    thread_store = run_ctx.thread_store
    existing = await thread_store.get(record.thread_id)
    if existing is None and owner_user_id:
        unscoped = await thread_store.get(record.thread_id, user_id=None)
        if unscoped is not None:
            if unscoped.get("user_id") != owner_user_id:
                await thread_store.update_owner(record.thread_id, owner_user_id, user_id=None)
            existing = await thread_store.get(record.thread_id)
    if existing is None:
        if require_existing_thread:
            raise LookupError(f"Thread {record.thread_id} was deleted during run admission")
        from deerflow.persistence.thread_meta import THREAD_PROJECT_METADATA_KEY

        run_metadata = record.metadata or {}
        metadata = {
            key: value
            for key, value in run_metadata.items()
            # 取消(现有)运行的跟踪标识和保留会员身份的键:
            # 运行的接纳从未改变项目会员身份——栏目仅由
            # POST /api/threads 撰写;
            # /threads/{id}/move — so the key must not persist either.
            if key not in (DEERFLOW_TRACE_METADATA_KEY, THREAD_PROJECT_METADATA_KEY)
        }
        # 在输入(预定运行)中命名其会话的运行会创建它
        # 的名称: 工人只在运行结束时复制了会话列表的标
        # 题，并且一个服务器创建会话一旦存在就被列出。
        run_input = (record.kwargs or {}).get("input")
        title = run_input.get("title") if isinstance(run_input, dict) else None
        existing = await thread_store.create(
            record.thread_id,
            assistant_id=record.assistant_id,
            display_name=title if isinstance(title, str) and title.strip() else None,
            metadata=metadata,
        )
    return existing


async def _stream_producer_lease_state(
    bridge: StreamBridge,
    run_id: str,
) -> StreamProducerLeaseState | None:
    producer_lease_state = getattr(bridge, "producer_lease_state", None)
    if producer_lease_state is None:
        return StreamProducerLeaseState.untracked
    try:
        state = await producer_lease_state(run_id)
        return StreamProducerLeaseState(state)
    except (TypeError, ValueError):
        return StreamProducerLeaseState.untracked
    except Exception:
        logger.debug(
            "Failed to inspect stream producer lease for run %s",
            sanitize_log_param(run_id),
            exc_info=True,
        )
        return None


async def _cleanup_expired_stream_producer(
    bridge: StreamBridge,
    run_id: str,
) -> bool:
    cleanup = _declared_bridge_method(
        bridge,
        "cleanup_expired_producer",
    )
    if cleanup is None:
        return True
    try:
        return bool(await cleanup(run_id))
    except Exception:
        logger.warning(
            "Failed to clean expired stream producer marker for run %s",
            sanitize_log_param(run_id),
            exc_info=True,
        )
        return False


async def _terminal_record_stream_missing(bridge: StreamBridge, record: RunRecord) -> bool:
    """True when a terminal run has no retained stream on bridges that can tell."""
    if not _run_is_terminal(record):
        return False
    if not getattr(record, "terminal_status_persisted", True):
        return False
    stream_exists = getattr(bridge, "stream_exists", None)
    if stream_exists is None:
        return False
    try:
        missing = not bool(await stream_exists(record.run_id))
    except Exception:
        logger.debug(
            "Failed to probe stream existence for terminal run %s",
            sanitize_log_param(record.run_id),
            exc_info=True,
        )
        return False
    if not missing:
        return False
    if getattr(bridge, "producer_lease_recovery_enabled", False) is not True:
        return True
    state = await _stream_producer_lease_state(bridge, record.run_id)
    if state == StreamProducerLeaseState.untracked:
        return True
    if state != StreamProducerLeaseState.expired:
        return False
    try:
        # 生产商可能附了尾巴，并在第一次 EXISTS
        # 之后解除了租约。在合成前观察期满后重新检查。
        still_missing = not bool(await stream_exists(record.run_id))
    except Exception:
        logger.debug(
            "Failed to recheck stream existence for terminal run %s",
            sanitize_log_param(record.run_id),
            exc_info=True,
        )
        return False
    if not still_missing:
        return False
    return await _cleanup_expired_stream_producer(
        bridge,
        record.run_id,
    )


async def _orphan_recovery_observed_after_heartbeat(
    record: RunRecord,
    run_mgr: RunManager,
    bridge: StreamBridge,
) -> str | None:
    """Return why durable state proves that the stream producer is gone.

    A normal terminal status is not sufficient: the producer persists status
    before publishing its final error/data frames and END. Orphan recovery is
    different because the producer is known to be gone and the durable
    ``stop_reason`` is written atomically with the terminal status by run or
    scheduled-task reconciliation.

    Redis producers additionally hold a short cross-process lease from before
    durable admission until END publication. A durable terminal row
    plus an explicitly expired producer lease closes the crash window where the
    row committed but the process died before publishing END. Untracked streams
    retain the historical conservative behavior.
    """
    refreshed = await run_mgr.get(record.run_id, user_id=record.user_id)
    if refreshed is None or not _run_is_terminal(refreshed):
        return None
    if refreshed.stop_reason in (
        ORPHAN_RECOVERY_STOP_REASON,
        "scheduled_task_orphan_recovered",
    ):
        if getattr(bridge, "producer_lease_recovery_enabled", False) is True:
            state = await _stream_producer_lease_state(
                bridge,
                record.run_id,
            )
            if state in (
                None,
                StreamProducerLeaseState.active,
            ):
                return None
            if state == StreamProducerLeaseState.expired:
                return _TERMINAL_STREAM_PRODUCER_EXPIRED
        return _TERMINAL_STREAM_RECOVERED
    if not getattr(refreshed, "terminal_status_persisted", True):
        return None
    if getattr(bridge, "producer_lease_recovery_enabled", False) is not True:
        return None
    state = await _stream_producer_lease_state(bridge, record.run_id)
    if state == StreamProducerLeaseState.expired:
        return _TERMINAL_STREAM_PRODUCER_EXPIRED
    return None


# ---------------------------------------------------------------------------
# 输入/ 配置助手
# ---------------------------------------------------------------------------


def _skips_input_guardrail(additional_kwargs: dict[str, Any], name: Any) -> bool:
    """Whether these markers would make ``InputSanitizationMiddleware`` skip a message.

    Mirrors ``is_genuine_user_message`` exactly, truthiness included: a
    ``summary`` name, or a truthy ``hide_from_ui`` without a valid human-input
    reply. Keying off key presence instead would mark ``hide_from_ui: False``,
    which never skipped the guardrail and so needs no mark.
    """
    if name == _SUMMARY_MESSAGE_NAME:
        return True
    return bool(additional_kwargs.get("hide_from_ui")) and read_human_input_response(additional_kwargs) is None


def _mark_untrusted_framework_markers(additional_kwargs: dict[str, Any], name: Any) -> dict[str, Any]:
    """Mark a caller's message whose markers would skip the input guardrail.

    ``is_genuine_user_message`` reads ``hide_from_ui`` and a human
    ``name="summary"`` as proof the framework wrote the message, and the guardrail
    skips those — so a caller able to set either one placed raw
    ``<system-reminder>`` text outside the user-input boundary markers, which the
    lead-agent prompt declares trusted internal framework data.

    The markers are deliberately *kept*. ``hide_from_ui`` has a second,
    legitimate role: three frontend senders (quoted conversation context, sidecar
    context, the agent save command) set it purely to keep a context message out
    of the transcript, carry no ``human_input_response``, and are hidden by
    nothing else — removing it would render all three as chat bubbles. Only the
    guardrail-skipping role is a vulnerability, so the two are separated here
    instead: the message stays hidden, and ``requires_input_sanitization`` reads
    this mark and sanitizes it anyway. Marking rather than removing also keeps
    this boundary from silently changing behaviour that reads the marker for
    presentation, persistence, or memory filtering.

    HumanInputCard replies need no mark: a valid ``human_input_response`` already
    makes them genuine, so they are sanitized on that path.
    """
    if not _skips_input_guardrail(additional_kwargs, name):
        return additional_kwargs
    return {**additional_kwargs, UNTRUSTED_INPUT_KEY: True}


def _is_human_message_like(message: Any) -> bool:
    """Whether *message* is the human role ``is_genuine_user_message`` acts on.

    Only that role reads ``name`` as a framework marker, and ``name`` on a
    ToolMessage is the tool's own name — reserving it there would rename tools.

    Matched by ``isinstance``, exactly as the predicate this defends does: a
    ``HumanMessageChunk`` is a ``HumanMessage`` whose ``type`` is not ``"human"``,
    so a ``type``-based check would leave that subclass's marker settable.
    """
    if isinstance(message, BaseMessage):
        return isinstance(message, HumanMessage)
    if isinstance(message, dict):
        return (message.get("type") or message.get("role")) in {"human", "user"}
    return False


def _strip_external_message_metadata(message: Any) -> Any:
    """Remove server-owned metadata from an untrusted input message.

    Also stamps ``untrusted_input`` on a human message whose caller-owned markers
    would skip the input guardrail — see ``_mark_untrusted_framework_markers``.
    The stamp is applied after the strip loop, so a caller cannot preset it.
    """
    if not isinstance(message, BaseMessage):
        return message
    additional_kwargs = dict(message.additional_kwargs)
    additional_kwargs.pop(ORIGINAL_USER_CONTENT_KEY, None)
    for key in _SERVER_OWNED_MESSAGE_METADATA_KEYS:
        additional_kwargs.pop(key, None)
    from deerflow.knowledge.sources import strip_source_artifact

    artifact = getattr(message, "artifact", None)
    clean_artifact = strip_source_artifact(artifact)
    if _is_human_message_like(message):
        additional_kwargs = _mark_untrusted_framework_markers(additional_kwargs, message.name)
    if additional_kwargs == message.additional_kwargs and clean_artifact is artifact:
        return message
    update = {"additional_kwargs": additional_kwargs}
    if clean_artifact is not artifact:
        update["artifact"] = clean_artifact
    return message.model_copy(update=update)


def _strip_external_metadata_from_message_like(item: Any) -> Any:
    """Strip server-owned keys from message-like values outside ``messages``.

    The top-level ``messages`` channel is canonicalized and role-checked by
    ``_normalize_input_messages``. Other middleware-contributed channels may
    still carry either ``BaseMessage`` objects or raw dictionaries, so this
    helper preserves those shapes while stripping metadata and stamping
    ``untrusted_input`` where caller-owned markers would skip the guardrail.
    """
    if isinstance(item, BaseMessage):
        return _strip_external_message_metadata(item)
    if not isinstance(item, dict):
        return item
    from deerflow.knowledge.sources import strip_source_artifact

    artifact = item.get("artifact")
    clean_artifact = strip_source_artifact(artifact)
    if clean_artifact is not artifact:
        item = {**item, "artifact": clean_artifact}
    # 缺少(或非标本) ``additional_kwargs`` 是最自然的要求
    # 形状，它仍然需要标记: 减少消息会用 ``convert_to_messages``
    # 强迫命令，而命令供给 ``additional_kwargs={}``,
    # 所以一个无标记的 ``name="summary"`` 会到达护栏真用
    # 户的模型上回退。 将它作为两个步骤的空来对待，而不是作为两个步骤的空去对待。
    # 早点回来
    source_kwargs = item.get("additional_kwargs")
    source_kwargs = source_kwargs if isinstance(source_kwargs, dict) else {}
    additional_kwargs = {key: value for key, value in source_kwargs.items() if key not in _SERVER_OWNED_MESSAGE_METADATA_KEYS and key != ORIGINAL_USER_CONTENT_KEY}
    if _is_human_message_like(item):
        additional_kwargs = _mark_untrusted_framework_markers(additional_kwargs, item.get("name"))
    if additional_kwargs == source_kwargs:
        # 没有什么可以改变的——包括普通的密钥传递的
        # 信息，它决不能仅仅通过这里获得空洞的教条。
        return item
    return {**item, "additional_kwargs": additional_kwargs}


#:服务器拥有的由代表团领导的条目上的判定键:运
# 行时被标记:执行证据(引用判决 PR2,接受
# 核对表 PR4 ),一个:呼叫者绝对不能提供。
_SERVER_OWNED_DELEGATION_VERDICT_KEYS = frozenset({"receipt_verdict", "acceptance_verdict"})


def _strip_external_delegation_verdict(entry: Any) -> Any:
    """Remove runtime-stamped verdicts from a caller-supplied ledger entry.

    ``receipt_verdict``/``acceptance_verdict`` are server-owned execution
    evidence stamped at task write-back. Ledger entries are plain dicts, not
    messages, so the message-metadata stripper never sees them; without this
    a caller can persist a forged verdict that ``render_delegation_ledger``
    would present as fact.
    """
    if isinstance(entry, dict) and _SERVER_OWNED_DELEGATION_VERDICT_KEYS & entry.keys():
        return {key: value for key, value in entry.items() if key not in _SERVER_OWNED_DELEGATION_VERDICT_KEYS}
    return entry


def _normalize_input_messages(
    value: Any,
    *,
    location: str,
    trusted_internal: bool = False,
) -> list[BaseMessage]:
    """Coerce once, then check the actual role before any checkpoint write.

    Match add_messages' list-or-single convention. Checking raw ``role`` keys
    misses type aliases, (role, content) pairs, constructor envelopes and chunks.
    The normalized objects are also the ones forwarded to the graph: there is
    no second, unchecked interpretation of an accepted wire representation.
    """
    messages = value if isinstance(value, list) else [value]
    converted: list[BaseMessage] = []
    for index, item in enumerate(messages):
        try:
            message = convert_to_messages([item])[0]
        except (ValueError, TypeError, NotImplementedError, KeyError, AttributeError) as exc:
            # LangChain 错误可能包含完整的呼叫者消息。 其消息验证者为一些
            # 错误的字段而提出 AttributeError, e.g. a
            # string ``tool_calls`` on a AI message.
            raise HTTPException(
                status_code=400,
                detail=f"Invalid message at {location}[{index}]",
            ) from exc
        if not trusted_internal:
            if isinstance(message, SystemMessage) or (isinstance(message, ChatMessage) and message.role.strip().lower() in {"system", "developer"}):
                raise HTTPException(
                    status_code=400,
                    detail=(f"External system/developer messages are not allowed at {location}[{index}]"),
                )
            message = _strip_external_message_metadata(message)
        converted.append(message)
    return converted


#:只有国家频道的服务器写作。 ``goal_outcome``
# 是“目标达到”:记录清除满意目标写作。一个呼叫者副本会伪造一个。
SERVER_OWNED_STATE_CHANNELS = frozenset({"sandbox", "thread_data", "viewed_images", "goal_outcome"})


def _normalize_external_goal(value: Any, *, location: str) -> dict[str, Any] | None:
    """Require usable goal text without rebuilding caller-supplied goal state."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or not isinstance(value.get("objective"), str):
        raise HTTPException(status_code=400, detail=f"{location} must be an object with a string objective")
    if "__overwrite__" in value or value.get("type") == "__overwrite__":
        raise HTTPException(status_code=400, detail=f"{location} cannot contain an Overwrite marker")
    try:
        objective = normalize_goal_objective(value["objective"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{location}: {exc}") from None
    for field in ("continuation_count", "max_continuations", "no_progress_count", "max_no_progress_continuations"):
        if field in value and (type(value[field]) is not int or value[field] < 0):
            raise HTTPException(status_code=400, detail=f"{location}.{field} must be a non-negative integer")
    return {**value, "objective": objective}


def strip_server_owned_state_metadata(values: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and sanitize caller-supplied state values before checkpointing.

    The ``SERVER_OWNED_STATE_CHANNELS`` are rejected. The ``messages`` channel
    is canonicalized to a list of ``BaseMessage``
    objects, rejects external system/developer roles with HTTP 400, and strips
    server-owned metadata. Other channels keep their existing shapes while
    forged metadata and delegation verdicts are removed. ``normalize_input``
    applies the same message boundary to run input.

    The thread-state mutation route writes values straight into a checkpoint,
    so an authenticated client must not be able to persist forged provenance,
    transform trails, or privileged message roles. Every channel is walked
    because middleware-contributed channels can also carry message-like values.
    """
    rejected = SERVER_OWNED_STATE_CHANNELS.intersection(values)
    if rejected:
        raise HTTPException(
            status_code=400,
            detail=f"External {sorted(rejected)[0]} state is not allowed",
        )

    stripped: dict[str, Any] = {}
    for channel, value in values.items():
        if channel == "goal":
            stripped[channel] = _strip_external_metadata_from_message_like(_normalize_external_goal(value, location="values.goal"))
        elif channel == "messages" and value is not None:
            stripped[channel] = _normalize_input_messages(value, location="values.messages")
        elif channel == "delegations" and isinstance(value, list):
            stripped[channel] = [_strip_external_delegation_verdict(item) for item in value]
        elif isinstance(value, list):
            stripped[channel] = [_strip_external_metadata_from_message_like(item) for item in value]
        else:
            stripped[channel] = _strip_external_metadata_from_message_like(value)
    return stripped


def normalize_input(raw_input: dict[str, Any] | None, *, trusted_internal: bool = False) -> dict[str, Any]:
    """Convert LangGraph Platform input format to LangChain state dict.

    Delegates dict→message coercion to ``langchain_core.messages.utils.convert_to_messages``
    so that ``additional_kwargs`` (e.g. uploaded-file metadata — gh #3132), ``id``,
    ``name``, and history roles (ai/tool) survive unchanged. System/developer
    messages require authenticated internal admission; ordinary API credentials
    (including admin and PAT callers) do not grant system-prompt authority. An earlier
    hand-rolled version only forwarded ``content`` and collapsed every role to
    ``HumanMessage``, which silently stripped frontend-supplied attachments.

    Malformed message dicts (missing ``role``/``type``/``content``, unsupported
    role, etc.) raise ``HTTPException(400)`` with the offending index, instead
    of bubbling up as a 500.  The gateway is a system boundary, so per-entry
    validation errors are the right shape for clients to retry against.

    The ``SERVER_OWNED_STATE_CHANNELS`` are also rejected. External callers
    cannot select a provider resource by id, supply host image paths, or forge a
    met goal; trusted internal run admission may carry restored values. A caller
    ``goal`` replaces the goal, so it also clears the previous ``goal_outcome``.

    ``original_user_content``, dynamic-context reminder markers, the transient
    view-image context marker, the execution-only knowledge-scope marker, tool
    receipts, delegated receipt metadata/verdicts, and ``untrusted_input`` are
    server-owned. External callers cannot supply them; trusted internal channel
    calls may preserve metadata they added before invoking this boundary. The
    same applies to the ``delegations`` channel: a caller-supplied ledger entry's
    ``receipt_verdict`` is a forgery and is stripped before the graph runs.

    ``hide_from_ui`` and a human ``summary`` name are the exception: they stay
    caller-owned and are deliberately preserved, because ``hide_from_ui`` is also
    how three frontend senders (quoted conversation context, sidecar context, the
    agent save command) keep a context message out of the transcript, and nothing
    else hides those. What they must not do is tell
    ``is_genuine_user_message`` the framework authored the message, which would
    skip input sanitization — so a caller's message carrying either marker is
    stamped with ``untrusted_input`` instead, and
    ``requires_input_sanitization`` sanitizes it anyway. That key is stripped
    first, so a caller can neither forge nor clear it. HumanInputCard replies need
    no stamp: a valid ``human_input_response`` already makes them genuine.
    """
    if raw_input is None:
        return {}
    if not trusted_internal:
        rejected = SERVER_OWNED_STATE_CHANNELS.intersection(raw_input)
        if rejected:
            raise HTTPException(
                status_code=400,
                detail=f"External {sorted(rejected)[0]} state is not allowed",
            )
    result = raw_input
    messages = raw_input.get("messages")
    if messages is not None:
        converted = _normalize_input_messages(messages, location="input.messages", trusted_internal=trusted_internal)
        result = {**raw_input, "messages": converted}
    if not trusted_internal:
        delegations = result.get("delegations")
        if isinstance(delegations, list):
            cleaned = [_strip_external_delegation_verdict(entry) for entry in delegations]
            if cleaned != delegations:
                result = {**result, "delegations": cleaned}
        # merge_goal 忽略了 None,因此只有一个目标值来取代这个目标。
        if result.get("goal") is not None:
            result = {**result, "goal": _normalize_external_goal(result["goal"], location="input.goal"), "goal_outcome": None}
    return result


def _assign_missing_run_input_message_ids(graph_input: dict[str, Any], *, thread_id: str, idempotency_key: str | None) -> dict[str, Any]:
    """Give the run record and graph the same IDs before add_messages runs.

    Keyed retries must produce the same IDs before run admission compares their
    input. Unkeyed runs get fresh IDs so repeated text remains a new turn.
    Caller-supplied IDs and the original request objects are left untouched.
    """
    messages = graph_input.get("messages")
    if not isinstance(messages, list):
        return graph_input

    used_ids = {message.id for message in messages if isinstance(message, BaseMessage) and message.id}
    assigned = []
    changed = False
    for index, message in enumerate(messages):
        if not isinstance(message, BaseMessage) or message.id:
            assigned.append(message)
            continue
        attempt = 0
        while True:
            if idempotency_key is None:
                message_id = str(uuid.uuid4())
            else:
                name = f"deerflow:run-input:{thread_id}:{idempotency_key}:{index}:{attempt}"
                message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, name))
            if message_id not in used_ids:
                break
            attempt += 1
        used_ids.add(message_id)
        assigned.append(message.model_copy(update={"id": message_id}))
        changed = True
    return {**graph_input, "messages": assigned} if changed else graph_input


def _canonical_run_record_input(
    raw_input: dict[str, Any] | None,
    graph_input: object,
) -> dict[str, Any] | None:
    """Persist the same normalized messages that cross run admission.

    The run record is a client-visible audit surface. Keeping the original raw
    message there would preserve a non-canonical scope even though the graph
    receives the validated form.
    """
    if not isinstance(graph_input, dict):
        return raw_input
    canonical = dict(raw_input or {})
    messages = graph_input.get("messages")
    if isinstance(messages, list):
        canonical["messages"] = [message.model_dump(mode="json") if isinstance(message, BaseMessage) else message for message in messages]
    return canonical


RUN_IDEMPOTENCY_REQUEST_VERSION = 1


def _strict_json_identity(value: Any, active: set[int] | None = None) -> Any:
    """Return a type-preserving, order-stable identity for a JSON value."""
    value_type = type(value)
    if value is None:
        return ["null"]
    if value_type is bool:
        return ["bool", value]
    if value_type is int:
        return ["int", str(value)]
    if value_type is float:
        if not math.isfinite(value):
            raise ValueError("non-finite number")
        return ["float", value.hex()]
    if value_type is str:
        return ["string", value]
    if value_type not in {list, dict}:
        raise TypeError(f"unsupported {value_type.__name__}")

    active = active if active is not None else set()
    identity = id(value)
    if identity in active:
        raise ValueError("cyclic value")
    active.add(identity)
    try:
        if value_type is list:
            return ["array", [_strict_json_identity(item, active) for item in value]]
        if not all(type(key) is str for key in value):
            raise TypeError("object keys must be strings")
        return [
            "object",
            [[key, _strict_json_identity(value[key], active)] for key in sorted(value)],
        ]
    finally:
        active.remove(identity)


def _run_idempotency_request(body: RunCreateRequest) -> dict[str, Any]:
    """Build the versioned request identity persisted for keyed admissions."""
    command = getattr(body, "command", None)
    if not command or command.get("resume") is None:
        return {"version": RUN_IDEMPOTENCY_REQUEST_VERSION, "kind": "input"}
    try:
        identity = _strict_json_identity(command["resume"])
        encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    except (RecursionError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="command.resume must be a finite, acyclic strict JSON value") from exc
    return {
        "version": RUN_IDEMPOTENCY_REQUEST_VERSION,
        "kind": "resume",
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


def _legacy_stored_idempotency_request(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Read only the exact private identity shape emitted by the old writer."""
    identity = kwargs.get("idempotency_request")
    if not isinstance(identity, dict) or set(identity) != {"version", "kind", "sha256"}:
        return None
    if identity.get("version") != RUN_IDEMPOTENCY_REQUEST_VERSION or identity.get("kind") != "resume":
        return None
    digest = identity.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        return None
    return identity


_DEFAULT_ASSISTANT_ID = "lead_agent"


# 朗格法-相配层从 ``body.context`` 向跑的配置
# ``config["context"]`` 中前进的运行文本密钥白名单 LangGraph --0.6中
# 存在，但这些值必须写给 ``configurable`` (对于遗产
# ``_get_runtime_config`` 消费者)和 ``context``,因为 LangGraph
# -1.1.9不再产生 ``ToolRuntime.context`` 了。
# ``configurable``,面向消费者如 ``setup_agent``.
_CONTEXT_CONFIGURABLE_KEYS: frozenset[str] = frozenset(
    {
        "model_name",
        "mode",
        "thinking_enabled",
        "reasoning_effort",
        "is_plan_mode",
        "subagent_enabled",
        "max_concurrent_subagents",
        "max_total_subagents",
        "agent_name",
        "is_bootstrap",
        "bootstrap_draft",
    }
)

# 钥匙只为内部认证的呼叫者调度器道)而获得。
# ``interaction_mode`` 和 ``non_interactive`` 控制澄清的可用性;
# 任意 HTTP / IM 客户不得强迫自主执行。
_CONTEXT_INTERNAL_CALLER_KEYS: frozenset[str] = frozenset({"interaction_mode", "non_interactive"})

# 服务器拥有的授权和沙箱生命周期身份域，绝不允许从客户端
# 提供 ``body.config.context`` 或
# ``body.config.configurable``. They
# 或由网关认证状态产生，从单独认证的内部请求通道
# 中被认可，或为 LangGraph 服务器预留。
#   ``is_internal`` ——取自 ``request.state.auth_source``
#   ``authz_attributes`` ——第1A阶段没有出入口的侧出厂。已清关。
#   ``channel_user_id`` ——只从信任的内部背景接受。
#   ``langgraph_auth_user*`` ——仅由 LangGraph 服务器认证人居住。
#   ``sandbox_*_id`` ——只在跑道/水管生命周期内创建。
_SERVER_OWNED_RUNTIME_CONTEXT_KEYS: frozenset[str] = (
    frozenset(
        {
            "is_internal",
            "authz_attributes",
            "channel_user_id",
            "is_subagent",
            "agent_id",
            "__run_loop_detection_recorder",
            "__run_tool_promotion_recorder",
            "__run_tool_progress_recorder",
            "langgraph_auth_user",
            "langgraph_auth_user_id",
            THREAD_INCARNATION_METADATA_GUARD_KEY,
            # 服务器自控被绑定的项目快照(spec `7.1):
            # 从 threads_meta 入站时解决一次。
            # 客户端提供的值在任一运行配置区段都决不能活下来。
            PROJECT_CONTEXT_KEY,
            KNOWLEDGE_SCOPE_KEY,
            KNOWLEDGE_SCOPE_RUNTIME_KEY,
            HR_DATABASE_READER_KEY,
        }
    )
    | SANDBOX_SERVER_OWNED_CONTEXT_KEYS
)

# 密钥从 ``body.context`` 输入 ``config['context']``
# ONLY (无) 运行时上下文变成 ``ToolRuntime.context`` /
# ``runtime.context``),从不进入 ``config['configurable']``。
# 这些由工具和中间软件从 ``runtime.context`` 并且没有理由生活
# ``configurable`` ——和 ``configurable`` 持续在检查点，所以，我说
# 保存诸如 ``github_token`` 等
# 秘密，避免在检查点商店中写出一个短命的安装符。
#
#   ``github_token`` -由 GitHub 道机
#                              所铸造的App安装符;bash工具将其曝光为 ``GH_TOKEN``
#                              / ``GITHUB_TOKEN`` 等
#                              ``gh`` 和 ``git`` 推为bot,而不是主机用户。
#   ``disable_clarification`` ——为非互
#                              动性频道 GitHub Webhook 设置，故
#                              ClarificationMiddleware 为入场取胜而不用死跑道。
#
#   ``channel_name`` -互动策略使用的可信赖的频道身份。
#
# 这些由频道运行的政策 ``ChannelManager._apply_channel_policy``
# 和 ``app.gateway.github.run_policy``
# 制成的服务器侧面，通过内部认证的请求频道到达网关，因此它们也只属于内部范
# 围——见:data: `_INTERNAL_ONLY_CONTEXT_KEYS`.
_CONTEXT_RUNTIME_ONLY_KEYS: frozenset[str] = frozenset({"github_token", "disable_clarification", "channel_name"})

# 公共运行控制通过 body.context 接受，而不是 body.config.
_MODEL_SELECTION_CONTEXT_KEYS = frozenset({"subagent_model_name", "model_selection_requested"})

# 每个运行的文本密钥，一个外部客户端都可能永远无法提供，在其中任一部分。
# 这两套仅在以下两个方面有所不同:* 合法的内部征召者的价值
# 土地(仅两节对 ``context`` );其信任要求相同。
#
# ``disable_clarification`` 不是 ``non_interactive`` 更温和的表亲:
# ``ClarificationMiddleware`` 回答每一个澄清——
# ``risk_confirmation`` 包括——用"不问而得"而不是打断，
# ``SandboxMiddleware`` 将两个键读作同一种非交互信号。
# 因此，接受客户的证明，复制了 ``non_interactive``
# 门存在防止 ``github_token`` 的效应，即
# ``bash`` 出口为 ``GH_TOKEN`` /
# ``GITHUB_TOKEN`` 的活证，通过
# ``body.config['configurable']`` 走私的复制件将写给检查点商店。
_INTERNAL_ONLY_CONTEXT_KEYS: frozenset[str] = _CONTEXT_INTERNAL_CALLER_KEYS | _CONTEXT_RUNTIME_ONLY_KEYS | _SERVER_OWNED_RUNTIME_CONTEXT_KEYS


def strip_internal_context_keys(config: dict[str, Any]) -> None:
    """Drop internal-only keys a non-internal caller smuggled into the run config.

    Gating :func:`merge_run_context_overrides` is not enough on its own:
    ``build_run_config`` copies a client-supplied ``body.config['context']`` /
    ``body.config['configurable']`` verbatim, so the same keys must be scrubbed
    from both sections after the config is assembled.
    """
    for section in ("context", "configurable"):
        value = config.get(section)
        if isinstance(value, dict):
            for key in _INTERNAL_ONLY_CONTEXT_KEYS | _SERVER_OWNED_RUNTIME_CONTEXT_KEYS:
                value.pop(key, None)


def _sanitize_request_client_context(raw: Any) -> dict[str, Any] | None:
    """Sanitize a caller's ``context.client``, logging when fields are dropped.

    The log line carries no values: ``client.name`` and preference values are
    caller-controlled text.
    """
    client = sanitize_client_context(raw)
    if client != raw:
        logger.debug("Dropped or normalized context.client fields from the run request (kept_any=%s)", client is not None)
    return client


def merge_run_context_overrides(config: dict[str, Any], context: Mapping[str, Any] | None, *, internal: bool = False) -> None:
    """Merge whitelisted keys from ``body.context`` into both ``config['configurable']``
    and ``config['context']`` so they are visible to legacy configurable readers and
    to LangGraph ``ToolRuntime.context`` consumers (e.g. the ``setup_agent`` tool —
    see issue #2677).

    ``user_id`` is intentionally propagated into ``config['context']`` in addition to
    the whitelisted keys, so non-web callers (e.g. IM channels) that supply identity in
    ``body.context`` keep it on ``ToolRuntime.context``. It is merged with
    ``setdefault`` so a server-authenticated id stamped by
    :func:`inject_authenticated_user_context` always wins over the client-supplied one.

    :data:`_CONTEXT_INTERNAL_CALLER_KEYS` are also forwarded when ``internal``
    is True; for non-internal callers those keys are dropped from client requests
    by :func:`strip_internal_context_keys`.

    A second set of keys (``_CONTEXT_RUNTIME_ONLY_KEYS`` — e.g. ``github_token``,
    ``disable_clarification``) is likewise forwarded only when ``internal`` is True,
    and then into ``config['context']`` only, never ``configurable``. These are
    secrets / runtime flags read by tools and middlewares from ``runtime.context``;
    keeping them out of ``configurable`` avoids persisting a short-lived token in the
    checkpoint store.

    Client capability context is runtime-only: it is sanitized and copied into
    ``config['context']['client']`` but never into ``configurable``.
    """
    existing_configurable = config.get("configurable")
    if isinstance(existing_configurable, dict):
        # ``build_run_config`` 份) 逐字记录 ``body.config['configurable']``
        # 份), ``configurable`` 份) 仍保留在检查点份).
        existing_configurable.pop("client", None)
        existing_configurable.pop("locale", None)
    existing_runtime_context = config.get("context")
    if isinstance(existing_runtime_context, dict) and "locale" in existing_runtime_context:
        locale = ui_locale(existing_runtime_context)
        existing_runtime_context.pop("locale")
        if locale is not None:
            existing_runtime_context["locale"] = locale
    for section in (existing_configurable, existing_runtime_context):
        if isinstance(section, dict):
            for key in _MODEL_SELECTION_CONTEXT_KEYS:
                section.pop(key, None)
    if isinstance(existing_runtime_context, dict) and "client" in existing_runtime_context:
        existing_client_context = _sanitize_request_client_context(existing_runtime_context.get("client"))
        if existing_client_context is None:
            existing_runtime_context.pop("client", None)
        else:
            existing_runtime_context["client"] = existing_client_context

    if not context:
        return

    configurable = config.setdefault("configurable", {})
    runtime_context = config.setdefault("context", {})
    # UI 语言是公共请求数据，从不默认检查点。 明确无效/
    # 无效值清除了遗产 config.context 偏好。
    if "locale" in context and isinstance(runtime_context, dict):
        runtime_context.pop("locale", None)
        locale = ui_locale(context)
        if locale is not None:
            runtime_context["locale"] = locale
    keys = _CONTEXT_CONFIGURABLE_KEYS | _CONTEXT_INTERNAL_CALLER_KEYS if internal else _CONTEXT_CONFIGURABLE_KEYS
    for key in keys:
        if key in context:
            if isinstance(configurable, dict):
                configurable.setdefault(key, context[key])
            if isinstance(runtime_context, dict):
                runtime_context.setdefault(key, context[key])
    # 明确选择属于这一运行，绝不是检查点默认。
    # 在组装过程中和在儿童发送时，对经认证的身份
    # 授权使用模型。这些字段没有给予额外权限。
    for key in _MODEL_SELECTION_CONTEXT_KEYS:
        if key in context:
            value = context[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise HTTPException(status_code=400, detail="A configured model name is required.")
            if isinstance(runtime_context, dict):
                runtime_context[key] = value
    if "model_selection_requested" in context and (context.get("model_name") != context["model_selection_requested"] or not isinstance(runtime_context, dict) or runtime_context.get("model_name") != context["model_selection_requested"]):
        raise HTTPException(status_code=400, detail="model_selection_requested must match model_name in context.")
    # 仅以上下文为主的键(密/运行时旗))只降落于 ``config['context']``
    # ——从不登陆 ``configurable``
    # (在检查点中坚持),并且只降落于内部的来电者，唯一合法的生产者。
    if internal:
        for key in _CONTEXT_RUNTIME_ONLY_KEYS:
            if key in context and isinstance(runtime_context, dict):
                runtime_context.setdefault(key, context[key])
    if "user_id" in context and isinstance(runtime_context, dict):
        runtime_context.setdefault("user_id", context["user_id"])

    if "client" in context:
        client_context = _sanitize_request_client_context(context["client"])
        if client_context is not None and isinstance(runtime_context, dict):
            runtime_context.setdefault("client", client_context)


async def resolve_trusted_internal_owner_for_attribution(request: Request, owner_user_id: str | None) -> Any | None:
    """Resolve the DeerFlow user used only for trusted internal attribution."""

    if not owner_user_id:
        return None
    user = getattr(request.state, "user", None)
    if getattr(user, "system_role", None) != INTERNAL_SYSTEM_ROLE:
        return None
    try:
        return await get_local_provider().get_user(owner_user_id)
    except Exception:
        logger.exception("Failed to resolve trusted internal owner %s", sanitize_log_param(owner_user_id))
        return None


def inject_authenticated_user_context(
    config: dict[str, Any],
    request: Request,
    *,
    internal_owner_user: Any | None = None,
    request_context: Mapping[str, Any] | None = None,
) -> None:
    """Stamp the authenticated user into the run context for background tools.

    Tool execution may happen after the request handler has returned, so tools
    that persist user-scoped files should not rely only on ambient ContextVars.
    The value comes from server-side auth state, never from client context.

    ``request_context.channel_user_id`` is the sole exception: it is honored
    only after ``request.state.auth_source`` proves the caller is internal.
    Values copied through the free-form RunnableConfig are always cleared.
    """

    # --- 服务器拥有的授权和沙箱生命周期身份字段 -- -- 从两个
    # 配置部分清除任何客户端预设的值， 然后写权威值 is_internal。
    # 这在 ALL 早期返回之前运行， 这样即使 user_id
    # -is- None路径都会得到定义值 is_internal。
    runtime_context = config.setdefault("context", {})
    if not isinstance(runtime_context, dict):
        raise TypeError("run context must be a mapping")
    for key in _SERVER_OWNED_RUNTIME_CONTEXT_KEYS:
        runtime_context.pop(key, None)
    configurable = config.get("configurable")
    if isinstance(configurable, dict):
        for key in _SERVER_OWNED_RUNTIME_CONTEXT_KEYS:
            configurable.pop(key, None)
    auth_source = getattr(getattr(request, "state", None), "auth_source", None)
    # ``user_id`` 是服务器拥有的 EXTERNAL 呼叫器:
    # 它现在选择了用户的认证用户范围 MCP 的用户授权注射，所以
    # 客户端的值决不能在低于任何早期返回的情况下存活下来——在这里擦除
    # 并只从 ``request.state.user`` 恢复。
    # 内部呼叫器 IM 频道调度器是故意的例外:它们认证了自己的端口。
    # 用户和在运行上下文中提供该身份 PR #
    # 3294,下面的内部作用分支保留该身份。
    user = getattr(getattr(request, "state", None), "user", None)
    if auth_source != AUTH_SOURCE_INTERNAL and getattr(user, "system_role", None) != INTERNAL_SYSTEM_ROLE:
        runtime_context.pop("user_id", None)
        if isinstance(configurable, dict):
            configurable.pop("user_id", None)
    runtime_context["is_internal"] = auth_source == AUTH_SOURCE_INTERNAL
    if auth_source == AUTH_SOURCE_INTERNAL and request_context is not None:
        channel_user_id = request_context.get("channel_user_id")
        if channel_user_id is not None:
            runtime_context["channel_user_id"] = channel_user_id

    user = getattr(request.state, "user", None)
    user_id = getattr(user, "id", None)
    if user_id is None:
        return

    if getattr(user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
        runtime_context = config.setdefault("context", {})
        if not isinstance(runtime_context, dict):
            return
        if internal_owner_user is None:
            runtime_context.pop("user_role", None)
            runtime_context.pop("oauth_provider", None)
            runtime_context.pop("oauth_id", None)
            return
        owner_user_id = getattr(internal_owner_user, "id", None)
        if owner_user_id is not None:
            runtime_context["user_id"] = str(owner_user_id)
        runtime_context["user_role"] = getattr(internal_owner_user, "system_role", None)
        runtime_context["oauth_provider"] = getattr(internal_owner_user, "oauth_provider", None)
        runtime_context["oauth_id"] = getattr(internal_owner_user, "oauth_id", None)
        return

    runtime_context = config.setdefault("context", {})
    if isinstance(runtime_context, dict):
        runtime_context["user_id"] = str(user_id)
        runtime_context["user_role"] = getattr(user, "system_role", None)
        runtime_context["oauth_provider"] = getattr(user, "oauth_provider", None)
        runtime_context["oauth_id"] = getattr(user, "oauth_id", None)


def resolve_agent_factory(assistant_id: str | None):
    """Resolve the agent factory callable from config.

    Custom agents are implemented as ``lead_agent`` + an ``agent_name``
    injected into ``configurable`` or ``context`` — see
    :func:`build_run_config`.  All ``assistant_id`` values therefore map to the
    same factory; the routing happens inside the assembly when it reads
    ``cfg["agent_name"]``.

    The result is ``assemble_lead_agent``, which returns a
    ``LeadAgentAssembly(graph, descriptor)`` rather than a bare graph, so every
    consumer must unwrap ``.graph``. A third-party factory that still returns a
    bare graph keeps working: the unwrap sites are type-checked, not assumed.
    """
    from deerflow.agents.lead_agent.agent import assemble_lead_agent

    return assemble_lead_agent


# 铅代理重现预算限制。 网关必须 NOT 信任客户端提供的
# ``recursion_limit`` 逐字记录:任意大值允许一次运行执行未约束
# LangGraph 超步(每个超步至少一个 LLM ), 允许运行
# API 成本 / DoS. ``_DEFAULT_RECURSION_LIMIT``
# 是应用程序配置无法被装入时的回退。 正常服务器默认和硬
# 上限可配置于 ``AppConfig.recursion_limit`` 和
# ``AppConfig.max_recursion_limit``.
_DEFAULT_RECURSION_LIMIT = 100
_DEFAULT_MAX_RECURSION_LIMIT = 1000
WORKSPACE_DEFAULT_RECURSION_LIMIT = 1000


def _resolve_gateway_recursion_limits() -> tuple[int, int]:
    """Resolve the run default and ceiling from one hot-reloaded snapshot."""
    try:
        app_config = get_app_config()
        raw = app_config.recursion_limit
        max_limit = app_config.max_recursion_limit
        if raw > max_limit:
            logger.warning(
                "recursion_limit %d exceeds max_recursion_limit %d; clamped to %d for Gateway runs",
                raw,
                max_limit,
                max_limit,
            )
        return min(raw, max_limit), max_limit
    except Exception:
        logger.warning(
            "failed to load app config; falling back to recursion_limit=%d and max_recursion_limit=%d for Gateway runs",
            _DEFAULT_RECURSION_LIMIT,
            _DEFAULT_MAX_RECURSION_LIMIT,
        )
        return _DEFAULT_RECURSION_LIMIT, _DEFAULT_MAX_RECURSION_LIMIT


def _resolve_max_recursion_limit() -> int:
    """Resolve the clamp ceiling from ``AppConfig.max_recursion_limit``.

    Falls back to ``_DEFAULT_MAX_RECURSION_LIMIT`` when the app config cannot be
    loaded (e.g. no ``config.yaml`` in a bare unit-test environment) so that the
    clamp still applies rather than crashing the run-config assembly.
    """
    try:
        return get_app_config().max_recursion_limit
    except Exception:
        return _DEFAULT_MAX_RECURSION_LIMIT


async def _load_browser_run_preferences(request: Request, user) -> BrowserRunPreferences | None:
    """使用网关已经验证的网页账号读取偏好。"""
    if user is None or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        return None

    from app.gateway.organization.runtime_policy import effective_preferences
    from deerflow.persistence.engine import get_session_factory

    sessions = get_session_factory()
    if sessions is None:
        return None
    return await effective_preferences(sessions, user)


def _resolve_scheduler_recursion_limit() -> int:
    """Resolve the scheduled-run recursion_limit from ``AppConfig.scheduler``.

    Falls back to ``_DEFAULT_RECURSION_LIMIT`` when the app config cannot be
    loaded so a missing ``config.yaml`` in tests still launches with the server
    default rather than crashing dispatch. The value is clamped to
    ``max_recursion_limit`` here, at dispatch, so an operator value above the
    ceiling never reaches ``build_run_config`` as an unclamped value — which
    would otherwise be misattributed as a "client" overage and emit a
    ``clamped client recursion_limit`` warning on every scheduled run.
    ``build_run_config`` keeps its own clamp for genuine client-supplied
    bodies (defense in depth; its warning then only fires for real clients).

    Both silent paths now emit an operator-visible warning: the pre-clamp
    (operator value above ``max_recursion_limit``) and the config-load failure
    fallback (``_DEFAULT_RECURSION_LIMIT`` returned instead of the operator
    value).
    """
    try:
        raw = get_app_config().scheduler.recursion_limit
        max_limit = _resolve_max_recursion_limit()
        if raw > max_limit:
            logger.warning(
                "scheduler.recursion_limit %d exceeds max_recursion_limit %d; clamped to %d for scheduled runs",
                raw,
                max_limit,
                max_limit,
            )
        return min(raw, max_limit)
    except Exception:
        logger.warning(
            "failed to load app config; falling back to recursion_limit=%d for scheduled runs",
            _DEFAULT_RECURSION_LIMIT,
        )
        return _DEFAULT_RECURSION_LIMIT


def _clamp_recursion_limit(value: Any, max_limit: int, default_limit: int) -> int:
    """Clamp a client-supplied ``recursion_limit`` into a safe server range.

    Non-integer values (including ``bool``, an ``int`` subclass) and non-positive
    values fall back to the configured default; valid positive integers are
    capped at ``max_limit`` (from ``AppConfig.max_recursion_limit``).
    """
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return default_limit
    return min(value, max_limit)


def custom_agent_name(assistant_id: str | None) -> str | None:
    """Return the custom agent *assistant_id* selects, or ``None`` for the lead agent.

    Custom names are normalized (trimmed, lowercased, ``_`` to ``-``) and must
    then contain only letters, digits and hyphens.

    Raises:
        ValueError: *assistant_id* cannot name an agent.
    """
    if not assistant_id or assistant_id == _DEFAULT_ASSISTANT_ID:
        return None
    normalized = assistant_id.strip().lower().replace("_", "-")
    if not normalized or not re.fullmatch(r"[a-z0-9-]+", normalized):
        raise ValueError(f"Invalid assistant_id {assistant_id!r}: must contain only letters, digits, and hyphens after normalization.")
    return normalized


def build_run_config(
    thread_id: str,
    request_config: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    *,
    assistant_id: str | None = None,
) -> dict[str, Any]:
    """Build a RunnableConfig dict for the agent.

    When *assistant_id* refers to a custom agent (anything other than
    ``"lead_agent"`` / ``None``), the name is forwarded as ``agent_name`` in
    both ``configurable`` and ``context`` so it is visible to legacy
    configurable readers and to LangGraph ``ToolRuntime.context`` consumers
    (e.g. the ``setup_agent`` tool, which since LangGraph >=1.1.9 no longer
    falls back from ``context`` to ``configurable``).  An explicit
    ``agent_name`` in either container takes precedence over the value
    derived from ``assistant_id``.  ``make_lead_agent`` reads this key to
    load the matching ``agents/<name>/SOUL.md`` and per-agent config —
    without it the agent silently runs as the default lead agent.

    This mirrors the channel manager's ``_resolve_run_params`` logic. IM
    channel runs send no ``recursion_limit`` unless their session config or
    channel policy sets one, so they get the same configured default here.
    """
    # 铅代理再现预算(仅指铅图的 LangGraph 超步): 独
    # 立于子智能体深度: a `task()` 调度在 ONE 内
    # 部运行整个子智能体铅代理工具-节点步骤， 子智能体通过
    # `subagents.max_turns` 执行自己的限制。 不要
    # 将本预算与通用子智能体 ' s max_turns 相混淆。
    default_recursion_limit, max_recursion_limit = _resolve_gateway_recursion_limits()
    config: dict[str, Any] = {"recursion_limit": default_recursion_limit}
    if request_config:
        caller_configurable = request_config.get("configurable")
        if caller_configurable is not None and not isinstance(caller_configurable, Mapping):
            raise ValueError("request config 'configurable' must be a mapping or null.")
        # LangGraph 0.6. 0. 0. 0 引入了 ``context``,
        # 作为传递线程级数据的优先方式， 并拒绝包含 ``configurable``
        # 和 ``context`` 的请求。 如果呼叫者已经发送 ``context``,
        # 请尊重它并跳过我们自己的 ``configurable`` dict。
        if "context" in request_config:
            if "configurable" in request_config:
                logger.warning(
                    "build_run_config: client sent both 'context' and 'configurable'; preferring 'context' (LangGraph >= 0.6.0). thread_id=%s, caller_configurable keys=%s",
                    thread_id,
                    list((caller_configurable or {}).keys()),
                )
            context_value = request_config["context"]
            if context_value is None:
                context = {}
            elif isinstance(context_value, Mapping):
                # 电话源源 ``__`` 提供-prefixed 键:这
                # 些是电源的私人跑线通道(技能秘密来源、活动机密集、运
                # 行日记)。 电话源不能播种并伪造内部状态 e.g。 假
                # 的(98730)。 否则，电源将绕过电源
                # ``__slash_skill_secret_source``。
                # 技能启用/ ALLLIS/ 声明门#3938。 合法
                # 的呼叫键 ``secrets``, ``user_id``,
                # 模型覆盖) 从未使用过 ``__`` 前缀。
                context = {key: value for key, value in context_value.items() if not (isinstance(key, str) and key.startswith("__"))}
            else:
                raise ValueError("request config 'context' must be a mapping or null.")
            context["thread_id"] = thread_id
            config["context"] = context
            # 检查点存储器总是通过可配置的"(" thread_id ")"来
            # 表示范围，无论呼叫者是否通过上下文(" e.g ")来驱动跑道。
            # 请求范围机密， #3861. thread_id 来
            # 源于 URL 路径，而不是调用者配置， 因此在此镜
            # 像，同时保留有秘密的上下文密钥， 使其不可用来配置。
            config["configurable"] = {"thread_id": thread_id}
        else:
            configurable = {"thread_id": thread_id}
            configurable.update(caller_configurable or {})
            configurable["thread_id"] = thread_id
            config["configurable"] = configurable
        for k, v in request_config.items():
            if k not in ("configurable", "context"):
                config[k] = v
        # 永远不要信任一个客户端提供的 recursion_limit
        # 逐字记录:将其夹入安全服务器范围，所以单行不能执行无
        # 约束 LangGraph 超步(跑出 LLM 成本/DoS)
        # . 通关后应用，这样它就可以覆盖客户端发送的任何内容。
        if "recursion_limit" in request_config:
            clamped = _clamp_recursion_limit(request_config["recursion_limit"], max_recursion_limit, default_recursion_limit)
            if clamped != request_config["recursion_limit"]:
                logger.warning(
                    "build_run_config: clamped client recursion_limit %r -> %d (max %d). thread_id=%s",
                    request_config["recursion_limit"],
                    clamped,
                    max_recursion_limit,
                    thread_id,
                )
            config["recursion_limit"] = clamped
    else:
        config["configurable"] = {"thread_id": thread_id}

    # 调用者指定非默认助手时， 输入自定义智能体名称。
    # 在两个选项的容器中都有一个明确字 agent_name,即运行时。
    normalized = custom_agent_name(assistant_id)
    if normalized is not None:
        configurable = config.setdefault("configurable", {})
        runtime_context = config.setdefault("context", {})
        explicit_agent_name: str | None = None
        if isinstance(configurable, dict) and isinstance(configurable.get("agent_name"), str):
            explicit_agent_name = configurable["agent_name"]
        elif isinstance(runtime_context, dict) and isinstance(runtime_context.get("agent_name"), str):
            explicit_agent_name = runtime_context["agent_name"]
        effective_agent_name = explicit_agent_name or normalized
        if isinstance(configurable, dict):
            configurable["agent_name"] = effective_agent_name
        if isinstance(runtime_context, dict):
            runtime_context["agent_name"] = effective_agent_name
        config.setdefault("run_name", resolve_root_run_name(config, normalized))
    for section in ("configurable", "context"):
        external_values = config.get(section)
        if isinstance(external_values, dict):
            external_values.pop(INTERNAL_CHECKPOINT_MODE_KEY, None)

    if metadata:
        # 被合并到副本上: 配置 ['" 元数据 ""是和呼叫
        # 者的 body.config ["元数据"] (在副
        # 本引用上方的通过) 相同的命令对象， 并进行现场更新，
        # 将服务器上印有的密钥 - 微量ID - 写入请求
        # 机构， 并且作为运行的 kwargs 被坚持和回放。
        existing_metadata = config.get("metadata")
        merged_metadata = dict(existing_metadata) if isinstance(existing_metadata, dict) else {}
        merged_metadata.update(metadata)
        config["metadata"] = merged_metadata
    return config


def build_checkpoint_state_mutation_accessor(
    request: Request,
    *,
    thread_id: str,
    as_node: str,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
    state_schema: Any | None = None,
) -> tuple[CheckpointStateAccessor, dict[str, Any]]:
    """Build a state-only graph whose writer node finishes immediately.

    ``state_schema`` should be the thread's effective schema (from
    :func:`graph_state_schema` on the assistant graph) whenever the write
    carries materialized state; with the base-schema fallback, channels
    contributed by custom middleware are silently discarded.
    """
    mode = getattr(request.app.state, "checkpoint_channel_mode", "full")
    config: dict[str, Any] = {
        "configurable": {
            "thread_id": thread_id,
            "checkpoint_ns": checkpoint_ns,
        }
    }
    if checkpoint_id is not None:
        config["configurable"]["checkpoint_id"] = checkpoint_id
    inject_checkpoint_mode(config, mode)

    graph = build_state_mutation_graph(as_node, mode, state_schema)
    accessor = CheckpointStateAccessor.bind(
        graph,
        get_checkpointer(request),
        store=getattr(request.app.state, "store", None),
        mode=mode,
        direct_namespace=True,
    )
    return accessor, config


# 工厂建造的存取器图的缓存。存取器操作 aget_state /
# aupdate_state 从未执行过图表节点或中间软件，
# 因此，每个请求的变异(用户，模型，技能)不能影响实际化的语义;
# 汇编的图表是稳定的(assistant_id模式 snapshot_frequency,
# app_config). The
# 工厂和 app_config 身份在每一次呼叫上都重
# 新验证，所以补丁工厂立即生效，一个 config.yaml
# 热重装(重建 AppConfig 对象)从不
# 服务于被分解的已编译的图表——缓存的参考文献保持了旧
# 的配置，因此id-再使用不能产生 false 命中。
# 盖可配置 database.checkpoint_graph_cache.accessor_graph_max,
# 每一次驱逐检查都要重新阅读，所以热重载生效，不
# a restart.
_STATE_ACCESSOR_GRAPH_CACHE_MAX = 64
_state_accessor_graph_cache: dict[tuple[str | None, str, int | None], tuple[Any, Any, Any]] = {}
_state_accessor_graph_cache_lock = threading.Lock()
_state_accessor_graph_build_locks = KeyedLockTable[tuple[str | None, str, int | None]]()


def _accessor_graph_cache_max(app_config: Any) -> int:
    return resolve_checkpoint_graph_cache_max(
        getattr(app_config, "database", None),
        "accessor_graph_max",
        _STATE_ACCESSOR_GRAPH_CACHE_MAX,
    )


def _cached_state_accessor_graph(key: tuple[str | None, str, int | None], agent_factory: Any, app_config: Any) -> Any | None:
    with _state_accessor_graph_cache_lock:
        cached = _state_accessor_graph_cache.get(key)
        if cached is not None and cached[0] is agent_factory and cached[1] is app_config:
            return cached[2]
    return None


def _cache_state_accessor_graph(key: tuple[str | None, str, int | None], agent_factory: Any, app_config: Any, graph: Any) -> None:
    with _state_accessor_graph_cache_lock:
        if len(_state_accessor_graph_cache) >= _accessor_graph_cache_max(app_config):
            _state_accessor_graph_cache.clear()
        _state_accessor_graph_cache[key] = (agent_factory, app_config, graph)


def _build_state_accessor_graph(agent_factory: Any, config: dict[str, Any]) -> Any:
    agent_result = agent_factory(config=config)
    try:
        from deerflow.agents.lead_agent.agent import unwrap_agent_graph

        return unwrap_agent_graph(agent_result)
    except Exception:
        # 定制工厂必须保持工作，
        # 即使进口铅组装类型失败。
        return agent_result


def _state_accessor_graph(agent_factory: Any, assistant_id: str | None, mode: str, snapshot_frequency: int | None, config: dict[str, Any]) -> Any:
    app_config = (config.get("context") or {}).get("app_config")
    key = (assistant_id, mode, snapshot_frequency)
    cached = _cached_state_accessor_graph(key, agent_factory, app_config)
    if cached is not None:
        return cached

    # 建筑运行在组装池上会话，所以同键冷漏被
    # 串接到一个会话锁上。锁下重检使重复的
    # 第一读者完全运行了工厂一次。一个服务员，
    # 其工厂或应用配置身份在等待时改变了，
    # 仍然在重建，保留基于身份的缓存无效。
    with _state_accessor_graph_build_locks.hold(key):
        cached = _cached_state_accessor_graph(key, agent_factory, app_config)
        if cached is not None:
            return cached
        graph = _build_state_accessor_graph(agent_factory, config)
        _cache_state_accessor_graph(key, agent_factory, app_config, graph)
        return graph


class _RawCheckpointSnapshot:
    """StateSnapshot-shaped view over a raw checkpoint tuple (full mode only).

    ``next``/``tasks`` are not derivable without the compiled graph and
    degrade to empty; everything the read endpoints serialize (values,
    metadata, config ancestry, created_at) comes straight from the tuple.
    """

    __slots__ = ("checkpoint_exists", "config", "values", "metadata", "parent_config", "created_at", "tasks", "tasks_known", "next", "channel_versions")

    def __init__(self, config: dict[str, Any], tup: Any | None) -> None:
        self.checkpoint_exists = tup is not None
        self.config = getattr(tup, "config", None) or config
        checkpoint = getattr(tup, "checkpoint", None) or {}
        self.values = dict(checkpoint.get("channel_values") or {})
        self.metadata = dict(getattr(tup, "metadata", None) or {})
        self.parent_config = getattr(tup, "parent_config", None)
        self.created_at = checkpoint.get("ts") or self.metadata.get("created_at", "")
        self.tasks: tuple = ()
        self.tasks_known = False
        self.next: tuple = ()
        versions = checkpoint.get("channel_versions")
        self.channel_versions = dict(versions) if isinstance(versions, dict) else None


class _RawCheckpointReadAccessor:
    """Degraded full-mode read accessor for when the agent factory is down.

    Full-mode checkpoints persist complete ``channel_values``, so reads do not
    need the compiled graph. The fail-closed delta gate still applies: delta
    checkpoints are rejected with :class:`CheckpointModeMismatchError` instead
    of being served as partial state. Writes are unsupported — mutation paths
    keep using the graph-backed accessor.
    """

    def __init__(self, checkpointer: Any, mode: str) -> None:
        self.checkpointer = checkpointer
        self.mode = mode

    @staticmethod
    def _gate(tup: Any) -> None:
        if checkpoint_tuple_uses_delta(tup):
            raise CheckpointModeMismatchError("Thread requires delta mode; materialize and convert its checkpoints before using full mode.")

    async def aget(self, config: dict[str, Any]) -> _RawCheckpointSnapshot:
        tup = await self.checkpointer.aget_tuple(config)
        self._gate(tup)
        return _RawCheckpointSnapshot(config, tup)

    async def ahistory(self, config: dict[str, Any], *, limit: int | None = None) -> list[_RawCheckpointSnapshot]:
        if limit is not None and limit <= 0:
            return []
        result: list[_RawCheckpointSnapshot] = []
        before = None
        walk_config = config
        if config.get("configurable", {}).get("checkpoint_id"):
            # Pregel's get_state_history
            # 将 config.checkpoint_id 作为行
            # 走的包容性起步，而allist(fore=.)则是独有
            # 的——取出锚地明确，这样退化的路径就与图表路径相匹配。
            before = config
            walk_config = {
                **config,
                "configurable": {k: v for k, v in config.get("configurable", {}).items() if k != "checkpoint_id"},
            }
            anchor = await self.checkpointer.aget_tuple(before)
            self._gate(anchor)
            if anchor is not None:
                result.append(_RawCheckpointSnapshot(config, anchor))
        if limit is None or len(result) < limit:
            remaining = None if limit is None else limit - len(result)
            async for tup in self.checkpointer.alist(walk_config, before=before, limit=remaining):
                self._gate(tup)
                result.append(_RawCheckpointSnapshot(config, tup))
                if limit is not None and len(result) >= limit:
                    break
        return result


def build_checkpoint_state_accessor(
    request: Request,
    *,
    thread_id: str,
    assistant_id: str | None = None,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
) -> tuple[CheckpointStateAccessor, dict[str, Any]]:
    """Build the mode-selected lead graph used for materialized checkpoint state."""
    ctx = get_run_context(request)
    try:
        custom_agent_name(assistant_id)
    except ValueError:
        # 会话创建并不总是验证 assistant_id,所以存储
        # 的一款可能命名为智能体。 跑创建拒绝这样的名称，所以没有
        # 运行运行像它一样运行:读取与领先智能体的计谋而不是失败。
        logger.warning("Thread %s records an invalid assistant_id; reading its state with the lead agent schema", sanitize_log_param(thread_id))
        assistant_id = None
    config = build_run_config(thread_id, None, None, assistant_id=assistant_id)
    configurable = config.setdefault("configurable", {})
    configurable["checkpoint_ns"] = checkpoint_ns
    if checkpoint_id is not None:
        configurable["checkpoint_id"] = checkpoint_id

    if ctx.app_config is not None:
        config.setdefault("context", {})["app_config"] = ctx.app_config
    inject_checkpoint_mode(config, ctx.checkpoint_channel_mode)

    agent_factory = resolve_agent_factory(assistant_id)
    try:
        graph = _state_accessor_graph(
            agent_factory,
            assistant_id,
            ctx.checkpoint_channel_mode,
            getattr(ctx, "checkpoint_snapshot_frequency", None),
            config,
        )
    except Exception:
        if ctx.checkpoint_channel_mode != "full":
            # 三角洲物质化需要图的通道表。 没
            # 有退化路径。 视厂故障情况而定。
            raise
        # 全模检查点载体完成 channel_values:可降
        # 解为生检查点存储器读取状态端点，能活过一个破碎智能体
        # 的工厂(坏型相接器， MCP 服务器倒下，配置不当).
        logger.warning(
            "Agent factory unavailable for thread %s; falling back to raw checkpointer reads",
            thread_id,
            exc_info=True,
        )
        return _RawCheckpointReadAccessor(ctx.checkpointer, ctx.checkpoint_channel_mode), config
    accessor = CheckpointStateAccessor.bind(
        graph,
        ctx.checkpointer,
        store=ctx.store,
        mode=ctx.checkpoint_channel_mode,
    )
    return accessor, config


async def abuild_checkpoint_state_accessor(
    request: Request,
    *,
    thread_id: str,
    assistant_id: str | None = None,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
) -> tuple[CheckpointStateAccessor, dict[str, Any]]:
    """Async variant of :func:`build_checkpoint_state_accessor`.

    Identical accessor construction, but the agent-factory assembly — which
    re-enters ``get_available_tools()`` and may block on MCP cache
    initialization — runs off-loop on the dedicated assembly pool so the
    Gateway event loop keeps making progress (issue #5172). Repeat calls hit
    ``_state_accessor_graph_cache`` and only pay the thread hop; overlapping
    cold readers with the same cache key are serialized per key so the
    factory runs exactly once, and a reader whose factory or app-config
    identity changed while it waited rebuilds instead of reusing the
    winner's graph.
    """
    kwargs: dict[str, Any] = {
        "thread_id": thread_id,
        "assistant_id": assistant_id,
        "checkpoint_id": checkpoint_id,
    }
    if checkpoint_ns:
        kwargs["checkpoint_ns"] = checkpoint_ns
    return await run_assembly(build_checkpoint_state_accessor, request, **kwargs)


async def resolve_thread_assistant_id(
    request: Request,
    thread_id: str,
    *,
    fail_closed: bool = False,
) -> str | None:
    """Return the assistant_id recorded in thread metadata, or ``None``.

    Missing records degrade to ``None`` (the default lead agent). Store
    failures do the same for read callers, while mutation callers set
    ``fail_closed`` so they cannot compile a write graph with the wrong schema.
    """
    from app.gateway.deps import get_thread_store

    try:
        thread_store = get_thread_store(request)
        record = await thread_store.get(thread_id)
    except Exception:
        logger.warning("Failed to resolve assistant_id for thread %s", thread_id, exc_info=True)
        if fail_closed:
            raise
        return None
    return record.get("assistant_id") if isinstance(record, dict) else None


async def build_thread_checkpoint_state_accessor(
    request: Request,
    *,
    thread_id: str,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
    fail_closed: bool = False,
) -> tuple[CheckpointStateAccessor, dict[str, Any]]:
    """Single resolution boundary for state endpoints.

    Thread metadata -> assistant_id -> effective assistant graph. Materializing
    with the default lead schema would drop channels contributed by a custom
    ``AgentMiddleware.state_schema`` from the response.
    """
    assistant_id = await resolve_thread_assistant_id(request, thread_id, fail_closed=fail_closed)
    kwargs: dict[str, Any] = {
        "thread_id": thread_id,
        "assistant_id": assistant_id,
        "checkpoint_id": checkpoint_id,
    }
    if checkpoint_ns:
        kwargs["checkpoint_ns"] = checkpoint_ns
    return await abuild_checkpoint_state_accessor(request, **kwargs)


async def build_thread_checkpoint_state_mutation_accessor(
    request: Request,
    *,
    thread_id: str,
    as_node: str,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
) -> tuple[CheckpointStateAccessor, dict[str, Any]]:
    """Mutation accessor compiled with the thread's effective state schema.

    Derives the schema through :func:`build_thread_checkpoint_state_accessor`
    so writes carrying materialized state do not silently discard
    extension-owned channels.
    """
    read_kwargs: dict[str, Any] = {
        "thread_id": thread_id,
        "checkpoint_id": checkpoint_id,
        "fail_closed": True,
    }
    if checkpoint_ns:
        read_kwargs["checkpoint_ns"] = checkpoint_ns
    read_accessor, _read_config = await build_thread_checkpoint_state_accessor(request, **read_kwargs)
    state_schema = graph_state_schema(getattr(read_accessor, "graph", None))
    mutation_kwargs: dict[str, Any] = {
        "thread_id": thread_id,
        "as_node": as_node,
        "checkpoint_id": checkpoint_id,
        "state_schema": state_schema,
    }
    if checkpoint_ns:
        mutation_kwargs["checkpoint_ns"] = checkpoint_ns
    return build_checkpoint_state_mutation_accessor(request, **mutation_kwargs)


async def apply_checkpoint_to_run_config(
    config: dict[str, Any],
    *,
    body: Any,
    thread_id: str,
    request: Request,
) -> None:
    """Validate an optional run checkpoint and attach it to RunnableConfig."""
    checkpoint = getattr(body, "checkpoint", None)
    checkpoint_id = getattr(body, "checkpoint_id", None)
    checkpoint_ns = ""
    checkpoint_map = None

    if checkpoint:
        if not isinstance(checkpoint, Mapping):
            raise HTTPException(status_code=400, detail="checkpoint must be an object")
        checkpoint_thread_id = checkpoint.get("thread_id")
        if checkpoint_thread_id is not None and str(checkpoint_thread_id) != thread_id:
            raise HTTPException(status_code=400, detail="checkpoint thread_id does not match request thread_id")
        raw_checkpoint_id = checkpoint.get("checkpoint_id")
        if raw_checkpoint_id:
            checkpoint_id = str(raw_checkpoint_id)
        raw_checkpoint_ns = checkpoint.get("checkpoint_ns")
        if raw_checkpoint_ns is not None:
            checkpoint_ns = str(raw_checkpoint_ns)
        checkpoint_map = checkpoint.get("checkpoint_map")

    if not checkpoint_id:
        return

    read_config: dict[str, Any] = {
        "configurable": {
            "thread_id": thread_id,
            "checkpoint_ns": checkpoint_ns,
            "checkpoint_id": str(checkpoint_id),
        }
    }
    if checkpoint_map is not None:
        read_config["configurable"]["checkpoint_map"] = checkpoint_map

    checkpointer = get_checkpointer(request)
    try:
        checkpoint_tuple = await checkpointer.aget_tuple(read_config)
    except Exception as exc:
        logger.exception("Failed to validate checkpoint %s for thread %s", checkpoint_id, sanitize_log_param(thread_id))
        raise HTTPException(status_code=500, detail="Failed to validate checkpoint") from exc
    if checkpoint_tuple is None:
        raise HTTPException(status_code=404, detail=f"Checkpoint {checkpoint_id} not found")

    configurable = config.setdefault("configurable", {})
    if not isinstance(configurable, dict):
        raise HTTPException(status_code=400, detail="request config configurable must be an object")
    configurable["thread_id"] = thread_id
    configurable["checkpoint_ns"] = checkpoint_ns
    configurable["checkpoint_id"] = str(checkpoint_id)
    if checkpoint_map is not None:
        configurable["checkpoint_map"] = checkpoint_map


async def ensure_checkpoint_history_seeded(
    request: Request,
    *,
    thread_id: str,
    assistant_id: str | None,
) -> None:
    """Backfill an empty run-event feed from an existing checkpoint head.

    No-op unless the feed is empty AND a checkpoint head with messages
    exists — i.e. a legacy checkpoint-only thread facing its first journaled
    run. This is a migration shim: remove it once pre-journal threads are no
    longer a supported upgrade source. The info log on a successful seed is
    the observability hook for that decision — when it stops appearing, the
    shim is dead.
    """
    event_store = request.app.state.run_event_store
    # 空心检查是故意的线程扫描， 从未使用过 :
    # 种子行可能用不同的主 NULL 来印出无主种子，
    # 或者另一个用户在共享 NULL -所有者会话上，
    # 因此用户范围查询会错过它们，每主重复播映历史。
    # 通 user_id = None 也明确选择退
    # 出 AUTO 决议，当没有设置用户背景var
    # e.g 时，会提高调度器无主内部任务的发射路径。
    if await event_store.list_messages(thread_id, limit=1, user_id=None):
        return

    checkpoint_config = {
        "configurable": {
            "thread_id": thread_id,
            "checkpoint_ns": "",
        }
    }
    if await get_checkpointer(request).aget_tuple(checkpoint_config) is None:
        return

    accessor, config = await abuild_checkpoint_state_accessor(
        request,
        thread_id=thread_id,
        assistant_id=assistant_id,
    )
    snapshot = await accessor.aget(config)
    values = getattr(snapshot, "values", None)
    messages = values.get("messages") if isinstance(values, dict) else None
    if not isinstance(messages, list) or not messages:
        return

    events = build_checkpoint_history_seed_events(
        messages,
        thread_id=thread_id,
        run_id_prefix=f"checkpoint-seed-{thread_id}",
    )
    if not events:
        return
    await event_store.put_batch(events)
    logger.info("Seeded %d checkpoint-history events for thread %s", len(events), thread_id)


def _message_identifier(message: Any) -> str | None:
    if isinstance(message, BaseMessage):
        return str(message.id) if message.id else None
    if isinstance(message, Mapping):
        value = message.get("id")
        return str(value) if value else None
    return None


def _message_additional_kwargs(message: Any) -> Mapping[str, Any]:
    if isinstance(message, BaseMessage):
        return message.additional_kwargs
    if isinstance(message, Mapping):
        value = message.get("additional_kwargs")
        return value if isinstance(value, Mapping) else {}
    return {}


def _is_scope_source_human_message(message: Any) -> bool:
    """Return whether a checkpoint message can originate a recovered scope."""
    if isinstance(message, HumanMessage):
        return is_genuine_user_message(message)
    if not isinstance(message, Mapping):
        return False
    if message.get("type") != "human" and message.get("role") not in {"human", "user"}:
        return False
    return not _skips_input_guardrail(dict(_message_additional_kwargs(message)), message.get("name"))


async def _recover_run_knowledge_scope(
    request: Request,
    *,
    thread_id: str,
    target_message_id: str | None,
    checkpoint_id: str | None = None,
    checkpoint_ns: str = "",
) -> object | None:
    """Recover the source turn's scope from the selected checkpoint or head."""
    checkpoint_kwargs: dict[str, Any] = {}
    if checkpoint_id is not None:
        checkpoint_kwargs["checkpoint_id"] = checkpoint_id
    if checkpoint_ns:
        checkpoint_kwargs["checkpoint_ns"] = checkpoint_ns
    accessor, config = await build_thread_checkpoint_state_accessor(
        request,
        thread_id=thread_id,
        **checkpoint_kwargs,
    )
    try:
        snapshot = await accessor.aget(config)
    except Exception as exc:
        logger.exception("Failed to recover knowledge scope for thread %s", sanitize_log_param(thread_id))
        raise HTTPException(status_code=500, detail="Failed to recover knowledge scope") from exc
    values = getattr(snapshot, "values", None)
    messages = values.get("messages") if isinstance(values, Mapping) else None
    if not isinstance(messages, list):
        messages = []

    source: Any | None = None
    if target_message_id:
        target_index = next(
            (index for index, message in enumerate(messages) if _message_identifier(message) == target_message_id),
            None,
        )
        if target_index is not None:
            source = next(
                (message for message in reversed(messages[:target_index]) if _is_scope_source_human_message(message)),
                None,
            )
        else:
            # 中断的助手输出可能永远无法达到 a检查点。 其出
            # 处仍然是最新状态的终端 HumanMessage.
            source = next(
                (message for message in reversed(messages) if _is_scope_source_human_message(message)),
                None,
            )
        if source is None:
            raise HTTPException(
                status_code=409,
                detail="Could not recover the source HumanMessage knowledge_scope",
            )
    else:
        source = next(
            (message for message in reversed(messages) if _is_scope_source_human_message(message)),
            None,
        )
    if source is None:
        return None
    additional_kwargs = _message_additional_kwargs(source)
    return additional_kwargs.get(KNOWLEDGE_SCOPE_KEY)


def _current_human_message(graph_input: object) -> HumanMessage | None:
    if not isinstance(graph_input, Mapping):
        return None
    messages = graph_input.get("messages")
    if not isinstance(messages, list):
        return None
    return next(
        (message for message in reversed(messages) if isinstance(message, HumanMessage)),
        None,
    )


async def _load_scope_agent_config(
    *,
    assistant_id: object,
    user_id: str | None,
) -> Any | None:
    if not assistant_id or assistant_id == _DEFAULT_ASSISTANT_ID:
        return None
    try:
        # 来电者所发的"通" ``agent_name`` 到此未验证。
        if not isinstance(assistant_id, str):
            raise ValueError("agent_name must be a string")
        normalized = assistant_id.strip().lower().replace("_", "-")
        return await asyncio.to_thread(
            load_agent_config,
            normalized,
            user_id=user_id,
        )
    except AssignedAgentUnavailable:
        raise HTTPException(status_code=404, detail="找不到可使用的智能体") from None
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail="knowledge_scope assistant configuration could not be resolved",
        ) from exc


def _prepare_hr_database_reader(agent_reference: str, user_id: str, thread_id: str | None = None):
    """为实际使用账号绑定查询，并在每次取数前复核账号和智能体。"""
    from app.gateway.data_sources.query import query_hr_database

    async def read(query):
        account = await get_local_provider().get_user(user_id)
        if account is None or account.disabled:
            return {"error": "当前账号无法查询人力数据"}
        try:
            agent = await _load_scope_agent_config(assistant_id=agent_reference, user_id=user_id)
        except HTTPException:
            return {"error": "当前账号已无权使用该智能体"}
        options = getattr(agent, "database_capabilities", None)
        if options is not None and not options.data_query:
            return {"error": "当前智能体已关闭数据查询"}
        from app.gateway.applications.runtime import hr_sources

        sources = await hr_sources(user_id, getattr(agent, "_application_id", None))
        if not sources:
            return {"error": "当前智能体未获授权使用此应用的人力查询，请检查应用归属、成员和角色。"}
        result = await query_hr_database(user_id, sources, query)
        if thread_id:
            from app.gateway.organization.result_scope import authorize_history

            try:
                await authorize_history(thread_id, user_id, required=True)
            except HTTPException:
                return {"error": "查询期间权限已变化，请新建会话重试。"}
        return result

    async def route(text, kind, personal, context=None):
        from app.gateway.applications.runtime import NO_APP, dispatch

        try:
            agent = await _load_scope_agent_config(assistant_id=agent_reference, user_id=user_id)
        except HTTPException:
            return {"deny": NO_APP}
        if not agent or not agent.database_capabilities.data_query:
            return {"deny": "智能体已关闭数据查询。"}
        result = await dispatch(user_id, getattr(agent, "_application_id", None), text, kind, personal, context=context)
        if thread_id and result and result.get("category") == "aggregate":
            from app.gateway.organization.result_scope import authorize_history

            try:
                await authorize_history(thread_id, user_id, required=True)
            except HTTPException:
                return {"deny": "查询期间权限已变化，请新建会话重试。"}
        return result

    read.application_route = route
    read.follow_up_route = route
    return read


async def _validate_scope_thread_binding(
    run_ctx: RunContext,
    *,
    thread_id: str,
    assistant_id: str | None,
) -> None:
    existing = await run_ctx.thread_store.get(thread_id)
    if not isinstance(existing, Mapping):
        return
    bound = existing.get("assistant_id")
    if isinstance(bound, str) and bound and assistant_id and bound != assistant_id:
        raise HTTPException(
            status_code=409,
            detail="Thread assistant does not match knowledge_scope assistant",
        )


# ---------------------------------------------------------------------------
# 运行生命周期
# ---------------------------------------------------------------------------

_SCHEDULER_METADATA_KEYS = frozenset(
    {"scheduled_task_id", "scheduled_task_run_id", "scheduled_trigger", "scheduled_goal_objective", "scheduled_previous_thread_id", "scheduled_context_mode", "scheduled_tool_created", "__scheduler_capability"}
)


_MAX_CLIENT_TIMEZONE_CHARS = 64


async def _client_timezone_from_context(context: Mapping[str, Any] | None) -> str | None:
    """The browser timezone the web client sent in ``body.context``, if valid.

    Read only for the schedule capability (default zone for new tasks). It is
    not a ``_CONTEXT_CONFIGURABLE_KEYS`` entry, so it never reaches the run
    config, the checkpoint or the prompt.
    """
    raw = context.get("client_timezone") if isinstance(context, Mapping) else None
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw or len(raw) > _MAX_CLIENT_TIMEZONE_CHARS:
        logger.debug("Ignoring a malformed client_timezone in the run context")
        return None
    try:
        return await asyncio.to_thread(validate_timezone, raw)
    except (ValueError, OSError):
        logger.debug("Ignoring an unknown client_timezone %s", sanitize_log_param(raw))
        return None


def _admit_scheduler_metadata(value: object, *, trusted: bool) -> dict[str, Any]:
    """Keep scheduler snapshots only on the private scheduler launch path."""
    result = dict(value) if isinstance(value, Mapping) else {}
    if not trusted:
        for key in _SCHEDULER_METADATA_KEYS:
            result.pop(key, None)
    # 序列化的值永远无法恢复执行能力。
    result.pop("__scheduler_capability", None)
    return result


async def start_run(
    body: RunCreateRequest,
    thread_id: str,
    request: Request,
    *,
    idempotency_key: str | None = None,
    require_existing_thread: bool = False,
    evidence_origin: str | None = None,
    scheduled_task_runtime: Mapping[str, Any] | None = None,
) -> RunRecord:
    """Create a RunRecord and launch the background agent task.

    Parameters
    ----------
    body : RunCreateRequest
        The validated request body shared by HTTP and internal launch paths.
    thread_id : str
        Target thread.
    request : Request
        FastAPI request — used to retrieve singletons from ``app.state``.
    require_existing_thread : bool
        Reject a missing thread instead of auto-creating metadata. Internal
        notification runs use this so a deleted chat cannot be resurrected.
    evidence_origin : str | None
        Trusted Python entry-point provenance, never copied from request data.
        Internal launches without an explicit origin remain unknown.
    """
    # 取消能力门。 中断/ 倒转策略终止了已经运行的运行
    # —— 运行: 取消能力， 而不是运行: 创建 ——
    # 所以只创建 PAT 绝不能到达它们。 在此执行， 每个
    # 运行创建路径流经 HTTP 路线和内部发射装置的单个
    # 阻塞点， 因此没有切入点可以绕过它。 重生发射通过。
    # multitask_strategy ="拒绝"且未受影响。
    # 请求没有加盖标记的认证上下文(内部/测试组成) 跳过闸口。
    require_cancel_permission_if(request, body.multitask_strategy != "reject")
    if scheduled_task_runtime is not None and getattr(request.state, "auth_source", None) != AUTH_SOURCE_INTERNAL:
        raise HTTPException(status_code=403, detail="Scheduled runtime authority requires an internal launcher")

    try:
        validate_thread_id(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    body_config = getattr(body, "config", None)
    config_metadata = body_config.get("metadata") if isinstance(body_config, dict) else None
    try:
        validate_run_metadata_secrets(getattr(body, "metadata", None))
        validate_run_metadata_secrets(config_metadata)
    except LegacyRunMetadataSecretError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    request_identity = _run_idempotency_request(body)
    idempotency_request = request_identity if idempotency_key and request_identity["kind"] == "resume" else None

    stream_modes = normalize_stream_modes(body.stream_mode)
    bridge = get_stream_bridge(request)
    run_mgr = get_run_manager(request)
    run_ctx = get_run_context(request)
    admission_run_id: str | None = None
    producer_lease_started = False
    producer_lease_handed_off = False

    disconnect = DisconnectMode.cancel if body.on_disconnect == "cancel" else DisconnectMode.continue_

    body_context = getattr(body, "context", None) or {}
    model_name = body_context.get("model_name")
    # 切换前的 Corce 非字符串 model_name 值为字符串。
    if model_name is not None and not isinstance(model_name, str):
        model_name = str(model_name)

    # 提供 model_name 时对照许可清单验证模型。
    if model_name:
        app_config = get_app_config()
        resolved = app_config.get_model_config(model_name)
        if resolved is None:
            raise HTTPException(
                status_code=400,
                detail=f"Model {model_name!r} is not in the configured model allowlist",
            )

    owner_user_id = get_trusted_internal_owner_user_id(request)
    # 无国籍的跑出终点在请求中 thread_id,所以
    # @require_permission(owner_check=True) decorator -- which resolves ownership
    # 无法保护它们。 在此执行会话所有权， 在创建任何运行之前， 因此
    # 一个用户不能开始运行( 或读 /wait 检查点从) 另一个用
    # 户的运行会话。 缺少行( 自动创建临时会话 ) 和 NULL —
    # — 拥有行( 共享/ 预自动数据) ), 只能通过
    # check_access 继续访问。 拒绝使用已经为另一个用户所有的会话。
    # 404,匹配 thread_runs.py 的反
    # 点记行为。 内部通道运行代表X- DeerFlow
    # -Owner-User-Id所携带的连接所有者
    # 行事，因此它们被范围到该所有者身上而不是绕过检查—
    # —一个被泄露的内部标志不得允许交叉用户会话访问。
    user = getattr(request.state, "user", None)

    async def thread_access_allowed() -> bool:
        if user is None:
            if not require_existing_thread:
                return True
            return await run_ctx.thread_store.get(thread_id) is not None
        allowed = await run_ctx.thread_store.check_access(
            thread_id,
            str(user.id),
            require_existing=require_existing_thread,
        )
        if not allowed and owner_user_id and getattr(user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
            # 频道工作人员也可以为在被信任头 e.g
            # 中被命名的连接所有者代理。 声称其真实
            # 所有者拥有一个遗留的默认拥有频道会话。
            allowed = await run_ctx.thread_store.check_access(
                thread_id,
                owner_user_id,
                require_existing=require_existing_thread,
            )
        return allowed

    if not await thread_access_allowed():
        raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")

    owner_context_token = set_current_user(SimpleNamespace(id=owner_user_id)) if owner_user_id else None
    try:
        is_internal_caller = getattr(getattr(request, "state", None), "auth_source", None) == AUTH_SOURCE_INTERNAL
        # 即使恢复优先，也验证，因此，被忽略的投入似乎
        # 不能作为未加控制的运行中审计数据被承认或持续。
        normalized_input = normalize_input(body.input, trusted_internal=is_internal_caller)
        # 冷解析度导入铅- 剂堆栈。 使用组装池，
        # 导入锁服务员不能饿死不相关的默认执行工作。
        # 在录入前保留此功能， 因此导入失败不能创建运行。
        agent_factory = await run_assembly(resolve_agent_factory, body.assistant_id)
        admitted_origin = evidence_origin or ("unknown" if is_internal_caller else "interactive")
        if admitted_origin not in EVIDENCE_ORIGINS:
            raise ValueError("Unsupported host evidence origin")
        command = getattr(body, "command", None)
        if command and command.get("resume") is not None:
            graph_input = Command(resume=command["resume"])
        else:
            # LangGraph 继续等待与 None 一起工作;______开始新投入。
            graph_input = normalized_input if body.input is not None else None
        # 将幂等性身份保存在呼叫者前的印花形状中。键盘重试
        # 可以再使用运行，即使其存储的运行输入有Gateway
        # 发行的ID,而旧的无ID运行记录仍然可比。
        request_input = _canonical_run_record_input(body.input, graph_input) if idempotency_key else None
        knowledge_default_request_hash = hashlib.sha256(json.dumps(request_input, sort_keys=True, ensure_ascii=False).encode()).hexdigest() if idempotency_key else None
        if isinstance(graph_input, dict):
            graph_input = _assign_missing_run_input_message_ids(graph_input, thread_id=thread_id, idempotency_key=idempotency_key)
        # deerflow_trace_id 是服务器发行的，所以在信任边界处将呼
        # 叫者值替换在这里。 body.metadata 叉入了两种方式 -- --
        # 通过 build_run_config 被转换为配置["元数据],运行
        # 工人再贴出",通过 create_or_reject 被转换为运行记录，运
        # 行 API 对运行记录进行逐字回放。 下游，只有第一个被覆盖，所以如此。
        # 运行记录是坚持伪造的标识，与响应头，
        # 日志和检查点不相符的一个表面。
        # 调用者自己的元数据密钥被保存下来。
        # deerflow_origin 也是服务器拥有的:只有服务器侧出
        # request.state.run_origin 或内部频道调用
        # 器可以设置，两者元数据叉都将任何客户端副本。 build_run_config
        # 将 body.config [""元数据]合并入活
        # 配置中，所以下面的第二个流行是将活运行配置中一个伪造值保存在外的。
        origin = resolve_request_origin(request, body.metadata)
        run_metadata = _admit_scheduler_metadata(body.metadata, trusted=scheduled_task_runtime is not None)
        run_metadata.pop(DEERFLOW_ORIGIN_KEY, None)
        if origin is not None:
            run_metadata[DEERFLOW_ORIGIN_KEY] = origin
        run_metadata[DEERFLOW_TRACE_METADATA_KEY] = ensure_trace_id()

        try:
            config = build_run_config(thread_id, body.config, run_metadata, assistant_id=body.assistant_id)
        except ValueError as exc:
            # 仅为呼叫者自己的配置部分或 assistant_id 而起。
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(config.get("metadata"), dict):
            config["metadata"] = _admit_scheduler_metadata(config["metadata"], trusted=scheduled_task_runtime is not None)
            config["metadata"].pop(DEERFLOW_ORIGIN_KEY, None)
            if origin is not None:
                config["metadata"][DEERFLOW_ORIGIN_KEY] = origin
        await apply_checkpoint_to_run_config(config, body=body, thread_id=thread_id, request=request)

        # 合并 DeerFlow - 特定上下文覆盖到两个上下文 ``configurable`` 和 ``context``.
        # 电话 ``context`` 字段是自定义的带 Langgraph-compat 层的扩展智能体配置( E)
        # model_name, thinking_enabled, 等). 互联网档案馆的存檔，存档日期2013-12-21..
        # 仅转发与代理相关的密钥。未知密钥 e.g. thread_id 被忽略。
        merge_run_context_overrides(config, getattr(body, "context", None), internal=is_internal_caller)
        if not is_internal_caller:
            # ``body.config`` 是免费形式，并逐字复制由
            # ``build_run_config`` 来进行。刷取被偷运到那里的只内部的密钥。
            strip_internal_context_keys(config)

        replay_kind = run_metadata.get("replay_kind")
        target_message_id = run_metadata.get("regenerate_from_message_id")
        scope_graph_input = graph_input if isinstance(graph_input, dict) else {"messages": []}
        current_human_message = _current_human_message(graph_input)
        current_message_has_scope = current_human_message is not None and KNOWLEDGE_SCOPE_KEY in current_human_message.additional_kwargs
        replay_requires_scope_recovery = graph_input is None or isinstance(graph_input, Command) or (isinstance(target_message_id, str) and bool(target_message_id) and (replay_kind != "edit" or not current_message_has_scope))
        is_human_input_response = current_human_message is not None and "human_input_response" in current_human_message.additional_kwargs
        # 澄清和编辑-重播消息可能有意替换源范围。
        # 如果客户端中的任何一位忽略了当前选择者快照，
        # 则继承源范围的权威，而不是将运行范围扩
        # 大到每个操作员批准的数据集。其他重播路径总
        # 是使用服务器恢复，而不管客户端输入与否。
        is_scope_recovery = replay_requires_scope_recovery or (is_human_input_response and not current_message_has_scope)
        recovery_checkpoint: dict[str, Any] = {}
        if graph_input is None:
            configurable = config.get("configurable") or {}
            recovery_checkpoint = {key: configurable[key] for key in ("checkpoint_id", "checkpoint_ns") if configurable.get(key)}
        recovery_scope = (
            await _recover_run_knowledge_scope(
                request,
                thread_id=thread_id,
                target_message_id=(target_message_id if isinstance(target_message_id, str) else None),
                **recovery_checkpoint,
            )
            if is_scope_recovery
            else None
        )
        # 匹配铅-剂组装:运行时上下文会覆盖可配置的。
        # 年长 API /频道呼叫者可以通过上下文命名智能体，同
        # 时保留 lead_agent 作为他们的路由助理 ID.
        scope_runtime_config = dict(config.get("configurable") or {})
        if isinstance(config.get("context"), dict):
            scope_runtime_config.update(config["context"])
        scope_assistant_id = scope_runtime_config.get("agent_name") or _DEFAULT_ASSISTANT_ID
        requested_assignment = assigned_agent_id(custom_agent_name(body.assistant_id))
        if requested_assignment and requested_assignment != assigned_agent_id(scope_assistant_id):
            raise HTTPException(status_code=422, detail="分配的智能体与会话配置不一致")
        if scope_runtime_config.get("is_bootstrap") and assigned_agent_id(scope_assistant_id):
            raise HTTPException(status_code=422, detail="已分配的智能体应通过正常会话启动")
        # 靴子装配故意不装入智能体配置:新智能体可能还不
        # 存在并 setup_agent 创建了它的定义。
        agent_config = (
            await _load_scope_agent_config(
                assistant_id=scope_assistant_id,
                user_id=owner_user_id or (str(user.id) if user is not None else None),
            )
            if not scope_runtime_config.get("is_bootstrap")
            else None
        )
        # 即使智能体最初没有约束，也要保留默认前的
        # 身份:添加默认时决不能拒绝已经接受的重试。
        # 持久投入仍然暴露出最初接受的范围。
        accepts_knowledge_default = not is_scope_recovery and not current_message_has_scope and knowledge_default_request_hash is not None
        admitted_knowledge_scope = admit_message_knowledge_scope(
            scope_graph_input,
            assistant_id=scope_assistant_id,
            app_config=run_ctx.app_config or get_app_config(),
            agent_config=agent_config,
            recovery_scope=recovery_scope,
            recovery=is_scope_recovery,
            extensions=getattr(request.app.state, "extensions", None),
        )
        if admitted_knowledge_scope is not None:
            await _validate_scope_thread_binding(
                run_ctx,
                thread_id=thread_id,
                assistant_id=body.assistant_id,
            )
        run_record_input = _canonical_run_record_input(body.input, graph_input)

        internal_owner_user = await resolve_trusted_internal_owner_for_attribution(request, owner_user_id)
        if internal_owner_user is None and owner_user_id == AUTH_DISABLED_USER_ID and is_auth_disabled():
            internal_owner_user = get_auth_disabled_user()
        if getattr(internal_owner_user, "disabled", False):
            # 调度器的在发(和 MCP 任务-事件交付)中
            # 编织了跳过 AuthMiddleware,内
            # 地悬浮门的住地。在运行中录入#3462空档3
            # 时重新刷回:一个残疾的主人的出现在这里失败了，
            # 而不是驾驶智能体。 调度器记录了这个情况。
            # 拒绝为事件发射出错。
            from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse

            raise HTTPException(
                status_code=401,
                detail=AuthErrorResponse(code=AuthErrorCode.ACCOUNT_DISABLED, message="Account disabled").model_dump(),
            )
        inject_authenticated_user_context(
            config,
            request,
            internal_owner_user=internal_owner_user,
            request_context=getattr(body, "context", None),
        )

        preferences = await _load_browser_run_preferences(request, user)
        if preferences is not None:
            if preferences.run_max_steps is not None:
                config["recursion_limit"] = min(preferences.run_max_steps, _resolve_max_recursion_limit())
            run_ctx = replace(run_ctx, browser_preferences=preferences)

        guarded_actor = None
        data_actor = internal_owner_user or user
        if data_actor is not None and str(data_actor.id) != AUTH_DISABLED_USER_ID:
            from app.gateway.organization.result_scope import authorize_history

            # 关闭查询工具后仍须核对旧业务会话，防止历史上下文被继续利用。
            await authorize_history(thread_id, str(data_actor.id))
            if getattr(agent_config, "database_source_ids", None) and getattr(getattr(agent_config, "database_capabilities", None), "data_query", True):
                guarded_actor = str(data_actor.id)
                run_ctx = replace(run_ctx, hr_database_reader=_prepare_hr_database_reader(scope_assistant_id, guarded_actor, thread_id))

        if scheduled_task_runtime is not None:
            run_ctx = replace(run_ctx, scheduled_task_runtime=dict(scheduled_task_runtime))
        conversation_references = list(getattr(body, "conversation_references", None) or [])
        if conversation_references:
            from app.gateway.conversation_access import prepare_conversation_reader

            prepared = prepare_conversation_reader(
                conversation_references,
                request=request,
                user_id=owner_user_id or (str(user.id) if user is not None else None),
                run_context=run_ctx,
                run_manager=run_mgr,
                app_config=get_app_config(),
            )
            reader, source_ids = prepared
            run_ctx = replace(run_ctx, conversation_reader=reader)
            if isinstance(graph_input, dict):
                # 保留这个端点的只列出单线合约，
                # 尽管消息收录语能将单信息短手化。
                raw_messages = (body.input or {}).get("messages")
                if raw_messages is not None and not isinstance(raw_messages, list):
                    raise HTTPException(status_code=422, detail="input.messages must be a list")
                reference_messages = graph_input.get("messages")
                if reference_messages is None:
                    reference_messages = []
                # ``normalize_input`` 在这里保证列
                # 表。 上面的原始输入检查是权威的列表唯一的线性验证。
                # 引用ID 是用户选择的数据。 让他们迅速
                # 退出系统， 并且不从这个持续提示中授权。
                graph_input = {
                    **graph_input,
                    "messages": [
                        *reference_messages,
                        HumanMessage(
                            content="Read-only conversation references for this run: " + json.dumps(source_ids),
                            additional_kwargs={"hide_from_ui": True},
                        ),
                    ],
                }
        elif scheduled_task_runtime is not None and isinstance(run_metadata.get("scheduled_previous_thread_id"), str):
            from app.gateway.conversation_access import prepare_scheduled_conversation_reader

            owner = internal_owner_user
            if owner is not None and "runs:read" in await resolve_route_permissions(owner, is_internal=False):
                prepared = prepare_scheduled_conversation_reader([run_metadata["scheduled_previous_thread_id"]], owner_user_id=str(owner.id), run_context=run_ctx, run_manager=run_mgr, app_config=run_ctx.app_config or get_app_config())
                if prepared is not None:
                    reader, source_ids = prepared

                    async def scheduled_reader(*args, **kwargs):
                        current_owner = get_auth_disabled_user() if str(owner.id) == AUTH_DISABLED_USER_ID and is_auth_disabled() else await get_local_provider().get_user(str(owner.id))
                        if current_owner is None or "runs:read" not in await resolve_route_permissions(current_owner, is_internal=False):
                            return json.dumps({"status": "unavailable", "messages": [], "next_cursor": None, "has_more": False})
                        return await reader(*args, **kwargs)

                    run_ctx = replace(run_ctx, conversation_reader=scheduled_reader)
                    if isinstance(graph_input, dict):
                        graph_input = {
                            **graph_input,
                            "messages": [*(graph_input.get("messages") or []), HumanMessage(content="Read-only conversation references for this run: " + json.dumps(source_ids), additional_kwargs={"hide_from_ui": True})],
                        }
        # 解决并固定会话的项目上下文，每次运行(Spec
        # `7.1):中间的软件和工具只读这个服务器拥
        # 有的快照——没有重新解决成员中跑问题，而接纳从来
        # 不写成员(`10.7)。 解答失败会降为未分配，
        # 并在解答者内部发出警告。它永远不会失败运行。
        project_context = await resolve_project_context(
            run_ctx.thread_store,
            getattr(request.app.state, "project_repo", None),
            thread_id,
            getattr(request.app.state, "project_document_repo", None),
        )
        if project_context is not None:
            config["context"][PROJECT_CONTEXT_KEY] = project_context

        async def run_after_metadata(record: RunRecord) -> None:
            metadata_task = asyncio.create_task(
                _ensure_thread_metadata(
                    run_ctx,
                    record,
                    owner_user_id=owner_user_id,
                    require_existing_thread=require_existing_thread,
                )
            )
            abort_task = asyncio.create_task(record.abort_event.wait())
            metadata_failure_logged = False
            metadata_failure: Exception | None = None
            metadata_record: dict[str, Any] | None = None
            try:
                done, _ = await asyncio.wait(
                    (metadata_task, abort_task),
                    timeout=_THREAD_METADATA_SETUP_TIMEOUT_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if metadata_task in done:
                    try:
                        metadata_record = metadata_task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        metadata_failure_logged = True
                        metadata_failure = exc
                        logger.warning(
                            "Failed to ensure thread_meta for %s%s",
                            sanitize_log_param(thread_id),
                            "" if require_existing_thread else " (non-fatal)",
                            exc_info=True,
                        )
                elif abort_task not in done:
                    logger.warning(
                        "Timed out ensuring thread_meta for %s after %.1fs",
                        sanitize_log_param(thread_id),
                        _THREAD_METADATA_SETUP_TIMEOUT_SECONDS,
                    )
                    if require_existing_thread:
                        metadata_failure = TimeoutError("Timed out verifying existing thread metadata")
            finally:
                if metadata_task.done():
                    if metadata_record is None and not metadata_failure_logged:
                        try:
                            metadata_record = metadata_task.result()
                        except asyncio.CancelledError:
                            pass
                        except Exception as exc:
                            metadata_failure_logged = True
                            metadata_failure = exc
                            logger.warning(
                                "Failed to ensure thread_meta for %s%s",
                                sanitize_log_param(thread_id),
                                "" if require_existing_thread else " (non-fatal)",
                                exc_info=True,
                            )
                else:
                    metadata_task.cancel()
                    metadata_task.add_done_callback(
                        lambda task: _log_thread_metadata_task_result(
                            task,
                            thread_id=thread_id,
                        )
                    )
                if not abort_task.done():
                    abort_task.cancel()
                    abort_task.add_done_callback(_consume_task_result)
            if metadata_failure is not None and require_existing_thread:
                await run_mgr.fail_start_if_pending(
                    record.run_id,
                    error=str(metadata_failure),
                )
            # 即使在元数据中止、超时或严格核查失
            # 败之后仍继续 run_agent:
            # 其启动屏障是将待取消的单一路径变为无
            # 代理建筑加 publish_end.
            incarnation_kwargs: dict[str, str | None] = {}
            if metadata_record is None:
                if not record.abort_event.is_set():
                    logger.warning(
                        "Thread metadata for %s is unavailable; MCP access will fail closed",
                        sanitize_log_param(thread_id),
                    )
            else:
                if "incarnation" not in metadata_record:
                    logger.warning(
                        "Thread metadata for %s has no incarnation; MCP access will fail closed",
                        sanitize_log_param(thread_id),
                    )
                else:
                    incarnation = metadata_record["incarnation"]
                    if is_valid_thread_incarnation(incarnation):
                        incarnation_kwargs["thread_incarnation"] = incarnation
                    else:
                        logger.warning(
                            "Thread metadata for %s has an invalid incarnation; MCP access will fail closed",
                            sanitize_log_param(thread_id),
                        )
            from app.gateway.scheduled_task_access import prepare_scheduler_capability

            human_text = ""
            if current_human_message is not None:
                original = current_human_message.additional_kwargs.get("original_user_content", current_human_message.content)
                if isinstance(original, str):
                    human_text = original
                elif isinstance(original, list):
                    human_text = "\n".join(block["text"] for block in original if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
            scheduler_capability = None
            if scheduler_tools_enabled(getattr(run_ctx, "app_config", None)):
                client_timezone = await _client_timezone_from_context(body.context)
                try:
                    scheduler_capability = await prepare_scheduler_capability(
                        request,
                        user=internal_owner_user or user,
                        thread_id=thread_id,
                        run_id=record.run_id,
                        assistant_id=scope_assistant_id,
                        original_user_text=human_text,
                        interaction_policy=resolve_run_interaction_policy(config),
                        scheduled_task_runtime=scheduled_task_runtime,
                        client_timezone=client_timezone,
                    )
                except Exception:
                    logger.warning("Scheduler tool capability is unavailable for this run", exc_info=True)
            execution_context = replace(run_ctx, scheduler_capability=scheduler_capability) if scheduler_capability is not None else run_ctx
            await run_agent(
                bridge,
                run_mgr,
                record,
                ctx=execution_context,
                agent_factory=agent_factory,
                graph_input=graph_input,
                config=config,
                stream_modes=stream_modes,
                stream_subgraphs=body.stream_subgraphs,
                interrupt_before=body.interrupt_before,
                interrupt_after=body.interrupt_after,
                knowledge_scope=admitted_knowledge_scope,
                **incarnation_kwargs,
            )

        try:
            async with goal_thread_lock(thread_id):
                await ensure_checkpoint_history_seeded(
                    request,
                    thread_id=thread_id,
                    assistant_id=body.assistant_id,
                )
                # 严格呼叫者可能在同时删除之前会话，
                # 并同时删除它检查点。 在永
                # 久接纳前立即重新检查。 删除路径
                # 持有持久线程操作保留， 因此在
                # 此之后， 运行或删除获胜。 它们
                # 无法在工人中间成功网关人)。
                if require_existing_thread and not await thread_access_allowed():
                    raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")
                admission_run_id = str(uuid.uuid4())
                start_producer_lease = _declared_bridge_method(
                    bridge,
                    "start_producer_lease",
                )
                if start_producer_lease is not None:
                    producer_lease_started = await start_producer_lease(admission_run_id)
                    if not producer_lease_started and getattr(bridge, "supports_cross_process", False) is True:
                        # 最佳: 跨过程桥回 False
                        # 只有在瞬间后端出错， 部分租赁
                        # 登记被安全回滚( 完全没有跟踪)。
                        # 一个没有跟踪的生产者回到了
                        # 历史保守的恢复路径 — — 等待
                        # 真实 END 或保留流 TTL 而
                        # 不是合成流 — — 因此，这一跑步
                        # 的安全性不亚于生产者租赁存在之前。
                        # 拒绝在这里的接纳将转折为500个。
                        logger.warning(
                            "Stream producer tracking unavailable for run %s; admitting it with untracked (conservative) stream recovery",
                            sanitize_log_param(admission_run_id),
                        )
                try:
                    record = await run_mgr.create_or_reject(
                        thread_id,
                        body.assistant_id,
                        on_disconnect=disconnect,
                        metadata=run_metadata,
                        # 坚持由编辑后复制的配置:运行记录被写到
                        # runs.kwargs_json 并被运行 API 所回放，
                        # 因此请求范围的秘密#3861或客户提示不得随行。
                        # 上面的活化配置保存着它们，以进行实际运行。
                        kwargs={
                            "input": run_record_input,
                            **({"knowledge_default_request_hash": knowledge_default_request_hash} if accepts_knowledge_default else {}),
                            "config": redact_config_secrets(body.config),
                            **({"conversation_references": conversation_references} if conversation_references else {}),
                        },
                        idempotency_request=idempotency_request,
                        multitask_strategy=body.multitask_strategy,
                        model_name=model_name,
                        user_id=owner_user_id,
                        idempotency_key=idempotency_key,
                        evidence_origin=admitted_origin,
                        # 冠名智能体密钥，不是路由化名或显示名称。
                        # 拖鞋和未解决的遗留身份留下只读。
                        evidence_agent_id=(None if scope_runtime_config.get("is_bootstrap") else (_DEFAULT_ASSISTANT_ID if scope_assistant_id == _DEFAULT_ASSISTANT_ID else getattr(agent_config, "name", None))),
                        run_id=admission_run_id,
                        **({"execution_fence": request.state.extension_execution_fence} if getattr(request.state, "extension_execution_fence", None) is not None else {}),
                    )
                except RunIdempotencyUnsupported as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
                except RunIdempotencyKeyMismatch as exc:
                    # 信任的内部密钥由所有者范围来标注，而不是会话:
                    # 在另一个会话 IM ( ``/new`` )上
                    # 请求的同一条消息是已经被接受的运行的不同请求。
                    raise HTTPException(status_code=409, detail="Idempotency-Key already used with a different request") from exc

                if record.idempotency_reused:
                    stored = record.kwargs or {}
                    stored_input = stored.get("input")
                    stored_idempotency_request = record.idempotency_request or _legacy_stored_idempotency_request(stored)
                    if request_identity["kind"] == "resume":
                        matches_idempotency_request = stored_idempotency_request == idempotency_request
                        matches_input = True
                    else:
                        matches_idempotency_request = stored_idempotency_request is None
                        # 新运行持续了被接受的，可控的信
                        # 息快照，因此无法通过运行记录重
                        # 写范围显示。接受原始请求，也可以
                        # 接受由旧版本网关编写的记录，同
                        # 时将可控重写与存储的记录相同。
                        matches_default_request = knowledge_default_request_hash is not None and stored.get("knowledge_default_request_hash") == knowledge_default_request_hash
                        # 预设的无范围记录可能已经包含已规
                        # 范的信息，但没有摘要。在今天的
                        # 默认情况下，在注射前进行对比。明
                        # 确的范围和恢复不使用此兼容路径。
                        matches_legacy_default_request = accepts_knowledge_default and "knowledge_default_request_hash" not in stored and stored_input == request_input
                        matches_input = matches_default_request or matches_legacy_default_request or stored_input == body.input or stored_input == request_input or stored_input == run_record_input
                    if not matches_idempotency_request or not matches_input or record.assistant_id != body.assistant_id or stored.get("conversation_references", []) != conversation_references:
                        raise HTTPException(
                            status_code=409,
                            detail="Idempotency-Key already used with a different request",
                        )
                    return record

                worker = run_after_metadata(record)
                try:
                    if guarded_actor:
                        from app.gateway.organization.result_scope import freeze

                        await freeze(record.run_id, thread_id, guarded_actor, scope_assistant_id, getattr(agent_config, "_application_id", None))
                    # 溪地租借在持久入住之前已经建立。
                    # 保留进入任务窗口的窗
                    # 口等待取消不能拖一排
                    record.task = asyncio.create_task(worker)
                    if producer_lease_started:
                        transfer_producer_lease = _declared_bridge_method(
                            bridge,
                            "transfer_producer_lease",
                        )
                        if transfer_producer_lease is not None:
                            transfer_producer_lease(
                                record.run_id,
                                record.task,
                            )
                        producer_lease_handed_off = True
                except Exception as exc:
                    worker.close()
                    await run_mgr.fail_start_if_pending(
                        record.run_id,
                        error=f"Failed to attach run worker: {exc}",
                    )
                    raise
        except ConflictError as exc:
            raise BusyThreadConflict(str(exc)) from exc
        except UnsupportedStrategyError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc

        # 标题同步由 worker.py 最后块处理，该块从检查
        # 点和 thread_store 的调用中读取标题。
        # update_display_name 在运行完成后。

        return record
    finally:
        try:
            if producer_lease_started and not producer_lease_handed_off and admission_run_id is not None:
                try:
                    await await_drained(bridge.abort_producer_lease(admission_run_id))
                except Exception:
                    logger.warning(
                        "Failed to release unused stream producer lease for run %s",
                        sanitize_log_param(admission_run_id),
                        exc_info=True,
                    )
        finally:
            if owner_context_token is not None:
                reset_current_user(owner_context_token)


async def launch_scheduled_thread_run(
    *,
    thread_id: str,
    assistant_id: str | None,
    prompt: str,
    request: Request | None = None,
    app: Any | None = None,
    owner_user_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    origin: dict[str, Any] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Start one scheduled occurrence as an internal run.

    The prompt message gets a stable id per occurrence (retried launches and
    reconnect hydration see one message) and, with ``origin``, the
    ``SCHEDULED_ORIGIN_KEY`` metadata the run thread renders. ``title``
    pre-sets a fresh run thread's title, so no title is generated.
    """
    if request is None:
        if app is None:
            raise ValueError("launch_scheduled_thread_run requires request or app")
        request = SimpleNamespace(
            app=app,
            headers=({INTERNAL_OWNER_USER_ID_HEADER_NAME: owner_user_id} if owner_user_id else {}),
            state=SimpleNamespace(
                user=get_internal_user(),
                auth_source=AUTH_SOURCE_INTERNAL,
                # 每个触发器(排程或"现在运行")都是服务器启动的。
                run_origin=make_origin("schedule"),
            ),
            cookies={},
        )
    scheduled_task_run_id = (metadata or {}).get("scheduled_task_run_id")
    message: dict[str, Any] = {
        "role": "user",
        "content": prompt,
        "id": f"scheduled-{scheduled_task_run_id}" if isinstance(scheduled_task_run_id, str) else f"scheduled-{uuid.uuid4().hex}",
    }
    if origin:
        message["additional_kwargs"] = {SCHEDULED_ORIGIN_KEY: origin}
    graph_input: dict[str, Any] = {"messages": [message]}
    if title:
        graph_input["title"] = title
    body = RunCreateRequest(
        assistant_id=assistant_id,
        input=graph_input,
        command=None,
        metadata=metadata or {},
        config={"recursion_limit": _resolve_scheduler_recursion_limit()},
        # ``user_id`` 反射了 IM 频道所投放的 ``body.context``
        # 如此运行时-直通的消费者，没有 ContextVar 回退 e.g.
        # 用户范围 GuardrailMiddleware 提供方见自有用户;
        # ``inject_authenticated_user_context`` 跳过内部用户。
        context=({"non_interactive": True, "user_id": owner_user_id} if owner_user_id else {"non_interactive": True}),
        webhook=None,
        checkpoint_id=None,
        checkpoint=None,
        interrupt_before=None,
        interrupt_after=None,
        stream_mode=None,
        stream_subgraphs=False,
        stream_resumable=None,
        on_disconnect="continue",
        on_completion=None,
        multitask_strategy="reject",
        after_seconds=None,
        if_not_exists="create",
        feedback_keys=None,
    )
    scheduled_task_runtime = None
    task_id = (metadata or {}).get("scheduled_task_id")
    if owner_user_id and isinstance(task_id, str) and isinstance(scheduled_task_run_id, str):
        scheduled_task_runtime = {"task_id": task_id, "occurrence_id": scheduled_task_run_id, "user_id": owner_user_id}
        if (metadata or {}).get("scheduled_context_mode") == "fresh_thread_per_run" and isinstance((metadata or {}).get("scheduled_goal_objective"), str):
            scheduled_task_runtime["goal_objective"] = metadata["scheduled_goal_objective"]
    idempotency_key = f"scheduled-task:{scheduled_task_run_id}" if isinstance(scheduled_task_run_id, str) else None
    # 非 HTTP 入站点:寿命调度器用合成请求来称呼，所以
    # TraceMiddleware 永远不运行。范围是每次发射打开的，从
    # 不绕过传粉器环路，或者每次预定运行都会倒入一个ID。从内部
    # HTTP 请求中到达 -- -- 手动触发器，或者调度器服务本身的
    # 偶发范围 -- -- ensure_trace_context
    # 保持这个痕迹而不是在磨一个相竞的
    with ensure_trace_context():
        record = await start_run(
            body,
            thread_id,
            request,
            idempotency_key=idempotency_key,
            evidence_origin="scheduled",
            scheduled_task_runtime=scheduled_task_runtime,
        )
    return {"run_id": record.run_id, "thread_id": record.thread_id}


def _mcp_task_notification_prompt(event: dict[str, Any]) -> str:
    """Build the internal user turn for one immutable MCP task event snapshot."""
    payload = frame_untrusted_text(json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str))
    instruction = (
        "A durable background MCP task has an update that requires the user's attention. "
        "Explain the update clearly and concisely. Do not expose or ask for a remote task ID. "
        "When status is input_required, show the question but explain that this MCP integration "
        "cannot resume the remote task with user input yet. When tracking_degraded is true, explain "
        "that DeerFlow will continue retrying at a lower frequency."
    )
    return f"{instruction}\n\n{payload}"


async def launch_mcp_task_notification_run(
    *,
    app: Any,
    thread_id: str,
    assistant_id: str | None,
    owner_user_id: str,
    task_id: str,
    dispatch_version: int,
    dispatch_attempt: int,
    event: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently launch the Agent run that delivers one task event."""
    request = SimpleNamespace(
        app=app,
        headers={INTERNAL_OWNER_USER_ID_HEADER_NAME: owner_user_id},
        state=SimpleNamespace(user=get_internal_user(), auth_source=AUTH_SOURCE_INTERNAL, run_origin=make_origin("mcp_notification")),
        cookies={},
    )
    body = RunCreateRequest(
        assistant_id=assistant_id,
        input={
            "messages": [
                {
                    "role": "user",
                    "content": _mcp_task_notification_prompt(event),
                    "additional_kwargs": {"hide_from_ui": True},
                }
            ]
        },
        command=None,
        metadata={
            "mcp_task_notification": {
                "task_id": task_id,
                "dispatch_version": dispatch_version,
                "dispatch_attempt": dispatch_attempt,
            }
        },
        config=None,
        context={"non_interactive": True, "user_id": owner_user_id},
        webhook=None,
        checkpoint_id=None,
        checkpoint=None,
        interrupt_before=None,
        interrupt_after=None,
        stream_mode=None,
        stream_subgraphs=False,
        stream_resumable=None,
        on_disconnect="continue",
        on_completion=None,
        multitask_strategy="reject",
        after_seconds=None,
        if_not_exists="create",
        feedback_keys=None,
    )
    idempotency_key = f"mcp-task:{task_id}:{dispatch_version}:{dispatch_attempt}"
    # 非 HTTP 入站点，与上 launch_scheduled_thread_run
    # 相同: MCP 任务服务从自己的背景循
    # 环驱动，因此每份通知一个范围保持每次交付尝试的单独可腐蚀性。
    try:
        with ensure_trace_context():
            record = await start_run(
                body,
                thread_id,
                request,
                idempotency_key=idempotency_key,
                require_existing_thread=True,
            )
    except HTTPException as exc:
        if isinstance(exc, BusyThreadConflict):
            raise ConflictError(str(exc.detail)) from exc
        if exc.status_code in {400, 401, 403, 404, 409, 422, 501}:
            raise PermanentNotificationError(str(exc.detail)) from exc
        raise
    return {"run_id": record.run_id, "thread_id": record.thread_id}


async def sse_consumer(
    bridge: StreamBridge,
    record: RunRecord,
    request: Request,
    run_mgr: RunManager,
    *,
    apply_on_disconnect: bool = True,
    emit_gap_on_missing_stream: bool = False,
):
    """Async generator that yields SSE frames from the bridge.

    The ``finally`` block implements ``on_disconnect`` semantics, but only for
    the stream returned by the *creating* endpoint (``apply_on_disconnect=True``):

    - ``cancel``: abort the background task on client disconnect.
    - ``continue``: let the task run; events are discarded.

    Join/observer streams pass ``apply_on_disconnect=False``: the creator's
    cancel-on-disconnect policy expresses the creator's intent for their own
    connection, and a read-only observer closing a join must not cancel the
    run (a runs:read-only credential would otherwise cancel without
    runs:cancel just by disconnecting).

    ``emit_gap_on_missing_stream`` is a separate creating-retry signal, default
    ``False``. ``create_or_reject`` sets ``record.idempotency_reused`` on the
    shared cached record and never clears it, so this function must not read
    that flag. Thread-scoped ``/runs/stream`` passes True only for this
    request's reuse; default callers (joins, stateless ``/api/runs/stream``,
    tests) keep ``end`` when a terminal record's stream is gone.
    """
    last_event_id = request.headers.get("Last-Event-ID")
    if await _terminal_record_stream_missing(bridge, record):
        if emit_gap_on_missing_stream:
            # 创建- endpoint 重试: 赤色 `end`
            # 看起来像是无结果的运行。 将客户端指向持久状态。
            yield format_sse(
                "gap",
                {
                    "code": "stream_replay_gap",
                    "run_id": record.run_id,
                    "requested_event_id": last_event_id,
                    "earliest_available_event_id": None,
                    "latest_available_event_id": None,
                    "recovery": "reload_durable_state",
                },
            )
            return
        yield format_sse("end", None)
        return

    gap_emitted = False
    terminal_emitted = False
    disconnect_observed = False
    expired_heartbeat_seen = False
    try:
        async for entry in bridge.subscribe(record.run_id, last_event_id=last_event_id):
            if await request.is_disconnected():
                disconnect_observed = True
                break

            if isinstance(entry, StreamGap):
                gap_emitted = True
                yield format_sse(
                    "gap",
                    {
                        "code": "stream_replay_gap",
                        "run_id": record.run_id,
                        "requested_event_id": entry.requested_event_id,
                        "earliest_available_event_id": entry.earliest_available_event_id,
                        "latest_available_event_id": entry.latest_available_event_id,
                        "recovery": "reload_durable_state",
                    },
                )
                return

            if entry is HEARTBEAT_SENTINEL:
                completion_reason = await _orphan_recovery_observed_after_heartbeat(
                    record,
                    run_mgr,
                    bridge,
                )
                if completion_reason == _TERMINAL_STREAM_RECOVERED or (completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and expired_heartbeat_seen):
                    if completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and not await _cleanup_expired_stream_producer(
                        bridge,
                        record.run_id,
                    ):
                        expired_heartbeat_seen = False
                        yield ": heartbeat\n\n"
                        continue
                    terminal_emitted = True
                    yield format_sse("end", None)
                    return
                expired_heartbeat_seen = completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED
                yield ": heartbeat\n\n"
                continue

            expired_heartbeat_seen = False
            if entry is END_SENTINEL:
                terminal_emitted = True
                yield format_sse("end", None, event_id=entry.id or None)
                return

            yield format_sse(entry.event, entry.data, event_id=entry.id or None)

        if not disconnect_observed:
            raise RuntimeError("stream bridge subscription ended before a terminal event")
    except (GeneratorExit, asyncio.CancelledError):
        # 星座关闭响应生成器， 或在创建者连接消
        # 失时取消其请求任务。 普通桥的例外不
        # 能被误认为是客户端拥有的生命周期信号。
        disconnect_observed = True
        raise
    finally:
        # store_only 记录是跨工作观察控
        # 件。在签名前，已持续了明确的取消时流动作。
        # 纯连接断开不能发明新的取消请求。 只
        # 应用 on_disconnect 并且只
        # 在创作者自己的溪流上——从不参与观察者。
        if disconnect_observed and apply_on_disconnect and not gap_emitted and not terminal_emitted and not record.store_only and record.status in (RunStatus.pending, RunStatus.running):
            if record.on_disconnect == DisconnectMode.cancel:
                await await_drained(run_mgr.cancel(record.run_id))


def serialize_wait_run_status(record: RunRecord) -> dict[str, Any]:
    """Return durable status and the error envelope recognized by the SDK."""
    result: dict[str, Any] = {"status": record.status.value, "error": record.error}
    if record.status == RunStatus.error:
        # 运行在其步骤限制上停止的运行会保留其
        # 流出错误帧的错误名称，因此 IM 等
        # 调用器可以显示其消息而不是通用失败。
        name = "GraphRecursionError" if getattr(record, "stop_reason", None) == "recursion_capped" else "RunError"
        result["__error__"] = {"error": name, "message": record.error or "Run failed."}
    return result


async def wait_for_run_completion(
    bridge: StreamBridge,
    record: RunRecord,
    request: Request,
    run_mgr: RunManager,
) -> bool:
    """Block until the run publishes ``END_SENTINEL``, honouring on_disconnect.

    Creator-side only, unlike ``sse_consumer``'s observer joins: every caller
    must be the endpoint that created the run or a path reached only after an
    explicit, permission-gated cancel. This helper intentionally keeps
    applying the record's ``on_disconnect`` policy on disconnect — do not
    wire it to observer surfaces.

    The non-streaming ``/wait`` endpoints used to ``await record.task``
    directly with no disconnect handling.  When the client (or an
    intermediate HTTP proxy) timed out during a long tool call such as
    ``pip install``, the handler would swallow ``CancelledError`` and
    serialize whatever checkpoint happened to exist — masking a half-finished
    run as a normal completion (issue #3265).

    This helper consumes the same bridge that ``sse_consumer`` does so the
    wait path shares its disconnect semantics: each wake-up polls
    ``request.is_disconnected()``; on a real disconnect it cancels the
    background run when ``record.on_disconnect`` is ``cancel``.  The bridge's
    heartbeat sentinels guarantee at least one wake-up per
    ``heartbeat_interval`` even when the agent emits no events for a while.

    Returns:
        ``True`` when ``END_SENTINEL`` was observed (run reached a terminal
        state), ``False`` when the loop exited because the client
        disconnected.  Callers must skip checkpoint serialization on
        ``False`` so a partial checkpoint is not returned as a normal
        response.

    Raises:
        RuntimeError: The bridge subscription ended without a terminal event.
        Other bridge failures propagate unchanged.
    """
    completed = False
    disconnect_observed = False
    if await _terminal_record_stream_missing(bridge, record):
        return True

    resume_from_event_id: str | None = None
    expired_heartbeat_seen = False
    try:
        while True:
            gap_seen = False
            async for entry in bridge.subscribe(record.run_id, last_event_id=resume_from_event_id):
                # END_SENTINEL 指跑道已到达
                # 终端状态。即使客户端刚刚断开，所以呼叫者
                # 仍然会将真实的终局检查点序列化来纪念。
                if entry is END_SENTINEL:
                    completed = True
                    return True
                if isinstance(entry, StreamGap):
                    # 等待 API 只需要终端完成，而不是完全的事
                    # 件重放。 Resume at the release
                    # 而不是将桥接缺口作为客户端断接处理。
                    if entry.latest_available_event_id is None:
                        current = await run_mgr.get(record.run_id, user_id=record.user_id) if record.store_only else record
                        if current is not None and await _terminal_record_stream_missing(bridge, current):
                            completed = True
                            return True
                    resume_from_event_id = entry.latest_available_event_id
                    gap_seen = True
                    break
                if entry is HEARTBEAT_SENTINEL:
                    completion_reason = await _orphan_recovery_observed_after_heartbeat(
                        record,
                        run_mgr,
                        bridge,
                    )
                    if completion_reason == _TERMINAL_STREAM_RECOVERED or (completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and expired_heartbeat_seen):
                        if completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and not await _cleanup_expired_stream_producer(
                            bridge,
                            record.run_id,
                        ):
                            expired_heartbeat_seen = False
                            continue
                        completed = True
                        return True
                    expired_heartbeat_seen = completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED
                else:
                    expired_heartbeat_seen = False
                if await request.is_disconnected():
                    disconnect_observed = True
                    return False
                # 心跳和常规赛:继续等 END_SENTINEL.
            if not gap_seen:
                raise RuntimeError("stream bridge subscription ended before a terminal event")
    except asyncio.CancelledError:
        # 请求任务取消是Starlette关闭一个
        # SSE 响应生成器的非流式传输等同物。
        disconnect_observed = True
        raise
    finally:
        if disconnect_observed and not completed and record.status in (RunStatus.pending, RunStatus.running):
            if record.on_disconnect == DisconnectMode.cancel:
                await await_drained(run_mgr.cancel(record.run_id))
