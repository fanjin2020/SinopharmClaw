"""Shared helpers for turning conversations into memory update inputs."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from copy import copy
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

_UPLOAD_BLOCK_RE = re.compile(r"<current_uploads>[\s\S]*?</current_uploads>\n*", re.IGNORECASE)

_PATTERN_CACHE: dict[tuple[str, str | None], list[re.Pattern[str]]] = {}


def load_patterns(name: str, *, patterns_dir: str | None = None) -> list[re.Pattern[str]]:
    """Load and compile signal patterns from a YAML file.

    ``name`` is ``"correction"`` or ``"reinforcement"``. ``patterns_dir``
    overrides the bundled ``core/message_patterns/`` directory; ``None`` (the
    default) loads the bundled defaults, which mirror the pre-externalization
    hardcoded patterns so zero-config behavior is unchanged. Compiled patterns
    are cached per ``(name, patterns_dir)``.

    Each YAML list entry is either a string (compiled with no flags) or a
    mapping ``{pattern: <regex>, flags: [...]}`` where ``flags`` may contain
    ``"ignorecase"``. Raises ``ValueError`` for invalid YAML, a non-list
    top-level value, or an invalid regex (all with the file path in the message).
    For explicit *patterns_dir*: missing files raise ``FileNotFoundError``;
    unreadable files (OSError) are re-raised. Malformed entries and unknown flag
    names are skipped with a WARNING. For bundled defaults (*patterns_dir* is
    ``None``): missing/unreadable files log a WARNING and return ``[]``
    (packaging bug, not a configuration error).
    """
    cache_key = (name, patterns_dir)
    cached = _PATTERN_CACHE.get(cache_key)
    if cached is not None:
        return cached

    base = Path(patterns_dir) if patterns_dir else Path(__file__).parent / "message_patterns"
    path = base / f"{name}.yaml"
    if not path.exists():
        if patterns_dir is not None:
            raise FileNotFoundError(f"Signal patterns file not found: {path}")
        logger.warning("Signal patterns file not found (%s); %s detection disabled.", path, name)
        _PATTERN_CACHE[cache_key] = []
        return []

    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or []
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML in {path}: {e}") from e
    except OSError as e:
        if patterns_dir is not None:
            raise OSError(f"Failed to read signal patterns file {path}: {e}") from e
        logger.warning("Failed to read signal patterns %s: %s; %s detection disabled.", path, e, name)
        _PATTERN_CACHE[cache_key] = []
        return []

    if not isinstance(data, list):
        raise ValueError(f"Signal patterns file {path} must contain a list, not {type(data).__name__}")

    compiled: list[re.Pattern[str]] = []
    for i, entry in enumerate(data):
        if isinstance(entry, str):
            pattern_text, flag_names = entry, []
        elif isinstance(entry, Mapping):
            pattern_text = entry.get("pattern")
            flag_names = entry.get("flags", []) or []
        else:
            logger.warning("Skipping non-string/non-mapping entry %d in %s (type %s)", i, path, type(entry).__name__)
            continue
        if not isinstance(pattern_text, str) or not pattern_text:
            logger.warning("Skipping entry %d in %s: missing or empty 'pattern'", i, path)
            continue
        flags = 0
        for flag_name in flag_names:
            if flag_name == "ignorecase":
                flags |= re.IGNORECASE
            else:
                logger.warning("Ignoring unknown flag %r in entry %d of %s", flag_name, i, path)
        try:
            compiled.append(re.compile(pattern_text, flags))
        except re.error as e:
            raise ValueError(f"Invalid regex in {path} entry {i}: {e} (pattern={pattern_text!r})") from e

    _PATTERN_CACHE[cache_key] = compiled
    return compiled


def extract_message_text(message: Any) -> str:
    """Extract plain text from message content for filtering and signal detection."""
    content = getattr(message, "content", "")
    if isinstance(content, list):
        text_parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                text_parts.append(part)
            elif isinstance(part, dict):
                text_val = part.get("text")
                if isinstance(text_val, str):
                    text_parts.append(text_val)
        return " ".join(text_parts)
    return str(content)


def _non_empty_str(value: object) -> str | None:
    """Return ``value`` if it is a non-empty (stripped) string, else None."""
    return value if isinstance(value, str) and value.strip() else None


def _is_human_clarification_response(additional_kwargs: Any) -> bool:
    """Return True iff ``additional_kwargs`` carries a well-formed human
    clarification response (a user-authored answer worth remembering).

    Host-agnostic structural mirror of deer-flow's ``read_human_input_response``
    (which the host injects via ``should_keep_hidden_message`` in production):
    a ``human_input_response`` mapping with version 1 + kind
    ``human_input_response``, non-empty source/request_id/value, and (for
    option responses) a non-empty option_id. Malformed/partial payloads return
    False so they are excluded like other hide_from_ui framework messages.
    Kept inline (no host import) so the bare ``filter_messages_for_memory``
    does the right thing standalone and in tests. NOTE: if the
    human_input_response format changes, keep this in sync with
    ``read_human_input_response`` (the production path) -- they must agree.
    """
    if not isinstance(additional_kwargs, Mapping):
        return False
    raw = additional_kwargs.get("human_input_response")
    if not isinstance(raw, Mapping):
        return False
    if raw.get("version") != 1 or raw.get("kind") != "human_input_response":
        return False
    if _non_empty_str(raw.get("source")) is None or _non_empty_str(raw.get("request_id")) is None or _non_empty_str(raw.get("value")) is None:
        return False
    response_kind = raw.get("response_kind")
    if response_kind == "text":
        return True
    if response_kind == "option":
        return _non_empty_str(raw.get("option_id")) is not None
    return False


def filter_messages_for_memory(messages: list[Any], *, should_keep_hidden_message: Any = None) -> list[Any]:
    """Keep only user inputs and final assistant responses for memory updates.

    ``hide_from_ui`` framework messages are skipped, but user-authored
    clarification answers (a well-formed ``human_input_response``) are kept by
    default via a host-agnostic structural check (mirrors deer-flow's
    ``read_human_input_response``). Pass a ``should_keep_hidden_message(
    additional_kwargs) -> bool`` hook to override the keep decision; the host
    injects one delegating to the authoritative ``read_human_input_response``
    in production.
    """
    filtered = []
    skip_next_ai = False
    for msg in messages:
        msg_type = getattr(msg, "type", None)

        if msg_type == "human":
            # 中端输入的隐藏信件( E)e.g. TodoMiddleware.todo_reminder,
            # ViewImageMiddleware, p0
            # DynamicContextMiddleware. -- -- 纪念品)
            # hide_from_ui 永远不能到达记忆更新 LLM ——否则就是框架——内
            # 部文本长期污染记忆 (和p0 —— 记忆) 请求数据可能触发自我放大回路。
            additional_kwargs = getattr(msg, "additional_kwargs", {}) or {}
            if additional_kwargs.get("hide_from_ui"):
                # 框架注入的隐藏信件 TodoMiddleware 提
                # 醒， ViewImage 有效载荷,p0_元自标后卫被
                # 排除在外。 用户授权的澄清答案(一个完善的
                # human_input_response ) ARE 真实内容
                # 值得记住，因此它们默认通过宿主不可知的结构检查保存。
                # 主办单位 ``should_keep_hidden_message``
                # 钩子，在提供时，将覆盖此( 生产) DeerMem 向权威机构
                # 注入一个授权 read_human_input_response).
                if should_keep_hidden_message is not None:
                    keep = should_keep_hidden_message(additional_kwargs)
                else:
                    keep = _is_human_clarification_response(additional_kwargs)
                if not keep:
                    continue
            content_str = extract_message_text(msg)
            if "<current_uploads>" in content_str.lower():
                stripped = _UPLOAD_BLOCK_RE.sub("", content_str).strip()
                if not stripped:
                    skip_next_ai = True
                    continue
                clean_msg = copy(msg)
                clean_msg.content = stripped
                filtered.append(clean_msg)
                skip_next_ai = False
            else:
                filtered.append(msg)
                skip_next_ai = False
        elif msg_type == "ai":
            # 无效/ 提供者- raw 呼叫仍然是工具转折， 而不是最后回复。
            additional_kwargs = getattr(msg, "additional_kwargs", {}) or {}
            if getattr(msg, "tool_calls", None) or getattr(msg, "invalid_tool_calls", None) or additional_kwargs.get("tool_calls") or additional_kwargs.get("function_call"):
                continue
            if skip_next_ai:
                skip_next_ai = False
                continue
            filtered.append(msg)

    return filtered


def detect_correction(messages: list[Any], *, patterns: list[re.Pattern[str]] | None = None) -> bool:
    """Detect explicit user corrections in recent conversation turns.

    ``patterns`` overrides the loaded patterns (useful when the caller has
    already resolved ``DeerMemConfig.patterns_dir``); ``None`` loads the bundled
    defaults via :func:`load_patterns`. The scan window stays ``messages[-6:]``
    (the most recent human turns).
    """
    if patterns is None:
        patterns = load_patterns("correction")
    recent_user_msgs = [msg for msg in messages[-6:] if getattr(msg, "type", None) == "human"]

    for msg in recent_user_msgs:
        content = extract_message_text(msg).strip()
        if content and any(pattern.search(content) for pattern in patterns):
            return True

    return False


def detect_reinforcement(messages: list[Any], *, patterns: list[re.Pattern[str]] | None = None) -> bool:
    """Detect explicit positive reinforcement signals in recent conversation turns.

    ``patterns`` overrides the loaded patterns (useful when the caller has
    already resolved ``DeerMemConfig.patterns_dir``); ``None`` loads the bundled
    defaults via :func:`load_patterns`. The scan window stays ``messages[-6:]``.
    """
    if patterns is None:
        patterns = load_patterns("reinforcement")
    recent_user_msgs = [msg for msg in messages[-6:] if getattr(msg, "type", None) == "human"]

    for msg in recent_user_msgs:
        content = extract_message_text(msg).strip()
        if content and any(pattern.search(content) for pattern in patterns):
            return True

    return False


# 由: func: `detect_signals` 所检测到的信号类。 Names
# comple 符合事实 ``category`` enum
# CORE_CATEGORIES ),所以一个信号可以直接驱动一个提取类提示，除了
# ``reinforcement`` (没有同名分类。它会将提取提示中的偏好/行为映
# 射). 将新信号名称与 CORE_CATEGORIES 同步，然后添加到此处。
SIGNAL_NAMES: tuple[str, ...] = (
    "correction",
    "reinforcement",
    "preference",
    "identity",
    "goal",
    "decision",
)

#: Trailing messages: `detect_signals`
#默认扫描。 这是"最近:转"窗口提取提示和加固
#门是有关。一个呼叫者:有一个不同的问题——预屏 L3 的否决，
#它必须回答一个:整批——通过 ``window=None``.
_SIGNAL_WINDOW = 6


def detect_signals(
    messages: list[Any],
    *,
    patterns_dir: str | None = None,
    window: int | None = _SIGNAL_WINDOW,
) -> set[str]:
    """Detect signal classes in the recent conversation turns.

    Returns the set of signal names whose patterns match a human message among the
    last ``window`` messages (the default 6, the "recent turns" window the
    extraction hints and the reinforcement gate are about). ``window=None`` scans
    every message instead: the pre-screen's L3 veto needs that, because a skip
    consumes the whole post-watermark batch, so an explicit signal anywhere in that
    batch must keep it out of judging -- not only one inside the trailing window.
    This generalizes :func:`detect_correction` / :func:`detect_reinforcement` (which
    remain for backward compatibility) to the full signal set.
    """
    candidates = messages if window is None else messages[-window:]
    recent_user_msgs = [msg for msg in candidates if getattr(msg, "type", None) == "human"]
    if not recent_user_msgs:
        return set()

    hits: set[str] = set()
    for name in SIGNAL_NAMES:
        patterns = load_patterns(name, patterns_dir=patterns_dir)
        if not patterns:
            continue
        for msg in recent_user_msgs:
            content = extract_message_text(msg).strip()
            if content and any(pattern.search(content) for pattern in patterns):
                hits.add(name)
                break
    return hits


# 连连连的人
# 物都剥去,
_TRIVIAL_TRAIL = " \t\n\r.。,，!！?？;；"


def filter_trivial(
    messages: list[Any],
    *,
    patterns: list[re.Pattern[str]] | None = None,
    patterns_dir: str | None = None,
) -> list[Any]:
    """Drop pure-acknowledgment human turns and their AI replies.

    A human turn is "trivial" when its whole (stripped) text matches a trivial
    pattern (e.g. "嗯", "ok", "好的", "谢谢") -- matched via ``fullmatch`` so a
    substantive turn containing "ok" is never dropped. The matched human turn
    and its following assistant reply are both removed (reusing the
    ``skip_next_ai`` discipline from :func:`filter_messages_for_memory`). When
    every turn is trivial, the result is empty, which the caller treats as "do
    not enqueue" (saving an extraction LLM call).
    """
    if patterns is None:
        patterns = load_patterns("trivial", patterns_dir=patterns_dir)
    if not patterns:
        return list(messages)

    result: list[Any] = []
    skip_next_ai = False
    for msg in messages:
        msg_type = getattr(msg, "type", None)
        if msg_type == "human":
            content = extract_message_text(msg).strip().rstrip(_TRIVIAL_TRAIL)
            is_trivial = bool(content) and any(pattern.fullmatch(content) for pattern in patterns)
            if is_trivial:
                skip_next_ai = True
                continue
            result.append(msg)
            skip_next_ai = False
        elif msg_type == "ai":
            tool_calls = getattr(msg, "tool_calls", None)
            if not tool_calls:
                if skip_next_ai:
                    skip_next_ai = False
                    continue
                result.append(msg)
    return result
