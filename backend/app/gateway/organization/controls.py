"""共用的授权版本、事务审计与变更差异。"""

from contextvars import ContextVar

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from sinopharm.persistence.governance import audit_events, policies

operator: ContextVar[str] = ContextVar("sc_operator", default="system")


async def actor(request):
    operator.set(str(request.state.user.id))


async def audit(db, action, target, *, actor_id=None, **changes):
    # 后台依赖已设置操作人，业务线程须显式传入经过认证的实际使用者。
    account = str(actor_id) if actor_id is not None else operator.get()
    await db.execute(audit_events.insert().values(actor=account, action=action, target=str(target), changes=changes))
    if action in {"账号开户", "账号调整", "员工绑定", "员工换绑", "员工解绑", "部门范围变更", "应用授权变更", "账号启停"}:
        from app.gateway.organization.access_timeline import capture

        await capture(db, account, action, str(target), changes)


async def revision(db, key):
    return await db.scalar(sa.select(policies.c.revision).where(policies.c.key == key)) or 0


async def advance(db, key, expected=None):
    """原子比较和更新。后台任务可以主动推进，表单传上次读取的版本。"""
    if expected is None:
        expected = await revision(db, key)
    if expected == 0:
        try:
            await db.execute(policies.insert().values(key=key, revision=1))
        except IntegrityError:
            raise HTTPException(409, "配置已被修改，请刷新后重试") from None
    elif not (await db.execute(policies.update().where(policies.c.key == key, policies.c.revision == expected).values(revision=expected + 1))).rowcount:
        raise HTTPException(409, "配置已被修改，请刷新后重试")
    return expected + 1


async def advance_many(db, keys):
    """应用批量授权也要使旧账号表单失效，批量写入避免逐账号往返。"""
    if not keys:
        return
    if db.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    stmt = insert(policies).on_conflict_do_update(index_elements=["key"], set_={"revision": policies.c.revision + 1})
    await db.execute(stmt, [dict(key=key, revision=1) for key in sorted(set(keys))])


async def versions_for(db, prefix, identifiers=None):
    rows = sa.select(policies)
    if identifiers is None:
        rows = rows.where(policies.c.key.startswith(prefix))
    else:
        rows = rows.where(policies.c.key.in_([prefix + key for key in identifiers]))
    return {key[len(prefix) :]: v for key, v in await db.execute(rows)}
