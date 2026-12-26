import asyncio
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from alembic import command
from deerflow.persistence import bootstrap
from deerflow.persistence.ops_delivery import outbox, settings
from deerflow.persistence.ops_jobs import jobs
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.applications import closing_cache, ops_delivery, ops_jobs
from app.gateway.routers import admin_ops


@pytest.mark.asyncio
async def test_generation_and_failure(monkeypatch):
    redis = AsyncMock()
    redis.get.return_value = b"first"
    monkeypatch.setattr(closing_cache, "_get_redis", lambda: redis)
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    assert await closing_cache._generation() == b"first"
    assert (await closing_cache.invalidate_all(detailed=True))["status"] == "success"
    assert redis.set.await_args.args[0] == closing_cache.GENERATION
    redis.get.side_effect = redis.set.side_effect = TimeoutError()
    assert await closing_cache._generation() is None
    assert (await closing_cache.invalidate_all(detailed=True))["status"] == "failed"
    closing_cache._values[b"k"] = None
    assert (await closing_cache.invalidate_all(detailed=True))["status"] == "partial"


@pytest.mark.asyncio
async def test_outbox_retry_and_ownership(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'outbox.db'}")
    try:
        async with engine.begin() as db:
            await db.run_sync(jobs.create)
            await db.run_sync(outbox.create)
        sf = async_sessionmaker(engine)
        monkeypatch.setattr(ops_jobs.database, "require_session_factory", lambda: sf)
        job, _ = await ops_jobs.submit()
        key = job["job_id"]
        assert await ops_jobs.claim("one") == key
        event = {"items": [{"source_name": "A", "status": "drifted", "missing_tables": ["x"]}], "drifted": 1}
        assert not await ops_jobs.update_owned(key, "stale", event=event, status="completed")
        assert await ops_jobs.update_owned(key, "one", event=event, status="completed", active_slot=None)
        notify = AsyncMock(side_effect=[{"sent": False}, {"sent": True}])
        await asyncio.gather(*(ops_delivery.deliver_one(notify) for _ in range(2)))
        assert notify.await_count == 1
        assert notify.await_args.args[0]["items"][0]["missing_tables"] == 1
        async with sf.begin() as db:
            assert await db.scalar(sa.select(outbox.c.status)) == "pending"
            await db.execute(outbox.update().values(due=0))
        await ops_delivery.deliver_one(notify)
        await ops_delivery.deliver_one(notify)
        assert notify.await_count == 2
        async with sf() as db:
            assert await db.scalar(sa.select(outbox.c.status)) == "sent"
        assert not await ops_delivery.retry_failed(key)
        async with sf.begin() as db:
            await db.execute(outbox.update().values(status="pending", due=0, attempt=ops_delivery.LIMIT - 1))
        await ops_delivery.deliver_one(AsyncMock(return_value={"sent": False}))
        assert await ops_delivery.retry_failed(key)
        assert not await ops_delivery.retry_failed(key)
        await ops_delivery.deliver_one(AsyncMock(return_value={"sent": True}))
        assert (await ops_jobs.recent(key))[0]["delivery_status"] == "sent"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_config_and_migration(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")
    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        await asyncio.to_thread(command.downgrade, cfg, "0079_ops_jobs")
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda c: sa.inspect(c).has_table(settings.name))
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        sf = async_sessionmaker(engine)
        monkeypatch.setattr(ops_jobs.database, "require_session_factory", lambda: sf)
        from types import SimpleNamespace

        from cryptography.fernet import Fernet

        cipher = Fernet(Fernet.generate_key())
        monkeypatch.setattr(ops_delivery, "get_credentials_cipher", lambda: SimpleNamespace(encrypt_text=lambda v: cipher.encrypt(v.encode()).decode(), decrypt_text=lambda v: cipher.decrypt(v.encode()).decode()))
        first = await ops_delivery.save(dict(url="https://example.invalid/test", enabled=True, channel="wecom"))
        assert (await ops_delivery.load())["url"] == first["url"]
        async with sf() as db:
            assert "example.invalid" not in await db.scalar(sa.select(settings.c.ciphertext))
        await ops_delivery.save({**first, "enabled": False})
        await ops_delivery.receipt({**first, "last_attempt_at": "2026-01-01", "last_status": "old"})
        assert (await ops_delivery.load())["last_status"] is None
        with pytest.raises(admin_ops.HTTPException) as exc:
            await admin_ops._save_alert_config(first)
        assert exc.value.status_code == 503
        with pytest.raises(RuntimeError, match="防止降级丢失数据"):
            await asyncio.to_thread(command.downgrade, cfg, "0079_ops_jobs")
    finally:
        await engine.dispose()
