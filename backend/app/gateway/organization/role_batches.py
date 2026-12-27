"""业务角色批次以审计记录保存可执行清单，复用账号写锁和修订号。"""

from typing import Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.organization.account_search import app_members
from app.gateway.organization.controls import advance, audit, revision, versions_for
from app.gateway.organization.management import grantable_roles, managed_companies, managed_users
from sinopharm.persistence.applications import applications
from sinopharm.persistence.governance import audit_events
from sinopharm.persistence.organization.access import department_scope
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.business import user_business_roles as links
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.role_scope import role_apps
from sinopharm.persistence.user.model import UserRow


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str = Field(min_length=1, max_length=36)
    role_id: str = Field(min_length=1, max_length=36)
    operation: Literal["add", "remove"]
    user_ids: list[UUID] = Field(min_length=1, max_length=500)


class BatchRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID


async def _policy(db, manager, app, role):
    app_version = await db.scalar(sa.select(applications.c.revision).where(applications.c.id == app, applications.c.enabled.is_(True)).with_for_update())
    query = sa.select(role_apps.c.role_id).join_from(role_apps, business_roles).where(role_apps.c.role_id == role, role_apps.c.app_id == app)
    if manager:
        query = query.where(role_apps.c.role_id.in_(grantable_roles(manager)))
    if app_version is None or not await db.scalar(query.with_for_update()):
        raise HTTPException(403, "应用、角色归属或转授权限已变化，请重新选择")
    return dict(app_revision=app_version, role_revision=await revision(db, "role/" + role))


async def _inspect(db, manager, ids, app, role, operation, expected=None):
    # 即使任职在本级，跨辖区的数据授权也不能随批次取得新业务权限。
    eligible = sa.select(UserRow.id).where(UserRow.id.in_(ids))
    if manager:
        tree = managed_companies(manager)
        scope = department_scope(users=eligible)
        outside = sa.select(scope.c.user_id).where(scope.c.id.not_in(sa.select(tree.c.id)))
        eligible = eligible.where(UserRow.id.in_(managed_users(manager)), UserRow.id.not_in(outside))
    rows = await db.execute(sa.select(UserRow.id, UserRow.system_role, UserRow.disabled, employment_ok(UserRow.id).label("active")).where(UserRow.id.in_(eligible)).order_by(UserRow.id).with_for_update())
    accounts = {row.id: row for row in rows}
    members = set(await db.scalars(app_members(app, sa.select(UserRow.id).where(UserRow.id.in_(accounts.keys())))))
    versions = await versions_for(db, "user/", accounts)
    roles = {uid: set() for uid in accounts}
    for uid, key in await db.execute(sa.select(links).where(links.c.user_id.in_(accounts.keys()))):
        roles[uid].add(key)
    counts = dict(ready=0, already=0, missing=0, conflict=0, outside=len(ids) - len(accounts))
    ready, details = {}, []
    for uid, account in accounts.items():
        version = versions.get(uid, 0)
        if account.system_role != "user" or account.disabled or not account.active or (expected is not None and expected.get(uid) != version):
            status = "conflict"
        elif uid not in members:
            status = "missing"
        elif (role in roles[uid]) == (operation == "add"):
            status = "already"
        elif operation == "add" and len(roles[uid]) >= 128:
            status = "conflict"
        else:
            status = "ready"
            ready[uid] = version
        counts[status] += 1
        details.append(dict(user_id=uid, status=status))
    return ready, roles, dict(counts=counts, details=details)


_PREVIEW = "业务角色批次预览"
_APPLY = "业务角色批次提交"
_UNDO = "业务角色批次撤回"


async def preview_batch(db, actor, manager, body: BatchRequest):
    batch = str(uuid4())
    app, role = body.app_id, body.role_id
    policy = await _policy(db, manager, app, role)
    ready, _, result = await _inspect(db, manager, {str(uid) for uid in body.user_ids}, app, role, body.operation)
    # 不保存超出辖区的账号，也不允许客户端在确认时追加其他账号。
    await audit(db, _PREVIEW, batch, actor_id=actor, app_id=app, role_id=role, operation=body.operation, policy=policy, ready=ready, counts=result["counts"])
    return dict(batch_id=batch, **result)


async def apply_batch(db, actor, manager, batch, *, undo=False):
    from app.gateway.organization.access_timeline import role_changes

    batch = str(batch)
    events = {action: changes for action, changes in await db.execute(sa.select(audit_events.c.action, audit_events.c.changes).where(audit_events.c.target == batch, audit_events.c.actor == actor))}
    plan = events.get(_PREVIEW)
    if not plan:
        raise HTTPException(404, "批次不存在或不属于当前账号")
    if undo and (_APPLY not in events or plan["operation"] != "add"):
        raise HTTPException(409, "只能撤回已提交批次中的新增授权")
    action = _UNDO if undo else _APPLY
    if action in events:
        return dict(batch_id=batch, changed=0, skipped=0, replayed=True)
    app, role = plan["app_id"], plan["role_id"]
    policy = await _policy(db, manager, app, role)
    if policy["role_revision"] != plan["policy"]["role_revision"] or (not undo and policy != plan["policy"]):
        raise HTTPException(409, "应用或角色版本已变化，请重新预览")
    expected = events[_APPLY]["written"] if undo else plan["ready"]
    operation = "remove" if undo else plan["operation"]
    ready, roles, result = await _inspect(db, manager, set(expected), app, role, operation, expected)
    changes, written = {}, {}
    for uid, version in ready.items():
        written[uid] = await advance(db, "user/" + uid, version)
        old = roles[uid]
        new = old | {role} if operation == "add" else old - {role}
        changes[uid] = (sorted(old), sorted(new))
    if written:
        if operation == "add":
            await db.execute(links.insert(), [dict(user_id=uid, role_id=role) for uid in written])
        else:
            await db.execute(links.delete().where(links.c.user_id.in_(written.keys()), links.c.role_id == role))
        await role_changes(db, actor, changes, action="撤回批量业务角色" if undo else "批量业务角色")
    await audit(db, action, batch, actor_id=actor, app_id=app, role_id=role, operation=operation, written=written, counts=result["counts"])
    return dict(batch_id=batch, changed=len(written), skipped=len(expected) - len(written), replayed=False, **result)
