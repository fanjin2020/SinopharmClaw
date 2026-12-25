"""Database-backed admin jobs with conditional leases and bounded recovery."""

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime
from time import time
from uuid import uuid4

import sqlalchemy as sa

from app.gateway.applications import ops_delivery
from app.gateway.data_sources import database
from app.gateway.organization.writes import insert_unique
from sinopharm.persistence.ops_delivery import outbox
from sinopharm.persistence.ops_jobs import jobs

logger = logging.getLogger(__name__)
KIND = "full_drift_scan"
LEASE = 90
POLL = 5
MAX_ATTEMPTS = 3
c = jobs.c


def public(row):
    def stamp(value):
        return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None

    return {key: row[key] for key in ("job_id", "kind", "status", "attempt", "result")} | {
        "delivery_status": row.get("delivery_status"),
        "delivery_attempt": row.get("delivery_attempt"),
        "delivery_reason": row.get("reason"),
        "submitted_at": stamp(row["submitted_at"]),
        "started_at": stamp(row["started_at"]),
        "finished_at": stamp(row["finished_at"]),
        "summary": (row["result"] or {}).get("summary", "等待巡检" if row["status"] == "queued" else "正在巡检"),
    }


async def submit():
    sf = database.require_session_factory()
    for _ in range(3):
        async with sf.begin() as db:
            job_id = uuid4().hex
            inserted = await insert_unique(db, jobs, [c.active_slot], job_id=job_id, kind=KIND, active_slot=KIND, status="queued", submitted_at=time(), attempt=0)
            predicate = c.job_id == job_id if inserted else c.active_slot == KIND
            row = (await db.execute(sa.select(jobs).where(predicate))).mappings().one_or_none()
            if row is not None:
                return public(row), inserted
    raise RuntimeError("Unable to allocate a stable operations job")


async def recent(job_id=None):
    async with database.require_session_factory()() as db:
        stmt = sa.select(jobs, outbox.c.status.label("delivery_status"), outbox.c.attempt.label("delivery_attempt"), outbox.c.reason).outerjoin(outbox, outbox.c.job_id == c.job_id).where(c.kind == KIND)
        stmt = stmt.where(c.job_id == job_id) if job_id else stmt.order_by(c.submitted_at.desc(), c.job_id).limit(10)
        return [public(row) for row in (await db.execute(stmt)).mappings()]


async def claim(owner):
    now = time()
    expired = sa.and_(c.status == "running", c.lease_until <= now)
    async with database.require_session_factory().begin() as db:
        await db.execute(jobs.update().where(c.active_slot == KIND, expired, c.attempt >= MAX_ATTEMPTS).values(status="failed", active_slot=None, owner=None, lease_until=None, finished_at=now, result={"summary": "巡检恢复次数已达上限"}))
        claimed = await db.execute(
            jobs.update()
            .where(c.active_slot == KIND, sa.or_(c.status == "queued", expired), c.attempt < MAX_ATTEMPTS)
            .values(status="running", started_at=now, owner=owner, lease_until=now + LEASE, attempt=c.attempt + 1)
            .returning(c.job_id)
        )
        return claimed.scalar_one_or_none()


async def update_owned(job_id, expected_owner, *, event=None, **values):
    now = time()
    async with database.require_session_factory().begin() as db:
        changed = await db.execute(jobs.update().where(c.job_id == job_id, c.owner == expected_owner, c.status == "running", c.lease_until > now).values(**values))
        if changed.rowcount != 1:
            return False
        if event is not None:
            await ops_delivery.enqueue(db, job_id, event)
        return True


async def worker(run, notify=None):
    while True:
        try:
            owner = uuid4().hex
            if job_id := await claim(owner):
                await _execute(job_id, owner, run, notify)
        except Exception:
            logger.exception("Administrative job worker iteration failed")
        await asyncio.sleep(POLL)


async def _execute(job_id, owner, run, notify):
    task = asyncio.create_task(run())
    try:
        while not (await asyncio.wait({task}, timeout=LEASE / 3))[0]:
            if not await update_owned(job_id, owner, lease_until=time() + LEASE):
                return
        try:
            output = task.result()
            result = {name: output[name] for name in ("scanned", "clean", "drifted", "errors")}
            result["summary"] = "共检 {scanned} 个外库 · 正常 {clean} · 漂移 {drifted} · 异常 {errors}".format(**result)
            status = "completed"
        except Exception:
            logger.exception("Administrative scan failed")
            result = {"summary": "巡检执行失败，详情见服务日志"}
            status = "failed"
        event = output if status == "completed" and result["drifted"] else None
        saved = await update_owned(job_id, owner, event=event, status=status, finished_at=time(), result=result, active_slot=None, owner=None, lease_until=None)
        if saved and event and notify is not None:
            await ops_delivery.deliver_one(notify)
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
