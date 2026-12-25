"""单个网关进程的运行统计，不保留用户标识、请求路径、查询参数或响应正文。"""

import asyncio
import logging
import math
from collections import deque
from contextlib import contextmanager
from threading import Lock
from time import monotonic

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.gateway.request_telemetry import (
    maybe_log_request_stages,
    record_stage_timing,
    request_stage_context,
)

logger = logging.getLogger(__name__)
WINDOW_SECONDS = 300
SAMPLE_LIMIT = 4096
MIN_REQUESTS = 20


class RequestWindow:
    """按秒汇总请求数量。首响应时延取窗口内最近的有限样本，避免流式正文影响判断。"""

    def __init__(self):
        self._counts = deque()
        self._latency = deque(maxlen=SAMPLE_LIMIT)
        # 仅保留按秒聚合的计数与用时，不记录请求、公司、模型和数据源名称。
        self._decisions = deque()
        self._queries = deque()
        self._verifications = deque()
        self._checked = None
        self._last_alert = None
        self._lock = Lock()
        self._active = 0

    def inflight(self, change):
        with self._lock:
            self._active += change

    def _expire(self, now):
        for records in (self._counts, self._latency, self._decisions, self._queries, self._verifications):
            while records and records[0][0] <= now - WINDOW_SECONDS:
                records.popleft()

    def _business(self, records, elapsed, success, timeout=False):
        with self._lock:
            now = int(monotonic())
            self._expire(now)
            if not records or records[-1][0] != now:
                records.append([now, 0, 0, 0, 0])
            bucket = records[-1]
            bucket[1] += 1
            bucket[2] += int(success)
            bucket[3] += elapsed
            bucket[4] += int(timeout)

    def verification(self, passed: bool):
        # 窗口内只保留次数，不采集员工字段、原始问题、模型正文或任何工资值。
        self._business(self._verifications, 0, passed)

    def decision(self, matched, elapsed_ms):
        record_stage_timing("route", elapsed_ms)
        self._business(self._decisions, elapsed_ms, matched)

    @contextmanager
    def query(self, deadline=None, *, ignored=()):
        """只统计实际进入数据执行层的调用，正常的权限拒绝不计作数据源故障。"""
        started = monotonic()
        try:
            yield
        except asyncio.CancelledError:
            # 外层超时管理器在退出后才会将取消转为超时，手动取消不应计作数据源故障。
            elapsed_ms = (monotonic() - started) * 1000
            record_stage_timing("external_sql", elapsed_ms)
            if deadline and deadline.expired():
                self._business(self._queries, elapsed_ms, False, True)
            raise
        except ignored:
            raise
        except Exception as exc:
            elapsed_ms = (monotonic() - started) * 1000
            record_stage_timing("external_sql", elapsed_ms)
            self._business(self._queries, elapsed_ms, False, isinstance(exc, TimeoutError))
            raise
        else:
            elapsed_ms = (monotonic() - started) * 1000
            record_stage_timing("external_sql", elapsed_ms)
            self._business(self._queries, elapsed_ms, True)

    def finish(self, now, status, milliseconds, total_ms=None):
        second = int(now)
        with self._lock:
            self._expire(second)
            if not self._counts or self._counts[-1][0] != second:
                self._counts.append([second, 0, 0, 0, 0])
            self._counts[-1][1] += 1
            self._counts[-1][2] += int(status >= 500)
            self._counts[-1][3] += int(400 <= status < 500)
            self._counts[-1][4] += int(status == 429)
            self._latency.append((second, milliseconds, milliseconds if total_ms is None else total_ms))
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
        times = sorted(row[1] for row in self._latency)
        complete = sorted(row[2] for row in self._latency)
        p95 = round(times[math.ceil(len(times) * 0.95) - 1]) if times else None
        alerts = []
        if total >= MIN_REQUESTS:
            if errors / total >= 0.05:
                alerts.append("错误率过高")
            if p95 is not None and p95 >= 3000:
                alerts.append("首响应过慢")
        queries = sum(r[1] for r in self._queries)
        decisions = sum(r[1] for r in self._decisions)
        return dict(
            window_seconds=WINDOW_SECONDS,
            requests=total,
            errors=errors,
            samples=len(times),
            p95_ms=p95,
            active=self._active,
            alerts=alerts,
            client_errors=sum(r[3] for r in self._counts),
            rate_limited=sum(r[4] for r in self._counts),
            total_p95_ms=round(complete[math.ceil(len(complete) * 0.95) - 1]) if complete else None,
            verifications=sum(r[1] for r in self._verifications),
            verification_failures=sum(r[1] - r[2] for r in self._verifications),
            queries=queries,
            query_errors=queries - sum(r[2] for r in self._queries),
            query_timeouts=sum(r[4] for r in self._queries),
            query_avg_ms=round(sum(r[3] for r in self._queries) / queries) if queries else None,
            decisions=decisions,
            matched=sum(r[2] for r in self._decisions),
            decision_avg_ms=round(sum(r[3] for r in self._decisions) / decisions) if decisions else None,
        )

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

        with request_stage_context() as stage_timings:
            try:
                await self.app(scope, receive, observe)
            except Exception:
                status = 500
                raise
            finally:
                self.window.inflight(-1)
                end = monotonic()
                first_ms = ((first or end) - start) * 1000
                total_ms = (end - start) * 1000
                self.window.finish(end, status, first_ms, total_ms)
                maybe_log_request_stages(
                    method=str(scope.get("method") or ""),
                    route_template=str(getattr(scope.get("route"), "path", "") or ""),
                    status=status,
                    first_byte_ms=first_ms,
                    total_ms=total_ms,
                    timings=stage_timings,
                )
