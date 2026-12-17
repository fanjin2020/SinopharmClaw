"""只使用临时文件验证备份、恢复、权限隔离与运行统计。"""

import base64
import os
import sqlite3
from contextlib import closing

import pytest
from cryptography.exceptions import InvalidTag


def test_encrypted_backup_and_recovery(tmp_path, monkeypatch):
    from scripts.secure_sqlite_backup import backup, restore, verify

    source, vault, recovered = [tmp_path / name for name in ("source.db", "nightly.scb", "restored.db")]
    monkeypatch.delenv("SC_BACKUP_KEY", raising=False)
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE payslip(id INTEGER PRIMARY KEY, label TEXT, cents INTEGER)")
        db.execute("INSERT INTO payslip VALUES(1, 'private-fixture', 12345)")
        db.commit()
        with pytest.raises(ValueError):
            backup(source, vault)
        assert not vault.exists()
        key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        monkeypatch.setenv("SC_BACKUP_KEY", key)
        backup(source, vault)
        assert b"private-fixture" not in vault.read_bytes()
        verify(vault)
        restore(vault, recovered)
        with pytest.raises(FileExistsError):
            restore(vault, source)
        with pytest.raises(FileExistsError):
            backup(source, vault)
    with closing(sqlite3.connect(recovered)) as db:
        assert db.execute("SELECT cents FROM payslip").fetchall() == [(12345,)]
    wrong = tmp_path / "wrong.db"
    monkeypatch.setenv("SC_BACKUP_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    with pytest.raises(InvalidTag):
        restore(vault, wrong)
    monkeypatch.setenv("SC_BACKUP_KEY", key)
    damaged = bytearray(vault.read_bytes())
    damaged[-1] ^= 1
    vault.write_bytes(damaged)
    with pytest.raises(InvalidTag):
        restore(vault, wrong)
    assert not wrong.exists()


def test_window_alert_and_expiry(caplog):
    from app.gateway.operations import RequestWindow

    window = RequestWindow()
    for index in range(20):
        window.finish(100, 503 if index < 2 else 200, 50)
    snapshot = window.snapshot(100)
    assert snapshot["requests"] == 20 and snapshot["errors"] == 2
    assert snapshot["p95_ms"] == 50 and snapshot["alerts"] == ["错误率过高"]
    assert "错误率过高" in caplog.text
    assert window.snapshot(401)["requests"] == 0
    assert not window.snapshot(401)["alerts"]


@pytest.mark.asyncio
async def test_metrics_do_not_collect_urls_or_request_content():
    from app.gateway.operations import OperationsMiddleware, RequestWindow

    async def endpoint(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"private-answer"})

    async def send(event):
        pass

    window = RequestWindow()
    middleware = OperationsMiddleware(endpoint, window=window)
    await middleware({"type": "http", "path": "/private-name", "query_string": b"private-token"}, None, send)
    snapshot = window.snapshot()
    assert snapshot["requests"] == 1 and snapshot["active"] == 0
    assert "private" not in str(snapshot)


@pytest.mark.asyncio
async def test_inflight_under_concurrent_requests():
    import asyncio

    from app.gateway.operations import OperationsMiddleware, RequestWindow

    release = asyncio.Event()
    ready = asyncio.Event()
    window = RequestWindow()

    async def serve(scope, receive, send):
        if window.snapshot()["active"] == 32:
            ready.set()
        await release.wait()
        await send({"type": "http.response.start", "status": 200})

    async def send(event):
        pass

    middleware = OperationsMiddleware(serve, window)
    jobs = [asyncio.create_task(middleware({"type": "http", "path": "/test"}, None, send)) for _ in range(32)]
    try:
        await asyncio.wait_for(ready.wait(), timeout=5)
        assert window.snapshot()["active"] == len(jobs)
    finally:
        release.set()
        await asyncio.gather(*jobs)
    result = window.snapshot()
    assert result["requests"] == result["samples"] == len(jobs)
    assert result["active"] == result["errors"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "source", "status"),
    [
        ("admin", "session", 200),
        ("regional_admin", "session", 403),
        ("user", "session", 403),
        ("admin", "pat", 403),
    ],
)
async def test_metrics_require_interactive_system_administrator(role, source, status):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.gateway.routers.management import router

    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def signed_session(request, call_next):
        request.state.user = SimpleNamespace(id="test-account", system_role=role, disabled=False)
        request.state.auth_source = source
        return await call_next(request)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/admin/operations/metrics")
    assert response.status_code == status
    if status == 200:
        assert "no-store" in response.headers["cache-control"]
        assert "test-account" not in response.text
        assert {"p95_ms", "samples", "requests", "errors", "alerts"} <= response.json().keys()


def test_multiblock_backup_and_journal_conflict(tmp_path, monkeypatch):
    from scripts.secure_sqlite_backup import BLOCK, backup, restore, verify

    source, archive, copy = (tmp_path / name for name in ("large.db", "copy.scb", "new.db"))
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setenv("SC_BACKUP_STAGING", str(staging))
    monkeypatch.setenv("SC_BACKUP_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    data = os.urandom(BLOCK + 65)
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE data (content BLOB)")
        db.execute("INSERT INTO data VALUES (?)", (data,))
        db.commit()
    backup(source, archive)
    verify(archive)
    wal = tmp_path / "new.db-wal"
    wal.touch()
    with pytest.raises(FileExistsError):
        restore(archive, copy)
    assert not copy.exists()
    wal.unlink()
    restore(archive, copy)
    with closing(sqlite3.connect(copy)) as db:
        assert db.execute("SELECT content FROM data").fetchone()[0] == data
    short = tmp_path / "short.scb"
    short.write_bytes(archive.read_bytes()[:-1])
    with pytest.raises(ValueError):
        verify(short)
    assert not list(staging.iterdir())


def test_empty_sqlite_backup_uses_snapshot_size(tmp_path, monkeypatch):
    from scripts.secure_sqlite_backup import backup, restore, verify

    monkeypatch.setenv("SC_BACKUP_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    source, vault, restored = [tmp_path / name for name in ("empty.db", "empty.scb", "copy.db")]
    source.touch()
    backup(source, vault)
    verify(vault)
    restore(vault, restored)
    assert source.stat().st_size == 0
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)


def test_latency_and_business_metrics_expire_together(monkeypatch):
    import app.gateway.operations as ops

    now = 500.0
    monkeypatch.setattr(ops, "monotonic", lambda: now)
    window = ops.RequestWindow()
    window.finish(now, 429, 10, 130)
    window.finish(now, 404, 20, 30)
    window.decision(True, 8)
    window.decision(False, 12)
    with window.query():
        now += 0.1
    with pytest.raises(TimeoutError), window.query():
        raise TimeoutError
    snapshot = window.snapshot()
    assert (snapshot["client_errors"], snapshot["rate_limited"], snapshot["total_p95_ms"]) == (2, 1, 130)
    assert (snapshot["decisions"], snapshot["matched"], snapshot["decision_avg_ms"]) == (2, 1, 10)
    assert (snapshot["queries"], snapshot["query_errors"], snapshot["query_timeouts"]) == (2, 1, 1)
    assert snapshot["query_avg_ms"] == 50
    now += 301
    assert window.snapshot()["queries"] == window.snapshot()["decisions"] == 0
    assert window.snapshot()["total_p95_ms"] is None


@pytest.mark.asyncio
async def test_query_timeouts_distinguish_denial_and_cancellation():
    import asyncio

    from app.gateway.operations import RequestWindow

    window = RequestWindow()
    with pytest.raises(ValueError), window.query(ignored=(ValueError,)):
        raise ValueError("权限拒绝")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0) as deadline:
            with window.query(deadline):
                await asyncio.sleep(0)
    snapshot = window.snapshot()
    assert snapshot["queries"] == snapshot["query_errors"] == snapshot["query_timeouts"] == 1


def test_statistics_delivery_window(monkeypatch):
    from app.gateway import operations

    monkeypatch.setattr(operations, "monotonic", lambda: 100)
    window = operations.RequestWindow()
    window.verification(True)
    window.verification(False)
    result = window.snapshot()
    assert result["verifications"] == 2 and result["verification_failures"] == 1
    assert window.snapshot(401)["verifications"] == 0
