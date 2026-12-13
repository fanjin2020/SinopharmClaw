"""Global authentication middleware — fail-closed safety net.

Rejects unauthenticated requests to non-public paths with 401. When a
request passes the cookie check, resolves the JWT payload to a real
``User`` object and stamps it into both ``request.state.user`` and the
``deerflow.runtime.user_context`` contextvar so that repository-layer
owner filtering works automatically via the sentinel pattern.

Fine-grained permission checks remain in authz.py decorators.
"""

import logging
from collections.abc import Callable

from fastapi import HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.auth_disabled import (
    AUTH_SOURCE_AUTH_DISABLED,
    AUTH_SOURCE_INTERNAL,
    AUTH_SOURCE_PAT,
    AUTH_SOURCE_SESSION,
    get_auth_disabled_user,
    is_auth_disabled,
)
from app.gateway.authz import AuthContext, resolve_route_permissions
from app.gateway.internal_auth import INTERNAL_AUTH_HEADER_NAME, get_internal_user, is_valid_internal_auth_token
from app.gateway.request_path import get_request_route_path
from deerflow.runtime.user_context import reset_current_user, set_current_user

logger = logging.getLogger(__name__)

# 永远不需要认证的路径。
_PUBLIC_PATH_PREFIXES: tuple[str, ...] = (
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/v1/auth/oauth/",
    "/api/v1/auth/callback/",
    # 入站 Webhook 通过特定供应商签名 e.g 自我认证。
    # GitHub 的X-Hub-Signature-256),而不是会话饼干。
    "/api/webhooks/",
)

# 准确的公用认证路径( 登录/ 注册/ 状态检查)。
# /api/v1/auth/me, /api/v1/auth/change-password etc. are NOT public.
_PUBLIC_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/auth/login/local",
        "/api/v1/auth/register",
        "/api/v1/auth/logout",
        "/api/v1/auth/setup-status",
        "/api/v1/auth/initialize",
        "/api/v1/auth/providers",
    }
)


def _is_public(path: str) -> bool:
    stripped = path.rstrip("/")
    if stripped in _PUBLIC_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _PUBLIC_PATH_PREFIXES)


class AuthMiddleware(BaseHTTPMiddleware):
    """Strict auth gate: reject requests without a valid session.

    Two-stage check for non-public paths:

    1. Cookie presence — return 401 NOT_AUTHENTICATED if missing
    2. JWT validation via ``get_optional_user_from_request`` — return 401
       TOKEN_INVALID if the token is absent, malformed, expired, or the
       signed user does not exist / is stale

    On success, stamps ``request.state.user`` and the
    ``deerflow.runtime.user_context`` contextvar so that repository-layer
    owner filters work downstream without every route needing a
    ``@require_auth`` decorator. Routes that need per-resource
    authorization (e.g. "user A cannot read user B's thread by guessing
    the URL") should additionally use ``@require_permission(...,
    owner_check=True)`` for explicit enforcement — but authentication
    itself is fully handled here.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if _is_public(get_request_route_path(request)):
            return await call_next(request)

        internal_user = None
        if is_valid_internal_auth_token(request.headers.get(INTERNAL_AUTH_HEADER_NAME)):
            # 从信任的标题中提取频道所有者用户 ID。
            # 现时，合成内部用户携带实际所有者身份，以便
            # get_effective_user_id ()和
            # 每个用户的文件系统路径(海关技能，记忆，会话数
            # 据)解决到 IM 频道用户，而不是倒回"默认".
            from app.gateway.internal_auth import INTERNAL_OWNER_USER_ID_HEADER_NAME

            owner_user_id = request.headers.get(INTERNAL_OWNER_USER_ID_HEADER_NAME)
            if owner_user_id:
                owner_user_id = owner_user_id.strip()
            internal_user = get_internal_user(owner_user_id=owner_user_id or None)
            if owner_user_id and not is_auth_disabled():
                # 内部主机由信任的抬头合成，没有用户-浏览器的搜索，因
                # 此悬浮没有其他机会咬到这个表面(L.#3462 3号
                # 缺口:在这里执行，每个所有者都有一个门，内部 HTTP
                # 呼叫( 呼叫( 呼叫)IM 频道发送( 最重要的
                # 是) 是通过。 Auth- disabled 模式为
                # 免责——其所有者头部带有合成的
                # 认证无效身份，不存在可中止账户。
                # 用户行没有用户行的所有人ID允许停
                # 留(一个不存在的账户不能被中止),
                # 无法读取的商店也不能持有暂停判决。运
                # 行录入时会重新刷回该行的可读检查。
                from app.gateway.deps import get_local_provider

                try:
                    owner = await get_local_provider().get_user(owner_user_id)
                except Exception:
                    logger.warning("Internal-owner suspension check skipped: users lookup failed", exc_info=True)
                    owner = None
                if owner is not None and getattr(owner, "disabled", False):
                    return JSONResponse(
                        status_code=401,
                        content={
                            "detail": AuthErrorResponse(
                                code=AuthErrorCode.ACCOUNT_DISABLED,
                                message="Account disabled",
                            ).model_dump()
                        },
                    )

        auth_source = AUTH_SOURCE_SESSION
        access_token = request.cookies.get("access_token")
        authorization = request.headers.get("authorization")
        pat_scopes: frozenset[str] = frozenset()

        # 非公用路径: 需要会话 cookie
        if internal_user is not None:
            user = internal_user
            auth_source = AUTH_SOURCE_INTERNAL
        elif authorization is not None and not is_auth_disabled():
            # 接力器 PAT 证书优先级 #4849: 一个
            # 当前但无效的授权头是硬的 401, 并且永远不
            # 会默地回到会话饼干上。 这也使得 CSRF 中间
            # 软件接力器安全跳过—— 一个跨地点攻击者不能通
            # 过用垃圾接力器来支撑受害者的请求来骑取接力器。
            # 头条因为请求在任何路线运行前都会在这里被否决
            # Auth-disababled模式是所有认证的操作员
            # 的覆盖，因此它会停留在Bearer检查(代理中一个偏
            # 移的授权头不能是401 a E2E 沙箱)) 之前。
            from app.gateway.auth.pat import authenticate_pat, is_pat_allowed_route

            try:
                user, pat_scopes = await authenticate_pat(request.app, authorization)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            # 默认- 密度路由边界( E)#5041 审查 P1-1)
            # :范围只限制 @require_permission
            # 路线，所以任何在明确路线之外 PAT 关闭策略 PAT
            # 直截了当地——一个全能的符号不能到达无装饰的变异路线。
            if not is_pat_allowed_route(request.method, get_request_route_path(request)):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "PAT credentials are not permitted on this route"},
                )
            auth_source = AUTH_SOURCE_PAT
        elif access_token:
            # 严格 JWT 验证:用401号牌在这里拒绝废品/过期的代币，而
            # 不是默默地通过。这关闭了"junk cookie byprotect
            # " AUTH_TEST_PLAN 的缺口，测试7.5.8:
            # 如果没有这个，像 /api/models 这样
            # 的非同化路线会接受任何饼干形状的字符串作为认证。
            #
            # 我们称其为“严格”解析器，以便精确地确定错误代码(
            # token_expired, token_invalid, user_not_found,
            # .)从宣传 AuthErrorCode,不要被平
            # 整成一个通用代码。BaseHTTPMIDERMEP不让HTTP
            # 排除泡升起，所以我们捕捉到并把它变成JSONResponse。
            from app.gateway.deps import get_current_user_from_request

            try:
                user = await get_current_user_from_request(request)
            except HTTPException as exc:
                if not is_auth_disabled():
                    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
                user = get_auth_disabled_user()
                auth_source = AUTH_SOURCE_AUTH_DISABLED
        elif is_auth_disabled():
            user = get_auth_disabled_user()
            auth_source = AUTH_SOURCE_AUTH_DISABLED
        else:
            return JSONResponse(
                status_code=401,
                content={
                    "detail": AuthErrorResponse(
                        code=AuthErrorCode.NOT_AUTHENTICATED,
                        message="Authentication required",
                    ).model_dump()
                },
            )

        # 印出 request.state.user (为上下文图案)和
        # request.state.auth (因此为@ require_permission
        # 's "Auth is None " 分支短路，而不是运
        # 行整个 JWT - decode + DB - 期待管道第二次请求).
        request.state.user = user
        request.state.auth_source = auth_source
        permissions = await resolve_route_permissions(
            user,
            is_internal=auth_source == AUTH_SOURCE_INTERNAL,
        )
        if auth_source == AUTH_SOURCE_PAT:
            # A PAT 只能缩小其自有用户权限:所存
            # 储的瞄准镜会交叉已解析的路由权限，从不
            # 拓宽，角色更改/授权政策会保持权威，因为
            # 它们是从上面的自有用户处被解析出新鲜的。
            permissions = [permission for permission in permissions if permission in pat_scopes]
        request.state.auth = AuthContext(user=user, permissions=permissions)
        from deerflow.persistence.organization.administration import login_origin

        origin_token = login_origin.set(getattr(request.state, "login_origin", None) if auth_source == AUTH_SOURCE_SESSION else None)
        token = set_current_user(user)
        try:
            return await call_next(request)
        finally:
            login_origin.reset(origin_token)
            reset_current_user(token)
