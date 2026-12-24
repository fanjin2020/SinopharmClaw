"""发布前复用已授权汇总，固定一个数据快照比较两版公式。"""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.applications import analysis, lineage, metric_units, metrics, planner, profile_policy, runtime, service
from app.gateway.applications.contracts import EXTERNAL_DATABASES, Knowledge, Strict
from app.gateway.data_sources import database
from app.gateway.organization import result_scope
from app.gateway.organization.controls import audit
from sinopharm.persistence.applications import app_sources, applications, member_apps
from sinopharm.persistence.governance import as_utc, audit_events
from sinopharm.persistence.intelligence import cases

ACTION = "运行发布前影子回归"
EXPIRY = timedelta(minutes=15)


class Check(Strict):
    knowledge: Knowledge
    case_id: UUID


class BatchCheck(Strict):
    knowledge: Knowledge
    case_ids: list[UUID] | None = Field(default=None, max_length=50)


def pilot(row):
    config = row["config"]
    allowed = os.getenv("SINOPHARM_SHADOW_PILOTS", "").split(",")
    key = f"{row['id']}:{profile_policy.generation_for(row)}"
    gov_enabled = bool((config.get("governance") or {}).get("shadow_regression_enabled"))
    env_enabled = key in {item.strip() for item in allowed if item.strip()}
    return row["kind"] == "database" and not config.get("builtin_hr") and config.get("connection") in EXTERNAL_DATABASES and (gov_enabled or env_enabled)


async def owned_cases(uid, aid, sid):
    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
        if not row["published"] or not pilot(row):
            return {"enabled": False, "cases": []}
        if not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
            return {"enabled": True, "cases": []}
        query = sa.select(cases.c.id, cases.c.question).where(cases.c.app_id == aid, cases.c.owner == uid).order_by(cases.c.created_at.desc()).limit(100)
        return {"enabled": True, "cases": [dict(case) for case in (await db.execute(query)).mappings()]}


def read_basis(pub, plan):
    return {key: lineage.signature_for(pub, key, groups=(plan.group,) if plan.group else ()) for key in plan.required}


def comparable(published, old, pending, new):
    # 一个基础汇总对应一条 SQL。两版公式使用完全相同的已披露输入。
    if old != new or len(old.names) != 1 or len(old.required) != 1:
        return False
    if not old.period.start or old.period.comparison or old.group or old.monthly or old.threshold:
        return False
    base_graph = metrics.Graph(published["metrics"])
    draft_graph = metrics.Graph(pending["metrics"])
    name = old.names[0]
    operand = base_graph.items[old.required[0]]
    old_unit = base_graph.items[name].unit
    new_unit = draft_graph.items[name].unit
    unit_ok = old_unit == new_unit or (metric_units.kind(old_unit) is not None and metric_units.kind(old_unit) == metric_units.kind(new_unit))
    return len(analysis.leaf_windows(operand, old.period)) == 1 and unit_ok and read_basis(published, old) == read_basis(pending, new)


def outcome(before, after, tolerance):
    if before is None or after is None:
        return "missing", None
    with localcontext() as context:
        context.prec = 38
        if abs(before - after) <= Decimal(tolerance):
            return "equal", None
    return "changed", "up" if after > before else "down"


async def prepare(db, uid, aid, sid, body, case_id):
    row = await service.source_row(db, aid, sid)
    if row["revision"] != body.revision:
        service.conflict()
    if not row["published"] or not pilot(row):
        return {"status": "incomparable", "reason": "只在已登记的隔离试点和现有发布版本上执行。"}
    case = (await db.execute(sa.select(cases).where(cases.c.id == case_id, cases.c.app_id == aid, cases.c.owner == uid))).mappings().first()
    permission = await result_scope.current(db, uid, aid)
    if not case or permission is None:
        return {"status": "denied", "reason": "当前账号没有用例或应用的复核权限。"}
    original = await runtime._choose(db, uid, aid, case["question"], "data", None, only=sid)
    if isinstance(original, dict) and "deny" in original:
        return {"status": "denied", "reason": "当前账号没有已发布计划所需的角色、字段用途或组织权限。"}
    if not isinstance(original, tuple):
        return {"status": "incomparable", "reason": "质量用例未定位到本来源的已发布计划。"}
    approved, old, scope = original
    if approved["id"] != sid or approved["revision"] != row["revision"]:
        service.conflict()
    checked = service.reviewed(row, body)
    # 全量比对已启用的列和组织路径，禁止用草稿引入任何新的取数能力。
    published = row["published"]
    physical_keys = ("tables", "relations", "derived_dimensions", "origin_version")
    pending = {**checked, "origin_version": published.get("origin_version")}
    p_old, p_new = lineage.projection({**published, "origin_version": published.get("origin_version")}), lineage.projection(pending)
    if any(p_old.get(k) != p_new.get(k) for k in physical_keys):
        return {"status": "incomparable", "reason": "业务表、字段契约或组织路径有变化，需重新审批。"}
    current = await runtime._policy(db, uid, aid)
    if not current:
        return {"status": "denied", "reason": "复核权限已经变化。"}
    proposed = await planner.choose(
        db,
        uid,
        case["question"],
        [{**approved, "published": pending}],
        current[1],
        runtime.resolve_companies,
        runtime._match,
        sid,
    )
    if isinstance(proposed, dict) and "deny" in proposed:
        return {"status": "denied", "reason": "候选计划超出了当前账号的已批准范围。"}
    if not isinstance(proposed, tuple) or proposed[2] != scope or approved["target_codes"] != proposed[0]["target_codes"] or not comparable(published, old, pending, proposed[1]):
        return {"status": "incomparable", "reason": "请使用单一期间、单一已批准基础汇总且无分组的用例。单位或筛选变化时两个版本不可比。"}
    report_basis = result_scope.digest(
        [
            aid,
            sid,
            row["revision"],
            profile_policy.generation_for(row),
            checked,
            [case_id, case["question"], case["expected"], case["tolerance"]],
            permission,
            sorted(scope.items()),
            old,
            approved.get("_department_map"),
            sorted(approved.get("_partial_companies", ())),
        ]
    )
    return approved, old, scope, pending, case["tolerance"], report_basis


async def run(uid, aid, sid, body):
    from app.gateway.operations import window

    case_id = str(body.case_id)
    async with database.require_session_factory()() as db:
        prepared = await prepare(db, uid, aid, sid, body.knowledge, case_id)
        if isinstance(prepared, dict):
            return prepared
        approved, plan, scope, pending, tolerance, basis = prepared
        credentials = (await db.execute(sa.select(app_sources.c.secret).where(app_sources.c.id == sid, app_sources.c.revision == body.knowledge.revision))).first()
        if credentials is None:
            service.conflict()
        approved["secret"] = credentials.secret
    at = datetime.now(UTC)
    try:
        async with asyncio.timeout(15) as deadline:
            with window.query(deadline):
                collected = await analysis.collect(approved, replace(plan, names=plan.required), scope)
    except PermissionError:
        return {"status": "denied", "reason": "当前组织范围无法执行已批准的读取路径。"}
    values = {name: groups.get("") for name, groups in collected[(plan.period.start, plan.period.end)].items()}
    name = plan.names[0]
    base_graph = metrics.Graph(approved["published"]["metrics"])
    draft_graph = metrics.Graph(pending["metrics"])
    before = base_graph.value(name, values)
    after = draft_graph.value(name, values)
    old_unit = base_graph.items[name].unit
    new_unit = draft_graph.items[name].unit
    unit_normalized = False
    compared_after = after
    if old_unit != new_unit and after is not None:
        compared_after = metric_units.convert(after, new_unit, old_unit)
        unit_normalized = True
    status, direction = outcome(before, compared_after, tolerance)
    report_id = str(uuid4())
    async with database.require_session_factory().begin() as db:
        replay = await prepare(db, uid, aid, sid, body.knowledge, case_id)
        if isinstance(replay, dict) or replay[-1] != basis:
            raise HTTPException(409, "在回归过程中用例、口径或授权已变化，请重新执行。")
        await audit(
            db,
            ACTION,
            report_id,
            actor_id=uid,
            application=aid,
            source=sid,
            revision=body.knowledge.revision,
            case=case_id,
            basis=basis,
            status=status,
            direction=direction,
            review="pending",
            period=plan.period.label,
            companies=len(scope),
            snapshot_at=at.isoformat(),
            unit_normalized=unit_normalized,
        )
    return {
        "id": report_id,
        "status": status,
        "direction": direction,
        "review": "pending",
        "metric": name,
        "old_unit": old_unit,
        "new_unit": new_unit,
        "unit_normalized": unit_normalized,
        "period": plan.period.label,
        "companies": len(scope),
        "revision": body.knowledge.revision,
        "snapshot_at": at.isoformat(),
        "expires_at": (datetime.now(UTC) + EXPIRY).isoformat(),
    }


async def run_batch(uid, aid, sid, body: BatchCheck):
    listing = await owned_cases(uid, aid, sid)
    if not listing["enabled"]:
        return {
            "enabled": False,
            "summary": {"total": 0, "equal": 0, "changed": 0, "missing": 0, "incomparable": 0, "denied": 0},
            "items": [],
        }
    target_cases = listing["cases"]
    if body.case_ids is not None:
        wanted = {str(cid) for cid in body.case_ids}
        target_cases = [c for c in target_cases if str(c["id"]) in wanted]
    target_cases = target_cases[:50]
    items = []
    counts = {"equal": 0, "changed": 0, "missing": 0, "incomparable": 0, "denied": 0}
    for case in target_cases:
        res = await run(uid, aid, sid, Check(knowledge=body.knowledge, case_id=UUID(str(case["id"]))))
        st = res.get("status", "incomparable")
        if st in counts:
            counts[st] += 1
        items.append({"case_id": str(case["id"]), "question": case["question"], **res})
    return {"enabled": True, "summary": {"total": len(items), **counts}, "items": items}


async def confirm(db, row, body, uid):
    report_id = body.shadow_report_id
    if report_id is None:
        return
    report = (
        (
            await db.execute(
                sa.select(audit_events).where(
                    audit_events.c.action == ACTION,
                    audit_events.c.target == str(report_id),
                    audit_events.c.actor == uid,
                )
            )
        )
        .mappings()
        .first()
    )

    def outdated():
        raise HTTPException(409, "影子回归结果已不可用于本次发布，请重新执行。")

    if not report or datetime.now(UTC) >= as_utc(report["created_at"]) + EXPIRY:
        outdated()
    data = report["changes"]
    if data["source"] != row["id"] or data["application"] != row["app_id"] or data["revision"] != body.revision or data["status"] not in ("equal", "changed"):
        outdated()
    prepared = await prepare(db, uid, row["app_id"], row["id"], body, data["case"])
    if isinstance(prepared, dict) or prepared[-1] != data["basis"]:
        outdated()
    await audit(db, "确认发布前影子回归", str(report_id), actor_id=uid, application=row["app_id"], source=row["id"], revision=body.revision)
