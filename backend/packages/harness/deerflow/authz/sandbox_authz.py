"""Sandbox execution authorization gate.

Checks ``authorize("sandbox", "execute")`` before sandbox use so a role-scoped
policy can deny sandbox execution entirely. On deny, a
:class:`~deerflow.sandbox.exceptions.SandboxAuthorizationError` propagates up
through the tool's execution; the agent's tool-error handling converts it to a
friendly ``ToolMessage`` ("sandbox not permitted for your role") rather than
crashing the run (RFC §9).

Mirrors the Principal/provider pattern of ``apply_tool_authorization``
(``tool_filter.py``) and ``_authorize_model_name`` (``lead_agent/agent.py``)
so the sandbox path shares one identity source with the tool and model paths.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from deerflow.authz.principal import build_principal_from_context
from deerflow.authz.provider import AuthorizationProvider, AuthzDecision, AuthzRequest, Principal
from deerflow.authz.runtime import construct_authorization_provider, resolve_authorization_provider, resolve_authorization_provider_spec
from deerflow.config.app_config import AppConfig
from deerflow.sandbox.exceptions import SandboxAuthorizationError

logger = logging.getLogger(__name__)


def safe_app_config() -> AppConfig | None:
    """Load the global AppConfig, returning None when unavailable.

    Authorization can only be enabled via config, so no readable config ⇒ the
    sandbox gate is a no-op (``authorize_sandbox_execution`` treats a ``None``
    app_config the same as ``authorization.enabled: false``). This keeps the
    gate safe in environments without a ``config.yaml`` (e.g. CI runners and
    direct-call tests) where ``get_app_config`` would raise ``FileNotFoundError``.
    """
    try:
        from deerflow.config import get_app_config

        return get_app_config()
    except Exception:
        logger.debug("App config unavailable; sandbox:execute gate is a no-op", exc_info=True)
        return None


async def safe_app_config_async() -> AppConfig | None:
    """Load AppConfig without running config file I/O on the event loop."""
    return await asyncio.to_thread(safe_app_config)


# 沙箱是一个单一共享资源(执行环境),而不是像工具/模型/技能这样的命名目录。
# 因此，目标是一个“*”的监控器，意思是“The 沙箱整个“; RBAC
# ``allow: ["*"]`` / ``allow: true`` 允许它，
# ``allow: []`` / ``allow: false`` 否认吧
_SANDBOX_TARGET = "*"


def _resolve_authorization_inputs(
    *,
    context: Mapping[str, Any],
    app_config: AppConfig | None,
) -> tuple[AuthorizationProvider, Any, Principal] | None:
    """Resolve the enabled provider and principal shared by both call paths."""
    # 防摩克/ SimpleNamespace app_config 在不携带真相
    # AuthorizationConfig.. 得到tr所避免 AttributeError 和 ``is not True``
    # 身份检查所避免的有真相模拟属性(英语:mirrors
    # filter_available_skills_by_authorization in skill_filter.py ).
    authz_config = getattr(app_config, "authorization", None)
    if authz_config is None or getattr(authz_config, "enabled", None) is not True:
        return None

    # 提供方 * 决议*失败是同一项决定 fail_closed /
    # fail_open 作为授权()错误——此处的原始
    # ValueError 将实际上否认 fail_open (倒数语义)).
    try:
        provider = resolve_authorization_provider(authz_config)
    except Exception:
        logger.warning("Failed to resolve authorization provider for sandbox:execute", exc_info=True)
        if authz_config.fail_closed:
            raise SandboxAuthorizationError() from None
        # 失败打开: 尽管解析出错误， 允许沙箱使用。
        return None
    if provider is None:
        return None

    principal = build_principal_from_context(context, default_role=authz_config.default_role)
    return provider, authz_config, principal


async def _resolve_authorization_inputs_async(
    *,
    context: Mapping[str, Any],
    app_config: AppConfig | None,
) -> tuple[AuthorizationProvider, Any, Principal] | None:
    """Discover off-loop, then construct custom providers on this event loop."""
    authz_config = getattr(app_config, "authorization", None)
    if authz_config is None or getattr(authz_config, "enabled", None) is not True:
        return None

    try:
        if getattr(authz_config, "provider", None) is None:
            # 没有模块可导入。 保存同步解析器的
            # 缺失提供方验证， 而不需要工人跳。
            provider = resolve_authorization_provider(authz_config)
        else:
            spec = await asyncio.to_thread(resolve_authorization_provider_spec, authz_config)
            # Async 提供方可能在 _init_中创建回路-affine客户端。
            provider = construct_authorization_provider(spec, authz_config)
    except Exception:
        logger.warning("Failed to resolve authorization provider for sandbox:execute", exc_info=True)
        if authz_config.fail_closed:
            raise SandboxAuthorizationError() from None
        return None
    if provider is None:
        return None

    principal = build_principal_from_context(context, default_role=authz_config.default_role)
    return provider, authz_config, principal


def _authorization_request(principal: Principal) -> AuthzRequest:
    return AuthzRequest(principal=principal, resource="sandbox", action="execute", target=_SANDBOX_TARGET)


def _enforce_decision(decision: AuthzDecision, *, principal: Principal, method_name: str) -> None:
    if not isinstance(decision, AuthzDecision):
        raise TypeError(f"AuthorizationProvider.{method_name} must return AuthzDecision")
    if not decision.allow:
        raise SandboxAuthorizationError(role=principal.role)


def authorize_sandbox_execution(*, context: Mapping[str, Any], app_config: AppConfig | None) -> None:
    """Synchronously check ``authorize("sandbox", "execute")`` before use.

    ``app_config=None`` (unreadable config) is treated the same as
    ``authorization.enabled: false`` — a no-op. On deny (or provider error
    with ``fail_closed``), raises :class:`SandboxAuthorizationError`; on
    provider error with fail-open, returns silently (legacy allow behavior).
    """
    inputs = _resolve_authorization_inputs(context=context, app_config=app_config)
    if inputs is None:
        return
    provider, authz_config, principal = inputs

    try:
        decision = provider.authorize(_authorization_request(principal))
        _enforce_decision(decision, principal=principal, method_name="authorize")
    except SandboxAuthorizationError:
        raise
    except Exception:
        logger.warning("Authorization provider failed while checking sandbox:execute", exc_info=True)
        if authz_config.fail_closed:
            raise SandboxAuthorizationError(role=principal.role)
        # 已失效打开:尽管提供方有错误，仍允许沙箱使用。
        return


async def authorize_sandbox_execution_async(*, context: Mapping[str, Any], app_config: AppConfig | None) -> None:
    """Asynchronously check ``authorize("sandbox", "execute")`` before use.

    Provider discovery may import a custom module, so it runs off the event
    loop. Provider construction stays on the event loop because a valid async
    provider may create loop-affine clients in ``__init__``.
    """
    context_snapshot = dict(context)
    inputs = await _resolve_authorization_inputs_async(
        context=context_snapshot,
        app_config=app_config,
    )
    if inputs is None:
        return
    provider, authz_config, principal = inputs

    try:
        decision = await provider.aauthorize(_authorization_request(principal))
        _enforce_decision(decision, principal=principal, method_name="aauthorize")
    except SandboxAuthorizationError:
        raise
    except Exception:
        logger.warning("Authorization provider failed while checking sandbox:execute", exc_info=True)
        if authz_config.fail_closed:
            raise SandboxAuthorizationError(role=principal.role)
        # 已失效打开:尽管提供方有错误，仍允许沙箱使用。
        return
