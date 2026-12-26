"""分角色 IM 的共享入队、消费恢复和连接边界。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.channels.service import ChannelService
from app.channels.store import JsonChannelStore
from app.gateway.github import inbox_worker
from sinopharm.persistence.channel_webhook_inbox import ChannelWebhookInbox, consumers, inbox


@pytest.mark.asyncio
async def test_inbox_deduplicates_and_worker_recovers_claim(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'webhook.sqlite'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(inbox.create)
            await conn.run_sync(consumers.create)
        session_factory = async_sessionmaker(engine)
        first = ChannelWebhookInbox(session_factory)
        second = ChannelWebhookInbox(session_factory)
        await asyncio.gather(first.enqueue("one", "issues", {"issue": {"number": 1}}), second.enqueue("one", "issues", {"issue": {"number": 1}}))
        claims = [claim for claim in await asyncio.gather(first.claim(), second.claim()) if claim is not None]
        assert len(claims) == 1

        # 模拟 Worker 抢占后退出，另一个 Worker 在租期结束后恢复该回调。
        async with session_factory() as session, session.begin():
            await session.execute(sa.update(inbox).values(available_at=0))

        admitted = AsyncMock()
        service = SimpleNamespace(
            bus=object(),
            manager=SimpleNamespace(admit_webhook=admitted),
            get_channel_config=lambda _: {},
            is_channel_enabled=lambda provider: provider == "github",
        )
        processed = asyncio.Event()

        async def fake_fanout(bus, event, delivery_id, payload, *, publish_inbound, **kwargs):
            assert (event, delivery_id, payload["issue"]["number"]) == ("issues", "one", 1)
            await publish_inbound(delivery_id)

        class ObservedInbox(ChannelWebhookInbox):
            async def finish(self, delivery, *, retry=False):
                await super().finish(delivery, retry=retry)
                processed.set()

        monkeypatch.setattr(inbox_worker, "fanout_event", fake_fanout)
        restarted = ObservedInbox(session_factory)
        consumer = asyncio.create_task(inbox_worker.consume_webhooks(service, restarted))
        try:
            await asyncio.wait_for(processed.wait(), timeout=3)
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        admitted.assert_awaited_once_with("one")

        await first.finish(claims[0], retry=True)
        await second.enqueue("one", "issues", {"duplicate": True})
        assert await restarted.claim() is None
        async with session_factory() as session:
            row = (await session.execute(sa.select(inbox.c.payload, inbox.c.completed_at))).one()
            assert row.payload is None
            assert row.completed_at is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_web_service_does_not_start_manager_or_transport(monkeypatch, tmp_path):
    leadership = SimpleNamespace(
        acquire=AsyncMock(),
        observe_all=AsyncMock(),
        peer_transport_running=lambda provider: provider == "telegram",
        held_providers=lambda: (),
    )
    service = ChannelService(
        {"telegram": {"enabled": True}},
        run_transports=False,
        leadership=leadership,
        store=JsonChannelStore(tmp_path / "store.json"),
    )
    start = AsyncMock()
    monkeypatch.setattr(service.manager, "start", start)
    await service.start()
    try:
        assert await service.ensure_channel_ready("telegram")
        assert not await service.restart_channel("telegram")
        assert await service.configure_channel("telegram", {"enabled": True})
        start.assert_not_awaited()
        leadership.acquire.assert_not_awaited()
        assert service.get_channel("telegram") is None
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_web_restart_reports_worker_ownership(monkeypatch):
    from app.gateway.routers import channels

    service = SimpleNamespace(runs_transports=False, restart_channel=AsyncMock())
    monkeypatch.setattr(channels, "require_admin_user", AsyncMock())
    monkeypatch.setattr("app.channels.service.get_channel_service", lambda: service)
    reply = await channels.restart_channel("github", SimpleNamespace())
    assert not reply.success and "Worker" in reply.message
    service.restart_channel.assert_not_called()
