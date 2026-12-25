"""网关进程角色解析（web / worker / all）与全链路请求阶段耗时脱敏追踪。

设计约束：
1. 仅记录路由模板与各阶段毫秒耗时（route_ms / external_sql_ms / llm_ttft_ms），绝不记录原始提问、SQL 语句、绑定参数或用户标识。
2. 通过 ContextVar 隔离单次并发请求上下文，支持跨中间件汇总并在慢请求或异常请求结束时输出结构化诊断日志。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Final, Literal

from sinopharm.trace_context import get_current_trace_id

logger = logging.getLogger("app.gateway.telemetry")

REQUEST_ID_HEADER: Final[str] = "X-Request-ID"
GatewayRole = Literal["all", "web", "worker"]
StageName = Literal["route", "external_sql", "llm_ttft"]
_VALID_GATEWAY_ROLES: Final[frozenset[str]] = frozenset({"all", "web", "worker"})


def resolve_gateway_role(raw: str | None = None) -> GatewayRole:
    """解析网关运行角色：all（默认单进程兼容）、web（仅 HTTP/SSE）、worker（后台巡检/投递/训练）。"""
    candidate = (os.getenv("SC_GATEWAY_ROLE", "all") if raw is None else raw).strip().lower() or "all"
    if candidate not in _VALID_GATEWAY_ROLES:
        raise ValueError(f"Invalid SC_GATEWAY_ROLE={candidate!r}; expected one of: all, web, worker")
    return candidate  # type: ignore[return-value]


def gateway_runs_background_workers(role: str | None = None) -> bool:
    """判断当前网关实例是否应拉起常驻后台巡检、告警投递与路由训练协程。"""
    return resolve_gateway_role(role) in {"all", "worker"}


@dataclass
class StageTimings:
    route_ms: float = 0.0
    external_sql_ms: float = 0.0
    external_sql_calls: int = 0
    llm_ttft_ms: float = 0.0


_current_stage_timings: Final[ContextVar[StageTimings | None]] = ContextVar(
    "sinopharm_request_stage_timings",
    default=None,
)


def get_current_stage_timings() -> StageTimings | None:
    return _current_stage_timings.get()


@contextmanager
def request_stage_context() -> Iterator[StageTimings]:
    timings = StageTimings()
    token = _current_stage_timings.set(timings)
    try:
        yield timings
    finally:
        _current_stage_timings.reset(token)


def record_stage_timing(stage: StageName, elapsed_ms: float) -> None:
    timings = _current_stage_timings.get()
    if timings is None:
        return
    ms = max(0.0, float(elapsed_ms))
    if stage == "route":
        timings.route_ms += ms
    elif stage == "external_sql":
        timings.external_sql_ms += ms
        timings.external_sql_calls += 1
    elif stage == "llm_ttft" and timings.llm_ttft_ms == 0.0:
        timings.llm_ttft_ms = ms


@contextmanager
def measure_stage(stage: StageName) -> Iterator[None]:
    started = monotonic()
    try:
        yield
    finally:
        record_stage_timing(stage, (monotonic() - started) * 1000.0)


def maybe_log_request_stages(
    *,
    method: str,
    route_template: str,
    status: int,
    first_byte_ms: float,
    total_ms: float,
    timings: StageTimings | None,
) -> None:
    """在慢请求、服务端错误或显式开启 SC_STAGE_TIMING_LOG=1 时输出脱敏阶段耗时摘要。"""
    try:
        slow_threshold = float(os.getenv("SC_SLOW_REQUEST_LOG_MS", "1500"))
    except ValueError:
        slow_threshold = 1500.0
    always_log = os.getenv("SC_STAGE_TIMING_LOG") == "1"
    if not always_log and status < 500 and total_ms < slow_threshold:
        return
    t = timings or StageTimings()
    request_id = get_current_trace_id() or "-"
    log_fn = logger.warning if status >= 500 or total_ms >= slow_threshold else logger.info
    log_fn(
        "请求阶段耗时 request_id=%s method=%s route=%s status=%d first_byte_ms=%.1f total_ms=%.1f "
        "route_ms=%.1f external_sql_ms=%.1f external_sql_calls=%d llm_ttft_ms=%.1f",
        request_id,
        method or "-",
        route_template or "(unmatched)",
        status,
        first_byte_ms,
        total_ms,
        t.route_ms,
        t.external_sql_ms,
        t.external_sql_calls,
        t.llm_ttft_ms,
    )
