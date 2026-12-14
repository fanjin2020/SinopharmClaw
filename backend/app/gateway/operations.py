"""单个网关进程的运行统计，不保留用户标识、请求路径、查询参数或响应正文。"""

import logging
import math
from collections import deque
from threading import Lock
from time import monotonic

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
WINDOW_SECONDS = 300
SAMPLE_LIMIT = 4096
MIN_REQUESTS = 20


class RequestWindow:
    """按秒汇总请求数量。首响应时延取窗口内最近的有限样本，避免流式正文影响判断。"""

    def __init__(self):
        self._counts = deque()
        self._latency = deque(maxlen=SAMPLE_LIMIT)
        self._checked = None
        self._last_alert = None
        self._lock = Lock()
        self._active = 0

    def inflight(self, change):
        with self._lock:
            self._active += change

    def _expire(self, now):
        for records in (self._counts, self._latency):
            while records and records[0][0] <= now - WINDOW_SECONDS:
                records.popleft()

    def finish(self, now, status, milliseconds):
        second = int(now)
        with self._lock:
            self._expire(second)
            if not self._counts or self._counts[-1][0] != second:
                self._counts.append([second, 0, 0])
            self._counts[-1][1] += 1
            self._counts[-1][2] += int(status >= 500)
            self._latency.append((second, milliseconds))
            if second == self._checked:
                return
            if sum(item[1] for item in self._counts) < MIN_REQUESTS:
                return
            self._checked = second
            if self._last_alert is not None and second - self._last_alert < 60:
                return
            summary = self._summary()
            if summary["alerts"]:
                self._last_alert = second
                logger.warning("网关运行告警 %s，请求数=%d，服务端错误=%d，首响应P95=%d毫秒", "、".join(summary["alerts"]), summary["requests"], summary["errors"], summary["p95_ms"])

    def _summary(self):
        total = sum(item[1] for item in self._counts)
        errors = sum(item[2] for item in self._counts)
        times = sorted(ms for _, ms in self._latency)
        p95 = round(times[math.ceil(len(times) * 0.95) - 1]) if times else None
        alerts = []
        if total >= MIN_REQUESTS:
            if errors / total >= 0.05:
                alerts.append("错误率过高")
            if p95 is not None and p95 >= 3000:
                alerts.append("首响应过慢")
        return dict(window_seconds=WINDOW_SECONDS, requests=total, errors=errors, samples=len(times), p95_ms=p95, active=self._active, alerts=alerts)

    def snapshot(self, now=None):
        with self._lock:
            self._expire(int(monotonic() if now is None else now))
            return self._summary()


window = RequestWindow()


class OperationsMiddleware:
    """原样传递消息。排除探针和统计接口自身，异常结束按服务端错误记录。"""

    def __init__(self, app: ASGIApp, window: RequestWindow = window):
        self.app = app
        self.window = window

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["path"] in {"/health", "/health/ready", "/api/v1/admin/operations/metrics"}:
            await self.app(scope, receive, send)
            return
        start = monotonic()
        first = None
        status = 500
        self.window.inflight(1)

        async def observe(message: Message):
            nonlocal first, status
            if message["type"] == "http.response.start":
                status = message["status"]
                first = monotonic()
            await send(message)

        try:
            await self.app(scope, receive, observe)
        except Exception:
            status = 500
            raise
        finally:
            self.window.inflight(-1)
            end = monotonic()
            self.window.finish(end, status, ((first or end) - start) * 1000)
