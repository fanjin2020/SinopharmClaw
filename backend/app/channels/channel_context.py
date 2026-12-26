"""渠道会话上下文、身份与配置选择。"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html import escape
from typing import Any, NamedTuple

from langgraph_sdk.errors import ConflictError

from app.channels.message_bus import (
    InboundMessage,
)
from app.channels.response_stream import (
    _is_hidden_human_control_message,
)
from app.gateway.internal_auth import create_internal_auth_headers
from sinopharm.config.paths import make_safe_user_id
from sinopharm.runtime.run_origin import SINOPHARM_ORIGIN_KEY, make_origin
from sinopharm.skills.slash import parse_slash_skill_reference
from sinopharm.skills.storage import get_or_new_skill_storage
from sinopharm.skills.storage.skill_storage import SkillStorage

logger = logging.getLogger("app.channels.manager")


DEFAULT_ASSISTANT_ID = "lead_agent"

CUSTOM_AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")

MAX_CHANNEL_AGENT_LIST_ITEMS = 50

MAX_CHANNEL_AGENT_DESCRIPTION_CHARS = 120

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

# 网关凭这两类 409 详情区分本消息已受理和会话被其他运行占用。
_ADMITTED_RUN_CONFLICT_DETAILS = ("Idempotency-Key already used", "is not active on this worker and cannot be streamed")

_STALE_PIN_RETRY_NOTE = "Your message was not processed — please send it again."


class StalePinRecovery(NamedTuple):
    """Outcome of a handled stale-pin admission failure.

    ``text`` is the user-facing reply; ``resolved`` tells requeueing callers
    (the follow-up drain) whether the next attempt is free of *this*
    rejection — True when the pin was cleared or a different selection is now
    current, False when nothing was cleared and the next attempt rejects
    identically (the durable reset failed, or the selection came from session
    configuration, which still carries it).
    """

    text: str
    resolved: bool


BOUND_IDENTITY_REQUIRED_MESSAGE = "Connect this channel from SinopharmClaw Settings, complete the in-channel connect step, then send your message again."

# 支持合并追问的渠道按会话限制积压数量，并在当前运行结束后分批发送。
FOLLOWUP_BUFFER_MAX_PER_THREAD = 20

FOLLOWUP_DRAIN_BATCH_SIZE = 10

FOLLOWUP_BLOCK_TAG = "followups-while-busy"

# 只使用提供方稳定的消息标识，保证重投递可识别。
INBOUND_DEDUPE_METADATA_KEYS = ("event_id", "message_id", "msg_id")

_METADATA_DROP_KEYS = frozenset({"raw_message", "ref_msg"})


def _slim_metadata(meta: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of *meta* with known-large keys removed."""
    return {k: v for k, v in meta.items() if k not in _METADATA_DROP_KEYS}


class InvalidChannelSessionConfigError(ValueError):
    """Raised when IM channel session overrides contain invalid agent config."""


class SlashSkillCommandResolutionError(RuntimeError):
    """Raised when IM slash-skill command resolution cannot complete safely."""


@dataclass(frozen=True, slots=True)
class _SlashSkillCommandResolution:
    route_to_chat: bool = False
    failure_message: str | None = None


@dataclass(frozen=True, slots=True)
class _BoundIdentityRejection:
    message: str = BOUND_IDENTITY_REQUIRED_MESSAGE
    # 服务器端连接 ID, 它只能用作拒绝
    # 消息的输出路由提示。 这从不复制到输
    # 入消息。 它来自仓库在可用时的再读。
    outbound_connection_id: str | None = None
    # 服务器端所有者为上面的出入口路由连接。 它让通道发送者保留每个连接上下文， 而不相信被拒绝的入入口身份断言。
    outbound_owner_user_id: str | None = None


@dataclass(slots=True)
class _SerializedThreadRunState:
    """Per-thread lock state for channels that queue same-thread turns."""

    lock: asyncio.Lock
    waiters: int = 0


@dataclass(slots=True)
class _FollowupEntry:
    """One inbound message's text, buffered because its thread was busy.

    Routing/policy identity (channel_name, metadata, owner headers) for the
    eventual drained run comes from a separate ``carrier_msg`` — see
    ``ChannelManager._drain_followups_for_thread`` — not from a per-entry
    message, since every buffered entry for one thread_id shares that
    identity already (thread_id is itself derived deterministically from
    (repo, number, agent_name) for GitHub). Only the text needs to survive
    per entry.
    """

    dedupe_key: str
    text: str


def _is_thread_busy_error(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, ConflictError):
        return not _is_admitted_run_conflict(exc)
    return "already running a task" in str(exc)


def _is_admitted_run_conflict(exc: BaseException | None) -> bool:
    """True for a 409 about this message's own keyed run (see ``_ADMITTED_RUN_CONFLICT_DETAILS``)."""
    return isinstance(exc, ConflictError) and any(detail in str(exc) for detail in _ADMITTED_RUN_CONFLICT_DETAILS)


# 电话网关命名在之后停止步数限制的运行 LangGraph's
# GraphRecursionError,在其流出错误框及其
# /wait 错误。 消息说运行已停止， 并列出它从未显示的输出。
_STEP_LIMIT_ERROR_NAME = "GraphRecursionError"


def _step_limit_text(error: Any) -> str | None:
    """The message of a step-limit stream error frame or ``/wait`` error, else ``None``.

    The SDK raises a ``/wait`` error envelope as ``Exception("<name>: <message>")``.
    """
    if isinstance(error, BaseException):
        name, _, message = str(error).partition(": ")
    elif isinstance(error, dict):
        name, message = error.get("name"), error.get("message")
    else:
        return None
    if name != _STEP_LIMIT_ERROR_NAME or not isinstance(message, str) or not message.strip():
        return None
    return message.strip()


def _is_run_status_result(result: Any) -> bool:
    """A ``/wait`` response carrying run status instead of thread state.

    The Gateway answers a reused keyed run this way, because the thread head may
    already belong to a later run. A fresh run that left no checkpoint looks the
    same; both are resolved through ``_admitted_turn``.
    """
    return isinstance(result, dict) and "messages" not in result and isinstance(result.get("status"), str)


def _turn_of_message(values: Any, message_id: str) -> dict[str, Any] | None:
    """Thread *values* cut after the turn that answered human message *message_id*.

    The cut ends before the next visible human message, so the response, artifact
    and clarification extractors (which read the turn after the last human
    message) see this message's turn rather than a later run's.
    """
    if not isinstance(values, dict) or not isinstance(messages := values.get("messages"), list):
        return None
    for index, message in enumerate(messages):
        if isinstance(message, dict) and message.get("type") == "human" and message.get("id") == message_id:
            end = next(
                (later for later in range(index + 1, len(messages)) if isinstance(messages[later], dict) and messages[later].get("type") == "human" and not _is_hidden_human_control_message(messages[later])),
                len(messages),
            )
            return {**values, "messages": messages[:end]}
    return None


def _is_model_allowlist_error(exc: BaseException | None) -> bool:
    """True when *exc* is the run-admission rejection for an unlisted model.

    ``start_run`` rejects a run whose carried ``model_name`` is not in the
    configured model allowlist with this message; a stale ``/model`` pin
    surfaces here. Matched on the stable message substring, the same style
    as ``_is_thread_busy_error``.
    """
    if exc is None:
        return False
    return "is not in the configured model allowlist" in str(exc)


def _followup_dedupe_key(msg: InboundMessage) -> str:
    """Best-effort stable identifier for a buffered follow-up comment.

    Mirrors ``_inbound_dedupe_key``'s provider-id preference order (a GitHub
    webhook delivery id first, then the generic provider-message-id metadata
    keys), but scoped to one thread's follow-up buffer rather than the
    global cross-channel inbound dedupe map, and always returns a usable key
    — falling back to an object-identity key — since the follow-up buffer
    must still accept an entry even when a provider omits every known id
    field (unlike ``_inbound_dedupe_key``, which returns ``None`` to skip
    dedupe entirely in that case).
    """
    metadata = msg.metadata or {}
    gh = metadata.get("github")
    if isinstance(gh, dict):
        delivery_id = gh.get("delivery_id")
        if delivery_id:
            return f"github:delivery:{delivery_id}"

    for key in INBOUND_DEDUPE_METADATA_KEYS:
        value = metadata.get(key)
        if value:
            return f"{key}:{value}"

    raw_message = metadata.get("raw_message")
    if isinstance(raw_message, Mapping):
        for key in INBOUND_DEDUPE_METADATA_KEYS:
            value = raw_message.get(key)
            if value:
                return f"{key}:{value}"

    # 无稳定提供方 id 可用: 倒回到每通消息密钥，
    # 从而该条目仍然被缓冲( 只是从未被去除以重递).
    return f"__no_id__:{id(msg)}:{msg.created_at}"


def _format_followup_block(entries: list[_FollowupEntry]) -> str:
    """Coalesce buffered follow-up entries into one templated input block."""
    lines = [
        f"<{FOLLOWUP_BLOCK_TAG}>",
        "The following messages arrived on this thread while a previous run was still in progress. They were queued and are now delivered together as one turn:",
        "",
    ]
    for idx, entry in enumerate(entries, start=1):
        escaped_text = escape(entry.text, quote=False).replace(
            "\n",
            "\n   ",
        )
        lines.append(f"{idx}. {escaped_text}")
    lines.append(f"</{FOLLOWUP_BLOCK_TAG}>")
    return "\n".join(lines)


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _merge_dicts(*layers: Any) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for layer in layers:
        if isinstance(layer, Mapping):
            merged.update(layer)
    return merged


def _select_carried_value(run_config: Mapping, run_context: Mapping, key: str) -> str | None:
    """Pick a session-carried scalar out of merged run carriers.

    Carrier precedence mirrors the Gateway merge a run crosses: when the
    merged request config carries a ``context`` section, ``build_run_config``
    keeps it and *drops* ``configurable``, so ``config.context`` beats the
    top-level ``context``; otherwise ``merge_run_context_overrides`` /
    ``_get_runtime_config`` let the top-level ``context`` carrier win over
    ``configurable``.
    """
    if "context" in run_config:
        candidates = (
            _as_dict(run_config.get("context")).get(key),
            run_context.get(key),
        )
    else:
        candidates = (
            run_context.get(key),
            _as_dict(run_config.get("configurable")).get(key),
        )
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _select_carried_model_name(run_config: Mapping, run_context: Mapping) -> str | None:
    """Pick the session-configured model out of merged run carriers.

    Single source of truth for the carrier precedence shared by the run
    path and the ``/model`` status reply (see ``_select_carried_value`` for
    the merge rule). Reordering or extending session layers must update this
    rule and the layer merge in ``_resolve_run_params`` together.
    """
    return _select_carried_value(run_config, run_context, "model_name")


def _select_carried_agent_name(run_config: Mapping, run_context: Mapping) -> str | None:
    """Pick the session-carried agent out of merged run carriers.

    The effective agent rides the same three carriers across the Gateway
    merge as ``model_name``, so the same precedence applies (the run path
    only *defaults* an assistant-derived ``agent_name`` into the top-level
    context with ``setdefault``, so a context-carried agent always beats it).
    """
    return _select_carried_value(run_config, run_context, "agent_name")


def _normalize_custom_agent_name(raw_value: str) -> str:
    """Normalize legacy channel assistant IDs into valid custom agent names."""
    normalized = raw_value.strip().lower().replace("_", "-")
    if not normalized:
        raise InvalidChannelSessionConfigError("Channel session assistant_id is empty. Use 'lead_agent' or a valid custom agent name.")
    if not CUSTOM_AGENT_NAME_PATTERN.fullmatch(normalized):
        raise InvalidChannelSessionConfigError(f"Invalid channel session assistant_id {raw_value!r}. Use 'lead_agent' or a custom agent name containing only letters, digits, and hyphens.")
    return normalized


def _apply_explicit_agent_choice(
    run_config: dict[str, Any],
    run_context: dict[str, Any],
    agent_name: str | None,
) -> None:
    """Pin or clear an explicit channel agent in every runtime carrier.

    Gateway accepts ``agent_name`` from the request's top-level context and
    from either RunnableConfig container. Its compatibility merge preserves
    existing values with ``setdefault``, so an explicit ``/agent use`` choice
    must normalize all three carriers before the request crosses that boundary.
    ``None`` represents an explicit reset to the default lead agent.
    """
    carriers = [run_context]
    for section in ("configurable", "context"):
        value = run_config.get(section)
        if isinstance(value, Mapping):
            # 会话层拥有嵌入式词典。在修改之前复制，然后选择一个智能体用于对话， 不能改变管理器的可重用通道配置。
            copied = dict(value)
            run_config[section] = copied
            carriers.append(copied)

    for carrier in carriers:
        if agent_name is None:
            carrier.pop("agent_name", None)
        else:
            carrier["agent_name"] = agent_name


def _apply_explicit_model_choice(
    run_config: dict[str, Any],
    run_context: dict[str, Any],
    model_name: str,
) -> None:
    """Pin a ``/model`` selection in every runtime carrier.

    ``merge_run_context_overrides`` fills ``config['configurable']`` and
    ``config['context']`` from ``body.context`` with ``setdefault``, so a
    ``model_name`` inherited from channel session config in either carrier
    would silently win over a pin carried only by ``body.context``. Mirrors
    ``_apply_explicit_agent_choice``: normalize all three carriers.
    """
    carriers = [run_context]
    for section in ("configurable", "context"):
        value = run_config.get(section)
        if isinstance(value, Mapping):
            copied = dict(value)
            run_config[section] = copied
            carriers.append(copied)

    for carrier in carriers:
        carrier["model_name"] = model_name


def _auth_disabled_owner_user_id() -> str | None:
    try:
        from app.gateway.auth_disabled import AUTH_DISABLED_USER_ID, is_auth_disabled
    except Exception:
        logger.debug("Unable to inspect auth-disabled mode for channel owner fallback", exc_info=True)
        return None
    return AUTH_DISABLED_USER_ID if is_auth_disabled() else None


def _effective_owner_user_id(msg: InboundMessage) -> str | None:
    return _auth_disabled_owner_user_id() or msg.owner_user_id


def _apply_effective_owner(msg: InboundMessage) -> InboundMessage:
    owner_user_id = _effective_owner_user_id(msg)
    if owner_user_id:
        msg.owner_user_id = owner_user_id
    return msg


def _run_origin(msg: InboundMessage) -> dict[str, str] | None:
    """Server-owned ``deerflow_origin`` for a run this manager starts.

    The Gateway honours it only from internal callers (this manager's client
    carries the internal token); a provider name outside the origin shape is
    dropped rather than failing the message.
    """
    try:
        return make_origin("github" if msg.channel_name == "github" else "im_channel", provider=msg.channel_name)
    except ValueError:
        return None


def _apply_run_origin(run_kwargs: dict[str, Any], msg: InboundMessage) -> None:
    if (origin := _run_origin(msg)) is not None:
        run_kwargs["metadata"] = {SINOPHARM_ORIGIN_KEY: origin}


def _owner_headers(msg: InboundMessage) -> dict[str, str] | None:
    owner_user_id = _effective_owner_user_id(msg)
    if not owner_user_id:
        return None
    return create_internal_auth_headers(owner_user_id=owner_user_id)


def _run_request_headers(msg: InboundMessage, idempotency_key: str | None) -> dict[str, str] | None:
    headers = dict(_owner_headers(msg) or {})
    if idempotency_key:
        headers[IDEMPOTENCY_KEY_HEADER] = idempotency_key
    return headers or None


def _safe_user_id_for_run(raw_user_id: str) -> str:
    from sinopharm.config.paths import get_paths

    try:
        return get_paths().prepare_user_dir_for_raw_id(raw_user_id)
    except Exception:
        logger.exception("Failed to prepare channel run user directory")
        return make_safe_user_id(raw_user_id)


def _channel_storage_user_id(msg: InboundMessage) -> str | None:
    """Resolve the canonical SinopharmClaw user id for a channel-triggered message.

    Single source of truth for both the agent **run identity**
    (``_resolve_run_params`` → ``run_context["user_id"]``) and the **file/artifact
    storage bucket** (``receive_file`` / ``_ingest_inbound_files`` /
    ``_prepare_artifact_delivery``), so the bucket the agent reads/writes always
    matches where channel files are staged. Prefer the bound SinopharmClaw owner,
    otherwise fall back to the sanitized raw platform user id. Without that
    fallback, an unbound auth-enabled channel would run under ``safe(msg.user_id)``
    but stage files under ``get_effective_user_id()`` (the dispatcher task's unset
    contextvar → ``"default"``), so uploads would land in ``users/default/...``
    while the agent reads ``users/{safe_platform_user_id}/...``. Returns ``None``
    only when neither identity is available, leaving the caller to fall back to the
    contextvar/default user.

    Distinct from :func:`_owner_headers`, which deliberately sends the *raw* owner
    id (no sanitize, no platform fallback) over HTTP for gateway to re-resolve;
    this helper is the in-process, sanitized, filesystem-facing identity.
    """
    owner_user_id = _effective_owner_user_id(msg)
    if owner_user_id:
        return _safe_user_id_for_run(owner_user_id)
    if msg.user_id:
        return _safe_user_id_for_run(msg.user_id)
    return None


def _resolve_slash_skill_command(
    text: str,
    available_skills: set[str] | None = None,
    storage: SkillStorage | Callable[[], SkillStorage] | None = None,
) -> _SlashSkillCommandResolution | None:
    reference = parse_slash_skill_reference(text)
    if reference is None:
        return None
    try:
        resolved_storage = storage() if callable(storage) else storage or get_or_new_skill_storage()
        skills = resolved_storage.load_skills(enabled_only=False)

        skill = next((candidate for candidate in skills if candidate.name == reference.name), None)
        if skill is None:
            return None
        if not skill.enabled:
            return _SlashSkillCommandResolution(failure_message=f"Skill `/{reference.name}` is installed but disabled. Enable it before using slash activation.")
        if available_skills is not None and reference.name not in available_skills:
            return _SlashSkillCommandResolution(failure_message=f"Skill `/{reference.name}` is not available for this agent.")

        return _SlashSkillCommandResolution(route_to_chat=True)
    except Exception as exc:
        logger.exception("[Manager] failed to resolve slash skill command")
        raise SlashSkillCommandResolutionError("Failed to resolve slash skill command. Please check the skill configuration.") from exc
