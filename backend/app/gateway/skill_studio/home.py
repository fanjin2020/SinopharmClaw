"""首页按当前账号汇总可用技能和私有草稿，不逐应用读取完整工作区。"""

import sqlalchemy as sa

from sinopharm.persistence.applications import member_apps
from sinopharm.persistence.governance import as_utc
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.role_scope import assigned_roles
from sinopharm.persistence.studio import drafts, events, permissions, versions

from . import execution


def personal_activity(uid, items):
    """按当前目录约束本人洞察，筛选必须先于排序分页和应用汇总。"""
    if not items:
        return sa.false()
    e = events.c
    bindings = {(item["id"], item["agent_id"]) for item in items}
    revisions = {(item["id"], str(item["revision"])) for item in items}
    runs = sa.tuple_(e.target, e.details["agent"].as_string()).in_(bindings)
    # 导出日志不记录智能体。按当前可用的发布修订核对，不能凭同一草稿编号计入未发布版本。
    downloads = sa.tuple_(e.target, sa.cast(e.details["revision"].as_string(), sa.String)).in_(revisions)
    return sa.and_(e.actor == uid, e.outcome == "ok", sa.or_(sa.and_(e.operation == "execute", runs), sa.and_(e.operation == "download", downloads)))


async def with_usage(db, uid, items):
    """只给已通过本次授权检查的绑定附加使用时间，历史操作本身不能增加入口。"""
    if not items:
        return []
    e = events.c
    agent = e.details["agent"].as_string().label("agent_id")
    app_ids = {item["app_id"] for item in items}
    keys = {item["id"] for item in items}
    stmt = sa.select(e.app_id, agent, e.target, sa.func.max(e.created_at)).where(e.actor == uid, e.operation == "execute", e.outcome == "ok", e.app_id.in_(app_ids), e.target.in_(keys)).group_by(e.app_id, agent, e.target)
    recent = {(app, agent_id, key): as_utc(stamp).isoformat() for app, agent_id, key, stamp in await db.execute(stmt)}
    return [dict(item, last_used_at=recent.get((item["app_id"], item["agent_id"], item["id"]))) for item in items]


async def _author_apps(db, uid, members, admin):
    # 与工作区相同，管理员也必须是应用成员且通过任职校验。普通账号只检查本应用的角色。
    if admin or not members:
        return members
    p = permissions.c
    roles = assigned_roles(uid, p.app_id).correlate(permissions)
    stmt = sa.select(p.app_id, p.actions).where(p.app_id.in_(members), p.role_id.in_(roles))
    granted = {app for app, actions in await db.execute(stmt) if "author" in actions}
    return [app for app in members if app in granted]


async def _drafts(db, uid, author_apps):
    if not author_apps:
        return []
    d, v = drafts.c, versions.c
    stmt = (
        sa.select(d.app_id, d.id, d.revision, v.body["title"].as_string().label("title"))
        .join(versions, sa.and_(v.draft_id == d.id, v.app_id == d.app_id, v.revision == d.revision))
        .where(d.author == uid, d.app_id.in_(author_apps))
        .order_by(v.created_at.desc(), d.id)
    )
    return [dict(row) for row in (await db.execute(stmt)).mappings() if row["title"]]


async def directory(db, uid, apps, admin):
    # 管理目录可能包含非成员应用，不能直接用作技能或草稿的候选范围。
    current = set(await db.scalars(member_apps(uid).where(employment_ok(uid))))
    members = [app["id"] for app in apps if app["id"] in current]
    items = await execution.catalog(db, uid, members)
    fields = ("app_id", "agent_id", "agent_name", "id", "revision", "asset_view", "last_used_at")
    skills = []
    for item in await with_usage(db, uid, items):
        body = item["body"]
        skills.append({key: item[key] for key in fields} | {"title": body["title"], "purpose": body["purpose"]})
    author_apps = await _author_apps(db, uid, members, admin)
    return dict(skills=skills, author_apps=author_apps, drafts=await _drafts(db, uid, author_apps))
