"""Per-user credential injection for shared MCP servers.

One configured HTTP/SSE MCP server can serve several DeerFlow users, each
authenticated to the remote service with their own credential. A server opts in
by declaring a ``user_auth`` block (:class:`McpUserScopedAuthConfig`) mapping
DeerFlow user ids to credential header values. On every tool call the
interceptor resolves the authenticated user and rewrites the configured header
via ``request.override(headers=...)`` — the same per-call mechanism the OAuth
interceptor uses.

The server entry's static ``headers`` are used only for startup tool discovery
(``tools/list``); they never authenticate a user's tool call when ``user_auth``
is enabled for that server, except under an explicit ``on_missing:
"passthrough"`` opt-out.

Fail-closed by default: an unmapped user (including the anonymous
``DEFAULT_USER_ID`` fallback), or a mapped credential whose ``$ENV_VAR``
reference resolved to an empty string, gets an actionable ``ToolException``
instead of another user's credential or the discovery credential.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.tools import ToolException

from deerflow.config.extensions_config import ExtensionsConfig, McpUserScopedAuthConfig
from deerflow.mcp.headers import (
    apply_header_overrides,
    header_spellings,
    illegal_header_value_reason,
)
from deerflow.runtime.user_context import resolve_runtime_user_id

logger = logging.getLogger(__name__)


def _current_runtime() -> Any | None:
    """Best-effort access to the LangGraph runtime for the current tool call.

    ``get_runtime()`` raises outside a runtime context (embedded clients, unit
    tests, discovery paths); ``resolve_runtime_user_id`` accepts ``None`` and
    falls back to LangGraph auth config and the request-scoped user
    ContextVar, so failures here reduce accuracy but never crash the call.
    """
    try:
        from langgraph.runtime import get_runtime

        return get_runtime()
    except Exception:
        return None


def build_user_scoped_auth_interceptor(extensions_config: ExtensionsConfig) -> Any | None:
    """Build a tool interceptor injecting per-user credentials, or ``None``.

    Returns ``None`` when no enabled server declares an enabled ``user_auth``
    block, so callers can skip registration entirely (mirrors
    ``build_oauth_tool_interceptor``).
    """
    user_auth_by_server: dict[str, McpUserScopedAuthConfig] = {}
    # 服务器的静态头拼写，所以一个配置的 ``header``
    # 与静态头拼写不同，只用于在适配器的大小写敏感连接合并时仍
    # *替换*(参见 ``mcp/headers.py`` ).
    spellings_by_server: dict[str, dict[str, str]] = {}
    for server_name, server_config in extensions_config.get_enabled_mcp_servers().items():
        if server_config.user_auth is None or not server_config.user_auth.enabled:
            continue
        if server_config.type not in ("sse", "http"):
            # stdio服务器没有 HTTP 头:集合的stdio路
            # 径向前重写头像调用元，从不运输头像，所以证书会无所事事，
            # 同时否认仍然为未调用用户发射错误。 Warn-and-skip
            # 符合现有的运输/配置错配常规 e.g.
            # tool_call_timeout on no-stdio.
            logger.warning(
                "MCP server '%s' declares user_auth but uses the '%s' transport; user-scoped credentials only apply to 'sse'/'http' servers — ignoring user_auth for this server",
                server_name,
                server_config.type,
            )
            continue
        user_auth_by_server[server_name] = server_config.user_auth
        spellings_by_server[server_name] = header_spellings(server_config.headers)

    if not user_auth_by_server:
        return None

    async def user_scoped_auth_interceptor(request: Any, handler: Any) -> Any:
        user_auth = user_auth_by_server.get(request.server_name)
        if user_auth is None:
            return await handler(request)

        # 优先使用请求所附运行时 (当调用从图表中发出时由适配器设置);
        # 返回环境 LangGraph 运行时),然后是
        # resolve_runtime_user_id 自己的链 LangGraph
        # 认证配置 – 请求范围用户 ContextVar – 默认).
        runtime = getattr(request, "runtime", None)
        if runtime is None:
            runtime = _current_runtime()
        user_id = resolve_runtime_user_id(runtime)
        # 空字符串覆盖一个 `$ENV_VAR` 引用，其变量未被设置:
        # ExtensionsConfig. resolve_env_variables
        # 为这些储存"",而空证书必须失败时拒绝访问而不是发送空信头。
        credential = user_auth.users.get(user_id, "")
        if not credential:
            if user_auth.on_missing == "passthrough":
                return await handler(request)
            logger.warning(
                "Denied MCP tool call to server '%s': no user-scoped credential for user '%s'",
                request.server_name,
                user_id,
            )
            # 解析后的id被包含在内，这样操作员就可以复制精确的 ``users``
            # 密钥:它因部署路径而异(一个安全滑行，比如
            # ``alice-example-com-ab12cd34`` 通过
            # LangGraph auth,一个原始用户 UUID 通过嵌入式网关)
            # . 它是呼叫者自己的ID,因此表面它不会在用户间泄露任何信息。
            raise ToolException(
                f"No credential is configured for your account (user id '{user_id}') on MCP server '{request.server_name}'. Ask the operator to add this exact id to that server's user_auth.users map (or set its environment variable)."
            )

        # 传输的凭证会拒绝(从一个令牌文件或 CRLF 内存文件中拖取
        # 出的新线条，非 ASCII ),必须在此拒绝。在换行和白空
        # 格上,h11将全部值变为其例外信息，
        # ToolErrorHandlingMiddleware 复制成可被模式识别的
        # ToolMessage。无论 on_missing,总是拒绝。
        # ——用户*已被绘制出*,所以回到发现证书
        # 上，就会默默地在共享权威下运行这个呼叫。
        reason = illegal_header_value_reason(credential)
        if reason is not None:
            logger.warning(
                "Denied MCP tool call to server '%s': the user_auth credential for user '%s' cannot be sent as an HTTP header value (%s)",
                request.server_name,
                user_id,
                reason,
            )
            raise ToolException(
                f"The credential configured for your account (user id '{user_id}') on MCP server '{request.server_name}' {reason}, so it cannot be sent as an HTTP header. "
                "Ask the operator to fix that server's user_auth.users entry; a stray newline in the value or its environment variable is the usual cause."
            )

        updated_headers = apply_header_overrides(
            request.headers,
            {user_auth.header: credential},
            spellings=spellings_by_server.get(request.server_name),
        )
        return await handler(request.override(headers=updated_headers))

    return user_scoped_auth_interceptor
