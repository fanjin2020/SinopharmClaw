"""将定时任务的明确绑定编译成工坊受限步骤，回执只保留核验所需信息。"""

import re
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field, ValidationError, model_validator

from app.gateway.applications import closing, periods
from app.gateway.applications.sql_bounds import in_batches
from app.gateway.dispatching.engine import Choice
from app.gateway.organization.result_scope import digest
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.governance import results
from sinopharm.persistence.notification_deliveries.model import NotificationDeliveryRow
from sinopharm.persistence.organization.access import department_ids
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.scheduler import host_notes

from . import assets, execution, release
from .access import deny, session
from .availability import asset_closures
from .compute import windows
from .contracts import Blueprint, Key, Strict, Trial
from .slots import month

SCOPE_REVOKED = "固定公司范围授权已变更，订阅已暂停，请重新确认范围。"
REPORT_FAILURE = "定时报表未能执行，请检查订阅配置和权限。"
_PUBLIC_FIELDS = ("application_id", "agent_id", "skill_id", "revision", "period_mode", "comparison", "scope_mode")
_RECEIPT_FIELDS = (*_PUBLIC_FIELDS, "company_count", "month", "end_month", "notification_scope", "proof", "status")
_HOST_NOTES = (
    host_notes.RUN_ERROR_RESTARTED,
    host_notes.RUN_ERROR_LEASE_LOST,
    host_notes.RUN_ERROR_QUEUE_TIMEOUT,
    host_notes.RUN_ERROR_PAUSED_WHILE_QUEUED,
    host_notes.RUN_ERROR_DELETED_WHILE_QUEUED,
    host_notes.RUN_ERROR_END_REACHED,
    host_notes.RUN_ERROR_INTERRUPTED,
)


class FixedScopeRevoked(HTTPException):
    def __init__(self):
        super().__init__(409, SCOPE_REVOKED)


def safe_issue(exc):
    """只保留工坊生成的固定错误，禁止把异常参数、公司或凭据带进调度历史。"""
    issue = str(exc).removeprefix("409: ")
    if issue in (SCOPE_REVOKED, REPORT_FAILURE, "资产缺少共同关账信息，请检查统计期间。", "指定月份尚未关账或没有可交付数据。"):
        return issue
    if re.fullmatch(r"指定月份 \d{4}-\d{2} (?:尚未共同关账|关账状态未通过核验)，未替换月份。|固定版本 V\d+ 已不再生效，请重新确认订阅版本。", issue):
        return issue
    return None


def public_error(error):
    # 保留通用任务页能本地化的排队、取消和重启提示。
    return error if error in _HOST_NOTES else safe_issue(error) or REPORT_FAILURE


class ReportSubscription(Strict):
    application_id: Key
    agent_id: Key
    skill_id: Key
    revision: int | None = Field(strict=True, ge=1)
    period_mode: Literal["latest_closed", "last_month", "last_6_months"]
    comparison: Literal["", "同比", "环比"]
    # 只有存量任务可以缺少范围标记。保留旧序列化形态，编辑时可明确提示。
    scope_mode: Literal["fixed", "dynamic"] | None = Field(default=None, exclude_if=lambda value: value is None)
    companies: list[Key] = Field(default_factory=list, strict=True, max_length=1500, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def check_scope(self):
        if self.scope_mode is None and {"scope_mode", "companies"} & self.model_fields_set:
            raise ValueError("请选择公司的订阅范围。")
        if (self.scope_mode == "fixed") != bool(self.companies) or len(set(self.companies)) != len(self.companies):
            raise ValueError("固定范围需指定不重复的公司，动态范围不能指定公司。")
        return self


class _StoredSubscription(ReportSubscription):
    # 仅服务端创建，不能从新建请求或通用编辑器接收授权摘要。
    scope_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_fingerprint(self):
        if (self.scope_mode == "fixed") != bool(self.scope_fingerprint):
            raise ValueError("固定公司范围缺少有效授权摘要。")
        return self


def public_binding(raw):
    """通用定时任务只显示范围与数量，不随任务返回公司清单。"""
    if not isinstance(raw, dict):
        return {}
    view = {k: raw[k] for k in _PUBLIC_FIELDS if k in raw}
    if raw.get("scope_mode") == "fixed":
        companies = raw.get("companies")
        view["company_count"] = len(companies) if isinstance(companies, list) else 0
    return view


async def _scope_fingerprint(db, uid, app, companies):
    # 只冻结所选法人及其已授权部门。其他公司新增授权既不能加入报表，也不应中断订阅。
    company = sa.orm.aliased(Unit)
    stmt = sa.select(company.id, company.code, Unit.id, Unit.code).select_from(Unit).join(company, company.id == Unit.company_id).where(Unit.id.in_(department_ids(uid)), in_batches(company.code, companies)).order_by(company.id, Unit.id)
    try:
        rows = [tuple(row) for row in await db.execute(stmt)]
    except sa.exc.SQLAlchemyError:
        # 由调用方回滚事务，异常文本不能包含数据库绑定值。
        raise HTTPException(503, REPORT_FAILURE) from None
    if not rows or {row[1] for row in rows} != set(companies) or len({row[0] for row in rows}) != len(companies):
        raise FixedScopeRevoked()
    return digest([uid, app, rows])


async def fixed_scope_changed(db, uid, raw):
    """任务启动后若在取数中途撤权，收尾事务按当前授权决定是否暂停。"""
    try:
        spec = _StoredSubscription.model_validate(raw)
        return spec.scope_mode == "fixed" and await _scope_fingerprint(db, uid, spec.application_id, spec.companies) != spec.scope_fingerprint
    except (FixedScopeRevoked, ValidationError):
        return True


async def check_run_scope(db, run):
    """在取数前、写入回执前核对同一授权摘要，不能仅凭公司编码接受重映射。"""
    if run.scheduled_report.get("scope_mode") == "fixed" and await _scope_fingerprint(db, run.uid, run.app, run.trial.companies) != run.scheduled_scope:
        raise FixedScopeRevoked()


async def published(uid, spec):
    # 历史结果的只读核验资格不能充当新一次执行授权。
    item = await release.bound(uid, spec.application_id, spec.agent_id, spec.skill_id, automatic=True)
    if spec.revision is not None and item["revision"] != spec.revision:
        raise HTTPException(409, f"固定版本 V{spec.revision} 已不再生效，请重新确认订阅版本。")
    return item


async def check_binding(uid, raw, reference, *, creating=False, resuming=False):
    try:
        spec = (ReportSubscription if creating else _StoredSubscription).model_validate(raw)
    except ValidationError:
        if not creating and isinstance(raw, dict) and raw.get("scope_mode") == "fixed":
            raise FixedScopeRevoked() from None
        raise
    if creating and spec.scope_mode is None:
        raise HTTPException(422, "请明确选择固定公司或动态全部授权。")
    item = await published(uid, spec)
    async with session()() as db:
        agent = await db.get(AgentRow, spec.agent_id)
        if not agent or (agent.name if uid == agent.user_id else ASSIGNED_AGENT_PREFIX + agent.id) != reference:
            deny()
        if spec.scope_mode == "fixed":
            stamp = await _scope_fingerprint(db, uid, spec.application_id, spec.companies)
            if creating:
                spec = _StoredSubscription(**spec.model_dump(), scope_fingerprint=stamp)
            elif stamp != spec.scope_fingerprint:
                raise FixedScopeRevoked()
        if creating or resuming:
            # 预约只核验实时授权和编译，触发时再核对实际账期与比较基期。
            body = Blueprint.model_validate(item["body"])
            await assets.prepare(db, uid, spec.application_id, body.steps, Trial(month=body.cases[0].month, companies=spec.companies))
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
        return Trial(month=requested, comparison=spec.comparison, companies=spec.companies)
    if spec.period_mode == "last_6_months":
        return Trial(month=month(periods.shift(int(closed.replace("-", "")), -5)), end_month=closed, comparison=spec.comparison, companies=spec.companies)
    return Trial(month=closed, comparison=spec.comparison, companies=spec.companies)


async def prepare(runtime, uid, thread, reference):
    raw = runtime["binding"]
    try:
        spec, item = await check_binding(uid, raw, reference)
        return await _prepare_report(runtime, uid, thread, reference, spec, item)
    except ValidationError:
        # 不将 Pydantic 的原始输入带入调度器日志或运行记录。
        raise HTTPException(422, REPORT_FAILURE) from None
    except HTTPException as exc:
        if isinstance(raw, dict) and raw.get("scope_mode") == "fixed" and exc.status_code == 403:
            # 发布授权校验可能早于公司核验失败，仅在授权范围确实变化时暂停。
            async with session()() as db:
                if await fixed_scope_changed(db, uid, raw):
                    raise FixedScopeRevoked() from None
        raise


async def _prepare_report(runtime, uid, thread, reference, spec, item):
    body = Blueprint.model_validate(item["body"])
    async with session()() as db:
        plans, initial = await assets.prepare(db, uid, spec.application_id, body.steps, Trial(month=body.cases[0].month, companies=spec.companies))
        dates = await asset_closures(db, plans, comparison=spec.comparison, length=6 if spec.period_mode == "last_6_months" else 1)
        trial = period(spec, datetime.fromisoformat(runtime["scheduled_for"]), runtime["timezone"], dates)
        plans, actual = await assets.prepare(db, uid, spec.application_id, body.steps, trial)
        if initial != actual:
            deny()
        months, baseline = windows(trial)
        for key in dict.fromkeys([*months, *baseline.values()]):
            for plan in plans:
                if not await closing.studio_closed(db, plan.sources, plan.scope.values(), int(key.replace("-", ""))):
                    raise HTTPException(409, f"指定月份 {key} 关账状态未通过核验，未替换月份。")
    # 复用工坊确认后的结构化入口，执行前仍需复核发布印记和每一步授权。
    choice = Choice(agent=spec.agent_id, skill=release.name(spec.skill_id), app=spec.application_id, reference=reference, user=uid, state="skill", operation="scheduled")
    choice.continuation = (trial, item["stamp"])
    plan = await execution.prepare(choice, uid, thread, None)
    if spec.scope_mode == "fixed":
        plan.scheduled_scope = spec.scope_fingerprint
    plan.scheduled_report = {
        **public_binding(spec.model_dump()),
        "revision": item["revision"],
        "month": trial.month,
        "end_month": trial.end_month,
        "notification_scope": runtime["notification_scope"],
    }
    return plan


async def verified(run, data):
    """在授权快照中记录实际版本和核验号。未取到完整期间不能报成功。"""
    requested, _ = windows(run.trial)
    if run.scheduled_report.get("scope_mode") == "fixed" and (not run.trial.companies or sorted(run.trial.companies) != data.get("companies") or len(run.trial.companies) != run.scheduled_report["company_count"]):
        deny()
    if data["revision"] != run.scheduled_report["revision"] or set(requested) != {cell["period"] for cell in data["cells"]}:
        deny()
    available = {c["period"] for c in data["cells"] if c["state"] == "value"}
    if data["status"] == "no_values" or set(requested) != available or any(c["state"] == "pending" for c in data["cells"]):
        raise HTTPException(409, "指定月份尚未关账或没有可交付数据。")
    async with session().begin() as db:
        await check_run_scope(db, run)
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
            report = scope.get("studio", {}).get("report", {})
            reports[rid] = {key: report[key] for key in _RECEIPT_FIELDS if key in report}
        delivery = NotificationDeliveryRow
        query = sa.select(delivery.task_run_id, delivery.status, delivery.payload_json).where(delivery.owner_user_id == uid, delivery.task_id == task_id, delivery.task_run_id.in_(by_id), delivery.source_kind == "scheduled_task")
        for row in rows:
            # 调度历史不复用受业务权限约束的回答首行，查看原报告需再次核验。
            row["summary"] = None
            row.pop("lease_owner", None)
            row.pop("lease_expires_at", None)
            row["report_receipt"] = {**reports.get(row.get("run_id"), {}), "deliveries": []}
            if row.get("error"):
                row["error"] = public_error(row["error"])
                if row["error"] not in _HOST_NOTES:
                    row["report_receipt"]["issue"] = row["error"]
        for oid, status, payload in await db.execute(query):
            by_id[oid]["report_receipt"]["deliveries"].append({"scope": "group" if payload.get("target_type") == "group" else "personal", "status": status})
    return rows
