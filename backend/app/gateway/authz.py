"""Authorization decorators and context for DeerFlow.

Inspired by LangGraph Auth system: https://github.com/langchain-ai/langgraph/blob/main/libs/sdk-py/langgraph_sdk/auth/__init__.py

**Usage:**

1. Use ``@require_auth`` on routes that need authentication
2. Use ``@require_permission("resource", "action", filter_key=...)`` for permission checks
3. The decorator chain processes from bottom to top

**Example:**

    @router.get("/{thread_id}")
    @require_auth
    @require_permission("threads", "read", owner_check=True)
    async def get_thread(thread_id: str, request: Request):
        # User is authenticated and has threads:read permission
        ...

**Permission Model:**

- threads:read   - View thread
- threads:write  - Create/update thread
- threads:delete - Delete thread
- runs:create   - Run agent
- runs:read     - View run
- runs:cancel   - Cancel run
- memory:read   - View memory data/config
- memory:write  - Modify memory data (create/update/delete facts, import, clear)
- agents:read   - View custom agents and the user profile
- agents:write  - Create/update/delete custom agents and the user profile
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from fastapi import HTTPException, Request

from deerflow.authz.principal import build_principal_from_context
from deerflow.authz.provider import AuthorizationProvider, AuthzDecision, AuthzRequest, Principal
from deerflow.authz.runtime import construct_authorization_provider, resolve_authorization_provider, resolve_authorization_provider_spec
from deerflow.config.authorization_config import AuthorizationConfig

if TYPE_CHECKING:
    from app.gateway.auth.models import User
    from deerflow.config.app_config import AppConfig

P = ParamSpec("P")
T = TypeVar("T")
logger = logging.getLogger(__name__)


# 允许常数
class Permissions:
    """Permission constants for resource:action format."""

    # Threads
    THREADS_READ = "threads:read"
    THREADS_WRITE = "threads:write"
    THREADS_DELETE = "threads:delete"

    # Runs
    RUNS_CREATE = "runs:create"
    RUNS_READ = "runs:read"
    RUNS_CANCEL = "runs:cancel"
    # Projects
    PROJECTS_READ = "projects:read"
    PROJECTS_WRITE = "projects:write"
    PROJECTS_DELETE = "projects:delete"

    # 记忆 (用户数) 记忆数据显示于 /api/memory*)
    MEMORY_READ = "memory:read"
    MEMORY_WRITE = "memory:write"

    # 自定义智能体和每个用户 USER.md 的配置文件 /api/agents *, /api/user-profile
    AGENTS_READ = "agents:read"
    AGENTS_WRITE = "agents:write"


class AuthContext:
    """Authentication context for the current request.

    Stored in request.state.auth after require_auth decoration.

    Attributes:
        user: The authenticated user, or None if anonymous
        permissions: List of permission strings (e.g., "threads:read")
    """

    __slots__ = ("user", "permissions")

    def __init__(self, user: User | None = None, permissions: list[str] | None = None):
        self.user = user
        self.permissions = permissions or []

    @property
    def is_authenticated(self) -> bool:
        """Check if user is authenticated."""
        return self.user is not None

    def has_permission(self, resource: str, action: str) -> bool:
        """Check if context has permission for resource:action.

        Args:
            resource: Resource name (e.g., "threads")
            action: Action name (e.g., "read")

        Returns:
            True if user has permission
        """
        permission = f"{resource}:{action}"
        return permission in self.permissions

    def require_user(self) -> User:
        """Get user or raise 401.

        Raises:
            HTTPException 401 if not authenticated
        """
        if not self.user:
            raise HTTPException(status_code=401, detail="Authentication required")
        return self.user


def get_auth_context(request: Request) -> AuthContext | None:
    """Get AuthContext from request state."""
    return getattr(request.state, "auth", None)


def require_cancel_permission_if(request: Request, can_cancel: bool) -> None:
    """Require ``runs:cancel`` when a request carries cancel capability.

    Cancel capability reaches the run lifecycle through more than the dedicated
    cancel route: ``?action=interrupt|rollback`` on the join-stream entry and
    ``multitask_strategy=interrupt|rollback`` on run creation both terminate an
    already-active run. A credential whose scopes omit ``runs:cancel`` (e.g. a
    create- or read-only PAT) must not reach any of those paths, and
    decorators cannot express query- or body-parameter-conditional
    permissions, so callers apply this check where the capability is known.

    ``request.state.auth`` may be absent in middleware-less compositions
    (unit-test stubs, auth-disabled startup); the shipped Gateway always
    stamps it via ``AuthMiddleware`` before handlers run.
    """
    if not can_cancel:
        return
    auth = getattr(request.state, "auth", None)
    if auth is not None and not auth.has_permission("runs", "cancel"):
        raise HTTPException(status_code=403, detail="Permission denied: runs:cancel")


_ALL_PERMISSIONS: list[str] = [
    Permissions.THREADS_READ,
    Permissions.THREADS_WRITE,
    Permissions.THREADS_DELETE,
    Permissions.RUNS_CREATE,
    Permissions.RUNS_READ,
    Permissions.RUNS_CANCEL,
    Permissions.MEMORY_READ,
    Permissions.MEMORY_WRITE,
    Permissions.AGENTS_READ,
    Permissions.AGENTS_WRITE,
    Permissions.PROJECTS_READ,
    Permissions.PROJECTS_WRITE,
    Permissions.PROJECTS_DELETE,
]


def _make_test_request_stub() -> Any:
    """Create a minimal request-like object for direct unit calls.

    Used when decorated route handlers are invoked without FastAPI's
    request injection. Includes fields accessed by auth helpers.
    """
    return SimpleNamespace(state=SimpleNamespace(), cookies={}, _deerflow_test_bypass_auth=True)


def _get_route_authorization_config() -> AuthorizationConfig:
    """Return the hot-reloaded authorization config for this request.

    Falls back to a disabled config when AppConfig is not available (e.g. test
    environments without a config.yaml), preserving legacy all-permissions behavior.
    ``get_app_config()`` stats and hashes ``config.yaml`` and
    ``extensions_config.json`` on every call, so async request paths use
    :func:`_route_authorization_config_async`.
    """
    from deerflow.config.app_config import get_app_config

    try:
        return get_app_config().authorization
    except (FileNotFoundError, RuntimeError):
        return AuthorizationConfig()


async def _route_authorization_config_async() -> AuthorizationConfig:
    """Off-loop :func:`_get_route_authorization_config` for async request paths."""
    return await asyncio.to_thread(_get_route_authorization_config)


# ---提供方缓存 W1 / F1 --由配置对象身份(id)
# 键入，所以昂贵 model_dump 的签名只在
# get_app_config ()返回新对象(热重载)时才重制。
_route_provider_cache: dict[str, AuthorizationProvider] = {}
_route_provider_config_id: int | None = None
_route_provider_config_sig: str | None = None


def assignable_role_names() -> set[str]:
    """Role names an operator may assign via the admin role-assignment API.

    Always includes the built-ins ("admin", "user"); when the built-in RBAC
    provider is configured, its declared ``roles`` keys join the set — that is
    what makes custom roles like ``guest`` reachable for real users (RFC
    #4063 / issue #3462 gap 2). Custom providers have no enumerable role
    surface, so only the built-ins are assignable under them; the Gateway
    route guards remain the enforcement point either way.
    """
    from app.gateway.internal_auth import INTERNAL_SYSTEM_ROLE

    names = {"admin", "user"}
    try:
        config = _get_route_authorization_config()
        if config.enabled is True:
            provider = _get_cached_route_provider(config)
            known = getattr(provider, "known_roles", None)
            if isinstance(known, frozenset):
                names.update(r for r in known if isinstance(r, str) and r and r != INTERNAL_SYSTEM_ROLE)
    except Exception:
        logger.warning("Failed to resolve configured role names for assignment", exc_info=True)
    return names


def _get_cached_route_provider(config: AuthorizationConfig) -> AuthorizationProvider | None:
    """Resolve (or reuse) the authorization provider for route permissions.

    The provider is cached per config object identity. When ``get_app_config()``
    returns a new object (hot-reload), the signature is recomputed and compared;
    only an actual content change triggers re-resolution. This avoids calling
    ``model_dump()`` on every request — the fast path is a single ``id()`` check.
    """
    global _route_provider_config_id, _route_provider_config_sig, _route_provider_cache

    config_id = id(config)

    # 快路:与上回所保存的相容对象相同 ~ 提供方。
    if config_id == _route_provider_config_id and _route_provider_cache:
        return _route_provider_cache.get("provider")

    # 配置对象已更改( 热- 重装): 计算签名以检
    # 查内容是否实际更改， 或者仅仅是包装对象身份。
    sig = repr(sorted(config.model_dump().items()))
    if sig == _route_provider_config_sig and _route_provider_cache:
        # 内容相同，对象不同——更新代号，再用提供方。
        _route_provider_config_id = config_id
        return _route_provider_cache.get("provider")

    # 内容被更改(或先调出):重新解为本地先发，再将id
    # + sig + 提供方一起发布，以避开赛事窗口。
    _route_provider_cache.clear()

    provider = resolve_authorization_provider(config)
    if provider is not None:
        _route_provider_cache["provider"] = provider
    _route_provider_config_id = config_id
    _route_provider_config_sig = sig
    return provider


async def resolve_route_permissions(user: User, *, is_internal: bool) -> list[str]:
    """Return the route permissions granted to an authenticated user.

    Disabled authorization preserves the legacy all-permissions behavior.
    When enabled, every registered ``resource:action`` permission is evaluated
    independently so a provider failure affects only the route being checked.
    Provider instances are cached per config signature (hot-reload safe).
    The config is read in a worker: ``AuthMiddleware`` calls this for every
    authenticated request.
    """
    config = await _route_authorization_config_async()
    if config.enabled is not True:
        return list(_ALL_PERMISSIONS)

    try:
        provider = _get_cached_route_provider(config)
        if provider is None:
            raise ValueError("authorization is enabled but provider resolution returned None")
    except Exception:
        logger.warning("Failed to resolve authorization provider for Gateway routes", exc_info=True)
        return [] if config.fail_closed else list(_ALL_PERMISSIONS)

    # 与阶段一B的工具路径相适应:内部呼叫者 IM 频道工作人员调度器
    # 有 system_role ="内部",这并非真实角色 RBAC.
    # 照着 default_role,照出 inject_authenticated_user_context,
    # 即为没有确定主人的内部呼叫者提供 user_role。
    from app.gateway.internal_auth import INTERNAL_SYSTEM_ROLE

    user_role = getattr(user, "system_role", None)
    if user_role == INTERNAL_SYSTEM_ROLE:
        user_role = None

    principal = build_principal_from_context(
        {
            "user_id": str(user.id),
            "user_role": user_role,
            "oauth_provider": getattr(user, "oauth_provider", None),
            "oauth_id": getattr(user, "oauth_id", None),
            "is_internal": is_internal,
        },
        default_role=config.default_role,
    )

    # 以平行方式评价所有权限 W2。
    async def _evaluate(permission: str) -> str | None:
        _, action = permission.split(":", maxsplit=1)
        request = AuthzRequest(
            principal=principal,
            resource="route",
            action=action,
            target=permission,
        )
        try:
            decision = await provider.aauthorize(request)
            if not isinstance(decision, AuthzDecision):
                raise TypeError("AuthorizationProvider.aauthorize must return AuthzDecision")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "Authorization provider failed while evaluating route permission %s",
                permission,
                exc_info=True,
            )
            return permission if not config.fail_closed else None
        return permission if decision.allow else None

    results = await asyncio.gather(*[_evaluate(p) for p in _ALL_PERMISSIONS])
    return [p for p in results if p is not None]


async def resolve_route_permissions_for_request(request: Request, user: Any) -> list[str]:
    """Resolve the effective route permissions for a request's authenticated user.

    Public wrapper pairing ``resolve_route_permissions`` with the internal-caller
    heuristics of ``_is_internal_caller`` (auth source, synthetic internal role,
    internal auth header), so middleware-less consumers resolve exactly what
    ``_authenticate`` resolves and the two cannot drift apart.
    """
    return await resolve_route_permissions(user, is_internal=_is_internal_caller(request, user))


class _AuthorizationUnavailable(Exception):
    """Raised internally when the provider cannot be resolved for a route check.

    Carries the ``fail_closed`` flag so the caller can decide between deny-all
    and legacy allow-all without re-reading config.
    """

    def __init__(self, *, fail_closed: bool) -> None:
        self.fail_closed = fail_closed


def _resolve_route_scoped_authorization(user: User, *, is_internal: bool) -> tuple[AuthorizationProvider | None, Principal | None]:
    """Return ``(provider, principal)`` for route-level resource authorization.

    When authorization is disabled, returns ``(None, None)`` so callers can
    short-circuit to legacy behavior (resource visible). When enabled,
    resolves the cached provider and builds a Principal identical to
    ``resolve_route_permissions`` (including the ``INTERNAL_SYSTEM_ROLE``
    → ``None`` pop so internal callers fall under ``default_role``).

    Raises ``_AuthorizationUnavailable`` (carrying the ``fail_closed`` flag)
    when the provider cannot be resolved; callers translate that into the
    appropriate deny response (empty list / 403).
    """
    config = _get_route_authorization_config()
    if config.enabled is not True:
        return None, None

    try:
        provider = _get_cached_route_provider(config)
        if provider is None:
            raise ValueError("authorization is enabled but provider resolution returned None")
    except Exception:
        logger.warning("Failed to resolve authorization provider for route-level resources", exc_info=True)
        raise _AuthorizationUnavailable(fail_closed=config.fail_closed)

    principal = build_principal_from_context(
        _route_authz_context(user, is_internal=is_internal),
        default_role=config.default_role,
    )
    return provider, principal


def resolve_model_authorization(user: User, *, is_internal: bool) -> tuple[AuthorizationProvider | None, Principal | None]:
    """Return ``(provider, principal)`` for model-route authorization.

    Delegates to ``_resolve_route_scoped_authorization``: disabled →
    ``(None, None)``; provider-resolution failure raises
    ``_AuthorizationUnavailable`` (carrying ``fail_closed``).
    """
    return _resolve_route_scoped_authorization(user, is_internal=is_internal)


def authorize_model_use(user: User, model_name: str | None, *, is_internal: bool, app_config: AppConfig) -> None:
    """Enforce model:use for an explicit model or the factory's default model.

    Shared by model details and caller-selected one-shot requests. Explicit
    denies always reject; provider failures honor the configured failure policy.
    """
    if model_name is None:
        if not app_config.models:
            return  # 呼叫者现有的无型号处理方式仍然具有权威性。
        model_name = app_config.models[0].name
    detail = f"Model '{model_name}' is not available for your role"
    try:
        provider, principal = resolve_model_authorization(user, is_internal=is_internal)
    except _AuthorizationUnavailable:
        if app_config.authorization.fail_closed:
            raise HTTPException(status_code=403, detail=detail) from None
        return
    if provider is None or principal is None:
        return
    try:
        decision = provider.authorize(AuthzRequest(principal=principal, resource="model", action="use", target=model_name))
        if not isinstance(decision, AuthzDecision):
            raise TypeError("AuthorizationProvider.authorize must return AuthzDecision")
        allowed = decision.allow
    except Exception:
        logger.warning("Authorization provider failed while checking model:use for %s", model_name, exc_info=True)
        allowed = not app_config.authorization.fail_closed
    if not allowed:
        raise HTTPException(status_code=403, detail=detail)


def resolve_skill_authorization(user: User, *, is_internal: bool) -> tuple[AuthorizationProvider | None, Principal | None]:
    """Return ``(provider, principal)`` for skill-route authorization.

    Same resolution and Principal construction as ``resolve_model_authorization``
    (disabled → ``(None, None)``; provider-resolution failure raises
    ``_AuthorizationUnavailable`` carrying ``fail_closed``). Consumers translate
    that into the appropriate deny response (empty skill listing).
    """
    return _resolve_route_scoped_authorization(user, is_internal=is_internal)


def _route_authz_context(user: User, *, is_internal: bool) -> dict:
    """Build the shared Principal context dict for a request-scoped user.

    Applies the ``INTERNAL_SYSTEM_ROLE → None`` pop so internal callers fall
    under ``default_role`` (mirrors ``inject_authenticated_user_context``).
    Used by ``_resolve_route_scoped_authorization`` (model/skill routes) and
    ``authorize_sandbox_for_request`` so every route-level authorization path
    builds the identity the same way.
    """
    from app.gateway.internal_auth import INTERNAL_SYSTEM_ROLE

    user_role = getattr(user, "system_role", None)
    if user_role == INTERNAL_SYSTEM_ROLE:
        user_role = None
    return {
        "user_id": str(user.id),
        "user_role": user_role,
        "oauth_provider": getattr(user, "oauth_provider", None),
        "oauth_id": getattr(user, "oauth_id", None),
        "is_internal": is_internal,
    }


def authorize_sandbox_for_request(
    user: User,
    *,
    is_internal: bool,
    app_config: AppConfig | None,
) -> None:
    """Check ``sandbox:execute`` for a Gateway request before sandbox acquisition.

    Thin wrapper over the harness-level ``authorize_sandbox_execution`` that
    builds the Principal from the request-scoped ``user`` — the same identity
    construction as ``resolve_model_authorization`` (including the
    ``INTERNAL_SYSTEM_ROLE → None`` pop). Raises
    :class:`~deerflow.sandbox.exceptions.SandboxAuthorizationError` on deny or
    on provider-resolution failure under ``fail_closed``; callers translate
    that into skipping the sandbox sync (not an HTTP error, since the primary
    operation — e.g. file upload — can proceed without it).

    No-op when ``authorization.enabled`` is false.
    """
    from deerflow.authz.sandbox_authz import authorize_sandbox_execution
    from deerflow.sandbox.exceptions import SandboxAuthorizationError

    config = _get_route_authorization_config()
    if config.enabled is not True:
        return

    context = _route_authz_context(user, is_internal=is_internal)

    try:
        authorize_sandbox_execution(
            context=context,
            app_config=app_config,
        )
    except SandboxAuthorizationError:
        raise
    except Exception:
        # 防御深度:提供方分辨率和授权() 错误已经转换为
        # SandboxAuthorizationError (或允许在故障打开下)
        # 内部一层 authorize_sandbox_execution,
        # 所以通常这里只发现配置读出故障 e.g. get_config
        # ()) 在无配置的环境中升起。 这些不能是500。
        # 上传/艺术路线——按 fail_closed 降解。
        logger.warning("Failed to resolve authorization provider for sandbox:execute", exc_info=True)
        if config.fail_closed:
            raise SandboxAuthorizationError(role=context.get("user_role")) from None


# -- --插件资源授权 -- -- —— —— —— —— —— —— —— —— —— —— —— ——
#
# 插件请求路径故意做到 NOT 重新使用路径提供方
# 上面缓存: 缓存是同步的， 构造在调用时内置会话
# 和仅在配置身份上的密钥，所以一个命中无法证明实
# 例属于呼叫者的事件循环。 提供方可能是环亚基(它
# 的) ``__init__``,所以此缓存密钥在
# ``(config signature, loop key)``,
# 并且从不将一个循环所建的实例交给同步调用器或不同的循环。

_PLUGIN_PROVIDER_SYNC_SLOT = object()
#: loop_key → (配置签名， 提供方， 拥有回路或 None 同步槽。
_plugin_provider_cache: dict[object, tuple[str, AuthorizationProvider, asyncio.AbstractEventLoop | None]] = {}


class _PluginAuthorizationUnavailable(Exception):
    """Raised when the plugin provider cannot be resolved for a request.

    Carries ``fail_closed`` so callers choose between deny and legacy allow
    without re-reading config (mirrors ``_AuthorizationUnavailable``).
    """

    def __init__(self, *, fail_closed: bool) -> None:
        self.fail_closed = fail_closed


def _plugin_loaded_config() -> AppConfig | None:
    """The configuration this host is running on, or ``None`` if it has none.

    ``get_app_config()`` re-reads the file on every request (hot reload), so a
    failed read needs the last successfully loaded value to tell a host that has
    no configuration at all from one whose running policy just became
    unreadable.
    """
    from deerflow.config.app_config import peek_loaded_app_config

    return peek_loaded_app_config()


def _plugin_config_failure_fail_closed() -> bool:
    """Failure flag for a plugin decision whose configuration cannot be read.

    * No loaded config: the host never ran on a configuration, and the
      ``config.yaml``-less case returned no gate before reaching this call, so
      this is a file that exists but cannot be read or validated right now. The
      flag that would permit an allow is unreadable, so it fails closed
      (review P1, round 1).
    * A loaded config with authorization disabled: there is no gate to apply.
    * A loaded config with authorization enabled: follow that policy's own
      ``fail_closed`` (``True`` by default), so a host that lost the config it
      is running on answers like any other authorization failure instead of
      reading the loss as "disabled" (review P1, round 2).
    """
    loaded = _plugin_loaded_config()
    if loaded is None:
        return True
    authz_config = getattr(loaded, "authorization", None)
    if getattr(authz_config, "enabled", None) is not True:
        return False
    return getattr(authz_config, "fail_closed", False) is True


def _plugin_app_config() -> AppConfig | None:
    """Read the config snapshot for a plugin decision.

    ``None`` means this host has no configuration file *and* has never loaded
    one, so there is no policy to apply — the same rule the route-scoped gates
    use for environments without a ``config.yaml`` (CI runners, direct-call
    tests, a host that mounts only the plugins router): authorization can only
    be enabled through config.

    A host running on a configuration never reads a failed load as "disabled".
    Both the lost file (a hot reload, an atomic replace, a ConfigMap remount)
    and a file that exists but cannot be read or validated right now propagate,
    so the caller applies the failure policy of the policy it is running on
    (:func:`_plugin_config_failure_fail_closed`).
    """
    from deerflow.config.app_config import get_app_config

    try:
        return get_app_config()
    except FileNotFoundError:
        if _plugin_loaded_config() is None:
            logger.debug("No `config.yaml` and no loaded config; the plugin authorization gate is a no-op", exc_info=True)
            return None
        raise


async def _plugin_app_config_async() -> AppConfig | None:
    """Off-loop :func:`_plugin_app_config` for async request paths."""
    return await asyncio.to_thread(_plugin_app_config)


def _plugin_config_signature(config: AuthorizationConfig) -> str:
    return repr(sorted(config.model_dump().items()))


def _store_plugin_provider(loop_key: object, loop: asyncio.AbstractEventLoop | None, signature: str, provider: AuthorizationProvider) -> None:
    """Publish one entry, dropping entries whose loop has closed (bounded growth)."""
    for key, entry in list(_plugin_provider_cache.items()):
        owner = entry[2]
        if owner is not None and owner.is_closed():
            _plugin_provider_cache.pop(key, None)
    _plugin_provider_cache[loop_key] = (signature, provider, loop)


def _get_cached_plugin_provider_sync(config: AuthorizationConfig) -> AuthorizationProvider:
    """Resolve the provider for sync callers (and FastAPI ``def`` thread-pool workers)."""
    signature = _plugin_config_signature(config)
    cached = _plugin_provider_cache.get(_PLUGIN_PROVIDER_SYNC_SLOT)
    if cached is not None and cached[0] == signature:
        return cached[1]
    provider = resolve_authorization_provider(config)
    if provider is None:
        raise ValueError("authorization is enabled but provider resolution returned None")
    _store_plugin_provider(_PLUGIN_PROVIDER_SYNC_SLOT, None, signature, provider)
    return provider


async def _aget_cached_plugin_provider(config: AuthorizationConfig) -> AuthorizationProvider:
    """Resolve the provider belonging to *this* loop; a miss discovers off-loop."""
    loop = asyncio.get_running_loop()
    loop_key = id(loop)
    signature = _plugin_config_signature(config)
    cached = _plugin_provider_cache.get(loop_key)
    if cached is not None and cached[0] == signature:
        return cached[1]

    if getattr(config, "provider", None) is None:
        # 无可导入。 保存解析器本身的"启用但未配置"错误。
        provider = resolve_authorization_provider(config)
    else:
        spec = await asyncio.to_thread(resolve_authorization_provider_spec, config)
        # 建筑仍停留在调用回路:async 提供方可能在
        # ``__init__`` 中创建回路-affine客户端。
        provider = construct_authorization_provider(spec, config)
    if provider is None:
        raise ValueError("authorization is enabled but provider resolution returned None")
    _store_plugin_provider(loop_key, loop, signature, provider)
    return provider


def _plugin_request_principal(request: Request, authz_config: AuthorizationConfig) -> Principal | None:
    """Build the request-scoped Principal, or ``None`` when the caller is anonymous."""
    user = getattr(getattr(request, "state", None), "user", None)
    if user is None:
        return None
    return build_principal_from_context(
        _route_authz_context(user, is_internal=_is_internal_caller(request, user)),
        default_role=authz_config.default_role,
    )


def resolve_plugin_authorization(request: Request) -> tuple[AuthorizationProvider | None, Principal | None, AppConfig | None]:
    """Return ``(provider, principal, app_config)`` for plugin resources, for sync callers.

    ``provider is None`` means authorization is disabled for this host — the
    caller keeps today's behavior; ``app_config is None`` means there is no
    configuration at all. The same ``app_config`` snapshot that produced the
    provider is returned so the enforcement layer never re-reads the
    configuration. Raises ``_PluginAuthorizationUnavailable`` (carrying
    ``fail_closed``) when the configuration this host is running on became
    unreadable, or when the provider cannot be resolved.
    """
    try:
        app_config = _plugin_app_config()
    except Exception:
        logger.warning("App config unavailable for plugin authorization", exc_info=True)
        raise _PluginAuthorizationUnavailable(fail_closed=_plugin_config_failure_fail_closed()) from None
    if app_config is None:
        return None, None, None
    authz_config = getattr(app_config, "authorization", None)
    if getattr(authz_config, "enabled", None) is not True:
        return None, None, app_config
    try:
        provider = _get_cached_plugin_provider_sync(authz_config)
    except Exception:
        logger.warning("Failed to resolve authorization provider for plugin resources", exc_info=True)
        raise _PluginAuthorizationUnavailable(fail_closed=getattr(authz_config, "fail_closed", False) is True) from None
    return provider, _plugin_request_principal(request, authz_config), app_config


async def aresolve_plugin_authorization(request: Request) -> tuple[AuthorizationProvider | None, Principal | None, AppConfig | None]:
    """Async ``(provider, principal, app_config)`` for plugin resources.

    Never returns the sync slot, and never performs synchronous config loading,
    provider discovery or provider calls on the event loop. The returned
    ``app_config`` is the snapshot the provider was resolved from, so the
    enforcement layer never re-reads the configuration.
    """
    try:
        app_config = await _plugin_app_config_async()
    except Exception:
        logger.warning("App config unavailable for plugin authorization", exc_info=True)
        raise _PluginAuthorizationUnavailable(fail_closed=_plugin_config_failure_fail_closed()) from None
    if app_config is None:
        return None, None, None
    authz_config = getattr(app_config, "authorization", None)
    if getattr(authz_config, "enabled", None) is not True:
        return None, None, app_config
    try:
        provider = await _aget_cached_plugin_provider(authz_config)
    except Exception:
        logger.warning("Failed to resolve authorization provider for plugin resources", exc_info=True)
        raise _PluginAuthorizationUnavailable(fail_closed=getattr(authz_config, "fail_closed", False) is True) from None
    return provider, _plugin_request_principal(request, authz_config), app_config


async def authorize_plugin_action_for_request(request: Request, *, namespace: str, action_name: str) -> None:
    """Authorize a registered plugin action before its handler runs (O2).

    Returns normally when the action is permitted (or authorization is
    disabled); raises ``HTTPException(403)`` on deny, and on a provider
    resolution failure under ``fail_closed``.
    """
    from deerflow.authz.plugin_authz import PluginAuthorizationError, aenforce_plugin_action

    try:
        provider, principal, app_config = await aresolve_plugin_authorization(request)
    except _PluginAuthorizationUnavailable as unavailable:
        if unavailable.fail_closed:
            raise _plugin_action_denied() from None
        return
    if provider is None:
        # 授权被禁:今天的行为。
        return
    try:
        await aenforce_plugin_action(
            principal=principal,
            app_config=app_config,
            namespace=namespace,
            action_name=action_name,
            provider=provider,
        )
    except PluginAuthorizationError as error:
        raise _plugin_action_denied() from error


def _plugin_action_denied() -> HTTPException:
    return HTTPException(status_code=403, detail="Plugin action not permitted for your role.")


@dataclass(slots=True)
class SandboxRequestLease:
    """One Gateway request's process-local use of a sandbox client."""

    sandbox: object | None
    sandbox_id: str | None
    denied: bool
    owner_id: str | None
    provider: object | None

    async def release(self) -> None:
        """Drop the request holder without bypassing concurrent executions."""
        if self.owner_id is None or self.provider is None:
            return
        from deerflow.sandbox.lease import get_sandbox_lease_manager

        owner_id = self.owner_id
        self.owner_id = None
        await get_sandbox_lease_manager(self.provider).release_async(owner_id)


async def try_acquire_sandbox_for_request(
    request: Request,
    sandbox_provider,
    thread_id: str,
    *,
    user_id: str,
    app_config: AppConfig | None,
    owner_prefix: str = "gateway",
    release_on_last: bool = True,
) -> SandboxRequestLease:
    """Gate + acquire the thread sandbox for a Gateway sync path.

    Single entry point for the uploads/artifacts sandbox-sync paths so the
    deny/skip semantics live in one place: runs the ``sandbox:execute`` gate
    for the request's user, then acquires the sandbox under a unique request
    holder. Callers must await :meth:`SandboxRequestLease.release` after their
    last client operation.

    - denied role → no sandbox/owner and ``denied=True``: acquisition was skipped by policy;
      the primary operation (upload / artifact edit) proceeds without the
      sandbox copy.
    - allowed → ``sandbox`` is the acquired instance, or ``sandbox is None`` when
      the provider lost it right after acquiring (infrastructure error —
      callers surface it as 500 / RuntimeError respectively, since that is
      not a policy decision).
    - ``request is None`` (direct-call tests) and unresolvable users skip the
      gate — same fail-open semantics as the models routes' anonymous bypass.
    """
    from deerflow.sandbox.exceptions import SandboxAuthorizationError

    try:
        from app.gateway.deps import get_optional_user_from_request

        user = await get_optional_user_from_request(request) if request is not None else None
        if user is not None:
            authorize_sandbox_for_request(user, is_internal=_is_internal_caller(request, user), app_config=app_config)
    except SandboxAuthorizationError:
        logger.info("Sandbox sync skipped: sandbox execution not permitted for this caller (thread_id=%s)", thread_id)
        return SandboxRequestLease(
            sandbox=None,
            sandbox_id=None,
            denied=True,
            owner_id=None,
            provider=None,
        )

    from deerflow.sandbox.lease import SandboxClientUnavailableError, get_sandbox_lease_manager

    owner_id = f"{owner_prefix}:{uuid.uuid4()}"
    try:
        sandbox_id = await get_sandbox_lease_manager(sandbox_provider).acquire_async(
            owner_id,
            thread_id,
            user_id=user_id,
            release_on_last=release_on_last,
        )
    except SandboxClientUnavailableError as error:
        # 管理器已经调和了此获取， 但没有绑定
        # 我们的持有人。 请保存呼叫者的缺失客户
        # 端错误路径， 并避免请求第二次发布。
        return SandboxRequestLease(
            sandbox=None,
            sandbox_id=error.sandbox_id,
            denied=False,
            owner_id=None,
            provider=sandbox_provider,
        )
    return SandboxRequestLease(
        sandbox=sandbox_provider.get(sandbox_id),
        sandbox_id=sandbox_id,
        denied=False,
        owner_id=owner_id,
        provider=sandbox_provider,
    )


async def _authenticate(request: Request) -> AuthContext:
    """Authenticate request and return AuthContext.

    Delegates to deps.get_optional_user_from_request() for the JWT→User pipeline.
    Returns AuthContext with user=None for anonymous requests.
    """
    from app.gateway.deps import get_optional_user_from_request

    user = await get_optional_user_from_request(request)
    if user is None:
        return AuthContext(user=None, permissions=[])

    permissions = await resolve_route_permissions_for_request(request, user)
    return AuthContext(user=user, permissions=permissions)


def _is_internal_caller(request: Request, user: Any) -> bool:
    """Determine if the request originates from a trusted internal caller.

    Checks three signals (any one suffices):
    1. ``request.state.auth_source == AUTH_SOURCE_INTERNAL`` (set by AuthMiddleware).
    2. ``user.system_role == INTERNAL_SYSTEM_ROLE`` (synthetic internal user).
    3. The request carries a valid internal auth token header (decorator-only path
       where AuthMiddleware may not have stamped ``auth_source`` yet).
    """
    from app.gateway.auth_disabled import AUTH_SOURCE_INTERNAL
    from app.gateway.internal_auth import INTERNAL_AUTH_HEADER_NAME, INTERNAL_SYSTEM_ROLE, is_valid_internal_auth_token

    if getattr(getattr(request, "state", None), "auth_source", None) == AUTH_SOURCE_INTERNAL:
        return True
    if getattr(user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
        return True
    # 装饰者- 只使用路径: 直接检查内部的符号头。
    internal_token = request.headers.get(INTERNAL_AUTH_HEADER_NAME) if hasattr(request, "headers") else None
    if internal_token and is_valid_internal_auth_token(internal_token):
        return True
    return False


def require_auth[**P, T](func: Callable[P, T]) -> Callable[P, T]:
    """Decorator that authenticates the request and enforces authentication.

    Independently raises HTTP 401 for unauthenticated requests, regardless of
    whether ``AuthMiddleware`` is present in the ASGI stack. Sets the resolved
    ``AuthContext`` on ``request.state.auth`` for downstream handlers.

    Must be placed ABOVE other decorators (executes after them).

    Usage:
        @router.get("/{thread_id}")
        @require_auth  # Bottom decorator (executes first after permission check)
        @require_permission("threads", "read")
        async def get_thread(thread_id: str, request: Request):
            auth: AuthContext = request.state.auth
            ...

    Raises:
        HTTPException: 401 if the request is unauthenticated.
        ValueError: If 'request' parameter is missing.
    """

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        request = kwargs.get("request")
        if request is None:
            # 单元测试可以直接调用装饰处理器， 而无需一个
            # FastAPI 请求对象。 当被包裹的函数声
            # 明 `request` 时， 插入最小请求根。
            if "request" in inspect.signature(func).parameters:
                kwargs["request"] = _make_test_request_stub()
            else:
                raise ValueError("require_auth decorator requires 'request' parameter")
            request = kwargs["request"]

        if getattr(request, "_deerflow_test_bypass_auth", False):
            return await func(*args, **kwargs)

        # 认证和设置上下文
        auth_context = await _authenticate(request)
        request.state.auth = auth_context

        if not auth_context.is_authenticated:
            raise HTTPException(status_code=401, detail="Authentication required")

        return await func(*args, **kwargs)

    return wrapper


def require_permission(
    resource: str,
    action: str,
    owner_check: bool = False,
    require_existing: bool = False,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Decorator that checks permission for resource:action.

    Must be used AFTER @require_auth.

    Args:
        resource: Resource name (e.g., "threads", "runs")
        action: Action name (e.g., "read", "write", "delete")
        owner_check: If True, validates that the current user owns the resource.
                     Requires 'thread_id' path parameter and performs ownership check.
        require_existing: Only meaningful with ``owner_check=True``. If True, a
                          missing ``threads_meta`` row counts as a denial (404)
                          instead of "untracked legacy thread, allow". Use on
                          **destructive / mutating** routes (DELETE, PATCH,
                          state-update) so a deleted thread can't be re-targeted
                          by another user via the missing-row code path.

    Usage:
        # Read-style: legacy untracked threads are allowed
        @require_permission("threads", "read", owner_check=True)
        async def get_thread(thread_id: str, request: Request):
            ...

        # Destructive: thread row MUST exist and be owned by caller
        @require_permission("threads", "delete", owner_check=True, require_existing=True)
        async def delete_thread(thread_id: str, request: Request):
            ...

    Raises:
        HTTPException 401: If authentication required but user is anonymous
        HTTPException 403: If user lacks permission
        HTTPException 404: If owner_check=True but user doesn't own the thread
        ValueError: If owner_check=True but 'thread_id' parameter is missing
    """

    def decorator(func: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            # 将包裹的签名捆绑起来，因此一个请求以位
            # 置通过(单位测试中直接呼叫，非快取API
            # 呼叫),而不是与被注入的关键字根相撞。
            signature = inspect.signature(func)
            try:
                bound = signature.bind(*args, **kwargs)
            except TypeError:
                bound = None
            request = kwargs.get("request")
            if request is None and bound is not None:
                request = bound.arguments.get("request")
            if request is None:
                # 单元测试可以直接调用装饰的路由处理器——无论
                # 是否构造 FastAPI 请求对象——也可以
                # 通过 ``request`` 位置。 完全签
                # 名装入这个包装器顶端已经恢复了位置请求，所以
                # 只有处理器的接发器注射器才能得到这样的信号。
                # 声明 ``request``,但没有收到任何保留。
                if "request" in signature.parameters:
                    kwargs["request"] = _make_test_request_stub()
                    request = kwargs["request"]
                else:
                    return await func(*args, **kwargs)

            if getattr(request, "_deerflow_test_bypass_auth", False):
                return await func(*args, **kwargs)

            auth: AuthContext = getattr(request.state, "auth", None)
            if auth is None:
                auth = await _authenticate(request)
                request.state.auth = auth

            if not auth.is_authenticated:
                raise HTTPException(status_code=401, detail="Authentication required")

            # 检查权限
            if not auth.has_permission(resource, action):
                raise HTTPException(
                    status_code=403,
                    detail=f"Permission denied: {resource}:{action}",
                )

            # 所有者检查特定线索资源。
            #
            # 已移动 2. 0 弧会话元数据输入 SQL 持久性层(
            # ``threads_meta`` 表格中。我们通过“表格”来核实所有权。
            # ``ThreadMetaStore.check_access``:
            # 它返回 True 丢失行(未跟踪遗留) 会话)和对行
            # ``user_id`` 实值 NULL (共享/ 预生数据),所以这是
            # 严格地说，而不是严格地说，只有一条* 存在的* 排，
            # 有一个* 不同的* user_id 触发404。
            if owner_check:
                from app.gateway.internal_auth import INTERNAL_OWNER_USER_ID_HEADER_NAME, INTERNAL_SYSTEM_ROLE

                thread_id = kwargs.get("thread_id")
                if thread_id is None and bound is not None:
                    thread_id = bound.arguments.get("thread_id")
                if thread_id is None:
                    raise ValueError("require_permission with owner_check=True requires 'thread_id' parameter")

                from app.gateway.deps import get_thread_store

                thread_store = get_thread_store(request)
                allowed = await thread_store.check_access(
                    thread_id,
                    str(auth.user.id),
                    require_existing=require_existing,
                )
                if not allowed and getattr(auth.user, "system_role", None) == INTERNAL_SYSTEM_ROLE:
                    # 受信任的内部呼叫者(频道工作人员)也为X- DeerFlow
                    # -Owner-User-Id所携带的连接所有人行事。
                    # 检查范围是该所有者，而不是绕过它。泄露的内部
                    # 信使不能允许交叉用户会话进入。只有在
                    # ``auth`` 证明呼叫者持有内部信使(镜像
                    # get_trusted_internal_owner_user_id
                    # )之后，才尊重信使。
                    # 中相相器被打出 ``request.state.user``.
                    header_owner = (request.headers.get(INTERNAL_OWNER_USER_ID_HEADER_NAME) or "").strip()
                    if header_owner:
                        allowed = await thread_store.check_access(
                            thread_id,
                            header_owner,
                            require_existing=require_existing,
                        )
                if not allowed:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Thread {thread_id} not found",
                    )

            return await func(*args, **kwargs)

        return wrapper

    return decorator
