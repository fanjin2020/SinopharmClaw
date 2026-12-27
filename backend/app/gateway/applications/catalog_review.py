"""来源日检与管理员重试共用持久化状态。复检只维护草稿和核验时间，不延长失败来源的有效期。"""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import catalog, ops_delivery
from app.gateway.applications.contracts import EXTERNAL_DATABASES
from app.gateway.data_sources import database
from app.gateway.organization.result_scope import digest
from app.gateway.organization.writes import insert_unique
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.ops_jobs import jobs

KIND = "catalog_review"
INTERVAL = timedelta(hours=24)
LEASE = 90


def now():
    return datetime.now(UTC)


def threshold():
    try:
        return max(1, int(os.getenv("SC_CATALOG_ALERT_FAILURES", "2")))
    except ValueError:
        return 2


def review_key(row):
    return digest([KIND, row["app_id"], row["id"]])[:32]


def monitored(row):
    if not row["enabled"] or row["kind"] not in ("api", "database"):
        return False
    cfg = row["config"]
    if row["kind"] == "api":
        return bool(row["draft"])
    return cfg.get("connection") != "system-hr" and (cfg.get("connection") not in EXTERNAL_DATABASES or bool(cfg.get("tables")))


def success_at(row):
    raw = (row["published"] or row["draft"] or {}).get("scanned_at")
    try:
        value = datetime.fromisoformat(raw)
        return value.astimezone(UTC) if value.tzinfo else None
    except (TypeError, ValueError):
        return None


def status(row, state, instant):
    last = success_at(row)
    remaining = None
    if row["published"]:
        remaining = max(0, int((last + catalog.REVIEW_VALIDITY - instant).total_seconds())) if last and last <= instant else 0
    return dict(
        reference=review_key(row)[:12],
        last_success_at=last.isoformat() if last else None,
        remaining_seconds=remaining,
        failures=state.get("failures", 0),
        category=state.get("category"),
        recovered_at=state.get("recovered_at"),
        alerting=bool(state.get("alert_id")),
    )


async def states(db):
    return dict((await db.execute(sa.select(jobs.c.job_id, jobs.c.result).where(jobs.c.kind == KIND))).all())


def category(exc):
    # 只使用固定分类，严禁把异常文本、连接地址、账号或响应内容写入状态和推送。
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, sa.exc.TimeoutError)):
        return "超时"
    if isinstance(exc, (PermissionError, HTTPException)):
        return "访问受限"
    if isinstance(exc, (OSError, httpx.HTTPError, sa.exc.DBAPIError)):
        return "连接异常"
    return "核验失败"


async def claim(row, *, automatic):
    """先领取短租约再连接外库，避免多个网关将同一轮失败重复计数。"""
    key, owner, instant = review_key(row), uuid4().hex, now()
    last = success_at(row)
    if automatic and last and instant - last < INTERVAL:
        return None
    ts = instant.timestamp()
    c = jobs.c
    async with database.require_session_factory().begin() as db:
        await insert_unique(db, jobs, [c.job_id], job_id=key, kind=KIND, status="queued", submitted_at=ts, attempt=0, result={})
        available = sa.and_(c.job_id == key, c.kind == KIND, sa.or_(c.owner.is_(None), c.lease_until <= ts))
        if automatic:
            available &= sa.or_(c.finished_at.is_(None), c.finished_at <= ts - INTERVAL.total_seconds())
        claimed = await db.execute(jobs.update().where(available).values(owner=owner, lease_until=ts + LEASE, started_at=ts, status="running").returning(c.result))
        state = claimed.scalar_one_or_none()
        if state is None:
            if automatic:
                return None
            raise HTTPException(409, "该来源正在核验，请稍后刷新")
    return owner, state


async def complete(row, lease, *, failure=None):
    """状态变更与告警入队同一事务提交。一段连续失败最多对应一个投递编号。"""
    owner, state = lease
    key, instant = review_key(row), now()
    ts = instant.timestamp()
    c = jobs.c
    async with database.require_session_factory().begin() as db:
        valid = sa.and_(c.job_id == key, c.kind == KIND, c.owner == owner, c.lease_until > ts)
        release = jobs.update().where(valid).values(owner=None, lease_until=None)
        if failure is not None:
            src = app_sources.c
            version = await db.scalar(sa.select(src.revision).where(src.id == row["id"], src.app_id == row["app_id"], src.enabled.is_(True)))
            if version != row["revision"] or isinstance(failure, HTTPException) and failure.status_code in (404, 409):
                # 版本冲突、删除或停用不算外库异常，也不清除之前的连续失败。
                await db.execute(release.values(status="skipped"))
                return
        previous = state.get("alert_id")
        new_alert = None
        if failure is None:
            state = {"failures": 0, "recovered_at": instant.isoformat() if state.get("failures") else state.get("recovered_at")}
        else:
            state.update(failures=state.get("failures", 0) + 1, category=category(failure))
            if state["failures"] >= threshold() and not previous:
                new_alert = state["alert_id"] = uuid4().hex
        update = release.values(status="failed" if failure else "completed", attempt=state["failures"], finished_at=ts, result=state)
        if not (await db.execute(update)).rowcount:
            return
        if new_alert:
            info = status(row, state, instant)
            await ops_delivery.enqueue_review(db, new_alert, {k: info[k] for k in ("reference", "failures", "category", "remaining_seconds")})
        elif previous and not failure:
            await ops_delivery.resolve_review(db, previous)
