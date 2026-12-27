"""在同一事务内保存登录账号、任职记录、业务角色和所属部门的数据授权。"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, insert, or_, select

from app.gateway.organization.controls import advance, audit, versions_for
from app.gateway.organization.role_policy import account_apps, role_directory
from sinopharm.persistence.organization.access import active_department
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import business_roles as roles
from sinopharm.persistence.organization.business import employee_accounts as bindings
from sinopharm.persistence.organization.business import user_business_roles as links
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.personnel import personnel_records as people
from sinopharm.persistence.user.model import UserRow


class EmployeeAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_role: Literal["user", "admin", "regional_admin"] | None = None
    # 沿用客户端字段名，值必须是部门树节点 ID，不能传法人记录 ID。
    company_id: UUID | None = None
    record_id: int | None = Field(default=None, gt=0)
    include_descendants: bool = False
    valid_until: date | None = None
    scope_action: Literal["keep", "none", "company", "tree"] = "keep"
    revision: int = Field(default=0, ge=0)
    role_ids: list[str] = Field(max_length=128)
    app_ids: list[str] | None = Field(default=None, max_length=128)


def active_employees(company_id):
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    p = people.c
    latest = people.alias("latest")
    # 先找当前主职，再判断公司和有效性，避免选择调动前或离职前的记录。
    current = (
        select(latest.c.record_id).where(latest.c.psncode == p.psncode, latest.c.ismainjob == "主职", latest.c.begindate <= today).order_by(latest.c.begindate.desc(), latest.c.record_id.desc()).limit(1).correlate(people).scalar_subquery()
    )
    return (
        select(p.record_id, p.psncode, p.psnname, p.deptname, p.postname)
        .join(Unit, Unit.id == p.department_unit_id)
        .where(
            active_department(Unit.__table__), Unit.company_id == p.company_unit_id, p.department_unit_id == str(company_id), p.effstatus == "有效", p.ismainjob == "主职", p.record_id == current, or_(p.enddate.is_(None), p.enddate > today)
        )
    )


async def bind_employee(session, user_id: str, assignment: EmployeeAssignment, *, creating=False):
    """任职关系可空，员工身份与权限分别保存。编辑时须显式提交空值才解绑。"""
    uid = str(user_id)
    cid = str(assignment.company_id) if assignment.company_id else None
    old = (await session.execute(select(bindings.c.psncode, bindings.c.record_id, people.c.department_unit_id).join_from(bindings, people, people.c.record_id == bindings.c.record_id).where(bindings.c.user_id == uid))).first()
    update_employee = creating or "record_id" in assignment.model_fields_set
    employee = None
    if assignment.record_id is not None:
        if not cid:
            raise ValueError("绑定员工前请选择其所属部门")
        employee = (await session.execute(active_employees(cid).where(people.c.record_id == assignment.record_id).with_for_update())).first()
        if not employee:
            raise ValueError("所选员工不是该部门当前有效主职员工")
    elif cid and not await session.scalar(select(Unit.id).where(Unit.id == cid, active_department(Unit.__table__)).with_for_update()):
        raise ValueError("请选择有效部门")
    moved = bool(old and cid and old.department_unit_id != cid)
    if moved and not update_employee:
        raise ValueError("跨部门调整时请明确选择员工或不绑定员工")
    if moved and (assignment.scope_action == "keep" or assignment.app_ids is None):
        raise ValueError("跨部门换绑或调动需要重新确认部门权限、应用和角色")
    previous_record = old.record_id if old else None
    record = (employee.record_id if employee else None) if update_employee else previous_record
    rebound = bool(old and employee and old.psncode != employee.psncode)
    changed = rebound or previous_record != record
    action = assignment.scope_action
    if creating and action == "keep":
        action = ("tree" if assignment.include_descendants else "company") if cid else "none"
    if action in ("company", "tree") and not cid:
        raise ValueError("授予部门数据权限前请选择部门")
    if assignment.valid_until and (action not in ("company", "tree") or assignment.valid_until < datetime.now(ZoneInfo("Asia/Shanghai")).date()):
        raise ValueError("请明确选择授权范围，且有效期不得早于今天")
    selected = set(assignment.role_ids)
    if selected != set(await session.scalars(select(roles.c.id).where(roles.c.id.in_(selected)).with_for_update())):
        raise ValueError("业务角色已变更，请刷新后重试")
    await advance(session, "user/" + uid, assignment.revision)
    previous_roles = sorted(await session.scalars(select(links.c.role_id).where(links.c.user_id == uid)))

    async def grant_snapshot():
        rows = await session.execute(select(grants.c.department_unit_id, grants.c.include_descendants, grants.c.valid_until).where(grants.c.user_id == uid).order_by(grants.c.department_unit_id))
        return {k: dict(include_descendants=inc, valid_until=until.isoformat() if until else None) for k, inc, until in rows}

    old_grants = await grant_snapshot()
    before = {k: v["include_descendants"] for k, v in old_grants.items()}
    # 任职身份改变后立即使本账号旧会话失效，其他账号即使绑定相同员工也不受影响。
    if not creating and changed:
        row = await session.get(UserRow, uid, with_for_update=True)
        row.token_version += 1
    removed_agents = []
    if moved:
        from sinopharm.persistence.agents.access_model import agent_account_grants
        from sinopharm.persistence.agents.model import AgentRow
        from sinopharm.persistence.applications import app_agents

        assigned = select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == uid)
        query = select(AgentRow.name, AgentRow.config, app_agents.c.app_id).outerjoin(app_agents, app_agents.c.agent_id == AgentRow.id).where(AgentRow.id.in_(assigned))
        removed_agents = [[(cfg or {}).get("display_name") or name, app] for name, cfg, app in await session.execute(query)]
        await session.execute(delete(agent_account_grants).where(agent_account_grants.c.user_id == uid))

    await session.execute(delete(links).where(links.c.user_id == uid))
    if changed:
        if record is None:
            await session.execute(delete(bindings).where(bindings.c.user_id == uid))
        elif old:
            await session.execute(bindings.update().where(bindings.c.user_id == uid).values(record_id=record, psncode=employee.psncode))
        else:
            await session.execute(insert(bindings).values(user_id=uid, record_id=record, psncode=employee.psncode))
    if selected:
        await session.execute(insert(links), [{"user_id": uid, "role_id": key} for key in sorted(selected)])
    # 资料编辑默认不写授权，避免将已撤销的权限恢复为本部门。
    after = {} if moved else dict(before)
    if cid and action != "keep":
        drop = delete(grants).where(grants.c.user_id == uid)
        await session.execute(drop if moved else drop.where(grants.c.department_unit_id == cid))
        after.pop(cid, None)
        if action != "none":
            after[cid] = action == "tree"
            await session.execute(insert(grants).values(user_id=uid, department_unit_id=cid, include_descendants=after[cid], valid_until=assignment.valid_until))
    old_apps, new_apps = await account_apps(session, uid, assignment.app_ids, selected)
    new_grants = await grant_snapshot()
    name = "账号开户" if creating else "账号调整"
    if not creating and changed:
        if record is None:
            name = "员工解绑"
        elif previous_record is None:
            name = "员工绑定"
        else:
            name = "员工换绑"
    await audit(
        session,
        name,
        uid,
        原部门=before,
        原应用=old_apps,
        现应用=new_apps,
        原修订=assignment.revision,
        现修订=assignment.revision + 1,
        部门授权变化=[dict(department_id=k, before=old_grants.get(k), after=new_grants.get(k)) for k in sorted(old_grants.keys() | new_grants.keys()) if old_grants.get(k) != new_grants.get(k)],
        现部门=after,
        原角色=previous_roles,
        现角色=sorted(selected),
        应用=assignment.app_ids,
        本部门授权操作=action,
        截止日=assignment.valid_until.isoformat() if assignment.valid_until else None,
        任职变化=changed,
        撤销智能体=removed_agents,
        **({"原任职记录": previous_record, "现任职记录": record, "跨部门": moved} if changed else {}),
    )


async def directory(session, *, managed=None, tree=None):
    """批量读取账号摘要，员工候选单独按部门检索，避免加载全员明细。"""
    units_query = select(Unit.id, Unit.kind, Unit.name, Unit.code, Unit.set_id, Unit.parent_id, Unit.company_id, Unit.active).where(Unit.kind == "department")
    if tree is not None:
        units_query = units_query.where(Unit.id.in_(select(tree.c.id)))
    units = (await session.execute(units_query.order_by(Unit.code, Unit.name))).mappings().all()

    # 所属法人只用来定位公司档案。根部门和分级管理员不可见的祖先在返回时断开。
    visible = {node["id"] for node in units}
    units = [{**node, "parent_id": node["parent_id"] if node["parent_id"] in visible else None} for node in units]

    def scoped(stmt, col):
        return stmt.where(col.in_(managed)) if managed is not None else stmt

    p = people.c
    b = bindings.c
    stmt = select(b.user_id, b.record_id, b.psncode, p.psnname, p.deptname, p.department_unit_id.label("company_id"), grants.c.include_descendants, grants.c.valid_until).select_from(
        bindings.join(people, p.record_id == b.record_id).outerjoin(grants, and_(b.user_id == grants.c.user_id, p.department_unit_id == grants.c.department_unit_id))
    )
    accounts = {item["user_id"]: {**item, "role_ids": [], "app_ids": []} for item in (await session.execute(scoped(stmt, b.user_id))).mappings()}
    # 只有单一部门授权时才给未绑定账号预填部门。
    pending = {}
    for uid, company, includes, until in await session.execute(scoped(select(grants.c.user_id, grants.c.department_unit_id, grants.c.include_descendants, grants.c.valid_until), grants.c.user_id)):
        if uid not in accounts:
            pending[uid] = (company, includes, until) if uid not in pending else ("", None, None)
    for uid, (company, includes, until) in pending.items():
        accounts[uid] = {"user_id": uid, "company_id": company, "include_descendants": includes, "valid_until": until, "record_id": None, "role_ids": [], "app_ids": []}
    # 无员工和无部门也要返回账号版本、已有应用和角色，避免编辑时误删授权。
    for uid in await session.scalars(scoped(select(UserRow.id), UserRow.id)):
        accounts.setdefault(uid, dict(user_id=uid, company_id="", include_descendants=None, record_id=None, role_ids=[], app_ids=[]))
    for uid, role in await session.execute(scoped(select(links), links.c.user_id)):
        if uid in accounts:
            accounts[uid]["role_ids"].append(role)
    versions = await versions_for(session, "user/", accounts if managed is not None else None)
    for key, account in accounts.items():
        account["revision"] = versions.get(key, 0)
    return {"units": units, "accounts": accounts, **await role_directory(session, accounts, managed=managed)}


async def remove_account(session, uid: str):
    """仅删除已停用的本地普通账号，业务员工、工资和组织始终保留。"""
    from sinopharm.persistence.agents.access_model import agent_account_grants
    from sinopharm.persistence.agents.model import AgentRow

    row = await session.get(UserRow, uid, with_for_update=True)
    if not row or row.system_role == "admin" or not row.disabled or row.oauth_provider:
        raise ValueError("仅允许删除已禁用的本地普通账号")
    if await session.scalar(select(AgentRow.id).where(AgentRow.user_id == uid).limit(1)):
        raise ValueError("账号仍拥有智能体，请先处理关联智能体")
    for table in (agent_account_grants, grants, links, bindings):
        await session.execute(delete(table).where(table.c.user_id == uid))
    await session.delete(row)


def page_users(manager, company, offset, limit):
    """账号清单和授权摘要使用同一排序与分页，先过滤所属部门再分页。"""
    from app.gateway.organization.management import managed_users

    stmt = select(UserRow.id)
    if manager:
        stmt = stmt.where(UserRow.id.in_(managed_users(manager)))
    if company:
        bound = select(bindings.c.user_id).join_from(bindings, people, people.c.record_id == bindings.c.record_id).where(people.c.department_unit_id == company)
        pending = select(grants.c.user_id).where(grants.c.department_unit_id == company, grants.c.user_id.not_in(select(bindings.c.user_id)))
        stmt = stmt.where(or_(UserRow.id.in_(bound), UserRow.id.in_(pending)))
    return stmt.order_by(UserRow.created_at, UserRow.id).offset(offset).limit(limit)
