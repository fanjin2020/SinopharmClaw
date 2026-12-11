"""Honcho backend config — parses ``backend_config`` (see noop/config.py for the golden rule).

The backend receives everything through the ABC method args and this dict; it
imports nothing from deer-flow. Self-hosted Honcho commonly runs auth-less over
plain HTTP; a configured ``api_key`` over plain HTTP requires the explicit
``allow_insecure_http: true`` opt-in (same posture as the mem0 backend).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from typing import Any
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def sanitize_id(raw: str) -> str:
    """Map an arbitrary string onto Honcho's id grammar (``^[a-zA-Z0-9_-]+$``; grammar allows up to 100, capped here at 64)."""
    return _ID_RE.sub("-", str(raw)).strip("-")[:64]


def _mapping(value: Any, name: str) -> dict[str, Any]:
    """Narrow an operator-supplied nested value to a mapping.

    Falsy values (absent key, YAML null, ``{}``, ``""``) mean "unset" and keep
    the default. A truthy non-mapping — a bare string, a YAML list — is a
    config mistake, and naming the key here beats the ``AttributeError`` that
    ``.get``/``.items`` would otherwise raise inside backend construction. The
    mem0 and OpenViking backends already report these keys as ``ValueError``.
    """
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Honcho backend: {name} must be a mapping, got {type(value).__name__}")
    return value


def _number[T](cfg: dict[str, Any], key: str, default: T, cast: Callable[[Any], T]) -> T:
    """Narrow an operator-supplied numeric knob.

    Falsy values (absent key, YAML null, empty string) mean "unset" and keep the
    default — the same line ``_mapping`` draws above. Anything else that cannot be
    cast is a config mistake, and naming the key here beats the ``TypeError`` that
    ``float(None)`` or ``int({...})`` raise from inside backend construction
    without mentioning which knob or which file is wrong. Numeric strings keep
    working, because that is what ``float``/``int`` already accept.
    """
    value = cfg.get(key, default)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise ValueError(f"Honcho backend: {key} must be a number, got {type(value).__name__}") from None


def _bool(cfg: dict[str, Any], key: str, default: bool) -> bool:
    """Narrow an operator-supplied boolean knob.

    ``AppConfig.resolve_env_variables`` substitutes a ``$VAR`` reference with
    the raw environment string, and a quoted YAML scalar stays a string, so a
    configured ``false`` can arrive as ``"false"``. Truthiness would read that
    as ``True`` -- for ``allow_insecure_http`` it silently opts into sending the
    API key over plaintext HTTP. ``TypeAdapter(bool)`` reads the literal with
    Pydantic's boolean vocabulary instead (``true``/``t``/``y``/``yes``/``on``/
    ``1`` and their false counterparts, case-insensitive), the same vocabulary
    the sandbox providers accept (see the tenki ``sticky`` knob), and the knob
    is named in the error, so a typo fails at config load instead of degrading
    to ``True``.
    """
    value = cfg.get(key, default)
    if value is None:
        return default
    try:
        return TypeAdapter(bool).validate_python(value)
    except ValidationError:
        raise ValueError(f"Honcho backend: {key} must be a boolean, got {type(value).__name__}") from None


def _parse_override_map(cfg: dict[str, Any], key: str) -> dict[str, str]:
    """Overrides map raw user ids to explicit workspace/peer ids; an empty or
    null VALUE is always a config mistake (empty string is falsy and would
    silently fall through to the default derivation; YAML null would stringify
    into an id literally named "None"), so fail fast at parse time."""
    out: dict[str, str] = {}
    for k, v in _mapping(cfg.get(key), key).items():
        if v is None or not str(v).strip():
            raise ValueError(f"Honcho backend: {key}[{k!r}] has an empty value; remove the entry or set a non-empty id.")
        out[str(k)] = str(v)
    return out


@dataclass
class HonchoConfig:
    base_url: str = "http://localhost:8000"
    api_key: str | None = None
    workspace_prefix: str = "deerflow-u-"
    workspace_overrides: dict[str, str] = field(default_factory=dict)
    user_peer_overrides: dict[str, str] = field(default_factory=dict)
    assistant_peer: str = "deerflow"
    timeout_seconds: float = 10.0
    connect_timeout_seconds: float = 3.0
    message_char_limit: int = 8000
    max_injection_chars: int = 6000
    allow_insecure_http: bool = False
    read_fail_closed: bool = False
    storage_path: str = ""

    def __post_init__(self) -> None:
        # 无计划或非http值不是相对地址: httpx将" localhost:8000)
        # "变成"假" localhost:",所以以后每次请求
        # 失败，而网关启动时则保持绿色。 under a 权威没有主机("
        # http: // "," http://:8000 ")是同一被接受的
        # -现在，死后形状，所以警卫读取主机名而不是netloc. Mem0和
        # OpenViking 后端已经拒绝这种形状。 README.md 和
        # HonchoMemoryManager. from_config 都承诺过一个坏 URL 快失败。
        parsed_base_url = urlsplit(self.base_url)
        if parsed_base_url.scheme not in {"http", "https"} or not parsed_base_url.hostname:
            raise ValueError("Honcho backend: base_url must be an absolute http:// or https:// URL")
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Honcho backend: timeout_seconds must be a finite value > 0")
        if not isfinite(self.connect_timeout_seconds) or self.connect_timeout_seconds <= 0:
            raise ValueError("Honcho backend: connect_timeout_seconds must be a finite value > 0")
        # add() 和 get_context() 使用 text[:n] 截断。n 为 0 时结
        # 果为空，负数采用 Python 切片语义，例如 n == -1 对应 text[:-1]。
        if self.message_char_limit <= 0:
            raise ValueError("Honcho backend: message_char_limit must be > 0")
        if self.max_injection_chars <= 0:
            raise ValueError("Honcho backend: max_injection_chars must be > 0")

    @classmethod
    def from_backend_config(cls, backend_config: dict[str, Any] | None) -> HonchoConfig:
        cfg = dict(backend_config or {})
        failure_policy = _mapping(cfg.get("failure_policy"), "failure_policy")
        base_url = str(cfg.get("base_url", "http://localhost:8000")).rstrip("/")
        api_key = cfg.get("api_key") or None
        allow_insecure = _bool(cfg, "allow_insecure_http", False)
        # 解析出的方案，不是从("http: // "):一个呼叫者可以写出" HTTP:
        # //internal:: 8000)",而urlsplit/httpx都
        # 把这当作平平话 HTTP,所以一个对大小写敏感的前缀测试会泄露未加密的密钥。
        if api_key and urlsplit(base_url).scheme == "http" and not allow_insecure:
            raise ValueError("Honcho backend: api_key over plain http requires backend_config.allow_insecure_http: true (the key would be sent unencrypted). Use https, or set the opt-in for local development.")
        return cls(
            base_url=base_url,
            api_key=api_key,
            workspace_prefix=str(cfg.get("workspace_prefix", "deerflow-u-")),
            workspace_overrides=_parse_override_map(cfg, "workspace_overrides"),
            user_peer_overrides=_parse_override_map(cfg, "user_peer_overrides"),
            assistant_peer=str(cfg.get("assistant_peer", "deerflow")),
            timeout_seconds=_number(cfg, "timeout_seconds", 10.0, float),
            connect_timeout_seconds=_number(cfg, "connect_timeout_seconds", 3.0, float),
            message_char_limit=_number(cfg, "message_char_limit", 8000, int),
            max_injection_chars=_number(cfg, "max_injection_chars", 6000, int),
            allow_insecure_http=allow_insecure,
            read_fail_closed=str(failure_policy.get("read", "")).lower() == "fail_closed",
            storage_path=str(cfg.get("storage_path") or ""),
        )
