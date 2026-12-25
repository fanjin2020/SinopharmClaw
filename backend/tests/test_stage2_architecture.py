"""Stage 2 architecture tests: SC_GATEWAY_ROLE separation and X-Request-ID + sanitized stage timing telemetry."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway.csrf_middleware import CORS_EXPOSED_HEADERS
from app.gateway.operations import OperationsMiddleware, RequestWindow
from app.gateway.request_telemetry import (
    REQUEST_ID_HEADER,
    gateway_runs_background_workers,
    record_stage_timing,
    resolve_gateway_role,
)
from app.gateway.trace_middleware import TraceMiddleware
from sinopharm.trace_context import TRACE_ID_HEADER, get_current_trace_id


def test_gateway_role_resolution_and_worker_gate(monkeypatch) -> None:
    monkeypatch.delenv("SC_GATEWAY_ROLE", raising=False)
    assert resolve_gateway_role() == "all"
    assert gateway_runs_background_workers() is True

    monkeypatch.setenv("SC_GATEWAY_ROLE", "web")
    assert resolve_gateway_role() == "web"
    assert gateway_runs_background_workers() is False

    monkeypatch.setenv("SC_GATEWAY_ROLE", "WORKER")
    assert resolve_gateway_role() == "worker"
    assert gateway_runs_background_workers() is True

    monkeypatch.setenv("SC_GATEWAY_ROLE", "invalid-role")
    with pytest.raises(ValueError, match="SC_GATEWAY_ROLE"):
        resolve_gateway_role()


def test_x_request_id_roundtrip_and_sanitized_stage_timing_log(monkeypatch, caplog) -> None:
    assert REQUEST_ID_HEADER in CORS_EXPOSED_HEADERS
    monkeypatch.setenv("SC_STAGE_TIMING_LOG", "1")

    app = FastAPI()
    win = RequestWindow()
    app.add_middleware(OperationsMiddleware, window=win)
    app.add_middleware(TraceMiddleware)

    @app.get("/api/v1/demo/{item_id}")
    async def demo_endpoint(item_id: str, secret_query: str = ""):
        win.decision(True, 12.5)
        with win.query():
            pass
        record_stage_timing("llm_ttft", 185.0)
        return {"trace_id": get_current_trace_id(), "item": item_id}

    client = TestClient(app)
    with caplog.at_level(logging.INFO, logger="app.gateway.telemetry"):
        resp = client.get(
            "/api/v1/demo/order-42?secret_query=SELECT_SALARY_99999",
            headers={REQUEST_ID_HEADER: "req-sinopharm-20261225"},
        )

    assert resp.status_code == 200
    assert resp.headers[REQUEST_ID_HEADER] == "req-sinopharm-20261225"
    assert resp.headers[TRACE_ID_HEADER] == "req-sinopharm-20261225"
    assert resp.json()["trace_id"] == "req-sinopharm-20261225"

    # 日志必须包含关联 request_id、路由模板和阶段耗时，且绝不泄露查询参数或敏感路径值
    messages = "\n".join(r.getMessage() for r in caplog.records)
    assert "request_id=req-sinopharm-20261225" in messages
    assert "route=/api/v1/demo/{item_id}" in messages
    assert "route_ms=12.5" in messages
    assert "external_sql_calls=1" in messages
    assert "llm_ttft_ms=185.0" in messages
    assert "SELECT_SALARY_99999" not in messages
    assert "order-42" not in messages
