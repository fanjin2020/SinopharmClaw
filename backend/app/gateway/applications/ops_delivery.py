"""Persistent webhook settings and leased, at-least-once notification delivery."""

import asyncio
import json
import logging
from time import time
from uuid import uuid4

import sqlalchemy as sa

from app.gateway.data_sources import database
from app.gateway.organization.writes import insert_unique
from sinopharm.config.credentials_key import get_credentials_cipher
from sinopharm.persistence.ops_delivery import outbox, settings

logger = logging.getLogger(__name__)
NAME = "drift"
LIMIT = 4
c = outbox.c


async def load():
    async with database.require_session_factory()() as db:
        row = (await db.execute(sa.select(settings).where(settings.c.name == NAME))).mappings().one_or_none()
    if row is None:
        return None
    raw = await asyncio.to_thread(lambda: get_credentials_cipher().decrypt_text(row["ciphertext"]))
    return {**json.loads(raw), **{k: row[k] for k in ("revision", "last_status", "last_sent_at", "last_attempt_at")}}


async def save(cfg):
    raw = json.dumps({k: cfg[k] for k in ("enabled", "channel", "url")})
    encrypted = await asyncio.to_thread(lambda: get_credentials_cipher().encrypt_text(raw))
    values = dict(revision=uuid4().hex, ciphertext=encrypted, last_status=None, last_attempt_at=None, last_sent_at=None)
    async with database.require_session_factory().begin() as db:
        if cfg.get("revision"):
            res = await db.execute(settings.update().where(settings.c.name == NAME, settings.c.revision == cfg["revision"]).values(**values))
            saved = res.rowcount == 1
        else:
            saved = await insert_unique(db, settings, [settings.c.name], name=NAME, **values)
        if not saved:
            raise RuntimeError("configuration changed")
    return {**cfg, **{k: v for k, v in values.items() if k != "ciphertext"}}


async def receipt(cfg):
    values = {k: cfg[k] for k in ("last_attempt_at", "last_status")}
    if cfg.get("last_sent_at") == cfg["last_attempt_at"]:
        values["last_sent_at"] = cfg["last_sent_at"]
    async with database.require_session_factory().begin() as db:
        await db.execute(settings.update().where(settings.c.name == NAME, settings.c.revision == cfg["revision"], sa.or_(settings.c.last_attempt_at.is_(None), settings.c.last_attempt_at <= cfg["last_attempt_at"])).values(**values))


async def enqueue(db, job_id, output):
    items = []
    for item in output["items"]:
        if item["status"] == "drifted":
            items.append({"source_name": item["source_name"], **{key: len(item.get(key) or []) for key in ("missing_tables", "missing_columns", "impacted_metrics", "impacted_skills")}})
            if len(items) == 10:
                break
    await db.execute(outbox.insert().values(job_id=job_id, payload={"drifted": output["drifted"], "items": items}, status="pending", due=time(), attempt=0))


async def enqueue_review(db, job_id, review):
    # 复检异常独立于结构漂移统计，沿用同一个投递租约及失败退避。
    await db.execute(outbox.insert().values(job_id=job_id, payload={"review": review}, status="pending", due=time(), attempt=0))


async def resolve_review(db, job_id):
    # 恢复后终止尚未确认的投递及重试，保留已送达的历史回执。
    await db.execute(outbox.update().where(c.job_id == job_id, c.status.in_(("pending", "sending", "failed"))).values(status="resolved", owner=None, reason="recovered"))


async def deliver_one(notify):
    owner, now = uuid4().hex, time()
    ready = sa.and_(c.status.in_(["pending", "sending"]), c.due <= now)
    async with database.require_session_factory().begin() as db:
        await db.execute(outbox.update().where(ready, c.attempt >= LIMIT).values(status="failed", owner=None, reason="lease_expired"))
        job_id = await db.scalar(sa.select(c.job_id).where(ready, c.attempt < LIMIT).order_by(c.due, c.job_id).limit(1))
        if not job_id:
            return
        row = (await db.execute(outbox.update().where(ready, c.job_id == job_id, c.attempt < LIMIT).values(status="sending", owner=owner, due=now + 60, attempt=c.attempt + 1).returning(c.payload, c.attempt))).one_or_none()
    if row is None:
        return
    try:
        async with asyncio.timeout(30):
            response = await notify({**row.payload, "job_id": job_id})
        state = "sent" if response.get("sent") else "skipped" if response.get("reason") == "webhook_disabled_or_unconfigured" else "pending"
    except Exception as exc:
        logger.warning("Drift notification failed: %s", type(exc).__name__)
        state = "pending"
    if state == "pending" and row.attempt >= LIMIT:
        state = "failed"
    async with database.require_session_factory().begin() as db:
        await db.execute(
            outbox.update()
            .where(c.job_id == job_id, c.owner == owner, c.status == "sending")
            .values(status=state, owner=None, due=time() + 15 * 2 ** (row.attempt - 1), reason=None if state == "sent" else "disabled" if state == "skipped" else "delivery_unconfirmed")
        )


async def retry_failed(job_id):
    async with database.require_session_factory().begin() as db:
        changed = await db.execute(outbox.update().where(c.job_id == job_id, c.status == "failed").values(status="pending", due=time(), attempt=0, owner=None, reason=None))
        return changed.rowcount == 1


async def worker(notify):
    while True:
        try:
            await deliver_one(notify)
        except Exception as exc:
            logger.warning("Notification queue unavailable: %s", type(exc).__name__)
        await asyncio.sleep(5)
