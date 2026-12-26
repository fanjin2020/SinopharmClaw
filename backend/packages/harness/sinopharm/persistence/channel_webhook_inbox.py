"""回调持久化收件箱。已完成的行仅保留幂等键，不保留载荷。"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sinopharm.persistence.base import Base

# 该队列只接受已由 GitHub 路由验证的回调。GitHub delivery ID 在该提供方内唯一。
inbox = sa.Table(
    "channel_webhook_inbox",
    Base.metadata,
    sa.Column("delivery_id", sa.String(128), primary_key=True),
    sa.Column("event", sa.String(64), nullable=False),
    sa.Column("payload", sa.JSON),
    sa.Column("available_at", sa.BigInteger, nullable=False),
    sa.Column("claim_token", sa.String(32)),
    sa.Column("completed_at", sa.BigInteger),
    sa.Column("received_at", sa.BigInteger),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("first_failure_at", sa.BigInteger),
    sa.Column("error_kind", sa.String(24)),
    sa.Column("isolated_at", sa.BigInteger),
    sa.Index("ix_channel_webhook_inbox_ready", "completed_at", "available_at", "delivery_id"),
)

consumers = sa.Table(
    "sc_channel_consumers",
    Base.metadata,
    sa.Column("provider", sa.String(32), primary_key=True),
    sa.Column("last_seen", sa.BigInteger, nullable=False),
)

WEBHOOK_MAX_ATTEMPTS = 6
WEBHOOK_LEASE_SECONDS = 120
WEBHOOK_RETRY_SECONDS = 10
WEBHOOK_DEDUPE_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class WebhookDelivery:
    delivery_id: str
    event: str
    payload: dict
    claim_token: str
    attempts: int


class ChannelWebhookInbox:
    def __init__(self, session_factory: Callable) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _clock(session):
        clock = sa.func.clock_timestamp() if session.bind.dialect.name == "postgresql" else sa.func.current_timestamp()
        return sa.cast(sa.extract("epoch", clock), sa.BigInteger)

    async def enqueue(self, delivery_id: str, event: str, payload: dict) -> None:
        async with self._session_factory() as session, session.begin():
            insert = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
            await session.execute(insert(inbox).values(delivery_id=delivery_id, event=event, payload=payload, received_at=self._clock(session), available_at=self._clock(session)).on_conflict_do_nothing(index_elements=[inbox.c.delivery_id]))

    async def claim(self) -> WebhookDelivery | None:
        async with self._session_factory() as session, session.begin():
            clock = self._clock(session)
            ready = (inbox.c.completed_at.is_(None), inbox.c.isolated_at.is_(None), inbox.c.available_at <= clock, inbox.c.attempts < WEBHOOK_MAX_ATTEMPTS)
            candidate = sa.select(inbox.c.delivery_id).where(*ready).order_by(inbox.c.available_at, inbox.c.delivery_id).limit(1).with_for_update(skip_locked=True).scalar_subquery()
            token = uuid4().hex
            # 单条 UPDATE 同时选择并抢占，SQLite 也可防止两个消费者抢到同一回调。
            result = await session.execute(
                sa.update(inbox)
                .where(*ready, inbox.c.delivery_id == candidate)
                .values(claim_token=token, attempts=inbox.c.attempts + 1, available_at=clock + WEBHOOK_LEASE_SECONDS)
                .returning(inbox.c.delivery_id, inbox.c.event, inbox.c.payload, inbox.c.attempts)
            )
            row = result.first()
            return WebhookDelivery(row.delivery_id, row.event, row.payload, token, row.attempts) if row else None

    async def prune(self) -> None:
        async with self._session_factory() as session, session.begin():
            clock = self._clock(session)
            # 最后一次领取后进程可能崩溃。租约到期转隔离，给管理员七天复核。
            await session.execute(
                inbox.update()
                .where(inbox.c.completed_at.is_(None), inbox.c.isolated_at.is_(None), inbox.c.attempts >= WEBHOOK_MAX_ATTEMPTS, inbox.c.available_at <= clock)
                .values(isolated_at=clock, claim_token=None, error_kind="lease_expired", first_failure_at=sa.func.coalesce(inbox.c.first_failure_at, clock))
            )
            await session.execute(inbox.update().where(inbox.c.completed_at.is_(None), inbox.c.isolated_at < clock - WEBHOOK_DEDUPE_SECONDS).values(payload=sa.null(), completed_at=clock))
            expired = sa.select(inbox.c.delivery_id).where(inbox.c.completed_at < clock - WEBHOOK_DEDUPE_SECONDS).order_by(inbox.c.completed_at).limit(1000).scalar_subquery()
            await session.execute(sa.delete(inbox).where(inbox.c.delivery_id.in_(expired)))

    async def finish(self, delivery: WebhookDelivery, *, retry: bool = False, reason: str = "admission") -> None:
        async with self._session_factory() as session, session.begin():
            clock = self._clock(session)
            if retry:
                values = dict(
                    claim_token=None,
                    available_at=clock + WEBHOOK_RETRY_SECONDS * 2 ** (delivery.attempts - 1),
                    first_failure_at=sa.func.coalesce(inbox.c.first_failure_at, clock),
                    error_kind=reason if reason in {"admission", "timeout", "disabled"} else "other",
                    isolated_at=clock if delivery.attempts >= WEBHOOK_MAX_ATTEMPTS else None,
                )
            else:
                values = dict(claim_token=None, payload=sa.null(), completed_at=clock)
            await session.execute(
                sa.update(inbox)
                .where(
                    inbox.c.delivery_id == delivery.delivery_id,
                    inbox.c.claim_token == delivery.claim_token,
                    inbox.c.available_at > clock,
                )
                .values(**values)
            )

    async def heartbeat(self):
        async with self._session_factory() as db, db.begin():
            insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
            clock = self._clock(db)
            await db.execute(insert(consumers).values(provider="github", last_seen=clock).on_conflict_do_update(index_elements=[consumers.c.provider], set_={"last_seen": clock}))

    async def check_storage(self):
        """验证迁移列和写权限，不插入探测事件，不改动任何回调。"""
        async with self._session_factory() as db:
            await db.execute(sa.select(consumers.c.last_seen).limit(0))
            await db.execute(sa.select(inbox).limit(0))
            await db.execute(inbox.insert().from_select(["delivery_id", "event", "available_at"], sa.select(sa.literal("check"), sa.literal("probe"), self._clock(db)).where(sa.false())))
            await db.rollback()

    async def overview(self, *, page=1, state="all", search=""):
        async with self._session_factory() as db:
            clock = await db.scalar(sa.select(self._clock(db)))
            seen = await db.scalar(sa.select(consumers.c.last_seen).where(consumers.c.provider == "github"))
            c = inbox.c
            pending = sa.and_(c.completed_at.is_(None), c.isolated_at.is_(None))
            count, oldest = (await db.execute(sa.select(sa.func.count(), sa.func.min(c.received_at)).where(pending))).one()
            isolated = await db.scalar(sa.select(sa.func.count()).where(c.completed_at.is_(None), c.isolated_at.is_not(None)))
            filters = [c.completed_at.is_(None)]
            if state == "isolated":
                filters.append(c.isolated_at.is_not(None))
            elif state == "pending":
                filters.append(c.isolated_at.is_(None))
            if search.strip():
                filters.append(c.delivery_id.contains(search.strip(), autoescape=True))
            matched = await db.scalar(sa.select(sa.func.count()).where(*filters))
            entries = (
                await db.execute(
                    sa.select(c.delivery_id, c.attempts, c.first_failure_at, c.error_kind, c.isolated_at, c.available_at).where(*filters).order_by(c.isolated_at.is_not(None), c.received_at, c.delivery_id).limit(50).offset((page - 1) * 50)
                )
            ).mappings()
            return dict(matched=matched, worker_seen=seen, worker_online=bool(seen and clock - seen <= 90), pending=count, oldest_seconds=max(0, clock - oldest) if oldest else 0, isolated=isolated, items=[dict(e) for e in entries])

    @classmethod
    async def resolve(cls, db, delivery_id, action):
        """仅处理未完成且没有有效租约的事件，重新投递和清理要求先隔离。"""
        c = inbox.c
        clock = cls._clock(db)
        where = [c.delivery_id == delivery_id, c.completed_at.is_(None), sa.or_(c.claim_token.is_(None), c.available_at <= clock)]
        if action == "isolate":
            where.append(c.isolated_at.is_(None))
            values = dict(isolated_at=clock, claim_token=None, error_kind="manual")
        elif action == "retry":
            where.extend([c.isolated_at.is_not(None), c.isolated_at >= clock - WEBHOOK_DEDUPE_SECONDS])
            values = dict(attempts=0, available_at=clock, claim_token=None, isolated_at=None, error_kind=None, first_failure_at=None)
        elif action == "clear":
            where.append(c.isolated_at.is_not(None))
            values = dict(payload=sa.null(), completed_at=clock, claim_token=None)
        else:
            raise ValueError("未知回调处置操作")
        return bool((await db.execute(inbox.update().where(*where).values(**values))).rowcount)
