"""Gateway request trace middleware."""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deerflow.trace_context import TRACE_ID_HEADER, request_trace_context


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

        incoming_trace_id = Headers(scope=scope).get(TRACE_ID_HEADER)

        with request_trace_context(incoming_trace_id) as trace_id:
            response_started = False

            async def send_with_trace(message: Message) -> None:
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                    MutableHeaders(scope=message)[TRACE_ID_HEADER] = trace_id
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
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                raise
