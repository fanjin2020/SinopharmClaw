"""工作进程消费已验签回调，运行接纳后才清除载荷。"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import TYPE_CHECKING

from app.gateway.github.dispatcher import fanout_event
from sinopharm.persistence.channel_webhook_inbox import WEBHOOK_LEASE_SECONDS, ChannelWebhookInbox, WebhookDelivery

if TYPE_CHECKING:
    from app.channels.message_bus import InboundMessage
    from app.channels.service import ChannelService

logger = logging.getLogger(__name__)


async def _admit_delivery(service: ChannelService, delivery: WebhookDelivery) -> None:
    config = service.get_channel_config("github") or {}
    login = config.get("default_mention_login")
    failures: list[Exception] = []

    async def admit(msg: InboundMessage) -> None:
        try:
            await service.manager.admit_webhook(msg)
        except Exception as exc:
            # 一个智能体的会话繁忙不应阻断其他匹配的智能体。
            failures.append(exc)

    async with asyncio.timeout(WEBHOOK_LEASE_SECONDS / 2):
        await fanout_event(
            service.bus,
            delivery.event,
            delivery.delivery_id,
            delivery.payload,
            operator_default_mention_login=login if isinstance(login, str) else None,
            publish_inbound=admit,
        )
    if failures:
        raise failures[0]


async def consume_webhooks(service: ChannelService, inbox: ChannelWebhookInbox) -> None:
    next_prune = next_heartbeat = 0.0
    while True:
        try:
            if not service.is_channel_enabled("github"):
                await asyncio.sleep(5)
                continue
            if monotonic() >= next_heartbeat:
                await inbox.heartbeat()
                next_heartbeat = monotonic() + 15
            if monotonic() >= next_prune:
                await inbox.prune()
                next_prune = monotonic() + 3600
            delivery = await inbox.claim()
            if delivery is None:
                await asyncio.sleep(1)
                continue

            try:
                if not service.is_channel_enabled("github"):
                    # 滚动更新期间 Web 和 Worker 的开关可能短暂不一致。
                    await inbox.finish(delivery, retry=True, reason="disabled")
                    continue
                await _admit_delivery(service, delivery)
            except Exception as exc:
                logger.warning("GitHub 回调接纳失败，按重试次数退避或隔离，delivery=%s error=%s", delivery.delivery_id, type(exc).__name__)
                await inbox.finish(delivery, retry=True, reason="timeout" if isinstance(exc, TimeoutError) else "admission")
            else:
                await inbox.finish(delivery)
        except Exception as exc:
            logger.error("GitHub 回调收件箱暂不可用：%s", type(exc).__name__)
            await asyncio.sleep(5)
