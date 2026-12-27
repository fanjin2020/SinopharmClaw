"""授权写入与按人时间线共用事务。只复制白名单字段，不复制原始审计载荷。"""

from datetime import UTC, datetime, time, timedelta
from itertools import batched
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.management import managed_companies, managed_users
from sinopharm.persistence.access_reviews import access_timeline as events
from sinopharm.persistence.access_reviews import audit_readers
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import applications, member_apps
from sinopharm.persistence.governance import as_utc
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import business_roles, employee_accounts
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.personnel import personnel_records as people
from sinopharm.persistence.organization.role_scope import role_apps
from sinopharm.persistence.user.model import UserRow


async def _names(db, ids, key, name):
    result = {}
    for batch in batched(sorted(ids), 500):
        result.update((await db.execute(sa.select(key, name).where(key.in_(batch)))).all())
    return result


async def record(db, actor, action, rows):
    if not rows:
        return
    accounts = {row["user_id"] for row in rows}
    names = await _names(db, accounts | {actor}, UserRow.id, UserRow.email)
    # 有任职时以事发时绑定部门为准。多部门且无任职时不推断历史所属。
    homes = {}
    for batch in batched(sorted(accounts), 500):
        b, p, g = employee_accounts.c, people.c, grants.c
        single = sa.select(g.user_id, sa.func.min(g.department_unit_id)).where(g.user_id.in_(batch)).group_by(g.user_id).having(sa.func.count() == 1)
        bound = sa.select(b.user_id, p.department_unit_id).join_from(employee_accounts, people, p.record_id == b.record_id).where(b.user_id.in_(batch))
        homes.update((await db.execute(single)).all())
        homes.update((await db.execute(bound)).all())
    for row in rows:
        uid = row["user_id"]
        row.setdefault("department_id", homes.get(uid))
        row.setdefault("app_id", None)
        row.setdefault("approval", None)
        row.update(actor=names.get(actor, actor), account=names.get(uid, uid), action=action)
    apps = await _names(db, {r["app_id"] for r in rows if r["app_id"]}, applications.c.id, applications.c.name)
    units = await _names(db, {r["department_id"] for r in rows if r["department_id"]}, Unit.id, Unit.name)
    for row in rows:
        row.update(application=apps.get(row["app_id"]), department=units.get(row["department_id"]))
    await db.execute(events.insert(), rows)


def delta(uid, field, before, after, **scope):
    return dict(user_id=uid, field=field, before=before, after=after, **scope)


def toggle(uid, field, enabled, **scope):
    return delta(uid, field, "未授权" if enabled else "可使用", "可使用" if enabled else "未授权", **scope)


async def recipients(db, agent):
    return set(await db.scalars(sa.select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == agent)))


async def agent_changes(db, app, agent, previous, recipients_after):
    from app.gateway.organization.controls import operator

    after = set(recipients_after)
    if previous == after:
        return
    name, config = (await db.execute(sa.select(AgentRow.name, AgentRow.config).where(AgentRow.id == agent))).one()
    field = "智能体直接授权 · " + ((config or {}).get("display_name") or name)
    for batch in batched(sorted(previous ^ after), 500):
        await record(db, operator.get(), "分配智能体", [toggle(uid, field, uid in after, app_id=app) for uid in batch])


async def role_changes(db, actor, changes, action="批量业务角色"):
    diffs = [(uid, role, role in new) for uid, (old, new) in changes.items() for role in sorted(set(old) ^ set(new))]
    roles = {}
    for batch in batched(sorted({role for _, role, _ in diffs}), 500):
        stmt = sa.select(business_roles.c.id, business_roles.c.name, role_apps.c.app_id).outerjoin(role_apps, role_apps.c.role_id == business_roles.c.id).where(business_roles.c.id.in_(batch))
        roles.update({role: (name, aid) for role, name, aid in await db.execute(stmt)})
    for batch in batched(diffs, 500):
        rows = []
        for uid, role, granted in batch:
            name, aid = roles.get(role, (role, None))
            rows.append(toggle(uid, f"业务角色 · {name}", granted, app_id=aid))
        await record(db, actor, action, rows)


def _scope(value):
    if value is None:
        return "无"
    if isinstance(value, dict):
        value = [value["include_descendants"], value["valid_until"]]
    return ("含下级" if value[0] else "本部门") + (" · 至 " + value[1] if value[1] else "")


async def capture(db, actor, action, target, change):
    rows = []
    if action in {"账号开户", "账号调整", "员工绑定", "员工换绑", "员工解绑"}:
        old, new = set(change["原应用"]), set(change["现应用"])
        rows.extend(toggle(target, "应用成员", aid in new, app_id=aid) for aid in sorted(old ^ new))
        await role_changes(db, actor, {target: (change["原角色"], change["现角色"])}, action)
        for value in change["部门授权变化"]:
            rows.append(delta(target, "部门授权", _scope(value["before"]), _scope(value["after"]), department_id=value["department_id"]))
        if change["任职变化"]:
            before, after = change.get("原任职记录"), change.get("现任职记录")
            p = people.c
            company = Unit.__table__.alias()
            query = (
                sa.select(p.record_id, p.department_unit_id, Unit.name, company.c.name)
                .join_from(people, Unit, Unit.id == p.department_unit_id)
                .join_from(people, company, company.c.id == p.company_unit_id)
                .where(p.record_id.in_([before, after]))
            )
            jobs = {key: (dept, f"{company_name} / {name}") for key, dept, name, company_name in await db.execute(query)}
            labels = {key: info[1] for key, info in jobs.items()}
            # 同笔调动中撤销的原应用仍属原任职，不能被新辖区管理员借调岗查看。
            for row in rows:
                if row["field"] == "应用成员" and row["after"] == "未授权":
                    row["department_id"] = jobs.get(before, (None, ""))[0]
            rows.append(delta(target, "任职部门", labels.get(before, "未绑定"), labels.get(after, "未绑定")))
        for agent, app in change.get("撤销智能体", []):
            rows.append(toggle(target, "智能体 · " + agent, False, app_id=app))
    elif action == "部门范围变更":
        old, new = change["原部门"], change["现部门"]
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                rows.append(delta(target, "部门授权", _scope(old.get(key)), _scope(new.get(key)), department_id=key))
    elif action == "应用授权变更":
        for field, enabled in [("新增用户", True), ("撤销用户", False)]:
            for batch in batched(change[field], 500):
                await record(db, actor, action, [toggle(uid, "应用成员", enabled, app_id=target) for uid in batch])
    elif action == "账号启停":
        rows.append(delta(target, "账号状态", "启用" if change["停用"] else "停用", "停用" if change["停用"] else "启用"))
    await record(db, actor, action, rows)


async def history(db, manager, *, account="", application="", approval="", department="", start=None, end=None, offset=0):
    if (start and end and start > end) or (end and end == end.max) or (start and start == start.min):
        raise HTTPException(422, "请核对起止日期")
    t = events.c
    stmt = sa.select(events)
    if manager:
        if not await db.scalar(sa.select(audit_readers.c.user_id).where(audit_readers.c.user_id == manager)):
            raise HTTPException(403, "未获辖区审计只读授权")
        tree = managed_companies(manager)
        # 按当时部门与当前可管账号取交集。调岗详情、身份和跨区角色不可用筛选侧推。
        stmt = stmt.where(
            t.department_id.in_(sa.select(tree.c.id)),
            t.user_id.in_(managed_users(manager)),
            sa.or_(t.field.in_(["部门授权", "应用成员"]), t.field.startswith("智能体使用权 · ")),
            sa.or_(t.app_id.is_(None), t.app_id.in_(member_apps(manager))),
        )
    for term, fields in ((account, (t.user_id, t.account)), (application, (t.app_id, t.application)), (department, (t.department_id, t.department))):
        if term.strip():
            stmt = stmt.where(sa.or_(*(col.contains(term.strip(), autoescape=True) for col in fields)))
    if approval.strip():
        stmt = stmt.where(t.approval == approval.strip())
    if start:
        stmt = stmt.where(t.created_at >= datetime.combine(start, time.min, ZoneInfo("Asia/Shanghai")).astimezone(UTC))
    if end:
        stmt = stmt.where(t.created_at < datetime.combine(end + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")).astimezone(UTC))
    records = []
    for row in (await db.execute(stmt.order_by(t.created_at.desc(), t.id.desc()).offset(offset).limit(50))).mappings():
        item = dict(row, created_at=as_utc(row["created_at"]))
        if manager:
            item.update(actor="授权人员", action="辖区权限变更")
            if item["field"].startswith("智能体使用权 · "):
                item["field"] = "智能体使用权"
        records.append(item)
    return records
