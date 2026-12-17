"""私有草稿、修订差异和回归。每次保存都生成新版本，试跑记录只保留校验摘要。"""

from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from deerflow.persistence.studio import drafts, trials, versions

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


async def test(uid, app, key, revision, trial, *, admin=False, export=False):
    async with session()() as db:
        await require(db, uid, app, "author", admin)
        row = await owned(db, uid, app, key, revision, latest=True)
    body = Blueprint.model_validate(row["body"])
    try:
        result = await assets.run(uid, app, body, trial, export=export)
        checks = []
        if trial.mode == "live" and not export:
            for case in body.cases:
                sample = result if case.month == trial.month and not trial.companies else await assets.run(uid, app, body, Trial(month=case.month))
                state = outcome(sample["cells"])
                checks.append(dict(month=case.month, actual=state, passed=state == case.expected))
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
    _, scope = await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month))
    latest = (await db.execute(sa.select(trials).where(trials.c.version_id == row["id"], trials.c.author == uid, trials.c.mode == "live").order_by(trials.c.created_at.desc()).limit(1))).mappings().first()
    if not latest or latest["scope"] != scope or not latest["checks"] or not all(c["passed"] for c in latest["checks"]):
        raise HTTPException(409, "缺少当前版本和授权下的通过记录，请重新试跑并核对回归结果。")
    return latest
