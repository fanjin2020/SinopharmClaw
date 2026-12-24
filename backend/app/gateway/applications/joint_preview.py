"""把联合试算限制在现行发布版本和操作者的实时授权内。"""

import asyncio
from collections import Counter
from decimal import localcontext
from typing import Literal

import httpx
import sqlalchemy as sa
from pydantic import Field, model_validator

from app.gateway.applications import analysis, closing, federation, joint_department, periods, runtime
from app.gateway.applications.contracts import Name, Strict
from app.gateway.data_sources import database
from app.gateway.operations import window
from app.gateway.organization.controls import audit
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.user.model import UserRow

QUERY_TIMEOUT_SECONDS = 15


class Preview(Strict):
    company_code: str = Field(min_length=1, max_length=255)
    department_id: Name | None = None
    start: int = Field(strict=True)
    end: int = Field(strict=True)
    mode: Literal["普通", "同比", "环比"] = "普通"

    def period(self):
        return periods.Period(self.start, periods.shift(self.end, 1), "" if self.mode == "普通" else self.mode)

    @model_validator(mode="after")
    def check_dates(self):
        if not joint_department.valid_month(self.start) or not joint_department.valid_month(self.end) or not 1 <= self.period().length <= 12:
            raise ValueError("请选择正确的起止年月，试算最多十二个月")
        if self.mode != "普通" and not joint_department.valid_month(self.period().months()[0].baseline().start):
            raise ValueError("比较基期超出支持的年月范围")
        return self


async def enabled_rule(db, uid, aid, key, *, require_admin=False):
    account = sa.select(UserRow.system_role).where(UserRow.id == uid, UserRow.disabled.is_(False))
    if require_admin:
        account = account.where(UserRow.system_role == "admin")
    if not await db.scalar(account):
        raise PermissionError("当前账号无法试算该已发布联合指标")
    policy = await runtime._policy(db, uid, aid)
    item = (await db.execute(sa.select(joint_rules).where(joint_rules.c.app_id == aid, joint_rules.c.id == key))).mappings().one_or_none()
    if not policy or not item or not item["published"] or not policy[0].intersection(item["published"]["rule"]["roles"]):
        raise PermissionError("当前账号无法试算该已发布联合指标")
    return policy, item


def available_companies(policy):
    counts = Counter(unit.code for unit in policy[1])
    return [unit for unit in policy[1] if counts[unit.code] == 1]


async def organization_bounds(db, uid, sources):
    if sources:
        return sources[0]["_department_ids"], sources[0]["_partial_companies"]
    # 联合指标所在应用可以只发布联合定义，物理来源全属于其他应用。
    _, nodes, partial, _ = await runtime.organization_scope(db, uid)
    return nodes, partial


async def describe(uid, aid, key):
    async with database.require_session_factory()() as db:
        policy, item = await enabled_rule(db, uid, aid, key)
        companies = available_companies(policy)
        permitted, partial = await organization_bounds(db, uid, policy[2])
        choices = [{"code": unit.code, "name": unit.name, "company_allowed": unit.id not in partial} for unit in companies]
        alignment = item["published"]["rule"].get("department_alignment")
        if alignment and (approved := item["published"].get("department_approval")):
            node = next((unit for unit in companies if unit.id == alignment["company_id"]), None)
            if node:
                try:
                    _, roster, stamp = await joint_department.directory(db, node.id)
                except ValueError:
                    roster, stamp = [], None
                if stamp == approved["roster"]:
                    for choice in choices:
                        if choice["code"] == node.code:
                            choice["departments"] = [{"id": dep.id, "code": dep.code, "name": dep.name} for dep in roster if dep.id in permitted]
        return {"companies": [choice for choice in choices if choice["company_allowed"] or choice.get("departments")]}


async def select_plan(db, uid, aid, key, body, *, require_admin=False):
    policy, item = await enabled_rule(db, uid, aid, key, require_admin=require_admin)
    selected = next((unit for unit in available_companies(policy) if unit.code == body.company_code), None)
    if not selected:
        raise PermissionError("当前账号无法匹配所选法人")
    period = body.period()
    department = None
    if body.department_id:
        alignment = item["published"]["rule"].get("department_alignment")
        approved = item["published"].get("department_approval")
        if not alignment or not approved or selected.id != alignment["company_id"]:
            raise ValueError("所选法人没有已发布的部门对齐口径")
        baseline_start = period.months()[0].baseline().start if period.comparison else body.start
        if baseline_start < alignment["start"] or body.end > alignment["end"]:
            raise ValueError("当前月和比较基期都必须在已审核的部门映射有效期内")
        code, roster, stamp = await joint_department.directory(db, selected.id)
        if stamp != approved["roster"] or not any(node.id == body.department_id for node in roster):
            raise ValueError("部门目录与发布版本不一致，请重新审核对齐口径")
        department = ((selected.id, body.department_id), code, roster)
    decision = await federation.resolve(
        db,
        uid,
        aid,
        policy,
        item,
        period=period,
        monthly=True,
        codes=[selected.code],
        department=department,
    )
    if not isinstance(decision, tuple):
        if "deny" in decision:
            raise PermissionError(decision["deny"])
        raise ValueError(decision["answer"])
    if decision[2] != {selected.id: selected.code}:
        raise PermissionError("各输入未匹配到同一个授权法人")
    if not department and any(selected.id in row["_partial_companies"] for _, row, _ in decision[1].inputs):
        raise PermissionError("当前账号没有所选法人的完整部门授权")
    return decision


async def completeness(db, joint, scope):
    # 关账来源按月核对各账套。未接入关账且口径未要求关账的来源沿用原有试算规则。
    sources = {row["id"]: row for _, row, _ in joint.inputs}
    required = {row["id"] for _, row, plan in joint.inputs if plan.period_evidence}
    epochs = await closing.studio_epochs(db, sources)
    governed = required | epochs.keys()
    windows = analysis.windows(joint.template)
    months = {month.start for month in windows} | {month.baseline().start for month in windows if month.comparison}
    codes = list(scope.values())
    checks = {}
    for sid in sorted(governed):
        for month in sorted(months):
            if epochs.get(sid, (None, None, False))[2]:
                check = await closing.read_watermark(db, sources[sid], codes, month, month)
                checks[sid, month] = (check["complete"], check["status"], check["epoch"])
            else:
                checks[sid, month] = (False, "完整性未知", None)
    return epochs, checks


def points(plan, name, data, checks):
    incomplete = {month for (_, month), (complete, _, _) in checks.items() if not complete}
    output = []
    for month in analysis.windows(plan):
        value = data.get((month.start, month.end), {}).get(name, {}).get("")
        cell = {"month": month.start, "value": str(value) if value is not None else None}
        if month.start in incomplete:
            cell["provisional"] = True
        if month.comparison:
            prior = month.baseline()
            base = data.get((prior.start, prior.end), {}).get(name, {}).get("")
            rate = None
            if month.start not in incomplete and prior.start not in incomplete and value is not None and base is not None and base > 0:
                with localcontext() as ctx:
                    ctx.prec = 38
                    rate = analysis.fmt((value - base) / base * 100)
            cell.update(baseline_month=prior.start, baseline_value=str(base) if base is not None else None, change_pct=rate)
            if prior.start in incomplete:
                cell["baseline_provisional"] = True
        output.append(cell)
    return output


async def read(uid, aid, key, body, *, require_admin=False):
    sf = database.require_session_factory()
    async with asyncio.timeout(QUERY_TIMEOUT_SECONDS) as deadline:
        async with sf() as db:
            decision = await select_plan(db, uid, aid, key, body, require_admin=require_admin)
            head, joint, scope = decision
            # 法人级账套水位不能用于推断单个部门的到数或关账。
            closure = ({}, {}) if body.department_id else await completeness(db, joint, scope)
        try:
            with window.query(deadline):
                _, plan, data = await federation.collect_joint(joint, scope)
        except httpx.HTTPError:
            raise ValueError("联合来源读取失败，未生成结果") from None
        async with sf.begin() as db:
            try:
                live = await select_plan(db, uid, aid, key, body, require_admin=require_admin)
            except (PermissionError, ValueError):
                raise PermissionError("查询期间权限、部门映射或发布口径变化，结果已丢弃") from None
            if live != decision:
                raise PermissionError("查询期间权限、部门映射或发布口径变化，结果已丢弃")
            if not body.department_id and await completeness(db, live[1], live[2]) != closure:
                raise PermissionError("查询期间来源关账状态变化，结果已丢弃")
            await audit(db, "联合指标月序列试算", key, actor_id=uid, 应用=aid, 版本=head["published_revision"], 部门对齐=bool(body.department_id))
    return {
        "metric": joint.rule.name,
        "unit": joint.rule.unit,
        "revision": head["published_revision"],
        "formula": joint.rule.formula,
        "company_code": body.company_code,
        "department_id": body.department_id,
        "mode": body.mode,
        "points": points(plan, joint.rule.name, data, closure[1]),
        "evidence": [{"label": part.label, "source": row["name"], "metric": part.metric, "signature": federation.signature(row["published"])} for part, row, _ in joint.inputs],
        "export_allowed": joint.export,
    }
