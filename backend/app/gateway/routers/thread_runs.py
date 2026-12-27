"""Runs endpoints — create, stream, wait, cancel.

Implements the LangGraph Platform runs API on top of
:class:`sinopharm.agents.runs.RunManager` and
:class:`sinopharm.agents.stream_bridge.StreamBridge`.

SSE format is aligned with the LangGraph Platform protocol so that
the ``useStream`` React hook from ``@langchain/langgraph-sdk/react``
works without modification.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from app.gateway.artifact_archive import ArtifactArchiveError, ArtifactArchiveResult, build_artifact_archive
from app.gateway.authz import require_cancel_permission_if, require_permission
from app.gateway.checkpoint_lineage import (
    CheckpointLineageError,
    CheckpointParentMissingError,
    checkpoint_configurable,
    checkpoint_messages,
    find_checkpoint_before_message,
    find_checkpoint_before_message_chronologically,
    history_parent_index,
    is_duration_only_checkpoint,
    parent_from_history_index,
    resolve_history_versions,
    resolve_stamp_candidate_versions,
)
from app.gateway.context_usage import build_context_usage
from app.gateway.conversation_reader import (
    default_history_hidden_run_ids as _default_history_hidden_run_ids,
)
from app.gateway.conversation_reader import (
    read_visible_message_page,
)
from app.gateway.conversation_reader import (
    scan_visible_thread_messages as _scan_visible_thread_messages,
)
from app.gateway.deps import get_current_user, get_feedback_repo, get_run_event_store, get_run_manager, get_run_store, get_stream_bridge
from app.gateway.internal_auth import INTERNAL_SYSTEM_ROLE, get_trusted_internal_owner_user_id
from app.gateway.pagination import trim_run_message_page
from app.gateway.run_models import RunCreateRequest
from app.gateway.services import (
    abuild_checkpoint_state_accessor,
    build_thread_checkpoint_state_accessor,
    serialize_wait_run_status,
    sse_consumer,
    start_run,
    wait_for_run_completion,
)
from app.gateway.sse_headers import sse_response_headers
from app.gateway.utils import sanitize_log_param
from sinopharm.agents.human_input import read_human_input_response
from sinopharm.agents.middlewares.dynamic_context_middleware import strip_injected_user_message_id_suffix
from sinopharm.authz.sandbox_authz import safe_app_config_async
from sinopharm.config.database_capabilities import ReportFormat
from sinopharm.config.paths import get_paths, make_safe_user_id
from sinopharm.runtime import CancelOutcome, ConflictError, RunRecord, RunStatus, ThreadOperationKind, serialize_channel_values_for_api
from sinopharm.runtime.goal import is_active_goal
from sinopharm.runtime.runs.store.base import format_run_cursor_created_at, normalize_run_created_at_iso
from sinopharm.runtime.secret_context import redact_config_secrets, redact_metadata_secrets
from sinopharm.runtime.user_context import get_effective_user_id
from sinopharm.utils.llm_text import strip_leading_think_blocks
from sinopharm.utils.messages import ORIGINAL_USER_CONTENT_KEY, get_original_user_content_text, message_to_text
from sinopharm.utils.thread_id import ThreadId
from sinopharm.workspace_changes import get_workspace_changes_response

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/threads", tags=["runs"])
REGENERATE_HISTORY_SCAN_LIMIT = 200
# 双倍保留~200有效检查点，当持续时间仅为检查点(每
# 一次运行成功一次，处于平稳状态)消耗了大约一半的历史。
REGENERATE_HISTORY_RAW_SCAN_LIMIT = REGENERATE_HISTORY_SCAN_LIMIT * 2
THREAD_MESSAGE_PAGE_SCAN_BATCH = 201
_artifact_archive_slots = asyncio.Semaphore(4)
_MISSING_REGENERATE_BASE_DETAIL = "Could not find an addressable checkpoint before the target user message"
_UNSAFE_REGENERATE_LINEAGE_DETAIL = "Could not safely resolve the checkpoint before the target user message"
THREAD_MESSAGE_LEGACY_SCAN_BATCH = 201
MAX_EVENT_TYPE_FILTERS = 100
_LEGACY_IDEMPOTENCY_REQUEST_KEY = "idempotency_request"


IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        max_length=255,
        description="Retry key for idempotent run admission within this thread",
    ),
]


def _scope_http_run_idempotency_key(request: Request, thread_id: str, key: str | None) -> str | None:
    """Namespace a caller key for the process-wide run idempotency index.

    Browser and API keys are scoped by owner and thread. A trusted internal
    caller's key is scoped by owner only: the IM channel manager derives it
    from the provider message, and a redelivery may be requested on another
    thread once ``/new`` rebound the conversation; it must then meet the run
    admitted for the first delivery (a 409) instead of starting a second one.
    """
    if not isinstance(key, str):
        return None
    key = key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="Idempotency-Key must not be blank")
    owner_id = get_trusted_internal_owner_user_id(request)
    user = getattr(request.state, "user", None)
    if owner_id is None:
        user_id = getattr(user, "id", None)
        owner_id = str(user_id) if user_id is not None else get_effective_user_id()
    if getattr(user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
        return "internal-run:" + hashlib.sha256(f"{owner_id}\0{key}".encode()).hexdigest()
    digest = hashlib.sha256(f"{owner_id}\0{thread_id}\0{key}".encode()).hexdigest()
    return f"http-run:{digest}"


async def _refresh_store_backed_run(run_mgr: Any, record: Any) -> Any:
    """Overlay durable status/error/stop reason onto a hydrated store-only record."""
    if not getattr(record, "store_only", False):
        return record
    store = getattr(run_mgr, "_store", None)
    get = getattr(store, "get", None)
    if get is None:
        return record
    try:
        row = get(record.run_id)
        if hasattr(row, "__await__"):
            row = await row
    except Exception:
        logger.exception("Failed to refresh store-backed run %s", getattr(record, "run_id", None))
        return record
    if not isinstance(row, dict):
        return record
    raw_status = row.get("status")
    if raw_status:
        try:
            record.status = RunStatus(raw_status)
        except ValueError:
            pass
    if "error" in row:
        record.error = row.get("error")
    if "stop_reason" in row:
        record.stop_reason = row.get("stop_reason")
    return record


def _is_duration_only_checkpoint(checkpoint_tuple: Any, history_index: dict[tuple[str, str], Any], versions=None, parent_versions=None) -> bool:
    return is_duration_only_checkpoint(checkpoint_tuple, parent=parent_from_history_index(checkpoint_tuple, history_index), versions=versions, parent_versions=parent_versions)


def compute_run_durations(runs) -> dict[str, int]:
    """Map run_id -> duration in seconds from run timestamps."""
    from datetime import datetime

    durations: dict[str, int] = {}
    for r in runs:
        if r.created_at and r.updated_at:
            try:
                created = datetime.fromisoformat(r.created_at.replace("Z", "+00:00"))
                updated = datetime.fromisoformat(r.updated_at.replace("Z", "+00:00"))
                # 以 updated_at 与 created_at 的差值计时。运行总耗时在后处理阶段可能略高于模型实际输出结束时间。
                durations[r.run_id] = int((updated - created).total_seconds())
            except Exception:
                logger.warning("Failed to parse timestamps for run %s", r.run_id, exc_info=True)
    return durations


def stamp_turn_duration_on_last_ai(messages, run_durations: dict[str, int]) -> None:
    """Attach each run's elapsed seconds to that run's final visible AI message only.

    ``turn_duration`` is the run's wall-clock lifetime (``compute_run_durations``),
    not model thinking time — it belongs to the run, not to individual messages.
    Stamping every AI message made the UI repeat the same number once per
    message and let tool-wait time read as thinking latency (#4152).
    Middleware-caller messages (e.g. title generation) are skipped so the badge
    lands on the assistant's actual final answer.

    Accepts both message shapes that carry ``run_id``: event-store rows, which
    wrap the message payload in a ``content`` dict, and flat serialized
    checkpoint messages (``/history``), where the payload is the row itself.

    The middleware skip is only effective on the event-store shape: checkpoint
    messages replayed on ``/history`` never carry ``metadata.caller`` (they are
    plain serialized LangChain messages), so this skip is inert there. That is
    not a gap in practice — middleware writes (e.g. title generation) go to
    thread metadata, not the ``messages`` channel, so no middleware message
    reaches a checkpoint's ``messages`` list to begin with.
    """
    stamped: set[str] = set()
    for msg in reversed(messages):
        rid = msg.get("run_id")
        if not rid or rid in stamped or rid not in run_durations:
            continue
        content = msg.get("content")
        payload = content if isinstance(content, dict) else msg
        metadata = msg.get("metadata") or {}
        is_middleware = str(metadata.get("caller", "")).startswith("middleware:")
        if payload.get("type") == "ai" and not is_middleware:
            payload.setdefault("additional_kwargs", {})["turn_duration"] = run_durations[rid]
            stamped.add(rid)


# ---------------------------------------------------------------------------
# 请求/响应模式
# ---------------------------------------------------------------------------


class RegeneratePrepareRequest(BaseModel):
    message_id: str = Field(..., min_length=1, description="Assistant message id to regenerate")


class RegeneratePrepareResponse(BaseModel):
    input: dict[str, Any]
    checkpoint: dict[str, Any]
    metadata: dict[str, Any]
    target_run_id: str


class EditRegeneratePrepareRequest(BaseModel):
    human_message_id: str = Field(..., min_length=1, description="Source human message id to edit and rerun")
    replacement_text: str = Field(..., min_length=1, description="Replacement user-visible text")


class EditRegeneratePrepareResponse(RegeneratePrepareResponse):
    replacement_human_message_id: str
    source_message_ids: list[str]


class ThreadMessagesPageResponse(BaseModel):
    data: list[dict[str, Any]]
    has_more: bool
    next_before_seq: int | None = None


class RunResponse(BaseModel):
    run_id: str
    thread_id: str
    assistant_id: str | None = None
    status: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    multitask_strategy: str = "reject"
    created_at: str = ""
    updated_at: str = ""
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    llm_call_count: int = 0
    lead_agent_tokens: int = 0
    subagent_tokens: int = 0
    middleware_tokens: int = 0
    message_count: int = 0
    stop_reason: str | None = None


class ThreadRunsPageResponse(BaseModel):
    data: list[RunResponse]
    has_more: bool
    next_before_created_at: str | None = None
    next_before_run_id: str | None = None


class ArtifactArchiveManifestResponse(BaseModel):
    file_count: int


class ThreadTokenUsageModelBreakdown(BaseModel):
    tokens: int = 0
    runs: int = Field(
        default=0,
        description="Number of runs in which this model appeared; counts are non-exclusive for runs that used multiple models.",
    )


class ThreadTokenUsageCallerBreakdown(BaseModel):
    lead_agent: int = 0
    subagent: int = 0
    middleware: int = 0


class ThreadContextUsage(BaseModel):
    token_count: int = 0
    max_context_tokens: int | None = None
    percentage: float | None = None


class ThreadTokenUsageResponse(BaseModel):
    thread_id: str
    total_tokens: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_runs: int = 0
    by_model: dict[str, ThreadTokenUsageModelBreakdown] = Field(default_factory=dict)
    by_caller: ThreadTokenUsageCallerBreakdown = Field(default_factory=ThreadTokenUsageCallerBreakdown)
    context_usage: ThreadContextUsage | None = None


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def require_cancel_permission_when_action(request: Request, action: str | None) -> None:
    """Conditionally require ``runs:cancel`` for cancel-then-stream requests.

    ``stream_existing_run`` is gated at ``runs:read`` so action-less stream
    joins keep working with read-only credentials, but its ``action`` branch
    cancels the run — a separate permission. A read-only PAT (or any read-only
    credential) must not reach the cancel path, and decorators cannot express
    query-parameter-conditional permissions, so the check lives here. See
    ``authz.require_cancel_permission_if`` — the shared primitive for every
    request dimension that carries cancel capability.
    """
    require_cancel_permission_if(request, action is not None)


def _cancel_conflict_detail(run_id: str, record: RunRecord) -> str:
    if record.status in (RunStatus.pending, RunStatus.running):
        return f"Run {run_id} is not active on this worker and cannot be cancelled"
    return f"Run {run_id} is not cancellable (status: {record.status.value})"


def _compute_retry_after(lease_expires_at: str | None, grace_seconds: int) -> int | None:
    """Return seconds until the lease expires + grace, for ``Retry-After``.

    Returns ``None`` when the lease is NULL or unparseable so the caller
    can decide whether to send a generic 409 without the header.

    The ``max(1, ...)`` floor means a lease just about to expire yields
    ``Retry-After: 1``.  This is a lower bound, not a recommended poll
    interval — clients that honour this header should apply minimum
    backoff / jitter rather than retrying every second.
    """
    if lease_expires_at is None:
        return None
    try:
        dt = datetime.fromisoformat(lease_expires_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
    except (ValueError, TypeError):
        return None
    remaining = (dt - datetime.now(UTC)).total_seconds() + grace_seconds
    return max(1, int(remaining))


async def _raise_lease_valid_elsewhere(
    run_id: str,
    run_mgr,  # RunManager (避免导入以检验)
    record: RunRecord,
) -> None:
    """Re-fetch the lease and raise HTTP 409 + Retry-After.

    ``record.lease_expires_at`` may be stale (fetched at request start while
    the owner renewed between our read and the conditional UPDATE). Re-read
    from the store to get the fresh value so ``Retry-After`` is accurate.
    """
    fresh = await run_mgr.get(run_id)
    if fresh is not None:
        record = fresh
    retry_after = _compute_retry_after(record.lease_expires_at, run_mgr.grace_seconds)
    headers: dict[str, str] = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    raise HTTPException(
        status_code=409,
        detail=f"Run {run_id} is active on another worker; retry after lease expiry.",
        headers=headers,
    )


def _record_to_response(record: RunRecord) -> RunResponse:
    kwargs = dict(record.kwargs or {})
    legacy_idempotency_request = kwargs.pop(_LEGACY_IDEMPOTENCY_REQUEST_KEY, None)
    if isinstance(legacy_idempotency_request, dict) and legacy_idempotency_request.get("kind") == "resume":
        # 读者可能比0034前滚动升级围栏所写的行长。
        # 保留其私人摘要和合成输入， 避免在每次公共
        # 运行响应中出现。 新作者使用专用栏 ORM。
        kwargs["input"] = None
    if "config" in kwargs:
        kwargs["config"] = redact_config_secrets(kwargs["config"])

    return RunResponse(
        run_id=record.run_id,
        thread_id=record.thread_id,
        assistant_id=record.assistant_id,
        status=record.status.value,
        metadata=redact_metadata_secrets(record.metadata),
        kwargs=kwargs,
        multitask_strategy=record.multitask_strategy,
        created_at=record.created_at,
        updated_at=record.updated_at,
        total_input_tokens=record.total_input_tokens,
        total_output_tokens=record.total_output_tokens,
        total_tokens=record.total_tokens,
        llm_call_count=record.llm_call_count,
        lead_agent_tokens=record.lead_agent_tokens,
        subagent_tokens=record.subagent_tokens,
        middleware_tokens=record.middleware_tokens,
        message_count=record.message_count,
        stop_reason=record.stop_reason,
    )


def _message_id(message: Any) -> str | None:
    value = getattr(message, "id", None)
    if value is None and isinstance(message, dict):
        value = message.get("id")
    return str(value) if value else None


def _message_type(message: Any) -> str | None:
    value = getattr(message, "type", None)
    if value is None and isinstance(message, dict):
        value = message.get("type") or message.get("role")
    if value == "assistant":
        return "ai"
    return str(value) if value else None


def _message_name(message: Any) -> str | None:
    value = getattr(message, "name", None)
    if value is None and isinstance(message, dict):
        value = message.get("name")
    return str(value) if value else None


def _message_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def _message_text(message: Any) -> str:
    return message_to_text(message)


def _message_additional_kwargs(message: Any) -> dict[str, Any]:
    value = getattr(message, "additional_kwargs", None)
    if value is None and isinstance(message, dict):
        value = message.get("additional_kwargs")
    return dict(value or {}) if isinstance(value, dict) else {}


def _message_tool_calls(message: Any) -> list[Any]:
    value = getattr(message, "tool_calls", None)
    if value is None and isinstance(message, dict):
        value = message.get("tool_calls")
    if value is None:
        value = _message_additional_kwargs(message).get("tool_calls")
    return list(value) if isinstance(value, list) else []


def _is_hidden_or_control_message(message: Any) -> bool:
    message_type = _message_type(message)
    additional_kwargs = _message_additional_kwargs(message)
    return message_type == "remove" or _message_name(message) == "summary" or additional_kwargs.get("hide_from_ui") is True


def _is_visible_human_message(message: Any) -> bool:
    return _message_type(message) == "human" and not _is_hidden_or_control_message(message)


def _is_regenerate_human_message(message: Any) -> bool:
    """Return whether a human message is valid input for regenerate replay.

    Human-input card replies are intentionally hidden from the transcript, but
    they are still confirmed user input. Only the structured response protocol
    distinguishes them from summaries, goal continuations, and other hidden
    control messages.
    """
    if _message_type(message) != "human" or _message_name(message) == "summary":
        return False
    additional_kwargs = _message_additional_kwargs(message)
    if additional_kwargs.get("hide_from_ui") is True:
        return read_human_input_response(additional_kwargs) is not None
    return True


def _is_visible_ai_message(message: Any) -> bool:
    return _message_type(message) == "ai" and not _is_hidden_or_control_message(message)


def _checkpoint_messages(snapshot: Any) -> list[Any]:
    return checkpoint_messages(snapshot)


def _checkpoint_values(snapshot: Any) -> dict[str, Any]:
    values = getattr(snapshot, "values", None)
    return dict(values) if isinstance(values, dict) else {}


def _checkpoint_configurable(checkpoint_tuple: Any) -> dict[str, Any]:
    return checkpoint_configurable(checkpoint_tuple)


def _checkpoint_response(checkpoint_tuple: Any) -> dict[str, Any]:
    configurable = _checkpoint_configurable(checkpoint_tuple)
    checkpoint_id = configurable.get("checkpoint_id")
    if not checkpoint_id:
        raise HTTPException(status_code=409, detail="Checkpoint is missing checkpoint_id")
    return {
        "checkpoint_ns": str(configurable.get("checkpoint_ns") or ""),
        "checkpoint_id": str(checkpoint_id),
        "checkpoint_map": configurable.get("checkpoint_map"),
    }


def _clean_human_message_for_regenerate(message: Any) -> dict[str, Any]:
    additional_kwargs = _message_additional_kwargs(message)
    content = get_original_user_content_text(_message_content(message), additional_kwargs)
    additional_kwargs.pop(ORIGINAL_USER_CONTENT_KEY, None)
    # 验证的卡答必须保持隐藏，并在重新输
    # 入图表时保持其请求的相关性。其他
    # 重播的用户输入会像以前一样被显示。
    is_hidden_human_input_response = additional_kwargs.get("hide_from_ui") is True and read_human_input_response(additional_kwargs) is not None
    if not is_hidden_human_input_response:
        additional_kwargs.pop("hide_from_ui", None)

    clean_message: dict[str, Any] = {
        "type": "human",
        "content": [{"type": "text", "text": content}],
        "additional_kwargs": additional_kwargs,
    }
    # 重放客户端最初发送的ID. 动态- 康特提醒
    # 重键 a 会话到 `{id}__user`
    # 的第一个用户消息， 并重放坚持 id 的状态，
    # 尚未提醒的状态使中间软件将转弯视为已经注
    # 入， 默地放下了日期记忆并屏蔽了原来的转弯。
    message_id = strip_injected_user_message_id_suffix(_message_id(message))
    if message_id:
        clean_message["id"] = message_id
    name = _message_name(message)
    if name:
        clean_message["name"] = name
    return clean_message


def _clean_human_message_for_edit(message: Any, *, replacement_id: str, replacement_text: str) -> dict[str, Any]:
    source_kwargs = _message_additional_kwargs(message)
    additional_kwargs: dict[str, Any] = {}
    for key in ("files", "referenced_message_contexts"):
        if key in source_kwargs:
            additional_kwargs[key] = deepcopy(source_kwargs[key])

    clean_message: dict[str, Any] = {
        "type": "human",
        "id": replacement_id,
        "content": [{"type": "text", "text": replacement_text}],
        "additional_kwargs": additional_kwargs,
    }
    name = _message_name(message)
    if name:
        clean_message["name"] = name
    return clean_message


def _is_terminal_assistant_text_message(message: Any) -> bool:
    return _is_visible_ai_message(message) and bool(_message_text(message).strip()) and not _message_tool_calls(message)


def _has_title(values: dict[str, Any]) -> bool:
    title = values.get("title")
    return isinstance(title, str) and bool(title)


def _has_active_goal(snapshot: Any) -> bool:
    return is_active_goal(_checkpoint_values(snapshot).get("goal"))


def _latest_editable_turn(messages: list[Any], human_message_id: str) -> tuple[int, Any, int, Any, list[str]]:
    latest_human_index = next((index for index in range(len(messages) - 1, -1, -1) if _is_visible_human_message(messages[index])), None)
    if latest_human_index is None or _message_id(messages[latest_human_index]) != human_message_id:
        raise HTTPException(status_code=409, detail="Only the latest completed user turn can be edited")

    source_human = messages[latest_human_index]
    last_ai_index: int | None = None
    for index, message in enumerate(messages[latest_human_index + 1 :], start=latest_human_index + 1):
        if _is_visible_human_message(message):
            break
        if _is_visible_ai_message(message):
            last_ai_index = index

    if last_ai_index is None or not _is_terminal_assistant_text_message(messages[last_ai_index]):
        raise HTTPException(status_code=409, detail="Only completed assistant text turns can be edited")

    source_message_ids = [message_id for message in messages[latest_human_index : last_ai_index + 1] if (message_id := _message_id(message))]
    return latest_human_index, source_human, last_ai_index, messages[last_ai_index], source_message_ids


def _event_message_id(row: dict[str, Any]) -> str | None:
    content = row.get("content")
    if isinstance(content, BaseMessage):
        return _message_id(content)
    if isinstance(content, dict):
        return _message_id(content)
    return None


def _run_last_ai_matches_message(record: RunRecord, message: Any) -> bool:
    last_ai_message = (record.last_ai_message or "").strip()
    if not last_ai_message:
        return False
    target_text = _message_text(message)
    if not target_text:
        return False
    # 匹配历史生动摘要和较新的可见解析。
    return any(last_ai_message == text[: len(last_ai_message)] for text in (target_text.strip(), strip_leading_think_blocks(target_text)))


async def _find_target_run_id(
    thread_id: str,
    message_id: str,
    target_message: Any,
    source_human: Any,
    request: Request,
) -> str:
    user_id = await _run_scope_user_id(request, thread_id)
    event_store = get_run_event_store(request)
    rows = await event_store.list_messages(thread_id, limit=REGENERATE_HISTORY_SCAN_LIMIT, user_id=user_id)
    for row in reversed(rows):
        if row.get("event_type") not in {"ai_message", "llm.ai.response"}:
            continue
        if _event_message_id(row) == message_id:
            run_id = row.get("run_id")
            if isinstance(run_id, str) and run_id:
                return run_id

    source_run_id = _message_additional_kwargs(source_human).get("run_id")
    if isinstance(source_run_id, str) and source_run_id:
        return source_run_id

    run_mgr = get_run_manager(request)
    records = await run_mgr.list_by_thread(thread_id, user_id=user_id, limit=10)
    fallback_record = next(
        (record for record in records if record.status == RunStatus.success and _run_last_ai_matches_message(record, target_message)),
        None,
    )
    if fallback_record is not None:
        return fallback_record.run_id
    if len(rows) >= REGENERATE_HISTORY_SCAN_LIMIT:
        logger.warning(
            "Could not find source run for regenerate message %s in recent run events for thread %s (limit=%s)",
            message_id,
            thread_id,
            REGENERATE_HISTORY_SCAN_LIMIT,
        )
    raise HTTPException(status_code=409, detail="Could not find source run for assistant message")


async def _find_base_checkpoint_before_human(
    thread_id: str,
    human_message_id: str,
    request: Request,
    *,
    head_checkpoint: Any | None = None,
) -> Any:
    accessor, base_config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id)
    if head_checkpoint is not None:
        try:
            return await find_checkpoint_before_message(
                accessor,
                head_checkpoint,
                human_message_id,
                max_depth=REGENERATE_HISTORY_RAW_SCAN_LIMIT,
            )
        except CheckpointParentMissingError:
            # 旧的检查点和被导入的历史可能没有父链接。
            # 保留这些记录的限定时间顺序回退。
            logger.debug(
                "Could not resolve parent lineage for regenerate thread %s; falling back to history scan",
                sanitize_log_param(thread_id),
                exc_info=True,
            )
        except CheckpointLineageError as exc:
            logger.warning(
                "Rejected unsafe checkpoint lineage for regenerate thread %s",
                sanitize_log_param(thread_id),
                exc_info=True,
            )
            raise HTTPException(status_code=409, detail=_UNSAFE_REGENERATE_LINEAGE_DETAIL) from exc
    try:
        raw_checkpoints = await accessor.ahistory(base_config, limit=REGENERATE_HISTORY_RAW_SCAN_LIMIT)
        history_index = history_parent_index(raw_checkpoints)
        version_cache: dict[tuple[str, str, str], Any] = {}
        checkpoints = []
        for item in raw_checkpoints:
            parent = parent_from_history_index(item, history_index)
            versions, parent_versions = await resolve_stamp_candidate_versions(accessor, item, parent, version_cache)
            if not _is_duration_only_checkpoint(item, history_index, versions=versions, parent_versions=parent_versions):
                checkpoints.append(item)
    except Exception as exc:
        logger.exception("Failed to list checkpoints for regenerate thread %s", thread_id)
        raise HTTPException(status_code=500, detail="Failed to inspect checkpoint history") from exc

    previous_checkpoint, target_found = find_checkpoint_before_message_chronologically(raw_checkpoints, human_message_id, history_versions=await resolve_history_versions(accessor, raw_checkpoints, cache=version_cache))
    if target_found:
        if previous_checkpoint is None:
            raise HTTPException(
                status_code=409,
                detail=_MISSING_REGENERATE_BASE_DETAIL,
            )
        return previous_checkpoint

    if len(checkpoints) >= REGENERATE_HISTORY_SCAN_LIMIT:
        logger.warning(
            "Could not locate target user message %s in recent checkpoint history for thread %s (limit=%s)",
            human_message_id,
            thread_id,
            REGENERATE_HISTORY_SCAN_LIMIT,
        )
    raise HTTPException(
        status_code=409,
        detail=(f"Could not locate target user message in recent checkpoint history (limit={REGENERATE_HISTORY_SCAN_LIMIT})"),
    )


def _run_status_value(record: Any) -> str | None:
    status = getattr(record, "status", None)
    if isinstance(status, RunStatus):
        return status.value
    return str(status) if status is not None else None


async def _require_successful_source_run(thread_id: str, run_id: str, request: Request) -> RunRecord:
    run_mgr = get_run_manager(request)
    user_id = await _run_scope_user_id(request, thread_id)
    record = await run_mgr.get(run_id, user_id=user_id)
    if record is None:
        # 运行事件日记是上面的权威检索。 这回退
        # 只覆盖最近轮回的内存/ 仓库水分缺口。
        records = await run_mgr.list_by_thread(thread_id, user_id=user_id, limit=20)
        record = next((candidate for candidate in records if getattr(candidate, "run_id", None) == run_id), None)
    if record is None:
        raise HTTPException(status_code=409, detail="Could not find source run for assistant message")
    record_thread_id = getattr(record, "thread_id", None)
    if isinstance(record_thread_id, str) and record_thread_id and record_thread_id != thread_id:
        raise HTTPException(status_code=409, detail="Could not find source run for assistant message")
    if _run_status_value(record) != RunStatus.success.value:
        raise HTTPException(status_code=409, detail="Only successful assistant runs can be edited and rerun")
    return record


async def _find_interrupted_target_run_id(
    thread_id: str,
    source_human: Any,
    request: Request,
) -> str | None:
    source_run_id = _message_additional_kwargs(source_human).get("run_id")
    if not isinstance(source_run_id, str) or not source_run_id:
        return None

    run_mgr = get_run_manager(request)
    user_id = await _run_scope_user_id(request, thread_id)
    record = await run_mgr.get(source_run_id, user_id=user_id)
    if record is None:
        records = await run_mgr.list_by_thread(thread_id, user_id=user_id, limit=20)
        record = next(
            (candidate for candidate in records if getattr(candidate, "run_id", None) == source_run_id),
            None,
        )
    if record is None:
        return None
    if getattr(record, "thread_id", None) != thread_id:
        return None
    if _run_status_value(record) != RunStatus.interrupted.value:
        return None
    return source_run_id


async def _prepare_regenerate_payload(thread_id: str, message_id: str, request: Request) -> RegeneratePrepareResponse:
    accessor, latest_config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id)
    try:
        latest_checkpoint = await accessor.aget(latest_config)
    except Exception as exc:
        logger.exception("Failed to read latest checkpoint for regenerate thread %s", thread_id)
        raise HTTPException(status_code=500, detail="Failed to read latest checkpoint") from exc
    latest_checkpoint_id = _checkpoint_configurable(latest_checkpoint).get("checkpoint_id")
    if not latest_checkpoint_id:
        raise HTTPException(status_code=404, detail=f"Thread {thread_id} has no checkpoint")

    messages = _checkpoint_messages(latest_checkpoint)
    target_index = next((i for i, message in enumerate(messages) if _message_id(message) == message_id), None)
    if target_index is None:
        # 在 LLM 呼叫中中断的响应可以在直播流中被
        # 看到，而从未达到检查点。 最新用户信息上由服务
        # 器标注的运行 ID 是该部分转弯的持久链接。
        previous_human = next(
            (message for message in reversed(messages) if _is_regenerate_human_message(message)),
            None,
        )
        target_run_id = await _find_interrupted_target_run_id(thread_id, previous_human, request) if previous_human is not None else None
        if target_run_id is None:
            raise HTTPException(status_code=404, detail=f"Message {message_id} not found")
    else:
        target_message = messages[target_index]
        if not _is_visible_ai_message(target_message):
            raise HTTPException(status_code=409, detail="Only visible assistant messages can be regenerated")

        latest_visible_ai = next((message for message in reversed(messages) if _is_visible_ai_message(message)), None)
        if _message_id(latest_visible_ai) != message_id:
            raise HTTPException(status_code=409, detail="Only the latest assistant message can be regenerated")

        previous_human = next((message for message in reversed(messages[:target_index]) if _is_regenerate_human_message(message)), None)
        target_run_id = (
            await _find_target_run_id(
                thread_id,
                message_id,
                target_message,
                previous_human,
                request,
            )
            if previous_human is not None
            else None
        )
    if previous_human is None:
        raise HTTPException(status_code=409, detail="Could not find the user message for this assistant response")
    if target_run_id is None:
        raise HTTPException(status_code=409, detail="Could not find source run for assistant message")
    previous_human_id = _message_id(previous_human)
    if not previous_human_id:
        raise HTTPException(status_code=409, detail="The source user message is missing an id")

    base_checkpoint_tuple = await _find_base_checkpoint_before_human(
        thread_id,
        previous_human_id,
        request,
        head_checkpoint=latest_checkpoint,
    )
    checkpoint = _checkpoint_response(base_checkpoint_tuple)
    metadata = {
        "regenerate_from_message_id": message_id,
        "regenerate_from_run_id": target_run_id,
        "regenerate_checkpoint_id": checkpoint["checkpoint_id"],
    }
    regenerate_input: dict[str, Any] = {"messages": [_clean_human_message_for_regenerate(previous_human)]}
    latest_values = latest_checkpoint.values if isinstance(latest_checkpoint.values, dict) else {}
    latest_title = latest_values.get("title")
    if isinstance(latest_title, str) and latest_title:
        # 转基因从目标人转弯前的检查点恢复。
        # 即检查点可以提前手动重命名，因此重放当
        # 前标题作为图输入，而不是放出检查点回滚
        # 来恢复更古老的自动生成标题#4457.
        regenerate_input["title"] = latest_title
    return RegeneratePrepareResponse(
        input=regenerate_input,
        checkpoint=checkpoint,
        metadata=metadata,
        target_run_id=target_run_id,
    )


async def _prepare_edit_regenerate_payload(
    thread_id: str,
    human_message_id: str,
    replacement_text: str,
    request: Request,
) -> EditRegeneratePrepareResponse:
    normalized_text = replacement_text.strip()
    if not normalized_text:
        raise HTTPException(status_code=409, detail="Edited message cannot be empty")

    accessor, latest_config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id)
    try:
        latest_checkpoint = await accessor.aget(latest_config)
    except Exception as exc:
        logger.exception("Failed to read latest checkpoint for edit replay thread %s", thread_id)
        raise HTTPException(status_code=500, detail="Failed to read latest checkpoint") from exc
    latest_checkpoint_id = _checkpoint_configurable(latest_checkpoint).get("checkpoint_id")
    if not latest_checkpoint_id:
        raise HTTPException(status_code=404, detail=f"Thread {thread_id} has no checkpoint")

    messages = _checkpoint_messages(latest_checkpoint)
    if _has_active_goal(latest_checkpoint):
        raise HTTPException(status_code=409, detail="Cannot edit while a goal is active")

    _, source_human, _, source_ai, source_message_ids = _latest_editable_turn(messages, human_message_id)
    source_text = get_original_user_content_text(_message_content(source_human), _message_additional_kwargs(source_human)).strip()
    if normalized_text == source_text:
        raise HTTPException(status_code=409, detail="Edited message is unchanged")

    source_human_id = _message_id(source_human)
    source_ai_id = _message_id(source_ai)
    if not source_human_id:
        raise HTTPException(status_code=409, detail="The source user message is missing an id")
    if not source_ai_id:
        raise HTTPException(status_code=409, detail="The source assistant message is missing an id")

    base_checkpoint_tuple = await _find_base_checkpoint_before_human(
        thread_id,
        source_human_id,
        request,
        head_checkpoint=latest_checkpoint,
    )
    target_run_id = await _find_target_run_id(thread_id, source_ai_id, source_ai, source_human, request)
    source_record = await _require_successful_source_run(thread_id, target_run_id, request)
    checkpoint = _checkpoint_response(base_checkpoint_tuple)
    replacement_human_message_id = str(uuid.uuid4())
    source_metadata = getattr(source_record, "metadata", None) or {}
    existing_group_id = source_metadata.get("edit_version_group_id") if isinstance(source_metadata, dict) else None
    # 保留用于未来编辑链分组， 重复编辑相同的原始提示。 当前可
    # 见度仍然关闭 regenerate_from_run_id。
    edit_version_group_id = existing_group_id if isinstance(existing_group_id, str) and existing_group_id else source_human_id
    metadata = {
        "replay_kind": "edit",
        "regenerate_from_message_id": source_ai_id,
        "regenerate_from_run_id": target_run_id,
        "regenerate_checkpoint_id": checkpoint["checkpoint_id"],
        "edit_from_message_id": source_human_id,
        "edit_message_id": replacement_human_message_id,
        "edit_version_group_id": edit_version_group_id,
    }
    edit_input: dict[str, Any] = {
        "messages": [
            _clean_human_message_for_edit(
                source_human,
                replacement_id=replacement_human_message_id,
                replacement_text=normalized_text,
            )
        ]
    }
    base_values = base_checkpoint_tuple.values if isinstance(getattr(base_checkpoint_tuple, "values", None), dict) else {}
    latest_values = latest_checkpoint.values if isinstance(latest_checkpoint.values, dict) else {}
    latest_title = latest_values.get("title")
    if _has_title(base_values) and isinstance(latest_title, str) and latest_title:
        # 重播基础可以先于手动重取名，所以重放
        # 当前标题而不是让检查点回滚恢复旧标题#
        # 4457,同样的回滚再生已经对着卫士
        # 了。 无标题基础被故意留下:属于会话标
        # 题中件尚未命名，并给当前标题定了名。
        # 将保留此编辑替换的提示所产生的名称。
        edit_input["title"] = latest_title
    return EditRegeneratePrepareResponse(
        input=edit_input,
        checkpoint=checkpoint,
        metadata=metadata,
        target_run_id=target_run_id,
        replacement_human_message_id=replacement_human_message_id,
        source_message_ids=source_message_ids,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/{thread_id}/runs/regenerate/prepare", response_model=RegeneratePrepareResponse)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def prepare_regenerate_run(
    thread_id: ThreadId,
    body: RegeneratePrepareRequest,
    request: Request,
) -> RegeneratePrepareResponse:
    """Prepare input and checkpoint for regenerating the latest assistant turn."""
    return await _prepare_regenerate_payload(thread_id, body.message_id, request)


@router.post("/{thread_id}/runs/edit-regenerate/prepare", response_model=EditRegeneratePrepareResponse)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def prepare_edit_regenerate_run(
    thread_id: ThreadId,
    body: EditRegeneratePrepareRequest,
    request: Request,
) -> EditRegeneratePrepareResponse:
    """Prepare input and checkpoint for editing then rerunning the latest user turn."""
    return await _prepare_edit_regenerate_payload(thread_id, body.human_message_id, body.replacement_text, request)


@router.post("/{thread_id}/runs", response_model=RunResponse)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def create_run(
    thread_id: ThreadId,
    body: RunCreateRequest,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
) -> RunResponse:
    """Create a background run (returns immediately)."""
    record = await start_run(
        body,
        thread_id,
        request,
        idempotency_key=_scope_http_run_idempotency_key(request, thread_id, idempotency_key),
    )
    return _record_to_response(record)


@router.post("/{thread_id}/runs/stream")
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def stream_run(
    thread_id: ThreadId,
    body: RunCreateRequest,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
) -> StreamingResponse:
    """Create a run and stream events via SSE.

    The response includes a ``Content-Location`` header with the run's
    resource URL, matching the LangGraph Platform protocol.  The
    ``useStream`` React hook uses this to extract run metadata.
    """
    bridge = get_stream_bridge(request)
    run_mgr = get_run_manager(request)
    record = await start_run(
        body,
        thread_id,
        request,
        idempotency_key=_scope_http_run_idempotency_key(request, thread_id, idempotency_key),
    )

    # 相同的形状加入已拒绝 : 进程本地桥上一个再利用的只存储
    # 的控件没有所有者流。 订阅将创建空日志并永远等待。 终端
    # 再利用仍然通过。 sse_consumer 与
    # emit_gap_on_missing_stream 因此缺少了流
    # 出缺口而不是空端。第一次创建时会保留默认值 `end`.
    if record.store_only and not bridge.supports_cross_process and record.status in (RunStatus.pending, RunStatus.running):
        raise HTTPException(
            status_code=409,
            detail=f"Run {record.run_id} is not active on this worker and cannot be streamed",
        )

    return StreamingResponse(
        sse_consumer(
            bridge,
            record,
            request,
            run_mgr,
            emit_gap_on_missing_stream=record.idempotency_reused,
        ),
        media_type="text/event-stream",
        # LangGraph 平台包括运行元数据内容-定位。
        # 电话 SDK 使用贪婪的regex从这条路径中取出
        # 运行的ID,因此它必须指向犬跑资源而无需额外的后缀。
        headers=sse_response_headers(content_location=f"/api/threads/{thread_id}/runs/{record.run_id}"),
    )


@router.post("/{thread_id}/runs/wait", response_model=dict)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def wait_run(
    thread_id: ThreadId,
    body: RunCreateRequest,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
) -> dict:
    """Create a run and block until it completes, returning the final state.

    A reused in-flight run that this worker cannot observe returns the durable
    status without blocking. A reused completed run also returns durable
    status: the latest thread checkpoint may belong to a later run.
    """
    bridge = get_stream_bridge(request)
    run_mgr = get_run_manager(request)
    record = await start_run(
        body,
        thread_id,
        request,
        idempotency_key=_scope_http_run_idempotency_key(request, thread_id, idempotency_key),
    )
    # 等待前抓取: create_or_reject 变换了共享缓存记录的旗 idempotency_reused, 所以重叠的重试不得改变这个请求的检查点-vs-状态决定。
    reused = bool(getattr(record, "idempotency_reused", False))

    # 重新使用/水分记录没有本地任务。 当这名后台任务能够观察时， 等待桥上。 否则， 返回永久状态， 而不是将偶然存在的检查点进行序列化。
    if getattr(record, "store_only", False) and not getattr(bridge, "supports_cross_process", False):
        record = await _refresh_store_backed_run(run_mgr, record)
        return serialize_wait_run_status(record)

    if record.task is not None or getattr(record, "store_only", False):
        completed = await wait_for_run_completion(bridge, record, request, run_mgr)
    else:
        completed = True

    if completed:
        record = await _refresh_store_backed_run(run_mgr, record)
        if record.status == RunStatus.error:
            # 第一次检查点之前的失败留下了更早的答案会话头
            # 部。返回这次运行的错误，永远不要回到旧状态。
            return serialize_wait_run_status(record)

    # 幂等再利用不拘一跑特有检查点id. 最新会
    # 话头可能为后跑，所以不要声称这是跑的结果。
    if completed and not reused:
        try:
            accessor, config = await abuild_checkpoint_state_accessor(
                request,
                thread_id=thread_id,
                assistant_id=body.assistant_id,
            )
            snapshot = await accessor.aget(config)
            snapshot_config = snapshot.config or {}
            if snapshot_config.get("configurable", {}).get("checkpoint_id"):
                return serialize_channel_values_for_api(snapshot.values)
        except Exception:
            logger.exception("Failed to fetch final state for run %s", record.run_id)

    return serialize_wait_run_status(record)


def _parse_run_page_created_at(value: str) -> str:
    try:
        normalized = normalize_run_created_at_iso(value)
        datetime.fromisoformat(normalized)
    except ValueError:
        raise HTTPException(status_code=422, detail="before_created_at must be an ISO-8601 timestamp") from None
    return normalized


async def _thread_ownership_established(request: Request, thread_id: str) -> bool:
    """Whether an existing meta row with a concrete owner covers ``thread_id``.

    Missing rows (legacy compatibility) and NULL-owner rows (shared/pre-auth
    data) do **not** establish ownership, even though ``owner_check=True``
    still authorizes access to them.
    """
    thread_store = getattr(request.app.state, "thread_store", None)
    if thread_store is None:
        return False
    meta = await thread_store.get(thread_id, user_id=None)
    meta_owner = meta.get("user_id") if isinstance(meta, dict) else getattr(meta, "user_id", None)
    return meta is not None and bool(meta_owner)


async def _run_scope_user_id(request: Request, thread_id: str) -> str | None:
    """Resolve the data-filter id for run and message reads, not for authorization.

    Thread visibility on these endpoints is already authorized by
    ``@require_permission(..., owner_check=True)``. Trusted internal callers
    are authorized as a synthetic internal user instead — ``id="default"``
    without an owner header, or the ``make_safe_user_id``-normalized owner
    otherwise — while ``start_run`` stamps run rows and run-event rows with
    the raw trusted-owner value. Filtering by the authorization identity
    therefore never matches the persisted rows (#5437).

    Owner isolation (#5448 review P1): ``owner_check=True`` also authorizes
    threads whose meta row is missing (legacy compatibility) or NULL-owner
    (shared/pre-auth data). On those, an unfiltered read would expose other
    users' persisted runs to the acting owner's internal caller, so the
    per-user filter is only dropped when the thread's meta row exists with an
    established owner; otherwise the raw trusted owner — the exact value
    ``start_run`` stamps — is retained as the filter. Browser/API sessions
    always keep the per-user filter. The thread token-usage aggregate is
    scoped the same way.

    Feedback note: an explicit ``None`` also skips the ``user_id`` WHERE in
    ``FeedbackRepository``, so on shared/NULL-owner threads several users'
    feedback rows collapse per run — ``FeedbackRepository.list_by_thread_grouped``
    / ``list_by_run_ids`` order deterministically (latest wins, ``feedback_id``
    breaks ties) to keep that well-defined.
    """
    # 集中单位测试使用的无状态申请对台。
    state = getattr(request, "state", None)
    user = getattr(state, "user", None)
    if getattr(user, "system_role", None) != INTERNAL_SYSTEM_ROLE:
        return await get_current_user(request)
    if await _thread_ownership_established(request, thread_id):
        return None
    # 缺少或 NULL - 拥有者元行:所有权从未建立，
    # 因此隔离边界是代理拥有者的活口印章(确切值
    # start_run 写作)——或者，没有拥有者头目，
    # 合成"默认"身份，这只匹配了遗留的默认被标记行。
    owner = get_trusted_internal_owner_user_id(request)
    if owner is not None:
        return owner
    return await get_current_user(request)


async def _require_run_visible_to_scope(run_id: str, thread_id: str, request: Request) -> None:
    """Gate run-scoped sub-resource reads and writes (events, messages, join,
    stream, cancel, artifact archive).

    These routes query or mutate by ``(thread_id, run_id)``; events and
    messages add only the ``_run_scope_user_id`` data filter, which matches
    row stamps rather than gating the run itself. For trusted internal
    callers on threads without established ownership, a missing gate let an
    internal caller acting for owner A read or cancel owner B's run by id
    (#5448 review P1 follow-up).
    The run's own stamp must therefore match the acting owner's raw value (or
    the legacy ``"default"`` stamp); every other caller and every
    established-ownership thread keeps its existing semantics.
    """
    state = getattr(request, "state", None)
    user = getattr(state, "user", None)
    if getattr(user, "system_role", None) != INTERNAL_SYSTEM_ROLE:
        from app.gateway.organization.result_scope import authorize_history

        if request.method == "GET":
            await authorize_history(thread_id, getattr(user, "id", None), run_id=run_id)
        return
    if await _thread_ownership_established(request, thread_id):
        return
    scope = get_trusted_internal_owner_user_id(request) or "default"
    record = await get_run_manager(request).get(run_id)
    if record is None:
        return
    record_owner = getattr(record, "user_id", None) or "default"
    if record.thread_id != thread_id or record_owner != scope:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")


@router.get("/{thread_id}/runs", response_model=list[RunResponse])
@require_permission("runs", "read", owner_check=True)
async def list_runs(thread_id: ThreadId, request: Request) -> list[RunResponse]:
    """List the newest runs for a thread (default 100, as a bare array)."""
    run_mgr = get_run_manager(request)
    user_id = await _run_scope_user_id(request, thread_id)
    records = await run_mgr.list_by_thread(thread_id, user_id=user_id)
    return [_record_to_response(r) for r in records]


@router.get("/{thread_id}/runs/page", response_model=ThreadRunsPageResponse)
@require_permission("runs", "read", owner_check=True)
async def list_runs_page(
    thread_id: ThreadId,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    before_created_at: str | None = Query(default=None),
    before_run_id: str | None = Query(default=None, min_length=1),
) -> ThreadRunsPageResponse:
    """Return a newest-first keyset page of runs for a thread.

    Response: { data: [...], has_more: bool, next_before_created_at, next_before_run_id }
    Pass both cursor fields from the previous page's last row to continue.
    """
    if (before_created_at is None) != (before_run_id is None):
        raise HTTPException(
            status_code=422,
            detail="before_created_at and before_run_id must be provided together",
        )
    if before_created_at is not None:
        before_created_at = _parse_run_page_created_at(before_created_at)

    run_mgr = get_run_manager(request)
    user_id = await _run_scope_user_id(request, thread_id)
    records = await run_mgr.list_by_thread(
        thread_id,
        user_id=user_id,
        limit=limit + 1,
        before_created_at=before_created_at,
        before_run_id=before_run_id,
    )
    has_more = len(records) > limit
    page = records[:limit]
    last = page[-1] if page and has_more else None
    return ThreadRunsPageResponse(
        data=[_record_to_response(record) for record in page],
        has_more=has_more,
        next_before_created_at=format_run_cursor_created_at(last.created_at) if last else None,
        next_before_run_id=last.run_id if last else None,
    )


@router.get("/{thread_id}/runs/{run_id}", response_model=RunResponse)
@require_permission("runs", "read", owner_check=True)
async def get_run(thread_id: ThreadId, run_id: str, request: Request) -> RunResponse:
    """Get details of a specific run."""
    run_mgr = get_run_manager(request)
    user_id = await _run_scope_user_id(request, thread_id)
    record = await run_mgr.get(run_id, user_id=user_id)
    if record is None or record.thread_id != thread_id:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return _record_to_response(record)


@router.post("/{thread_id}/runs/{run_id}/cancel")
@require_permission("runs", "cancel", owner_check=True, require_existing=True)
async def cancel_run(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    wait: bool = Query(default=False, description="Block until run completes after cancel"),
    action: Literal["interrupt", "rollback"] = Query(default="interrupt", description="Cancel action"),
) -> Response:
    """Cancel a running or pending run.

    - action=interrupt: Stop execution, keep current checkpoint (can be resumed)
    - action=rollback: Stop execution, revert to pre-run checkpoint state
    - wait=true: Block until the run fully stops, return 204
    - wait=false: Return immediately with 202

    In multi-worker deployments, a cancel landing on a non-owning worker
    durably notifies the owner when its lease is live, or takes over and
    terminalizes the run when that lease has expired.
    """
    await _require_run_visible_to_scope(run_id, thread_id, request)
    run_mgr = get_run_manager(request)
    record = await run_mgr.get(run_id)
    if record is None or record.thread_id != thread_id:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    outcome = await run_mgr.cancel(run_id, action=action)

    # 正常取消路径，本地取消运行、通知当前持有者，或接管已异常退出的后台任务。
    if outcome in (
        CancelOutcome.cancelled,
        CancelOutcome.requested,
        CancelOutcome.taken_over,
    ):
        # 缺少登录上下文时只跳过行为记录，继续等待取消结果并传递原始错误。
        state = getattr(request, "state", None)
        actor = getattr(getattr(state, "user", None), "id", None)
        if actor:
            from app.gateway.dispatching.behavior import signal

            await signal(str(actor), run_id, "cancel")
        if wait and record.task is not None:
            try:
                await record.task
            except asyncio.CancelledError:
                pass
            return Response(status_code=204)
        if wait and outcome == CancelOutcome.requested:
            bridge = get_stream_bridge(request)
            if record.store_only and bridge.supports_cross_process:
                completed = await wait_for_run_completion(
                    bridge,
                    record,
                    request,
                    run_mgr,
                )
                if completed:
                    return Response(status_code=204)
        return Response(status_code=202)

    if outcome == CancelOutcome.lease_valid_elsewhere:
        await _raise_lease_valid_elsewhere(run_id, run_mgr, record)

    # not_cancellable, not_active_locally, 不详。
    raise HTTPException(status_code=409, detail=_cancel_conflict_detail(run_id, record))


@router.get("/{thread_id}/runs/{run_id}/join")
@require_permission("runs", "read", owner_check=True)
async def join_run(thread_id: ThreadId, run_id: str, request: Request) -> StreamingResponse:
    """Join an existing run's SSE stream."""
    await _require_run_visible_to_scope(run_id, thread_id, request)
    run_mgr = get_run_manager(request)
    record = await run_mgr.get(run_id)
    if record is None or record.thread_id != thread_id:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    bridge = get_stream_bridge(request)
    if record.store_only and not bridge.supports_cross_process:
        raise HTTPException(status_code=409, detail=f"Run {run_id} is not active on this worker and cannot be streamed")

    return StreamingResponse(
        # join是只读观察:由于一个观察者关闭了他
        # 们的连接，所以创作者的取消接通政策不能开火。
        sse_consumer(bridge, record, request, run_mgr, apply_on_disconnect=False),
        media_type="text/event-stream",
        headers=sse_response_headers(),
    )


def _reject_get_stream_action(
    action: Literal["interrupt", "rollback"] | None = Query(default=None, include_in_schema=False),
) -> None:
    """Keep the GET join read-only before thread ownership or run lookup."""
    if action is not None:
        # SameSite =Lax仍然发送会话
        # cookie进行跨站点顶级安全导航。 拒绝在端
        # 点包件完成所有者查询会话前进行状态变化动作。
        raise HTTPException(
            status_code=405,
            detail="`action` is only supported on POST requests",
            headers={"Allow": "POST"},
        )


async def _stream_existing_run(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    *,
    action: Literal["interrupt", "rollback"] | None,
    wait: int,
) -> Response:
    """Join an existing run's SSE stream, optionally cancelling it first.

    When ``action=interrupt`` or ``action=rollback`` is present the run is
    cancelled first; the response then streams any remaining buffered events
    so the client observes a clean shutdown.
    """
    require_cancel_permission_when_action(request, action)

    await _require_run_visible_to_scope(run_id, thread_id, request)
    run_mgr = get_run_manager(request)
    record = await run_mgr.get(run_id)
    if record is None or record.thread_id != thread_id:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    bridge = get_stream_bridge(request)
    if record.store_only and action is None and not bridge.supports_cross_process:
        raise HTTPException(status_code=409, detail=f"Run {run_id} is not active on this worker and cannot be streamed")

    # 如果请求动作( 停止按钮/ 中断流量) 取消
    if action is not None:
        outcome = await run_mgr.cancel(run_id, action=action)
        if outcome == CancelOutcome.taken_over:
            # 该运行归属其他后台进程且存储状态已标记为 error，本地无事件流可消费，立即返回避免客户端在 SSE 订阅上永久挂起。
            return Response(status_code=202)
        if outcome not in (CancelOutcome.cancelled, CancelOutcome.requested):
            if outcome == CancelOutcome.lease_valid_elsewhere:
                await _raise_lease_valid_elsewhere(run_id, run_mgr, record)
            raise HTTPException(status_code=409, detail=_cancel_conflict_detail(run_id, record))
        if outcome == CancelOutcome.requested and record.store_only and not bridge.supports_cross_process:
            # 请求是可持久地，但这座桥无法观察主人
            # 的溪流。 Returning 202
            # 比永远挂在进程-本地订阅上更安全。
            return Response(status_code=202)
        if wait and record.task is not None:
            try:
                await record.task
            except (asyncio.CancelledError, Exception):
                pass
            return Response(status_code=204)
        if wait and outcome == CancelOutcome.requested:
            completed = await wait_for_run_completion(
                bridge,
                record,
                request,
                run_mgr,
            )
            return Response(status_code=204 if completed else 202)

    return StreamingResponse(
        # 这个处理器的两种方法都是结合表面: a POST,上
        # 面明确载有一个动作取消(已经由
        # require_cancel_permission_when_action
        # 入门),一个无动作的结合是只读观察——创作者
        # 取消接通的政策不能因为结合者关闭了他们的连接而开火。
        sse_consumer(bridge, record, request, run_mgr, apply_on_disconnect=False),
        media_type="text/event-stream",
        headers=sse_response_headers(),
    )


# 注册 POST 之前的 GET,以保留历史路线优先和允许标
# 题，而单独的签名则保持了取消参数与 GET 计划相去甚远。
# 共享路线名称保持生成 operationIds 的稳定。
@router.post("/{thread_id}/runs/{run_id}/stream", response_model=None, name="stream_existing_run")
@require_permission("runs", "read", owner_check=True)
async def stream_existing_run(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    action: Literal["interrupt", "rollback"] | None = Query(default=None, description="Cancel action"),
    wait: int = Query(default=0, description="Block until cancelled (1) or return immediately (0)"),
) -> Response:
    """Join an existing run's SSE stream, optionally cancelling it first."""
    return await _stream_existing_run(thread_id, run_id, request, action=action, wait=wait)


@router.get(
    "/{thread_id}/runs/{run_id}/stream",
    response_model=None,
    dependencies=[Depends(_reject_get_stream_action)],
    name="stream_existing_run",
)
@require_permission("runs", "read", owner_check=True)
async def join_existing_run_stream(thread_id: ThreadId, run_id: str, request: Request) -> Response:
    """Join an existing run's observation-only SSE stream."""
    return await _stream_existing_run(thread_id, run_id, request, action=None, wait=0)


# ---------------------------------------------------------------------------
# 信件/ 事件/ 托肯用法终点
# ---------------------------------------------------------------------------


async def _answer_statistics(event_store, thread_id, row, user_id, source_ids):
    """只复核同次运行中选中回答之前可见的工具证据。"""
    from sinopharm.tools.hr_verification import evidence_bundle

    events = await event_store.list_messages_by_run(thread_id, row["run_id"], limit=65, before_seq=row["seq"], user_id=user_id)
    if len(events) > 64:
        return None
    selected = None
    batches = []
    for event in reversed(events):
        message = event.get("content")
        caller = str((event.get("metadata") or {}).get("caller", ""))
        if caller.startswith(("middleware:", "subagent:")) or _is_hidden_or_control_message(message):
            continue
        if _is_visible_human_message(message) or _is_terminal_assistant_text_message(message):
            break
        if event.get("event_type") != "llm.tool.result" or _message_type(message) != "tool" or _message_name(message) != "query_hr_database":
            continue
        text = _message_content(message)
        if not isinstance(text, str) or len(text) > 500_000:
            return None
        try:
            result = json.loads(text)
        except (ValueError, RecursionError):
            return None
        status = message.get("status") if isinstance(message, dict) else getattr(message, "status", None)
        if not isinstance(result, dict) or "error" in result or status == "error":
            return None
        evidence = result.get("evidence")
        if "summary" not in result and not evidence:
            if result.get("metadata_only"):
                continue
            return None
        if not isinstance(result.get("source"), dict) or result["source"].get("id") not in source_ids:
            return None
        if isinstance(evidence, dict) and evidence.get("lines"):
            batches.append(result)
            continue
        if selected is not None and selected != result:
            return None
        selected = result
    return evidence_bundle(list(reversed(batches))) if batches else selected


@router.get("/{thread_id}/report")
@require_permission("runs", "read", owner_check=True)
async def export_answer_report(thread_id: ThreadId, request: Request, message_id: Annotated[str, Query(min_length=1, max_length=512)], format: ReportFormat) -> Response:
    """只从已授权会话读取指定的最终答复，不接受客户端传入正文、账号或文件路径。"""
    from app.gateway.report_export import MEDIA_TYPES, answer_disposition
    from app.gateway.services import _load_scope_agent_config
    from sinopharm.tools.hr_routing import visible_text

    user_id = await _run_scope_user_id(request, thread_id)
    manager = get_run_manager(request)
    hidden = await _default_history_hidden_run_ids(manager, thread_id, user_id=user_id)
    # 沿用历史分页的账号、编辑和重新生成可见性。命中目标后立即停止。
    matches, _ = await _scan_visible_thread_messages(
        thread_id,
        limit=1,
        before_seq=None,
        after_seq=None,
        event_store=get_run_event_store(request),
        user_id=user_id,
        hidden_run_ids=hidden,
        include_middleware=False,
        include_extra=False,
        batch_size=THREAD_MESSAGE_PAGE_SCAN_BATCH,
        message_filter=lambda row: _event_message_id(row) == message_id and _is_terminal_assistant_text_message(row["content"]),
    )
    if not matches:
        raise HTTPException(status_code=404, detail="未找到可导出的回答")
    row = matches[0]
    run_id = row["run_id"]
    await _require_run_visible_to_scope(run_id, thread_id, request)
    record = await manager.get(run_id, user_id=user_id)
    if not record or record.thread_id != thread_id or (user_id and record.user_id and record.user_id != user_id):
        raise HTTPException(status_code=404, detail="未找到该回答对应的会话")
    if record.status != RunStatus.success:
        if record.status in (RunStatus.pending, RunStatus.running):
            raise HTTPException(409, "回答尚未完成，请等待完成后重试。", headers={"X-Report-Error": "pending"})
        raise HTTPException(409, "回答未能完成，请重新查询。")
    # 分享的智能体需要按使用者身份重新解析，撤销分配或关闭格式后，旧链接也应失效。
    agent = await _load_scope_agent_config(assistant_id=record.assistant_id, user_id=user_id or record.user_id)
    from app.gateway.organization.result_scope import authorize_history

    await authorize_history(thread_id, user_id or record.user_id, run_id=run_id, required=bool((user_id or record.user_id) and agent and agent.database_source_ids))
    if agent and agent.database_source_ids and format not in agent.database_capabilities.export_formats:
        raise HTTPException(status_code=403, detail="智能体未开放此格式")
    metadata = _message_additional_kwargs(row["content"])
    if metadata.get("personal_profile") or metadata.get("delivery_blocked") or metadata.get("export_allowed") is False:
        raise HTTPException(403, "当前指标未获得导出权限")
    # 回执中更窄的授权同样生效，旧版无格式字段时仍须通过当前权限和快照校验。
    if "export_formats" in metadata and (not isinstance(metadata["export_formats"], list) or format not in metadata["export_formats"]):
        raise HTTPException(403, "该回答未开放此格式")
    content = visible_text(_message_content(row["content"]))
    if not content or _message_additional_kwargs(row["content"]).get("report_download"):
        raise HTTPException(status_code=422, detail="此回答没有可导出正文")
    from_studio = metadata.get("studio_evidence") is True
    charts = metadata.get("studio_charts", []) if from_studio else []
    if from_studio:
        await authorize_history(thread_id, user_id or record.user_id, run_id=run_id, required=True, export=True, report_text=content, report_format=format, report_charts=charts, log_export=False)
    stats = None
    # 统计回答须核验原始来源、可见证据及正文。
    if metadata.get("statistics_ref") or metadata.get("has_profile"):
        from app.gateway.applications.metric_read import source_ids_for_export
        from sinopharm.tools.hr_verification import statistics_ref, verified_body

        if not agent or not agent.database_source_ids or not agent.database_capabilities.data_query:
            raise HTTPException(403, "当前智能体已关闭统计查询")
        aid = getattr(agent, "_application_id", None)
        sources = await source_ids_for_export(str(user_id), aid) if aid else set(agent.database_source_ids)
        stats = await _answer_statistics(get_run_event_store(request), thread_id, row, user_id, sources)
        if not stats or metadata.get("statistics_ref") != statistics_ref(stats, content) or not verified_body(content, stats):
            raise HTTPException(409, "无法核验原统计快照，请重新查询")
        if stats.get("evidence") and stats.get("export_allowed") is not True:
            raise HTTPException(403, "当前指标未获得导出权限")
    try:
        if from_studio:
            from app.gateway.skill_studio.delivery import render_evidence_report

            payload = await asyncio.to_thread(render_evidence_report, content, format, charts)
        else:
            from app.gateway.report_export import render_skill_report

            payload = await asyncio.to_thread(render_skill_report, content, format, stats)
    except ValueError as exc:
        raise HTTPException(422, "正文或表格超出导出限制，请缩小范围或选择其他已授权格式", headers={"X-Report-Error": "limit"}) from exc
    except Exception as exc:
        logger.warning("报告生成失败，格式=%s，异常类型=%s", format, type(exc).__name__)
        raise HTTPException(status_code=500, detail="文件生成失败，请检查字体和文件组件") from exc
    # 生成大文件期间也可能被撤权，发送字节前再次核验同一份原始业务范围。
    await authorize_history(
        thread_id, user_id or record.user_id, run_id=run_id, required=from_studio or bool((user_id or record.user_id) and agent and agent.database_source_ids), export=True, report_text=content, report_format=format, report_charts=charts
    )
    return Response(
        content=payload,
        media_type=MEDIA_TYPES[format],
        headers={
            "Content-Disposition": answer_disposition(content, metadata, stats, format),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{thread_id}/messages")
@require_permission("runs", "read", owner_check=True)
async def list_thread_messages(
    thread_id: ThreadId,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    before_seq: int | None = Query(default=None, ge=1),
    after_seq: int | None = Query(default=None, ge=1),
) -> list[dict]:
    """Return displayable messages for a thread (across all runs), with feedback attached."""
    # 一次解析数据过滤器 id (None 内部呼叫
    # 员请按会话拥有既定所有权——见
    # `_run_scope_user_id`;它能对反馈查询，隐藏
    # 运行的查询，事件存储扫描和转弯注射进行范围测算。
    user_id = await _run_scope_user_id(request, thread_id)
    run_mgr = get_run_manager(request)
    from app.gateway.organization.result_scope import authorize_history

    await authorize_history(thread_id, user_id)
    hidden_run_ids = await _default_history_hidden_run_ids(run_mgr, thread_id, user_id=user_id)
    messages, _ = await _scan_visible_thread_messages(
        thread_id,
        limit=limit,
        before_seq=before_seq,
        after_seq=after_seq,
        event_store=get_run_event_store(request),
        user_id=user_id,
        hidden_run_ids=hidden_run_ids,
        include_middleware=True,
        include_extra=False,
        batch_size=THREAD_MESSAGE_LEGACY_SCAN_BATCH,
    )

    # 查找最后 AI 条消息，每条 run_id. AI 条信息由 RunJournal 与
    # event_type " llm.ai.response " (见运行时间/ journal.py )坚持;
    # 事件存储返回该值的逐字记录， 因此匹配此值。
    last_ai_per_run: dict[str, int] = {}  # run_id - > 信件列表中的索引
    for i, msg in enumerate(messages):
        if msg.get("event_type") == "llm.ai.response":
            last_ai_per_run[msg["run_id"]] = i

    # 将反馈附加到每个运行的最后一个消息 AI 上。 只有当有
    # 一个 AI 消息被附加到—— 会话没有完成 AI 时， 才
    # 会进行查询， 否则会支付分组反馈查询， 其结果没有使用。
    feedback_map: dict[str, dict] = {}
    if last_ai_per_run:
        feedback_repo = get_feedback_repo(request)
        feedback_map = await feedback_repo.list_by_thread_grouped(thread_id, user_id=user_id)

    last_ai_indices = set(last_ai_per_run.values())
    for i, msg in enumerate(messages):
        if i in last_ai_indices:
            run_id = msg["run_id"]
            fb = feedback_map.get(run_id)
            msg["feedback"] = (
                {
                    "feedback_id": fb["feedback_id"],
                    "rating": fb["rating"],
                    "comment": fb.get("comment"),
                }
                if fb
                else None
            )
        else:
            msg["feedback"] = None

    runs = await run_mgr.list_by_thread(thread_id, user_id=user_id)
    run_durations = compute_run_durations(runs)

    if run_durations:
        stamp_turn_duration_on_last_ai(messages, run_durations)

    return messages


async def _scan_thread_message_page(
    thread_id: str,
    *,
    limit: int,
    before_seq: int | None,
    request: Request,
    user_id: str | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Select the newest ``limit + 1`` page-eligible rows before a cursor."""
    return await read_visible_message_page(
        event_store=get_run_event_store(request),
        run_manager=get_run_manager(request),
        thread_id=thread_id,
        limit=limit,
        before_seq=before_seq,
        user_id=user_id,
        batch_size=THREAD_MESSAGE_PAGE_SCAN_BATCH,
    )


async def _enrich_thread_message_page(
    thread_id: str,
    rows: list[dict[str, Any]],
    *,
    request: Request,
    user_id: str | None,
) -> list[dict[str, Any]]:
    """Attach run-scoped duration and feedback without mutating store rows."""
    data = deepcopy(rows)
    if not data:
        return data

    run_ids = {row["run_id"] for row in data if isinstance(row.get("run_id"), str)}
    run_mgr = get_run_manager(request)
    records = await run_mgr.get_many_by_thread(thread_id, run_ids, user_id=user_id)
    run_durations = compute_run_durations(records.values())

    event_store = get_run_event_store(request)
    last_ai_seq_by_run = await event_store.get_last_visible_ai_seq_by_run(thread_id, run_ids, user_id=user_id)
    feedback_map: dict[str, dict] = {}
    feedback_run_ids = {run_id for row in data if isinstance((run_id := row.get("run_id")), str) and row.get("seq") == last_ai_seq_by_run.get(run_id)}
    if feedback_run_ids:
        feedback_repo = get_feedback_repo(request)
        feedback_map = await feedback_repo.list_by_run_ids(thread_id, feedback_run_ids, user_id=user_id)

    for row in data:
        run_id = row.get("run_id")
        row["feedback"] = None
        if row.get("seq") == last_ai_seq_by_run.get(run_id):
            feedback = feedback_map.get(run_id)
            if feedback:
                row["feedback"] = {
                    "feedback_id": feedback["feedback_id"],
                    "rating": feedback["rating"],
                    "comment": feedback.get("comment"),
                }

    # ``turn_duration`` 是跑道的墙上行走时间，不是模型思维时
    # 间——在跑道上盖上可以看见的 LAST AI 消息，只好让 UI 在每道
    # 中间 AI 重复多步转弯#4152的同名消息。 ) 后传
    # ``GET /messages`` 和 ``/history`` 的终点已经使用
    # ``stamp_turn_duration_on_last_ai``;页。
    # 端点是内嵌等同回路，但每行 AI 都盖上印
    # 章,#4163固定在其他路径上并错失在此。
    stamp_turn_duration_on_last_ai(data, run_durations)
    return data


@router.get("/{thread_id}/messages/page", response_model=ThreadMessagesPageResponse)
@require_permission("runs", "read", owner_check=True)
async def list_thread_messages_page(
    thread_id: ThreadId,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    before_seq: int | None = Query(default=None, ge=1),
) -> ThreadMessagesPageResponse:
    """Return a backward page ordered by the thread-global event sequence."""
    if "after_seq" in request.query_params:
        raise HTTPException(status_code=422, detail="after_seq is not supported by this backward-only endpoint")

    user_id = await _run_scope_user_id(request, thread_id)
    from app.gateway.organization.result_scope import authorize_history

    await authorize_history(thread_id, user_id)
    rows, has_more = await _scan_thread_message_page(
        thread_id,
        limit=limit,
        before_seq=before_seq,
        request=request,
        user_id=user_id,
    )
    data = await _enrich_thread_message_page(thread_id, rows, request=request, user_id=user_id)
    return ThreadMessagesPageResponse(
        data=data,
        has_more=has_more,
        next_before_seq=data[0]["seq"] if has_more else None,
    )


@router.get("/{thread_id}/runs/{run_id}/messages")
@require_permission("runs", "read", owner_check=True)
async def list_run_messages(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    limit: int = Query(default=50, le=200, ge=1),
    before_seq: int | None = Query(default=None, ge=1),
    after_seq: int | None = Query(default=None, ge=1),
) -> dict:
    """Return paginated messages for a specific run.

    Response: { data: [...], has_more: bool }
    """
    await _require_run_visible_to_scope(run_id, thread_id, request)
    user_id = await _run_scope_user_id(request, thread_id)
    event_store = get_run_event_store(request)
    rows = await event_store.list_messages_by_run(
        thread_id,
        run_id,
        limit=limit + 1,
        before_seq=before_seq,
        after_seq=after_seq,
        user_id=user_id,
    )
    data, has_more = trim_run_message_page(rows, limit=limit, after_seq=after_seq)

    if data:
        run_mgr = get_run_manager(request)
        record = await run_mgr.get(run_id)
        if record:
            durations = compute_run_durations([record])
            if durations:
                stamp_turn_duration_on_last_ai(data, durations)

    return {"data": data, "has_more": has_more}


def _archive_response_chunks(result: ArtifactArchiveResult):
    try:
        while chunk := result.file.read(1024 * 1024):
            yield chunk
    finally:
        result.file.close()


async def _build_archive_without_abandoning_worker(
    outputs_dir,
    user_data_dir,
    presented_paths: list[str],
    *,
    extra_reserved_dir_names: set[str],
) -> ArtifactArchiveResult:
    if _artifact_archive_slots.locked():
        raise ArtifactArchiveError("Too many artifact archives are being created; try again shortly", 429)
    await _artifact_archive_slots.acquire()
    build_task = asyncio.create_task(
        asyncio.to_thread(
            build_artifact_archive,
            outputs_dir,
            presented_paths,
            user_data_dir=user_data_dir,
            extra_reserved_dir_names=extra_reserved_dir_names,
        )
    )
    try:
        return await asyncio.shield(build_task)
    except asyncio.CancelledError:
        while not build_task.done():
            try:
                await asyncio.shield(build_task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not build_task.cancelled():
            try:
                build_task.result().file.close()
            except Exception as close_exc:
                logger.debug("Cancelled artifact archive close ignored: %s", type(close_exc).__name__)
        raise
    finally:
        _artifact_archive_slots.release()


def _presented_files_from_delivery(events: list[dict]) -> list[str]:
    if len(events) != 1:
        raise HTTPException(status_code=409, detail="This response has no verified artifact delivery")
    content = events[0].get("content")
    by_tool = content.get("by_tool") if isinstance(content, dict) else None
    presented = by_tool.get("present_files") if isinstance(by_tool, dict) else None
    if not isinstance(presented, list) or not presented or any(not isinstance(path, str) for path in presented):
        raise HTTPException(status_code=409, detail="This response has no verified artifact delivery")
    return presented


async def _archive_presented_paths(thread_id: ThreadId, run_id: str, request: Request) -> list[str]:
    user_id = await _run_scope_user_id(request, thread_id)
    run = await get_run_store(request).get(run_id, user_id=user_id)
    if run is None or run.get("thread_id") != thread_id or run.get("operation_kind", "run") != "run":
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    if run.get("status") in {RunStatus.pending.value, RunStatus.running.value}:
        raise HTTPException(status_code=409, detail="This run has not finished")

    events = await get_run_event_store(request).list_events(
        thread_id,
        run_id,
        event_types=["run.delivery"],
        limit=2,
        user_id=user_id,
    )
    return _presented_files_from_delivery(events)


@router.get(
    "/{thread_id}/runs/{run_id}/artifacts/archive",
    response_model=ArtifactArchiveManifestResponse,
)
@require_permission("runs", "read", owner_check=True, require_existing=True)
async def get_run_artifact_archive_manifest(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
) -> ArtifactArchiveManifestResponse:
    """Return the verified terminal delivery count used by the archive."""
    await _require_run_visible_to_scope(run_id, thread_id, request)
    presented_paths = await _archive_presented_paths(thread_id, run_id, request)
    return ArtifactArchiveManifestResponse(file_count=len(dict.fromkeys(presented_paths)))


@router.post("/{thread_id}/runs/{run_id}/artifacts/archive")
@require_permission("runs", "read", owner_check=True, require_existing=True)
async def create_run_artifact_archive(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
) -> StreamingResponse:
    """Download the current contents of the files presented by one terminal run."""
    await _require_run_visible_to_scope(run_id, thread_id, request)
    presented_paths = await _archive_presented_paths(thread_id, run_id, request)

    raw_owner_user_id = get_trusted_internal_owner_user_id(request)
    effective_user_id = make_safe_user_id(raw_owner_user_id) if raw_owner_user_id else get_effective_user_id()
    app_config = await safe_app_config_async()
    custom_tool_output_dir = getattr(getattr(app_config, "tool_output", None), "storage_subdir", None)
    extra_reserved_dir_names = {custom_tool_output_dir} if isinstance(custom_tool_output_dir, str) else set()
    paths = get_paths()
    user_data_dir = paths.sandbox_user_data_dir(thread_id, user_id=effective_user_id)
    outputs_dir = paths.sandbox_outputs_dir(thread_id, user_id=effective_user_id)

    try:
        async with get_run_manager(request).reserve_thread_operation(
            thread_id,
            kind=ThreadOperationKind.artifact_archive,
            user_id=effective_user_id,
        ):
            result = await _build_archive_without_abandoning_worker(
                outputs_dir,
                user_data_dir,
                presented_paths,
                extra_reserved_dir_names=extra_reserved_dir_names,
            )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail="Artifacts are currently being modified; try again shortly") from exc
    except ArtifactArchiveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "", run_id)[:32] or "run"
    logger.info(
        "Created artifact archive thread_id=%s run_id=%s members=%d input_bytes=%d output_bytes=%d",
        sanitize_log_param(thread_id),
        sanitize_log_param(run_id),
        result.member_count,
        result.input_bytes,
        result.size,
    )
    return StreamingResponse(
        _archive_response_chunks(result),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="artifacts-{safe_run_id}.zip"',
            "Content-Length": str(result.size),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(result.file.close),
    )


@router.get("/{thread_id}/runs/{run_id}/events")
@require_permission("runs", "read", owner_check=True)
async def list_run_events(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    event_types: str | None = Query(default=None),
    task_id: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
    after_seq: int | None = Query(default=None, ge=1),
) -> list[dict]:
    """Return the full event stream for a run (debug/audit).

    ``task_id`` + ``after_seq`` let the subtask card page through one subagent
    task's persisted steps without the run-wide ``limit`` truncating the tail (#3779).
    """
    await _require_run_visible_to_scope(run_id, thread_id, request)
    user_id = await _run_scope_user_id(request, thread_id)
    event_store = get_run_event_store(request)
    if event_types:
        types = event_types.split(",")
        if len(types) > MAX_EVENT_TYPE_FILTERS:
            raise HTTPException(
                status_code=422,
                detail=f"event_types accepts at most {MAX_EVENT_TYPE_FILTERS} values",
            )
    else:
        types = None
    events = await event_store.list_events(
        thread_id,
        run_id,
        event_types=types,
        task_id=task_id,
        limit=limit,
        after_seq=after_seq,
        user_id=user_id,
    )
    return [
        {
            **event,
            "metadata": redact_metadata_secrets(event.get("metadata")),
        }
        if isinstance(event, dict) and "metadata" in event
        else event
        for event in events
    ]


@router.get("/{thread_id}/runs/{run_id}/workspace-changes")
@require_permission("runs", "read", owner_check=True)
async def get_run_workspace_changes(
    thread_id: ThreadId,
    run_id: str,
    request: Request,
    include_files: bool = Query(default=True),
    include_diff: bool = Query(default=True),
) -> dict:
    """Return workspace/output file changes recorded for one run."""
    await _require_run_visible_to_scope(run_id, thread_id, request)
    user_id = await _run_scope_user_id(request, thread_id)
    event_store = get_run_event_store(request)
    return await get_workspace_changes_response(
        event_store,
        thread_id,
        run_id,
        include_files=include_files,
        include_diff=include_diff,
        user_id=user_id,
    )


@router.get("/{thread_id}/token-usage", response_model=ThreadTokenUsageResponse)
@require_permission("threads", "read", owner_check=True)
async def thread_token_usage(
    thread_id: ThreadId,
    request: Request,
    include_active: bool = Query(default=False, description="Include running run progress snapshots"),
) -> ThreadTokenUsageResponse:
    """Thread-level token usage aggregation."""
    run_store = get_run_store(request)
    scope_user_id = await _run_scope_user_id(request, thread_id)
    if include_active:
        agg = await run_store.aggregate_tokens_by_thread(thread_id, include_active=True, user_id=scope_user_id)
    else:
        agg = await run_store.aggregate_tokens_by_thread(thread_id, user_id=scope_user_id)
    context_usage = await build_context_usage(request, thread_id, run_store, user_id=scope_user_id)
    return ThreadTokenUsageResponse(thread_id=thread_id, context_usage=context_usage, **agg)
