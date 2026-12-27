"""将定时任务的明确绑定编译成工坊受限步骤，回执只保留核验所需信息。"""

import re
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.applications import closing, periods
from app.gateway.dispatching.engine import Choice
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.governance import results
from sinopharm.persistence.notification_deliveries.model import NotificationDeliveryRow

from . import assets, execution, release
from .access import deny, session
from .compute import windows
from .contracts import Blueprint, Key, Strict, Trial
from .slots import month


class ReportSubscription(Strict):
    application_id: Key
    agent_id: Key
    skill_id: Key
    revision: int | None = Field(strict=True, ge=1)
    period_mode: Literal["latest_closed", "last_month", "last_6_months"]
    comparison: Literal["", "同比", "环比"]


async def published(uid, spec):
    # 历史结果的只读核验资格不能充当新一次执行授权。
    item = await release.bound(uid, spec.application_id, spec.agent_id, spec.skill_id, automatic=True)
    if spec.revision is not None and item["revision"] != spec.revision:
        raise HTTPException(409, f"固定版本 V{spec.revision} 已不再生效，请重新确认订阅版本。")
    return item


async def check_binding(uid, raw, reference):
    spec = ReportSubscription.model_validate(raw)
    item = await published(uid, spec)
    async with session()() as db:
        agent = await db.get(AgentRow, spec.agent_id)
        if not agent or (agent.name if uid == agent.user_id else ASSIGNED_AGENT_PREFIX + agent.id) != reference:
            deny()
    return spec, item


def period(spec, scheduled_for: datetime, timezone, dates):
    if not dates or not all(dates):
        raise HTTPException(409, "资产缺少共同关账信息，请检查统计期间。")
    closed = min(dates)
    if spec.period_mode == "last_month":
        local = scheduled_for.astimezone(ZoneInfo(timezone))
        requested = month(periods.shift(local.year * 100 + local.month, -1))
        if requested > closed:
            raise HTTPException(409, f"指定月份 {requested} 尚未共同关账，未替换月份。")
        return Trial(month=requested, comparison=spec.comparison)
    if spec.period_mode == "last_6_months":
        return Trial(month=month(periods.shift(int(closed.replace("-", "")), -5)), end_month=closed, comparison=spec.comparison)
    return Trial(month=closed, comparison=spec.comparison)


async def asset_closures(db, plans):
    """同时遵守资产静态截止月和适用来源的实时关账记录，不按日历猜测。"""
    configured = await closing.studio_epochs(db, {source["id"] for plan in plans for source in plan.sources})
    limits = []
    confirmed = None
    seen = set()
    for plan in plans:
        limit = plan.info.get("closed_through")
        if limit:
            limits.append(limit)
        for source in plan.sources:
            sid = source["id"]
            if sid not in configured:
                if not limit:
                    return []
                continue
            if not configured[sid][2]:
                return []
            scope = frozenset(plan.scope.values())
            if (sid, scope) in seen:
                continue
            seen.add((sid, scope))
            months = await closing.studio_confirmed_months(db, sid, scope)
            confirmed = months if confirmed is None else confirmed.intersection(months)
    if confirmed is None:
        return limits
    latest = max((month(key) for key in confirmed if not limits or month(key) <= min(limits)), default=None)
    return [latest] if latest else []


async def prepare(runtime, uid, thread, reference):
    spec, item = await check_binding(uid, runtime["binding"], reference)
    body = Blueprint.model_validate(item["body"])
    async with session()() as db:
        plans, _ = await assets.prepare(db, uid, spec.application_id, body.steps, Trial(month=body.cases[0].month))
        dates = await asset_closures(db, plans)
        trial = period(spec, datetime.fromisoformat(runtime["scheduled_for"]), runtime["timezone"], dates)
        plans, _ = await assets.prepare(db, uid, spec.application_id, body.steps, trial)
        months, baseline = windows(trial)
        for key in dict.fromkeys([*months, *baseline.values()]):
            for plan in plans:
                if not await closing.studio_closed(db, plan.sources, plan.scope.values(), int(key.replace("-", ""))):
                    raise HTTPException(409, f"指定月份 {key} 关账状态未通过核验，未替换月份。")
    # 复用工坊确认后的结构化入口，执行前仍需复核发布印记和每一步授权。
    choice = Choice(agent=spec.agent_id, skill=release.name(spec.skill_id), app=spec.application_id, reference=reference, user=uid, state="skill", operation="scheduled")
    choice.continuation = (trial, item["stamp"])
    plan = await execution.prepare(choice, uid, thread, None)
    plan.scheduled_report = {
        **spec.model_dump(),
        "revision": item["revision"],
        "month": trial.month,
        "end_month": trial.end_month,
        "notification_scope": runtime["notification_scope"],
    }
    return plan


async def verified(run, data):
    """在授权快照中记录实际版本和核验号。未取到完整期间不能报成功。"""
    requested, _ = windows(run.trial)
    if data["revision"] != run.scheduled_report["revision"] or set(requested) != {cell["period"] for cell in data["cells"]}:
        deny()
    available = {c["period"] for c in data["cells"] if c["state"] == "value"}
    if data["status"] == "no_values" or set(requested) != available or any(c["state"] == "pending" for c in data["cells"]):
        raise HTTPException(409, "指定月份尚未关账或没有可交付数据。")
    async with session().begin() as db:
        where = sa.and_(results.c.run_id == run.run_id, results.c.user_id == run.uid, results.c.thread_id == run.thread)
        scope = await db.scalar(sa.select(results.c.scope).where(where).with_for_update())
        studio = (scope or {}).get("studio", {})
        if studio.get("stamp") != run.stamp or studio.get("report") != run.scheduled_report:
            deny()
        report = {**run.scheduled_report, "proof": data["proof"][:16], "status": data["status"]}
        await db.execute(results.update().where(where).values(scope={**scope, "studio": {**studio, "report": report}}))


async def history(rows, uid, task_id):
    """按已鉴权的本页运行批量读取核验信息和实时发件箱，绝不返回公司、数值或群标识。"""
    if not rows:
        return rows
    by_id = {row["id"]: row for row in rows}
    reports = {}
    async with session()() as db:
        query = sa.select(results.c.run_id, results.c.scope).where(results.c.user_id == uid, results.c.run_id.in_([row["run_id"] for row in rows if row.get("run_id")]))
        for rid, scope in await db.execute(query):
            reports[rid] = scope.get("studio", {}).get("report", {})
        delivery = NotificationDeliveryRow
        query = sa.select(delivery.task_run_id, delivery.status, delivery.payload_json).where(delivery.owner_user_id == uid, delivery.task_id == task_id, delivery.task_run_id.in_(by_id), delivery.source_kind == "scheduled_task")
        for row in rows:
            # 调度历史不复用受业务权限约束的回答首行，查看原报告需再次核验。
            row["summary"] = None
            row["report_receipt"] = {**reports.get(row.get("run_id"), {}), "deliveries": []}
            # 只把本模块生成的固定文案放入默认视图。其他原始错误仍收在详情内。
            issue = (row.get("error") or "").removeprefix("409: ")
            if re.fullmatch(r"(指定月份 \d{4}-\d{2} (?:尚未共同关账|关账状态未通过核验)，未替换月份。|固定版本 V\d+ 已不再生效，请重新确认订阅版本。|资产缺少共同关账信息，请检查统计期间。)", issue):
                row["report_receipt"]["issue"] = issue
        for oid, status, payload in await db.execute(query):
            by_id[oid]["report_receipt"]["deliveries"].append({"scope": "group" if payload.get("target_type") == "group" else "personal", "status": status})
    return rows
