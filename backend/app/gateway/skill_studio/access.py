"""工坊操作权从应用的业务角色取得。系统管理员可以维护目录，读取数据仍校验本人授权。"""

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import runtime
from app.gateway.data_sources import database
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.role_scope import role_apps
from sinopharm.persistence.studio import events, permissions

session = database.require_session_factory


def deny():
    raise HTTPException(403, "当前账号没有该操作、应用或所需数据的权限。")


async def policy(db, uid, app):
    result = await runtime._policy(db, uid, app)
    if not result:
        deny()
    return result


async def actions(db, uid, app, admin=False):
    if admin:
        return {"author", "review", "publish"}
    roles = (await policy(db, uid, app))[0]
    granted = await db.scalars(sa.select(permissions.c.actions).where(permissions.c.app_id == app, permissions.c.role_id.in_(roles)))
    return {action for group in granted for action in group}


async def require(db, uid, app, action, admin=False):
    if action not in await actions(db, uid, app, admin):
        deny()


async def log(db, uid, app, operation, target, outcome="ok", **info):
    # 运行日志仅保存版本、状态与统计量，不落查询原文、知识片段或单元格。
    await db.execute(events.insert().values(app_id=app, actor=uid, operation=operation, target=target, outcome=outcome, details=info))


async def roles(db, app):
    available = (await db.execute(sa.select(business_roles.c.id, business_roles.c.name).join(role_apps, role_apps.c.role_id == business_roles.c.id).where(role_apps.c.app_id == app))).all()
    current = dict((await db.execute(sa.select(permissions.c.role_id, permissions.c.actions).where(permissions.c.app_id == app))).all())
    return [{"id": k, "name": n, "actions": current.get(k, [])} for k, n in available]


async def grant(uid, app, role, grants, expected=None):
    async with session().begin() as db:
        await db.scalar(sa.select(business_roles.c.id).where(business_roles.c.id == role).with_for_update())
        current = {r["id"]: r["actions"] for r in await roles(db, app)}
        if role not in current:
            deny()
        if expected is not None and set(current[role]) != set(expected):
            raise HTTPException(409, "工坊权限已被修改，请刷新后再操作。")
        await db.execute(permissions.delete().where(permissions.c.app_id == app, permissions.c.role_id == role))
        await db.execute(permissions.insert().values(app_id=app, role_id=role, actions=sorted(set(grants))))
        await log(db, uid, app, "grant", role, actions=grants)
