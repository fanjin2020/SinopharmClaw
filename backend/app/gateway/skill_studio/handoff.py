"""聊天超限时只保存本人短期查询条件。交接号不授予数据访问权。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.evolution import confirmations

from . import assets, execution, release
from .access import session
from .contracts import Blueprint, Strict, Trial


class Handoff(Strict):
    token: str = Field(pattern=r"^[0-9a-f]{32}$")


def expired():
    raise HTTPException(409, "交接已过期、已使用或原查询条件已变化，请返回聊天重新查询。")


def owner(uid, token):
    return digest(["studio-handoff", uid, token])


async def checked(db, uid, app, params):
    item = await release.resolve(db, uid, app, params["agent"], params["skill"], automatic=params["automatic"])
    trial = Trial.model_validate(params["trial"])
    plans, scope = await assets.prepare(db, uid, app, Blueprint.model_validate(item["body"]).steps, trial)
    # 即使明确选中的编码未变，组织实体替换或全部授权范围扩大也不得沿用旧确认。
    if any(sorted(plan.scope.values()) != params["companies"] for plan in plans):
        expired()
    return item, trial, scope, [p.scope for p in plans]


async def save(run, result):
    token = uuid4().hex
    params = dict(
        agent=run.agent,
        skill=run.key,
        stamp=run.stamp,
        review_id=run.review_id,
        epoch=run.release_epoch,
        automatic=run.automatic,
        trial=run.trial.model_dump(exclude_none=True),
        companies=sorted(result["companies"]),
    )
    async with session().begin() as db:
        item, _, scope, organizations = await checked(db, run.uid, run.app, params)
        if item["stamp"] != run.stamp or scope != result["scope"]:
            expired()
        params["revision"] = item["revision"]
        now = datetime.now(UTC)
        await db.execute(confirmations.delete().where(confirmations.c.expires_at <= now))
        await db.execute(confirmations.insert().values(id=token, app_id=run.app, source_stamp=owner(run.uid, token), trial_stamp=digest([run.app, params, scope, organizations]), payload=params, expires_at=now + timedelta(minutes=2)))
    return token


async def restore(uid, token, *, execute=False):
    where = sa.and_(confirmations.c.id == token, confirmations.c.source_stamp == owner(uid, token), confirmations.c.payload.is_not(None))
    async with session().begin() as db:
        row = (await db.execute(sa.select(confirmations).where(where, confirmations.c.expires_at > datetime.now(UTC)))).mappings().first()
        if not row:
            expired()
        params = row["payload"]
        app = row["app_id"]
        item, trial, scope, organizations = await checked(db, uid, app, params)
        signature = digest([app, params, scope, organizations])
        changed = (item["revision"], item["review_id"], item["release_epoch"]) != (params["revision"], params["review_id"], params["epoch"])
        if changed and execute:
            expired()
        if not changed and (item["stamp"] != params["stamp"] or signature != row["trial_stamp"]):
            expired()
        # 将原来的全部授权范围固定为当时的编码，杜绝预览后新增公司被带入取数。
        if not trial.companies:
            if not params["companies"] or len(params["companies"]) > 1500:
                expired()
            trial = trial.model_copy(update={"companies": params["companies"]})
        if not execute:
            return dict(
                app=app,
                agent=params["agent"],
                skill=params["skill"],
                trial=trial.model_dump(exclude_none=True),
                companies=params["companies"],
                revision=params["revision"],
                current_revision=item["revision"],
                changed=changed,
            )
        # 一次性消费先提交，随后再走正常技能执行路径。并发请求至多一个进入取数。
        used = await db.execute(confirmations.delete().where(where, confirmations.c.trial_stamp == signature, confirmations.c.expires_at > datetime.now(UTC)))
        if used.rowcount != 1:
            expired()
    result = await execution.execute(uid, app, params["agent"], params["skill"], trial, stamp=params["stamp"], automatic=params["automatic"])
    if result["scope"] != scope or sorted(result["companies"]) != params["companies"]:
        expired()
    async with session()() as db:
        fresh, _, current_scope, current = await checked(db, uid, app, params)
        if fresh["stamp"] != params["stamp"] or current_scope != scope or current != organizations:
            expired()
    return result
