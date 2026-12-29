"""Run lifecycle service layer.

Centralizes the business logic for creating runs, formatting SSE
frames, and consuming stream bridge events.  Router modules
(``thread_runs``, ``runs``) are thin HTTP handlers that delegate here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException, Request
from langchain_core.messages import BaseMessage, HumanMessage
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

# 兼容已有路由与扩展的导入路径。新调用方应从职责对应的模块导入。
from app.gateway.run_input import (  # noqa: F401
    _SERVER_OWNED_MESSAGE_METADATA_KEYS,
    SCHEDULED_ORIGIN_KEY,
    SERVER_OWNED_STATE_CHANNELS,
    _assign_missing_run_input_message_ids,
    _canonical_run_record_input,
    _normalize_input_messages,
    _skips_input_guardrail,
    _strip_external_message_metadata,
    _strip_external_metadata_from_message_like,
    normalize_input,
    strip_server_owned_state_metadata,
)
from app.gateway.run_models import RunCreateRequest
from app.gateway.run_origin import resolve_request_origin
from app.gateway.run_streaming import (  # noqa: F401
    _TERMINAL_RUN_STATUSES,
    _TERMINAL_STREAM_PRODUCER_EXPIRED,
    _TERMINAL_STREAM_RECOVERED,
    _cleanup_expired_stream_producer,
    _declared_bridge_method,
    _orphan_recovery_observed_after_heartbeat,
    _run_is_terminal,
    _stream_producer_lease_state,
    _terminal_record_stream_missing,
    format_sse,
    serialize_wait_run_status,
    sse_consumer,
    wait_for_run_completion,
)
from app.gateway.utils import sanitize_log_param
from app.mcp_tasks.errors import PermanentNotificationError
from sinopharm.agents.interaction_policy import resolve_run_interaction_policy
from sinopharm.agents.language import ui_locale
from sinopharm.agents.middlewares.input_sanitization_middleware import frame_untrusted_text
from sinopharm.agents.middlewares.message_utils import is_genuine_user_message
from sinopharm.config.agents_config import AssignedAgentUnavailable, assigned_agent_id
from sinopharm.config.agents_config import load_runnable_agent_config as load_agent_config
from sinopharm.config.app_config import get_app_config
from sinopharm.config.browser_run_preferences import BrowserRunPreferences
from sinopharm.config.database_config import resolve_checkpoint_graph_cache_max
from sinopharm.constants import HR_DATABASE_READER_KEY
from sinopharm.knowledge_scope import KNOWLEDGE_SCOPE_KEY, KNOWLEDGE_SCOPE_RUNTIME_KEY
from sinopharm.mcp_scope import (
    THREAD_INCARNATION_METADATA_GUARD_KEY,
    is_valid_thread_incarnation,
)
from sinopharm.projects.context import resolve_project_context
from sinopharm.runtime import (
    CheckpointStateAccessor,
    ConflictError,
    DisconnectMode,
    RunContext,
    RunIdempotencyKeyMismatch,
    RunIdempotencyUnsupported,
    RunRecord,
    ThreadOperationKind,
    UnsupportedStrategyError,
    build_state_mutation_graph,
    run_agent,
)
from sinopharm.runtime.checkpoint_mode import (
    INTERNAL_CHECKPOINT_MODE_KEY,
    CheckpointModeMismatchError,
    checkpoint_tuple_uses_delta,
    inject_checkpoint_mode,
)
from sinopharm.runtime.checkpoint_state import graph_state_schema
from sinopharm.runtime.client_context import sanitize_client_context
from sinopharm.runtime.context_keys import PROJECT_CONTEXT_KEY
from sinopharm.runtime.goal import goal_thread_lock
from sinopharm.runtime.journal import build_checkpoint_history_seed_events
from sinopharm.runtime.keyed_lock import KeyedLockTable
from sinopharm.runtime.run_origin import SINOPHARM_ORIGIN_KEY, make_origin
from sinopharm.runtime.runs.naming import resolve_root_run_name
from sinopharm.runtime.runs.schemas import EVIDENCE_ORIGINS
from sinopharm.runtime.secret_context import (
    LegacyRunMetadataSecretError,
    redact_config_secrets,
    validate_run_metadata_secrets,
)
from sinopharm.runtime.stream_modes import normalize_stream_modes
from sinopharm.runtime.user_context import reset_current_user, set_current_user
from sinopharm.sandbox.lease import SANDBOX_SERVER_OWNED_CONTEXT_KEYS
from sinopharm.scheduler.runtime import scheduler_tools_enabled
from sinopharm.scheduler.schedules import validate_timezone
from sinopharm.trace_context import SINOPHARM_TRACE_METADATA_KEY, ensure_trace_context, ensure_trace_id
from sinopharm.utils.assembly_io import run_assembly
from sinopharm.utils.file_io import await_drained
from sinopharm.utils.thread_id import validate_thread_id

logger = logging.getLogger(__name__)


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


_THREAD_METADATA_SETUP_TIMEOUT_SECONDS = 5.0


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
        from sinopharm.persistence.thread_meta import THREAD_PROJECT_METADATA_KEY

        run_metadata = record.metadata or {}
        metadata = {
            key: value
            for key, value in run_metadata.items()
            # 过滤运行追踪标识与项目归属保留键：接纳运行不改变会话所属项目。
            if key not in (SINOPHARM_TRACE_METADATA_KEY, THREAD_PROJECT_METADATA_KEY)
        }
        # 定时任务可能在输入中给出会话标题，创建会话时保留该标题。
        run_input = (record.kwargs or {}).get("input")
        title = run_input.get("title") if isinstance(run_input, dict) else None
        existing = await thread_store.create(
            record.thread_id,
            assistant_id=record.assistant_id,
            display_name=title if isinstance(title, str) and title.strip() else None,
            metadata=metadata,
        )
    return existing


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

# 这些调度字段只接受已通过内部认证的调用方传入。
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
# 保存诸如 ``github_token`` 等密钥，避免在检查点商店中写出一个短命的安装符。
#   ``github_token`` -由 GitHub 道机
#                              所铸造的App安装符;bash工具将其曝光为 ``GH_TOKEN``
#                              / ``GITHUB_TOKEN`` 等
#                              ``gh`` 和 ``git`` 推为bot,而不是主机用户。
# ``disable_clarification`` ——为非互动性通道 GitHub Webhook 设置，故 ClarificationMiddleware 为入场取胜而不用死跑道。
# ``channel_name`` -互动策略使用的可信赖的通道身份。
# 这些由通道运行的政策 ``ChannelManager._apply_channel_policy`` 和 ``app.gateway.github.run_policy``
# 制成的服务器侧面，通过内部认证的请求通道到达网关，因此它们也只属于内部范围——见:data: `_INTERNAL_ONLY_CONTEXT_KEYS`.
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
    # 明确选择属于这一运行，绝不是检查点默认。 在组装过程中和在子运行发送时，对经认证的身份授权使用模型。这些字段没有给予额外权限。
    for key in _MODEL_SELECTION_CONTEXT_KEYS:
        if key in context:
            value = context[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise HTTPException(status_code=400, detail="A configured model name is required.")
            if isinstance(runtime_context, dict):
                runtime_context[key] = value
    if "model_selection_requested" in context and (context.get("model_name") != context["model_selection_requested"] or not isinstance(runtime_context, dict) or runtime_context.get("model_name") != context["model_selection_requested"]):
        raise HTTPException(status_code=400, detail="model_selection_requested must match model_name in context.")
    # 密钥和仅在本轮生效的开关只放入 context，避免进入可能持久化的 configurable。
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
    """Resolve the Sinopharm user used only for trusted internal attribution."""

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

    # 清除客户端填写的身份和沙箱归属字段，再以服务端认证结果重建运行上下文。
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
    # 外部请求的 user_id 决定凭据与个人存储的归属，始终取自当前认证账号。
    # 内部通道可代已验证的账号运行，代理身份由下方的内部调用分支处理。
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
    from sinopharm.agents.lead_agent.agent import assemble_lead_agent

    return assemble_lead_agent


# 网关按部署配置限制主智能体的最大步数，防止客户端自行提高运行上限。
# 默认值和上限分别由 AppConfig 的运行步数配置决定。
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
    from sinopharm.persistence.engine import get_session_factory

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
    # 此限制只计算主图的 LangGraph 执行步数。子智能体另有自己的预算。
    default_recursion_limit, max_recursion_limit = _resolve_gateway_recursion_limits()
    config: dict[str, Any] = {"recursion_limit": default_recursion_limit}
    if request_config:
        caller_configurable = request_config.get("configurable")
        if caller_configurable is not None and not isinstance(caller_configurable, Mapping):
            raise ValueError("request config 'configurable' must be a mapping or null.")
        # LangGraph 使用 context 传递本轮上下文。兼容旧调用时也要为框架保留 configurable 所需的字段。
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
                # 过滤客户端传入的双下划线私有字段，避免伪造运行时能力或绕过技能授权。
                # 普通业务参数仍按下面的公开字段规则传递。
                context = {key: value for key, value in context_value.items() if not (isinstance(key, str) and key.startswith("__"))}
            else:
                raise ValueError("request config 'context' must be a mapping or null.")
            context["thread_id"] = thread_id
            config["context"] = context
            # 检查点存储固定使用 configurable 中的 thread_id 定位会话。
            # 两个配置位置都使用 URL 中已验证的会话标识，避免历史读取和当前运行指向不同会话。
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
        # 被合并到副本上: 配置 ['" 元数据 ""是和调用方的 body.config ["元数据"] (在副本引用上方的通过) 相同的命令对象， 并进行现场更新， 将服务器上印有的密钥 -
        # 微量ID - 写入请求机构， 并且作为运行的 kwargs 被坚持和回放。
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
        from sinopharm.agents.lead_agent.agent import unwrap_agent_graph

        return unwrap_agent_graph(agent_result)
    except Exception:
        # 自定义工厂可以独立工作。主智能体的组装类型导入失败时，仍允许按原约定调用自定义工厂。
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
            # 还原增量检查点需要图中各通道的定义。缺少定义时不能把不完整的状态当作完整历史返回。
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
        # agent_name 可能来自请求中的配置或上下文，规范化名称前先验证类型。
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
    from app.gateway.data_sources.reader import prepare_reader

    return prepare_reader(agent_reference, user_id, thread_id, resolve=_load_scope_agent_config, provider=get_local_provider)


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


async def _await_thread_metadata(record: RunRecord, run_ctx, *, owner_user_id, require_existing_thread: bool, thread_id: str, run_mgr) -> dict[str, Any] | None:
    """等待元数据或取消，始终取走已完成任务的异常。超时与取消不能留下后台等待者。"""
    metadata_task = asyncio.create_task(
        _ensure_thread_metadata(
            run_ctx,
            record,
            owner_user_id=owner_user_id,
            require_existing_thread=require_existing_thread,
        )
    )
    abort_task = asyncio.create_task(record.abort_event.wait())
    metadata_failure: Exception | None = None
    metadata_record: dict[str, Any] | None = None
    try:
        done, _ = await asyncio.wait(
            (metadata_task, abort_task),
            timeout=_THREAD_METADATA_SETUP_TIMEOUT_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )

        if metadata_task not in done and abort_task not in done:
            logger.warning(
                "Timed out ensuring thread_meta for %s after %.1fs",
                sanitize_log_param(thread_id),
                _THREAD_METADATA_SETUP_TIMEOUT_SECONDS,
            )
            if require_existing_thread:
                metadata_failure = TimeoutError("Timed out verifying existing thread metadata")
    finally:
        if metadata_task.done():
            try:
                metadata_record = metadata_task.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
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
    return metadata_record


def _thread_incarnation_options(record: RunRecord, thread_id: str, metadata_record: dict[str, Any] | None) -> dict[str, str | None]:
    """仅传递校验通过的会话实例标识，缺失或格式异常时保持 MCP 默认拒绝。"""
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
    return incarnation_kwargs


async def _start_after_metadata(
    record: RunRecord,
    *,
    run_ctx,
    owner_user_id,
    require_existing_thread,
    thread_id,
    run_mgr,
    current_human_message,
    body,
    request,
    internal_owner_user,
    user,
    scope_assistant_id,
    config,
    scheduled_task_runtime,
    bridge,
    agent_factory,
    graph_input,
    stream_modes,
    admitted_knowledge_scope,
) -> None:
    """等待线程元数据或取消信号。启动前再次检查线程归属，失败路径交由运行器统一收尾。"""
    metadata_record = await _await_thread_metadata(record, run_ctx, owner_user_id=owner_user_id, require_existing_thread=require_existing_thread, thread_id=thread_id, run_mgr=run_mgr)
    incarnation_kwargs = _thread_incarnation_options(record, thread_id, metadata_record)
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


@dataclass(kw_only=True, repr=False, eq=False)
class _RunAdmission:
    """单次请求的准入状态。身份、授权和幂等条件仅在本次准入过程中传递。"""

    body: RunCreateRequest
    thread_id: str
    request: Request
    idempotency_key: str | None
    require_existing_thread: bool
    evidence_origin: str | None
    scheduled_task_runtime: Mapping[str, Any] | None

    def __post_init__(self) -> None:
        """先校验请求能力、元数据和模型白名单，禁止非法请求进入创建流程。"""
        if self.scheduled_task_runtime is not None and getattr(self.request.state, "auth_source", None) != AUTH_SOURCE_INTERNAL:
            raise HTTPException(status_code=403, detail="Scheduled runtime authority requires an internal launcher")

        try:
            validate_thread_id(self.thread_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        body_config = getattr(self.body, "config", None)
        config_metadata = body_config.get("metadata") if isinstance(body_config, dict) else None
        try:
            validate_run_metadata_secrets(getattr(self.body, "metadata", None))
            validate_run_metadata_secrets(config_metadata)
        except LegacyRunMetadataSecretError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        self.request_identity = _run_idempotency_request(self.body)
        self.idempotency_request = self.request_identity if self.idempotency_key and self.request_identity["kind"] == "resume" else None

        self.stream_modes = normalize_stream_modes(self.body.stream_mode)
        self.bridge = get_stream_bridge(self.request)
        self.run_mgr = get_run_manager(self.request)
        self.run_ctx = get_run_context(self.request)
        self.admission_run_id: str | None = None
        self.producer_lease_started = False
        self.producer_lease_handed_off = False

        self.disconnect = DisconnectMode.cancel if self.body.on_disconnect == "cancel" else DisconnectMode.continue_

        body_context = getattr(self.body, "context", None) or {}
        self.model_name = body_context.get("model_name")
        if self.model_name is not None and not isinstance(self.model_name, str):
            self.model_name = str(self.model_name)

        if self.model_name:
            app_config = get_app_config()
            resolved = app_config.get_model_config(self.model_name)
            if resolved is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Model {self.model_name!r} is not in the configured model allowlist",
                )

        self.owner_user_id = get_trusted_internal_owner_user_id(self.request)
        self.user = getattr(self.request.state, "user", None)

    async def thread_access_allowed(self) -> bool:
        """同时校验线程可见性与可信的内部代办身份。"""
        if self.user is None:
            if not self.require_existing_thread:
                return True
            return await self.run_ctx.thread_store.get(self.thread_id) is not None
        allowed = await self.run_ctx.thread_store.check_access(
            self.thread_id,
            str(self.user.id),
            require_existing=self.require_existing_thread,
        )
        if not allowed and self.owner_user_id and getattr(self.user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
            allowed = await self.run_ctx.thread_store.check_access(
                self.thread_id,
                self.owner_user_id,
                require_existing=self.require_existing_thread,
            )
        return allowed

    async def execute(self) -> RunRecord:
        """访问检查先于运行创建，所有提前退出路径都归还用户上下文和未转交的流租约。"""
        if not await self.thread_access_allowed():
            raise HTTPException(status_code=404, detail=f"Thread {self.thread_id} not found")

        owner_context_token = set_current_user(SimpleNamespace(id=self.owner_user_id)) if self.owner_user_id else None

        try:
            await self._prepare_input()
            await self._recover_scope()
            await self._admit_dispatch()
            await self._bind_identity()
            await self._bind_references()
            await self._bind_project()
            return await self._launch()
        finally:
            try:
                await self._release_unused_lease()
            finally:
                if owner_context_token is not None:
                    reset_current_user(owner_context_token)

    async def _prepare_input(self) -> None:
        """规范化请求与恢复命令，保留幂等比较所需的原始参数。"""
        is_internal_caller = getattr(getattr(self.request, "state", None), "auth_source", None) == AUTH_SOURCE_INTERNAL
        normalized_input = normalize_input(self.body.input, trusted_internal=is_internal_caller)
        self.agent_factory = await run_assembly(resolve_agent_factory, self.body.assistant_id)
        self.admitted_origin = self.evidence_origin or ("unknown" if is_internal_caller else "interactive")
        if self.admitted_origin not in EVIDENCE_ORIGINS:
            raise ValueError("Unsupported host evidence origin")
        command = getattr(self.body, "command", None)
        if command and command.get("resume") is not None:
            self.graph_input = Command(resume=command["resume"])
        else:
            self.graph_input = normalized_input if self.body.input is not None else None
        self.request_input = _canonical_run_record_input(self.body.input, self.graph_input) if self.idempotency_key else None
        self.knowledge_default_request_hash = hashlib.sha256(json.dumps(self.request_input, sort_keys=True, ensure_ascii=False).encode()).hexdigest() if self.idempotency_key else None
        if isinstance(self.graph_input, dict):
            self.graph_input = _assign_missing_run_input_message_ids(self.graph_input, thread_id=self.thread_id, idempotency_key=self.idempotency_key)
        origin = resolve_request_origin(self.request, self.body.metadata)
        self.run_metadata = _admit_scheduler_metadata(self.body.metadata, trusted=self.scheduled_task_runtime is not None)
        self.run_metadata.pop(SINOPHARM_ORIGIN_KEY, None)
        if origin is not None:
            self.run_metadata[SINOPHARM_ORIGIN_KEY] = origin
        self.run_metadata[SINOPHARM_TRACE_METADATA_KEY] = ensure_trace_id()

        try:
            self.config = build_run_config(self.thread_id, self.body.config, self.run_metadata, assistant_id=self.body.assistant_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(self.config.get("metadata"), dict):
            self.config["metadata"] = _admit_scheduler_metadata(self.config["metadata"], trusted=self.scheduled_task_runtime is not None)
            self.config["metadata"].pop(SINOPHARM_ORIGIN_KEY, None)
            if origin is not None:
                self.config["metadata"][SINOPHARM_ORIGIN_KEY] = origin
        await apply_checkpoint_to_run_config(self.config, body=self.body, thread_id=self.thread_id, request=self.request)

        merge_run_context_overrides(self.config, getattr(self.body, "context", None), internal=is_internal_caller)
        if not is_internal_caller:
            strip_internal_context_keys(self.config)

    async def _recover_scope(self) -> None:
        """追问、重放和恢复请求按对应检查点恢复知识范围。"""
        replay_kind = self.run_metadata.get("replay_kind")
        self.target_message_id = self.run_metadata.get("regenerate_from_message_id")
        self.scope_graph_input = self.graph_input if isinstance(self.graph_input, dict) else {"messages": []}
        self.current_human_message = _current_human_message(self.graph_input)
        self.current_message_has_scope = self.current_human_message is not None and KNOWLEDGE_SCOPE_KEY in self.current_human_message.additional_kwargs
        replay_requires_scope_recovery = (
            self.graph_input is None or isinstance(self.graph_input, Command) or (isinstance(self.target_message_id, str) and bool(self.target_message_id) and (replay_kind != "edit" or not self.current_message_has_scope))
        )
        self.is_human_input_response = self.current_human_message is not None and "human_input_response" in self.current_human_message.additional_kwargs
        self.is_scope_recovery = replay_requires_scope_recovery or (self.is_human_input_response and not self.current_message_has_scope)
        recovery_checkpoint: dict[str, Any] = {}
        if self.graph_input is None:
            configurable = self.config.get("configurable") or {}
            recovery_checkpoint = {key: configurable[key] for key in ("checkpoint_id", "checkpoint_ns") if configurable.get(key)}
        self.recovery_scope = (
            await _recover_run_knowledge_scope(
                self.request,
                thread_id=self.thread_id,
                target_message_id=(self.target_message_id if isinstance(self.target_message_id, str) else None),
                **recovery_checkpoint,
            )
            if self.is_scope_recovery
            else None
        )
        self.scope_runtime_config = dict(self.config.get("configurable") or {})
        if isinstance(self.config.get("context"), dict):
            self.scope_runtime_config.update(self.config["context"])
        self.scope_assistant_id = self.scope_runtime_config.get("agent_name") or _DEFAULT_ASSISTANT_ID

    async def _admit_dispatch(self) -> None:
        """只接受授权目录内的调度选择和知识范围，保留调用方锁定的智能体。"""
        self.preferences = await _load_browser_run_preferences(self.request, self.user)
        self.dispatch_choice = None
        self.skill_plan = None
        if self.scheduled_task_runtime is not None and "report_subscription" in self.scheduled_task_runtime:
            from app.gateway.skill_studio.subscriptions import prepare as prepare_report

            if not self.owner_user_id or self.owner_user_id != self.scheduled_task_runtime["user_id"]:
                raise HTTPException(403, "定时报表无法确认订阅人。")
            self.skill_plan = await prepare_report(self.scheduled_task_runtime["report_subscription"], self.owner_user_id, self.thread_id, self.scope_assistant_id)
        if (
            self.user is not None
            and getattr(self.request.state, "auth_source", None) == AUTH_SOURCE_SESSION
            and not self.scope_runtime_config.get("is_bootstrap")
            and not self.is_scope_recovery
            and not self.target_message_id
            and not self.is_human_input_response
            and not self.scheduled_task_runtime
            and not getattr(self.body, "conversation_references", None)
            and self.current_human_message is not None
        ):
            from app.gateway.dispatching.runtime import admit

            locked = self.scope_assistant_id if self.scope_assistant_id != _DEFAULT_ASSISTANT_ID else ""
            self.dispatch_choice = await admit(self.request, self.current_human_message, self.thread_id, locked, preferences=self.preferences)
            if self.dispatch_choice and (self.dispatch_choice.skill or "").startswith("studio-"):
                from app.gateway.skill_studio.execution import prepare as prepare_studio

                if self.dispatch_choice.compose or self.dispatch_choice.state != "skill":
                    raise HTTPException(409, "业务技能需要单独执行，请在工坊中确认目标。")
                self.skill_plan = await prepare_studio(self.dispatch_choice, str(self.user.id), self.thread_id, self.current_human_message)
            if self.dispatch_choice and self.dispatch_choice.compose and self.preferences is not None and self.body.assistant_id in (None, _DEFAULT_ASSISTANT_ID):
                from app.gateway.dispatching.composition import prepare

                try:
                    async with asyncio.timeout(8):
                        self.skill_plan = await prepare(self.dispatch_choice, str(self.user.id), self.thread_id, self.preferences)
                    self.dispatch_choice.reference = self.skill_plan.bindings[0][0]
                except (ValueError, PermissionError, HTTPException, TimeoutError, OSError):
                    self.dispatch_choice.compose = False
            if self.skill_plan is None and self.preferences is not None and self.dispatch_choice and self.dispatch_choice.state in {"ambiguous", "multi_task", "skill_ambiguous", "cancelled", "clarify"}:
                from sinopharm.config.browser_run_preferences import DispatchPreferences

                self.preferences = DispatchPreferences(**self.preferences.model_dump(), clarify=self.dispatch_choice.state)
            if self.dispatch_choice and self.dispatch_choice.reference and not locked and self.body.assistant_id in (None, _DEFAULT_ASSISTANT_ID):
                self.scope_assistant_id = self.dispatch_choice.reference
                for container in ("configurable", "context"):
                    self.config.setdefault(container, {})["agent_name"] = self.scope_assistant_id
                self.scope_runtime_config["agent_name"] = self.scope_assistant_id
        requested_assignment = assigned_agent_id(custom_agent_name(self.body.assistant_id))
        if requested_assignment and requested_assignment != assigned_agent_id(self.scope_assistant_id):
            raise HTTPException(status_code=422, detail="分配的智能体与会话配置不一致")
        if self.scope_runtime_config.get("is_bootstrap") and assigned_agent_id(self.scope_assistant_id):
            raise HTTPException(status_code=422, detail="已分配的智能体应通过正常会话启动")
        self.agent_config = (
            await _load_scope_agent_config(
                assistant_id=self.scope_assistant_id,
                user_id=self.owner_user_id or (str(self.user.id) if self.user is not None else None),
            )
            if not self.scope_runtime_config.get("is_bootstrap")
            else None
        )
        self.accepts_knowledge_default = not self.is_scope_recovery and not self.current_message_has_scope and self.knowledge_default_request_hash is not None
        self.admitted_knowledge_scope = admit_message_knowledge_scope(
            self.scope_graph_input,
            assistant_id=self.scope_assistant_id,
            app_config=self.run_ctx.app_config or get_app_config(),
            agent_config=self.agent_config,
            recovery_scope=self.recovery_scope,
            recovery=self.is_scope_recovery,
            extensions=getattr(self.request.app.state, "extensions", None),
        )
        if self.admitted_knowledge_scope is not None:
            await _validate_scope_thread_binding(
                self.run_ctx,
                thread_id=self.thread_id,
                assistant_id=self.body.assistant_id,
            )
        self.run_record_input = _canonical_run_record_input(self.body.input, self.graph_input)

    async def _bind_identity(self) -> None:
        """在创建运行前核对操作者，注入受信的执行身份和数据访问能力。"""
        self.internal_owner_user = await resolve_trusted_internal_owner_for_attribution(self.request, self.owner_user_id)
        if self.internal_owner_user is None and self.owner_user_id == AUTH_DISABLED_USER_ID and is_auth_disabled():
            self.internal_owner_user = get_auth_disabled_user()
        if getattr(self.internal_owner_user, "disabled", False):
            from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse

            raise HTTPException(
                status_code=401,
                detail=AuthErrorResponse(code=AuthErrorCode.ACCOUNT_DISABLED, message="Account disabled").model_dump(),
            )
        inject_authenticated_user_context(
            self.config,
            self.request,
            internal_owner_user=self.internal_owner_user,
            request_context=getattr(self.body, "context", None),
        )

        if self.scheduled_task_runtime and "report_subscription" in self.scheduled_task_runtime:
            from app.gateway.organization.runtime_policy import effective_preferences
            from sinopharm.persistence.engine import get_session_factory

            # 工坊受限查询依赖真实账号的运行策略。内部调度身份不可替代订阅人。
            sessions = get_session_factory()
            if sessions is None or self.internal_owner_user is None or str(self.internal_owner_user.id) != self.owner_user_id or self.owner_user_id == AUTH_DISABLED_USER_ID or self.skill_plan is None:
                raise HTTPException(403, "定时报表订阅人或技能不可用。")
            self.preferences = await effective_preferences(sessions, self.internal_owner_user)
            # 受控计划已经接管订阅，通用运行上下文只需任务身份，不再携带公司与绑定摘要。
            self.scheduled_task_runtime = {key: value for key, value in self.scheduled_task_runtime.items() if key != "report_subscription"}

        if self.preferences is not None:
            if self.preferences.run_max_steps is not None:
                self.config["recursion_limit"] = min(self.preferences.run_max_steps, _resolve_max_recursion_limit())
            self.run_ctx = replace(self.run_ctx, browser_preferences=self.preferences)

        self.guarded_actor = None
        data_actor = self.internal_owner_user or self.user
        if data_actor is not None and str(data_actor.id) != AUTH_DISABLED_USER_ID:
            from app.gateway.organization.result_scope import authorize_history

            await authorize_history(self.thread_id, str(data_actor.id))
            if self.skill_plan is not None or getattr(self.agent_config, "database_source_ids", None) and getattr(getattr(self.agent_config, "database_capabilities", None), "data_query", True):
                self.guarded_actor = str(data_actor.id)
                reader = _prepare_hr_database_reader(self.scope_assistant_id, self.guarded_actor, self.thread_id)
                if self.skill_plan is not None:
                    if not self.agent_config or self.skill_plan.bindings[0][0] != self.scope_assistant_id or getattr(self.agent_config, "_application_id", None) != self.skill_plan.bindings[0][1]:
                        raise HTTPException(409, "组合计划的主应用已变化，请重新提问")
                    reader.skill_plan = self.skill_plan
                if self.dispatch_choice and self.dispatch_choice.agent:
                    if self.dispatch_choice.app != getattr(self.agent_config, "_application_id", None):
                        raise HTTPException(409, "智能体所属应用发生变化，请重新提问")
                    reader.dispatch_selection = self.dispatch_choice
                self.run_ctx = replace(self.run_ctx, hr_database_reader=reader)

        if self.scheduled_task_runtime is not None:
            self.run_ctx = replace(self.run_ctx, scheduled_task_runtime=dict(self.scheduled_task_runtime))

    async def _bind_references(self) -> None:
        """受引用会话需逐个授权，定时任务读取时再次校验执行人。"""
        self.conversation_references = list(getattr(self.body, "conversation_references", None) or [])
        if self.conversation_references:
            from app.gateway.conversation_access import prepare_conversation_reader

            prepared = prepare_conversation_reader(
                self.conversation_references,
                request=self.request,
                user_id=self.owner_user_id or (str(self.user.id) if self.user is not None else None),
                run_context=self.run_ctx,
                run_manager=self.run_mgr,
                app_config=get_app_config(),
            )
            reader, source_ids = prepared
            self.run_ctx = replace(self.run_ctx, conversation_reader=reader)
            if isinstance(self.graph_input, dict):
                raw_messages = (self.body.input or {}).get("messages")
                if raw_messages is not None and not isinstance(raw_messages, list):
                    raise HTTPException(status_code=422, detail="input.messages must be a list")
                reference_messages = self.graph_input.get("messages")
                if reference_messages is None:
                    reference_messages = []
                self.graph_input = {
                    **self.graph_input,
                    "messages": [
                        *reference_messages,
                        HumanMessage(
                            content="Read-only conversation references for this run: " + json.dumps(source_ids),
                            additional_kwargs={"hide_from_ui": True},
                        ),
                    ],
                }
        elif self.scheduled_task_runtime is not None and isinstance(self.run_metadata.get("scheduled_previous_thread_id"), str):
            from app.gateway.conversation_access import prepare_scheduled_conversation_reader

            owner = self.internal_owner_user
            if owner is not None and "runs:read" in await resolve_route_permissions(owner, is_internal=False):
                prepared = prepare_scheduled_conversation_reader(
                    [self.run_metadata["scheduled_previous_thread_id"]], owner_user_id=str(owner.id), run_context=self.run_ctx, run_manager=self.run_mgr, app_config=self.run_ctx.app_config or get_app_config()
                )
                if prepared is not None:
                    reader, source_ids = prepared

                    async def scheduled_reader(*args, **kwargs):
                        current_owner = get_auth_disabled_user() if str(owner.id) == AUTH_DISABLED_USER_ID and is_auth_disabled() else await get_local_provider().get_user(str(owner.id))
                        if current_owner is None or "runs:read" not in await resolve_route_permissions(current_owner, is_internal=False):
                            return json.dumps({"status": "unavailable", "messages": [], "next_cursor": None, "has_more": False})
                        return await reader(*args, **kwargs)

                    self.run_ctx = replace(self.run_ctx, conversation_reader=scheduled_reader)
                    if isinstance(self.graph_input, dict):
                        self.graph_input = {
                            **self.graph_input,
                            "messages": [*(self.graph_input.get("messages") or []), HumanMessage(content="Read-only conversation references for this run: " + json.dumps(source_ids), additional_kwargs={"hide_from_ui": True})],
                        }

    async def _bind_project(self) -> None:
        """将本次运行固定到已核对的项目上下文。"""
        project_context = await resolve_project_context(
            self.run_ctx.thread_store,
            getattr(self.request.app.state, "project_repo", None),
            self.thread_id,
            getattr(self.request.app.state, "project_document_repo", None),
        )
        if project_context is not None:
            self.config["context"][PROJECT_CONTEXT_KEY] = project_context

    async def _launch(self) -> RunRecord:
        """在同一个目标锁内完成二次授权、幂等判断和任务交接。"""
        try:
            async with goal_thread_lock(self.thread_id):
                await self._reserve_run()
                if self.record.idempotency_reused:
                    self._verify_reuse()
                else:
                    await self._attach_worker()
                return self.record
        except ConflictError as exc:
            raise BusyThreadConflict(str(exc)) from exc
        except UnsupportedStrategyError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc

    async def _reserve_run(self) -> None:
        """获取流生产者租约后尝试创建运行，冲突不会启动后台任务。"""
        await ensure_checkpoint_history_seeded(
            self.request,
            thread_id=self.thread_id,
            assistant_id=self.body.assistant_id,
        )
        if self.require_existing_thread and not await self.thread_access_allowed():
            raise HTTPException(status_code=404, detail=f"Thread {self.thread_id} not found")
        self.admission_run_id = str(uuid.uuid4())
        start_producer_lease = _declared_bridge_method(
            self.bridge,
            "start_producer_lease",
        )
        if start_producer_lease is not None:
            self.producer_lease_started = await start_producer_lease(self.admission_run_id)
            if not self.producer_lease_started and getattr(self.bridge, "supports_cross_process", False) is True:
                logger.warning(
                    "Stream producer tracking unavailable for run %s; admitting it with untracked (conservative) stream recovery",
                    sanitize_log_param(self.admission_run_id),
                )
        try:
            self.record = await self.run_mgr.create_or_reject(
                self.thread_id,
                self.body.assistant_id,
                on_disconnect=self.disconnect,
                metadata=self.run_metadata,
                kwargs={
                    "input": self.run_record_input,
                    **({"knowledge_default_request_hash": self.knowledge_default_request_hash} if self.accepts_knowledge_default else {}),
                    "config": redact_config_secrets(self.body.config),
                    **({"conversation_references": self.conversation_references} if self.conversation_references else {}),
                },
                idempotency_request=self.idempotency_request,
                multitask_strategy=self.body.multitask_strategy,
                model_name=self.model_name,
                user_id=self.owner_user_id,
                idempotency_key=self.idempotency_key,
                evidence_origin=self.admitted_origin,
                evidence_agent_id=(None if self.scope_runtime_config.get("is_bootstrap") else (_DEFAULT_ASSISTANT_ID if self.scope_assistant_id == _DEFAULT_ASSISTANT_ID else getattr(self.agent_config, "name", None))),
                run_id=self.admission_run_id,
                **({"execution_fence": self.request.state.extension_execution_fence} if getattr(self.request.state, "extension_execution_fence", None) is not None else {}),
            )
        except RunIdempotencyUnsupported as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except RunIdempotencyKeyMismatch as exc:
            raise HTTPException(status_code=409, detail="Idempotency-Key already used with a different request") from exc

    def _verify_reuse(self) -> None:
        """只有输入、智能体及会话引用全部匹配才允许复用已有运行。"""
        stored = self.record.kwargs or {}
        stored_input = stored.get("input")
        stored_idempotency_request = self.record.idempotency_request or _legacy_stored_idempotency_request(stored)
        if self.request_identity["kind"] == "resume":
            matches_idempotency_request = stored_idempotency_request == self.idempotency_request
            matches_input = True
        else:
            matches_idempotency_request = stored_idempotency_request is None
            matches_default_request = self.knowledge_default_request_hash is not None and stored.get("knowledge_default_request_hash") == self.knowledge_default_request_hash
            matches_legacy_default_request = self.accepts_knowledge_default and "knowledge_default_request_hash" not in stored and stored_input == self.request_input
            matches_input = matches_default_request or matches_legacy_default_request or stored_input == self.body.input or stored_input == self.request_input or stored_input == self.run_record_input
        if not matches_idempotency_request or not matches_input or self.record.assistant_id != self.body.assistant_id or stored.get("conversation_references", []) != self.conversation_references:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key already used with a different request",
            )

    async def _attach_worker(self) -> None:
        """冻结权限快照并转交租约，交接失败时关闭未运行的协程。"""
        worker = _start_after_metadata(
            self.record,
            run_ctx=self.run_ctx,
            owner_user_id=self.owner_user_id,
            require_existing_thread=self.require_existing_thread,
            thread_id=self.thread_id,
            run_mgr=self.run_mgr,
            current_human_message=self.current_human_message,
            body=self.body,
            request=self.request,
            internal_owner_user=self.internal_owner_user,
            user=self.user,
            scope_assistant_id=self.scope_assistant_id,
            config=self.config,
            scheduled_task_runtime=self.scheduled_task_runtime,
            bridge=self.bridge,
            agent_factory=self.agent_factory,
            graph_input=self.graph_input,
            stream_modes=self.stream_modes,
            admitted_knowledge_scope=self.admitted_knowledge_scope,
        )
        try:
            if self.guarded_actor:
                from app.gateway.organization.result_scope import freeze

                await freeze(
                    self.record.run_id,
                    self.thread_id,
                    self.guarded_actor,
                    self.scope_assistant_id,
                    getattr(self.agent_config, "_application_id", None),
                    config=self.agent_config,
                    skill=self.skill_plan.bindings[0][2] if self.skill_plan else getattr(self.dispatch_choice, "skill", None),
                    bindings=self.skill_plan.bindings[1:] if self.skill_plan else (),
                    studio=getattr(self.skill_plan, "studio", None),
                )
                self.run_ctx.hr_database_reader.run_id = self.record.run_id
            if self.dispatch_choice and self.dispatch_choice.tracked:
                from app.gateway.dispatching.runtime import record as record_dispatch

                await record_dispatch(self.dispatch_choice, self.record.run_id)
            self.record.task = asyncio.create_task(worker)
            if self.producer_lease_started:
                transfer_producer_lease = _declared_bridge_method(
                    self.bridge,
                    "transfer_producer_lease",
                )
                if transfer_producer_lease is not None:
                    transfer_producer_lease(
                        self.record.run_id,
                        self.record.task,
                    )
                self.producer_lease_handed_off = True
        except Exception as exc:
            worker.close()
            await self.run_mgr.fail_start_if_pending(
                self.record.run_id,
                error=f"Failed to attach run worker: {exc}",
            )
            raise

    async def _release_unused_lease(self) -> None:
        """对已取得但未移交的生产者租约执行可等待的清理。"""
        if self.producer_lease_started and not self.producer_lease_handed_off and self.admission_run_id is not None:
            try:
                await await_drained(self.bridge.abort_producer_lease(self.admission_run_id))
            except Exception:
                logger.warning(
                    "Failed to release unused stream producer lease for run %s",
                    sanitize_log_param(self.admission_run_id),
                    exc_info=True,
                )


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
    # 所有创建路径都先检查取消权限，再构造准入状态，避免低权限调用中断其他运行。
    require_cancel_permission_if(request, body.multitask_strategy != "reject")
    return await _RunAdmission(
        body=body, thread_id=thread_id, request=request, idempotency_key=idempotency_key, require_existing_thread=require_existing_thread, evidence_origin=evidence_origin, scheduled_task_runtime=scheduled_task_runtime
    ).execute()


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
    report_subscription: dict[str, Any] | None = None,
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
        # ``user_id`` 反射了 IM 通道所投放的 ``body.context`` 如此运行时-直通的消费者，没有 ContextVar 回退 e.g.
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
    if report_subscription is not None:
        if scheduled_task_runtime is None or (metadata or {}).get("scheduled_context_mode") != "fresh_thread_per_run":
            raise HTTPException(403, "定时报表要求独立的本人任务。")
        scheduled_task_runtime["report_subscription"] = report_subscription
    idempotency_key = f"scheduled-task:{scheduled_task_run_id}" if isinstance(scheduled_task_run_id, str) else None
    # 非 HTTP 入口，后台调度器通过合成请求对象调用此处逻辑。
    # 每次启动单独创建追踪上下文，手动触发时沿用已有的追踪标识。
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
        "that Sinopharm will continue retrying at a lower frequency."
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
