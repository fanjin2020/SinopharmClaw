"""mem0 backend config -- parses and validates ``backend_config``.

Follows the noop-template pattern: a plain dataclass + ``from_backend_config``.
The host injects ``storage_path`` (and optionally ``should_keep_hidden_message``)
into every backend's config dict; those keys are accepted and ignored. Any
OTHER unknown key is rejected -- a typo in persistent-state config must fail
fast, not silently fall back to defaults.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from typing import Any
from urllib.parse import urlsplit

#:主机厂注入 backend_config 的键。被接受并被忽略。
_HOST_INJECTED_KEYS = frozenset({"storage_path", "should_keep_hidden_message"})

_STARTUP_POLICIES = frozenset({"fail_fast", "tolerate"})
_READ_POLICIES = frozenset({"fail_open", "fail_closed"})
_WRITE_POLICIES = frozenset({"log_and_drop", "raise"})


def _number[T](cfg: dict[str, Any], key: str, default: T, cast: Callable[[Any], T]) -> T:
    """Read a numeric knob, treating a value-less key as unset.

    ``top_k:`` with nothing after it in YAML arrives as ``None``, and the range
    checks below never see it: ``int(None)`` raises ``TypeError`` from inside
    backend construction without naming the knob or the file. A key carrying no
    value keeps its default -- the same line ``failure_policy`` and
    ``allow_insecure_http`` already draw -- and a value that cannot be cast is
    reported as the config mistake it is. Numeric strings keep working, because
    that is what ``int``/``float`` already accept.
    """
    value = cfg.get(key, default)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise ValueError(f"mem0 {key} must be a number, got {type(value).__name__}") from None


@dataclass(frozen=True)
class Mem0Config:
    """Validated knobs for the mem0 HTTP backend."""

    #: 环境变量名称， 持有 mem0 API 键。
    # 键: 本身从未出现在 config.yaml 中。
    api_key_env: str = "MEM0_API_KEY"
    #: mem0平台 API root; 指向自托管服务器上为-prem.
    base_url: str = "https://api.mem0.ai"
    #: 允许在平话版上发送 API 的令牌
    # HTTP。 仅用于: 信任的本地开发网络。
    allow_insecure_http: bool = False
    #: 由 get_context /默认搜索宽度 (1-1000)注入的最大记忆。
    top_k: int = 8
    #:搜索结果的最低相关性分(mem0 `threshold`, 0-1.
    score_threshold: float = 0.1
    #: 注射文本上硬盖由 get_context 返回。 包
    # 含: 不匹配整段的记忆被跳过( 输入边界时会发生突起)。
    max_injection_chars: int = 12000
    #: 请求 HTTP 超时数秒。
    timeout_seconds: float = 10.0
    #:" fail_fast "=验证 from_config 中;"分子"=推迟使用。
    startup_policy: str = "fail_fast"
    #: " fail_open " =召回错误不注入任何信息，并持续;
    #: " fail_closed "=召回错误上升 MemoryManagerError.
    read_policy: str = "fail_open"
    #: " log_and_drop " = 记录并删除了(最多一次);
    #:"取出"=作错升起 MemoryManagerError.
    write_policy: str = "log_and_drop"

    @classmethod
    def from_backend_config(cls, backend_config: dict[str, Any] | None) -> Mem0Config:
        cfg = dict(backend_config or {})
        failure_policy = cfg.pop("failure_policy", {}) or {}
        unknown = (
            set(cfg)
            - {
                "api_key_env",
                "base_url",
                "allow_insecure_http",
                "top_k",
                "score_threshold",
                "max_injection_chars",
                "timeout_seconds",
                "startup_policy",
            }
            - _HOST_INJECTED_KEYS
        )
        if unknown:
            raise ValueError(f"mem0 backend_config has unknown keys: {sorted(unknown)}")
        if not isinstance(failure_policy, dict):
            raise ValueError("mem0 failure_policy must be a mapping {read, write}")
        unknown_fp = set(failure_policy) - {"read", "write"}
        if unknown_fp:
            raise ValueError(f"mem0 failure_policy has unknown keys: {sorted(unknown_fp)}")
        allow_insecure_http = cfg.get("allow_insecure_http", False)
        if not isinstance(allow_insecure_http, bool):
            raise ValueError("mem0 allow_insecure_http must be a boolean")

        config = cls(
            api_key_env=str(cfg.get("api_key_env", "MEM0_API_KEY")),
            base_url=str(cfg.get("base_url", "https://api.mem0.ai")).rstrip("/"),
            allow_insecure_http=allow_insecure_http,
            top_k=_number(cfg, "top_k", 8, int),
            score_threshold=_number(cfg, "score_threshold", 0.1, float),
            max_injection_chars=_number(cfg, "max_injection_chars", 12000, int),
            timeout_seconds=_number(cfg, "timeout_seconds", 10.0, float),
            startup_policy=str(cfg.get("startup_policy", "fail_fast")),
            read_policy=str(failure_policy.get("read", "fail_open")),
            write_policy=str(failure_policy.get("write", "log_and_drop")),
        )
        if config.startup_policy not in _STARTUP_POLICIES:
            raise ValueError(f"mem0 startup_policy must be one of {sorted(_STARTUP_POLICIES)}")
        if config.read_policy not in _READ_POLICIES:
            raise ValueError(f"mem0 failure_policy.read must be one of {sorted(_READ_POLICIES)}")
        if config.write_policy not in _WRITE_POLICIES:
            raise ValueError(f"mem0 failure_policy.write must be one of {sorted(_WRITE_POLICIES)}")
        if not 1 <= config.top_k <= 1000:
            raise ValueError("mem0 top_k must be in [1, 1000]")
        if not 0.0 <= config.score_threshold <= 1.0:
            raise ValueError("mem0 score_threshold must be in [0, 1]")
        if config.max_injection_chars <= 0:
            raise ValueError("mem0 max_injection_chars must be positive")
        if not isfinite(config.timeout_seconds) or config.timeout_seconds <= 0:
            raise ValueError("mem0 timeout_seconds must be a finite value > 0")
        if not config.api_key_env.strip():
            raise ValueError("mem0 api_key_env must be a non-empty env var name")
        parsed_base_url = urlsplit(config.base_url)
        if parsed_base_url.scheme not in {"http", "https"} or not parsed_base_url.netloc:
            raise ValueError("mem0 base_url must be an absolute http:// or https:// URL")
        if parsed_base_url.scheme == "http" and not config.allow_insecure_http:
            raise ValueError("mem0 base_url must use https:// because it carries the API key; set allow_insecure_http: true only for trusted local development")
        return config

    def resolve_api_key(self) -> str:
        """Read the API key from the configured environment variable."""
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise ValueError(f"mem0 API key missing: environment variable {self.api_key_env} is unset or empty")
        return key
