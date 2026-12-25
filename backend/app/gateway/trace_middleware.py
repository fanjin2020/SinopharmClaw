"""Gateway request trace middleware."""

from __future__ import annotations

import logging

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.gateway.request_telemetry import REQUEST_ID_HEADER
from sinopharm.trace_context import TRACE_ID_HEADER, request_trace_context

_admin_log = logging.getLogger("app.gateway.admin_audit")


def _record_admin_write(scope: Scope, status: int, trace_id: str) -> None:
    """管理操作只记录身份、路由模板、目标和结果，避免将密码或整批人员信息写入日志。"""
    method = scope.get("method")
    if method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    route = getattr(scope.get("route"), "path", "")
    if not route.startswith("/api/v1/admin/") and route not in {"/api/agents/{name}/assignments", "/api/agents/{name}", "/api/managed-models"}:
        return
    actor = getattr(scope.get("state", {}).get("user"), "id", None)
    params = scope.get("path_params", {})
    target = params.get("user_id") or params.get("unit_id") or params.get("name")
    # 参数来自请求路径，限制长度并转义控制字符。请求标识可关联同一次操作的错误日志。
    _admin_log.info("管理操作 账号=%s 方法=%s 路由=%s 目标=%r 状态码=%d 请求=%s", actor, method, route, str(target or "")[:128], status, trace_id)


class TraceMiddleware:
    """Bind a trace id to every HTTP request and write it to the response.

    Deliberately ungated. The id has to exist on every path so that everything
    downstream -- the run worker's run metadata, delegated subagents, the
    background memory threads -- reads one ContextVar instead of branching on
    "there might be no trace id". ``logging.enhance.enabled`` only decides
    whether log records print it (``logging_config.configure_logging``), so
    this middleware reads no ``AppConfig`` and is not entangled with the
    restart-required contract on that field.

    The header is written at ``http.response.start`` rather than on the
    finished response, which covers SSE and other streaming responses without
    consuming the body. ``CORS_EXPOSED_HEADERS`` lists it so split-origin
    browser clients can read it back.

    Unhandled exceptions get their own 500 here rather than in Starlette's
    ``ServerErrorMiddleware``: that middleware sits outside every user
    middleware and emits through the raw send, so its 500 -- the one response
    a user most needs to correlate with a log line -- would be the only one
    without the header.

    That fallback 500 is CORS-opaque: this middleware sits outside
    ``CORSMiddleware``, so the exception has already unwound past it and the
    500 carries no ``Access-Control-Allow-Origin`` -- a split-origin browser
    client cannot read the id on this one response, unchanged from the
    ``ServerErrorMiddleware`` 500 it replaces. Deliberately not fixed here:
    replicating the origin allowlist outside ``CORSMiddleware`` would let the
    two policies drift.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        incoming_trace_id = headers.get(TRACE_ID_HEADER) or headers.get(REQUEST_ID_HEADER)

        with request_trace_context(incoming_trace_id) as trace_id:
            response_started = False

            async def send_with_trace(message: Message) -> None:
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                    mutable = MutableHeaders(scope=message)
                    mutable[TRACE_ID_HEADER] = trace_id
                    mutable[REQUEST_ID_HEADER] = trace_id
                    _record_admin_write(scope, message["status"], trace_id)
                await send(message)

            try:
                await self.app(scope, receive, send_with_trace)
            except Exception:
                # 在响应开始前，将一平原500载头并重新加载:
                # 外层 ServerErrorMiddleware
                # 看到响应已经开始，只进行再加载，
                # 所以服务器的例外记录没有被改变。中流故障传
                # 播到没有改变的状态——第二个响应启动不能是
                # 已发送，且已写入的页眉已显示。 ID 已打印
                # ASCII 建筑工程(``normalize_trace_id``
                # / ``generate_trace_id``)
                # ,这使得生地的"一号"头编码安全。
                if not response_started:
                    _record_admin_write(scope, 500, trace_id)
                    body = b"Internal Server Error"
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 500,
                            # 内容长度保持框架字节-与
                            # ServerErrorMiddleware 响应的同义，这个响应
                            # 取代了。没有它， ASGI 服务器选择(被卡入
                            # HTTP /1.1, 紧接限制在1.0上).
                            "headers": [
                                (b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode("latin-1")),
                                (TRACE_ID_HEADER.encode("latin-1"), trace_id.encode("latin-1")),
                                (REQUEST_ID_HEADER.encode("latin-1"), trace_id.encode("latin-1")),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                raise
