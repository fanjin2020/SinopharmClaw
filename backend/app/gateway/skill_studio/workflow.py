"""私有草稿、修订差异和回归。有实质变动时创建修订，试跑记录只保留校验摘要。"""

from decimal import Decimal, localcontext
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.studio import drafts, trials, versions

from . import assets
from .access import deny, log, require, session
from .contracts import Blueprint, Case, ExpectedState, Trial, summarize_states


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
        await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month if body.cases else assets.metadata_month()))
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
    return summarize_states(c["state"] for c in cells)


def case_candidate(month, cells):
    """派生占比、诊断等不是新的指标分组，不能替代基础格的状态。"""
    base = [c for c in cells if c.get("kind", "base") == "base"]
    states = [
        ExpectedState(
            asset_id=c["asset_id"],
            group_key=digest([month, c["asset_id"], c["version"], c["dimension"], c["group"], c["unit"]]),
            state=c["state"],
        )
        for c in base
    ]
    # 展示顺序和相对名次变化不应影响用例。
    states.sort(key=lambda s: (s.asset_id, s.group_key))
    return Case(month=month, expected=outcome(base), states=states)


def check_case(case, sample, baselines):
    if case.states:
        observed = case_candidate(case.month, sample["cells"])
        actual = observed.expected
        states_matched = observed.states == sorted(case.states, key=lambda s: (s.asset_id, s.group_key))
    else:
        # 手填和旧版用例仍按原有整体状态核验。
        actual = outcome(sample["cells"])
        states_matched = actual == case.expected
    details = reconcile(case.month, sample, baselines, sample.get("required_balance", ()))
    return dict(month=case.month, actual=actual, states_matched=states_matched, passed=states_matched and details["balanced"], **details)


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
    matched_assets = set()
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
                matched_assets.add(cell["asset_id"])
    # 缺失组、多余组、单位不一致及金额异常均不能通过。只保留摘要，不保存金额、组名和对账依据原文。
    return dict(
        compared=len(rows),
        matched=matched,
        matched_assets=sorted(matched_assets),
        missing=missing,
        balanced=not missing and matched == len(rows),
        basis=[digest([r.basis, r.month, r.asset_id, r.group, r.unit, r.amount, r.tolerance]) for r in rows],
    )


def unverified_assets(required, checks):
    # 每项必核指标至少有一个月份实测合格。另一个指标的匹配数不能作为凭证。
    return sorted(set(required) - {asset for check in checks for asset in check.get("matched_assets", ())})


async def test(uid, app, key, revision, trial, *, admin=False, export=False, baselines=(), regression=False):
    async with session()() as db:
        await require(db, uid, app, "author", admin)
        row = await owned(db, uid, app, key, revision, latest=True)
    body = Blueprint.model_validate(row["body"])
    try:
        if baselines and (trial.mode != "live" or not {r.month for r in baselines} <= {c.month for c in body.cases}):
            raise HTTPException(422, "对账基准必须对应本人试跑的回归月份。")
        ranked = any(s.ranking for s in body.steps)
        complete = body.model_copy(update={"steps": [s.model_copy(update={"ranking": ""}) for s in body.steps]}) if ranked else body
        single = trial.mode == "live" and not export and not trial.companies and not trial.end_month and not trial.comparison
        if regression and not single:
            raise HTTPException(422, "请按本人全部授权范围试算单月，不含对比。")
        result = await assets.run(uid, app, complete if regression else body, trial, export=export)
        if regression and ranked:
            # 下载按原蓝图复算，不能把取消排名后的回执用于原报告。
            result["export_allowed"] = False
        checks = []
        if trial.mode == "live" and not export:
            # 排名只影响展示。对账使用未截断的全部可见分组，保留小样本抑制。
            canonical = single and (regression or not ranked)
            if canonical:
                result["case_candidate"] = case_candidate(trial.month, result["cells"]).model_dump()
            for case in body.cases:
                sample = result if canonical and case.month == trial.month else await assets.run(uid, app, complete, Trial(month=case.month))
                if sample["scope"] != result["scope"]:
                    deny()
                checks.append(check_case(case, sample, baselines))
            result["unverified_assets"] = unverified_assets(result.get("required_balance", ()), checks)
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
    required = [plan.step.asset_id for plan in plans if plan.info.get("require_balance")]
    if unverified_assets(required, latest["checks"]):
        raise HTTPException(409, "每个必核指标至少需要一个有数据的回归月份和相符的独立基准。")
    return latest
