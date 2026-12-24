"""私有草稿、修订差异和回归。有实质变动时创建修订，试跑记录只保留校验摘要。"""

from decimal import Decimal, localcontext
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.studio import drafts, trials, versions

from . import assets
from .access import deny, log, require, session
from .contracts import Blueprint, Trial


def conflict():
    raise HTTPException(409, "版本已变化，请刷新并对照差异后重新操作。")


async def owned(db, uid, app, key, revision, *, latest=False):
    query = sa.select(versions, drafts.c.revision.label("head")).join(drafts, drafts.c.id == versions.c.draft_id).where(drafts.c.id == key, drafts.c.author == uid, drafts.c.app_id == app, versions.c.revision == revision)
    row = (await db.execute(query)).mappings().first()
    if not row:
        deny()
    if latest and row["head"] != revision:
        conflict()
    return dict(row)


async def save(uid, app, body, key=None, revision=0, *, admin=False):
    async with session().begin() as db:
        await require(db, uid, app, "author", admin)
        from .delivery import check

        await check(db, app, body)
        await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month if body.cases else "2026-01"))
        if key:
            previous = await owned(db, uid, app, key, revision, latest=True)
            if previous["body"] == body.model_dump():
                return {"id": key, "revision": revision, "body": previous["body"]}
            change = await db.execute(drafts.update().where(drafts.c.id == key, drafts.c.app_id == app, drafts.c.author == uid, drafts.c.revision == revision).values(revision=revision + 1))
            if change.rowcount != 1:
                conflict()
        else:
            if revision:
                conflict()
            key = str(uuid4())
            await db.execute(drafts.insert().values(id=key, app_id=app, author=uid, revision=1))
        data = body.model_dump()
        await db.execute(versions.insert().values(app_id=app, draft_id=key, revision=revision + 1, body=data, digest=digest(data)))
        await log(db, uid, app, "save", key, revision=revision + 1)
        return {"id": key, "revision": revision + 1, "body": data}


async def load(uid, app, key, revision, *, admin=False):
    async with session()() as db:
        await require(db, uid, app, "author", admin)
        row = await owned(db, uid, app, key, revision)
        previous = (await owned(db, uid, app, key, revision - 1))["body"] if revision > 1 else {}
        row["diff"] = [dict(field=k, before=previous.get(k), after=v) for k, v in row["body"].items() if previous.get(k) != v]
        return row


async def mine(db, uid, app):
    query = (
        sa.select(drafts.c.id, drafts.c.revision, versions.c.body, versions.c.created_at)
        .join(versions, sa.and_(versions.c.draft_id == drafts.c.id, versions.c.revision == drafts.c.revision))
        .where(drafts.c.app_id == app, drafts.c.author == uid)
        .order_by(versions.c.created_at.desc())
    )
    return [dict(r) for r in (await db.execute(query)).mappings()]


def outcome(cells):
    states = {c["state"] for c in cells}
    if states == {"value"}:
        return "available"
    if states == {"pending"}:
        return "pending"
    if not states or states == {"unavailable"}:
        return "empty"
    return "mixed"


def reconcile(month, sample, baselines, required):
    """用独立基准核对相同月份、资产、分组和单位。必核指标要求所有可披露组均被覆盖。"""
    rows = [r for r in baselines if r.month == month]
    checks = {}
    for row in rows:
        key = (row.asset_id, row.group)
        if key in checks:
            raise HTTPException(422, "同一月份、指标和分组只能填写一个基准。")
        checks[key] = row
    matched = 0
    missing = 0
    with localcontext() as ctx:
        ctx.prec = 64
        for cell in sample["cells"]:
            if cell.get("kind", "base") != "base":
                continue
            key = (cell["asset_id"], cell["group"])
            spec = checks.pop(key, None)
            if spec is None:
                if cell["asset_id"] in required and cell["state"] == "value":
                    missing += 1
                continue
            if cell["state"] == "value" and cell["unit"] == spec.unit and abs(Decimal(cell["value"]) - Decimal(spec.amount)) <= Decimal(spec.tolerance):
                matched += 1
    # 缺失组、多余组、单位不一致及金额异常均不能通过。只保留摘要，不保存金额、组名和对账依据原文。
    return dict(compared=len(rows), matched=matched, missing=missing, balanced=not missing and matched == len(rows), basis=[digest([r.basis, r.month, r.asset_id, r.group, r.unit, r.amount, r.tolerance]) for r in rows])


async def test(uid, app, key, revision, trial, *, admin=False, export=False, baselines=()):
    async with session()() as db:
        await require(db, uid, app, "author", admin)
        row = await owned(db, uid, app, key, revision, latest=True)
    body = Blueprint.model_validate(row["body"])
    try:
        if baselines and (trial.mode != "live" or not {r.month for r in baselines} <= {c.month for c in body.cases}):
            raise HTTPException(422, "对账基准必须对应本人试跑的回归月份。")
        result = await assets.run(uid, app, body, trial, export=export)
        checks = []
        if trial.mode == "live" and not export:
            # 排名只影响展示。对账使用未截断的全部可见分组，保留小样本抑制。
            ranked = any(s.ranking for s in body.steps)
            complete = body.model_copy(update={"steps": [s.model_copy(update={"ranking": ""}) for s in body.steps]}) if ranked else body
            for case in body.cases:
                sample = result if not ranked and case.month == trial.month and not trial.companies and not trial.end_month and not trial.comparison else await assets.run(uid, app, complete, Trial(month=case.month))
                state = outcome(sample["cells"])
                details = reconcile(case.month, sample, baselines, sample.get("required_balance", ()))
                checks.append(dict(month=case.month, actual=state, passed=state == case.expected and details["balanced"], **details))
        async with session().begin() as db:
            await require(db, uid, app, "author", admin)
            await owned(db, uid, app, key, revision, latest=True)
            # 回归可能访问多个期间。开始试跑后发生任何授权变化均不得返回第一批数据。
            if (await assets.prepare(db, uid, app, body.steps, trial))[1] != result["scope"]:
                deny()
            if not export:
                await db.execute(trials.insert().values(app_id=app, version_id=row["id"], author=uid, scope=result["scope"], mode=trial.mode, proof=result["proof"], checks=checks))
                await log(db, uid, app, "test", key, mode=trial.mode, revision=revision, cells=len(result["cells"]))
        return dict(**result, checks=checks)
    except HTTPException as exc:
        async with session().begin() as db:
            await log(db, uid, app, "test", key, str(exc.status_code), revision=revision)
        raise


async def passed(db, row, uid, app):
    body = Blueprint.model_validate(row["body"])
    if not body.cases:
        raise HTTPException(409, "共享前至少添加一个回归案例并完成本人试跑。")
    plans, scope = await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month))
    latest = (await db.execute(sa.select(trials).where(trials.c.version_id == row["id"], trials.c.author == uid, trials.c.mode == "live").order_by(trials.c.created_at.desc()).limit(1))).mappings().first()
    if not latest or latest["scope"] != scope or not latest["checks"] or not all(c["passed"] for c in latest["checks"]):
        raise HTTPException(409, "缺少当前版本和授权下的通过记录，请重新试跑并核对回归结果。")
    if any(plan.info.get("require_balance") for plan in plans) and not any(c.get("matched") for c in latest["checks"]):
        raise HTTPException(409, "必核指标至少需要一个有数据的回归月份和相符的独立基准。")
    return latest
