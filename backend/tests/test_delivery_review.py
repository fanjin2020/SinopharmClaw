"""隔离、幂等、过期载荷清理以及 Web、Worker 各自的健康状态。"""

from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway import health
from sinopharm.persistence.channel_webhook_inbox import WEBHOOK_MAX_ATTEMPTS, ChannelWebhookInbox, consumers, inbox


@pytest.mark.asyncio
async def test_retries_isolation_restore_and_purge(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
    sf = async_sessionmaker(engine)
    box = ChannelWebhookInbox(sf)
    try:
        service = SimpleNamespace(webhook_inbox=box, get_status=lambda: {"service_running": True})
        assert await health._probe_inbox(service) == health.PROBE_UNREACHABLE
        async with engine.begin() as conn:
            await conn.run_sync(inbox.create)
            await conn.run_sync(consumers.create)
        assert await health._probe_inbox(service) == health.PROBE_OK
        assert not (await box.overview())["worker_online"]
        await box.heartbeat()
        assert (await box.overview())["worker_online"]
        async with sf.begin() as db:
            await db.execute(consumers.update().values(last_seen=1))
        assert not (await box.overview())["worker_online"]
        await box.enqueue("one", "issues", {"internal": "private"})
        for attempt in range(WEBHOOK_MAX_ATTEMPTS):
            item = await box.claim()
            assert item.attempts == attempt + 1
            async with sf.begin() as db:
                assert not await box.resolve(db, "one", "isolate")
            await box.finish(item, retry=True, reason="timeout")
            assert await box.claim() is None
            state = await box.overview()
            assert "private" not in str(state)
            row = state["items"][0]
            assert row["error_kind"] == "timeout" and row["available_at"] - row["first_failure_at"] >= 10 * 2**attempt
            async with sf.begin() as db:
                await db.execute(inbox.update().values(available_at=0))
        assert state["isolated"] == 1 and await box.claim() is None
        async with sf.begin() as db:
            assert await box.resolve(db, "one", "retry")
            assert not await box.resolve(db, "one", "retry")
        delivery = await box.claim()
        assert delivery.attempts == 1
        await box.finish(delivery)
        await box.enqueue("one", "issues", {"again": True})
        assert await box.claim() is None
        for key in ("expired", "manual"):
            await box.enqueue(key, "issues", {"private": "test"})
            async with sf.begin() as db:
                assert not await box.resolve(db, key, "clear")
                assert await box.resolve(db, key, "isolate")
        async with sf.begin() as db:
            assert await box.resolve(db, "manual", "clear")
            await db.execute(inbox.update().where(inbox.c.delivery_id == "expired").values(isolated_at=1))
        await box.prune()
        async with sf() as db:
            assert list(await db.scalars(sa.select(inbox.c.payload))) == [None] * 3
    finally:
        await engine.dispose()
