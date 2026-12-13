"""在同一事务内保存登录账号、任职记录、业务角色和所属公司的数据授权。"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, insert, or_, select

from app.gateway.organization.controls import advance, audit, versions_for
from app.gateway.organization.role_policy import account_apps, role_directory
from deerflow.persistence.organization.access import organization_user_grants as grants
from deerflow.persistence.organization.business import business_roles as roles
from deerflow.persistence.organization.business import employee_accounts as bindings
from deerflow.persistence.organization.business import user_business_roles as links
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.organization.personnel import personnel_records as people
from deerflow.persistence.user.model import UserRow


class EmployeeAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_role: Literal["user", "admin", "regional_admin"] | None = None
    company_id: UUID
    record_id: int = Field(gt=0)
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
        .join(Unit, Unit.id == p.company_unit_id)
        .where(Unit.kind == "company", Unit.active.is_(True), p.company_unit_id == str(company_id), p.effstatus == "有效", p.ismainjob == "主职", p.record_id == current, or_(p.enddate.is_(None), p.enddate > today))
    )


async def bind_employee(session, user_id: str, assignment: EmployeeAssignment, *, creating=False):
    """新建账号只授予所选公司。编辑时保留单独授予的其他公司，换人或调动则清空旧范围。"""
    uid = str(user_id)
    cid = str(assignment.company_id)
    employee = (await session.execute(active_employees(cid).where(people.c.record_id == assignment.record_id).with_for_update())).first()
    if not employee:
        raise ValueError("所选员工不是该公司当前有效主职员工")
    if await session.scalar(select(bindings.c.user_id).where(bindings.c.psncode == employee.psncode, bindings.c.user_id != uid)):
        raise ValueError("员工已绑定其他账号")
    selected = set(assignment.role_ids)
    if selected != set(await session.scalars(select(roles.c.id).where(roles.c.id.in_(selected)).with_for_update())):
        raise ValueError("业务角色已变更，请刷新后重试")
    old = (await session.execute(select(bindings.c.psncode, bindings.c.record_id, people.c.company_unit_id).join_from(bindings, people, people.c.record_id == bindings.c.record_id).where(bindings.c.user_id == uid))).first()
    if old and old.psncode != employee.psncode:
        raise ValueError("该账号已绑定其他员工，请停用原账号，为新员工独立开户")
    moved = bool(old and old.company_unit_id != cid)
    if moved and assignment.scope_action == "keep":
        raise ValueError("跨公司调动需要重新确认公司权限、应用和角色")
    await advance(session, "user/" + uid, assignment.revision)
    previous_roles = sorted(await session.scalars(select(links.c.role_id).where(links.c.user_id == uid)))
    before = dict((await session.execute(select(grants.c.company_unit_id, grants.c.include_descendants).where(grants.c.user_id == uid))).all())
    if not creating and (not old or old.record_id != employee.record_id):
        row = await session.get(UserRow, uid, with_for_update=True)
        row.token_version += 1
    if moved:
        from deerflow.persistence.agents.access_model import agent_account_grants

        await session.execute(delete(agent_account_grants).where(agent_account_grants.c.user_id == uid))
        if assignment.app_ids is None:
            raise ValueError("调动时需重新选择应用")

    await session.execute(delete(links).where(links.c.user_id == uid))
    await session.execute(delete(bindings).where(bindings.c.user_id == uid))
    await session.execute(insert(bindings).values(user_id=uid, record_id=employee.record_id, psncode=employee.psncode))
    if selected:
        await session.execute(insert(links), [{"user_id": uid, "role_id": key} for key in sorted(selected)])
    # 资料编辑默认不写授权，避免将已撤销的权限恢复为本公司。
    action = assignment.scope_action
    if creating and action == "keep":
        action = "tree" if assignment.include_descendants else "company"
    after = {} if moved else dict(before)
    if assignment.valid_until and (action not in ("company", "tree") or assignment.valid_until < datetime.now(ZoneInfo("Asia/Shanghai")).date()):
        raise ValueError("请明确选择授权范围，且有效期不得早于今天")
    if action != "keep":
        drop = delete(grants).where(grants.c.user_id == uid)
        await session.execute(drop if moved else drop.where(grants.c.company_unit_id == cid))
        after.pop(cid, None)
        if action != "none":
            after[cid] = action == "tree"
            await session.execute(insert(grants).values(user_id=uid, company_unit_id=cid, include_descendants=after[cid], valid_until=assignment.valid_until))
    await account_apps(session, uid, assignment.app_ids, selected)
    await audit(
        session,
        "账号开户" if creating else "账号调整",
        uid,
        原公司=before,
        现公司=after,
        原角色=previous_roles,
        现角色=sorted(selected),
        应用=assignment.app_ids,
        本公司授权操作=action,
        截止日=assignment.valid_until.isoformat() if assignment.valid_until else None,
        任职变化=bool(not old or old.record_id != employee.record_id),
    )


async def directory(session, *, managed=None, tree=None):
    """批量读取账号摘要，员工候选单独按公司检索，避免加载全员明细。"""
    units_query = select(Unit.id, Unit.kind, Unit.name, Unit.code, Unit.set_id, Unit.parent_id, Unit.company_id, Unit.active).where(Unit.kind == "company")
    if tree is not None:
        units_query = units_query.where(Unit.id.in_(select(tree.c.id)))
    units = (await session.execute(units_query.order_by(Unit.code, Unit.name))).mappings().all()

    def scoped(stmt, col):
        return stmt.where(col.in_(managed)) if managed is not None else stmt

    p = people.c
    b = bindings.c
    stmt = select(b.user_id, b.record_id, b.psncode, p.psnname, p.deptname, p.company_unit_id.label("company_id"), grants.c.include_descendants, grants.c.valid_until).select_from(
        bindings.join(people, p.record_id == b.record_id).outerjoin(grants, and_(b.user_id == grants.c.user_id, p.company_unit_id == grants.c.company_unit_id))
    )
    accounts = {item["user_id"]: {**item, "role_ids": [], "app_ids": []} for item in (await session.execute(scoped(stmt, b.user_id))).mappings()}
    # 存量账号没有员工记录。只有单一公司授权时才可预填，避免把多公司中的任意一家当成所属公司。
    pending = {}
    for uid, company, includes, until in await session.execute(scoped(select(grants.c.user_id, grants.c.company_unit_id, grants.c.include_descendants, grants.c.valid_until), grants.c.user_id)):
        if uid not in accounts:
            pending[uid] = (company, includes, until) if uid not in pending else ("", None, None)
    for uid, (company, includes, until) in pending.items():
        accounts[uid] = {"user_id": uid, "company_id": company, "include_descendants": includes, "valid_until": until, "record_id": None, "role_ids": [], "app_ids": []}
    for uid, role in await session.execute(scoped(select(links), links.c.user_id)):
        if uid in accounts:
            accounts[uid]["role_ids"].append(role)
    # 无公司且尚未绑人的存量账号也需要带回版本，撤权后可重新打开表单补绑。
    if managed is not None:
        for uid in await session.scalars(select(UserRow.id).where(UserRow.id.in_(managed))):
            accounts.setdefault(uid, dict(user_id=uid, company_id="", include_descendants=None, record_id=None, role_ids=[], app_ids=[]))
    versions = await versions_for(session, "user/", accounts if managed is not None else None)
    for key, account in accounts.items():
        account["revision"] = versions.get(key, 0)
    return {"units": units, "accounts": accounts, **await role_directory(session, accounts, managed=managed)}


async def remove_account(session, uid: str):
    """仅删除已停用的本地普通账号，业务员工、工资和组织始终保留。"""
    from deerflow.persistence.agents.access_model import agent_account_grants
    from deerflow.persistence.agents.model import AgentRow

    row = await session.get(UserRow, uid, with_for_update=True)
    if not row or row.system_role == "admin" or not row.disabled or row.oauth_provider:
        raise ValueError("仅允许删除已禁用的本地普通账号")
    if await session.scalar(select(AgentRow.id).where(AgentRow.user_id == uid).limit(1)):
        raise ValueError("账号仍拥有智能体，请先处理关联智能体")
    for table in (agent_account_grants, grants, links, bindings):
        await session.execute(delete(table).where(table.c.user_id == uid))
    await session.delete(row)


def page_users(manager, company, offset, limit):
    """账号清单和授权摘要使用同一排序与分页，先过滤所属公司再分页。"""
    from app.gateway.organization.management import managed_users

    stmt = select(UserRow.id)
    if manager:
        stmt = stmt.where(UserRow.id.in_(managed_users(manager)))
    if company:
        bound = select(bindings.c.user_id).join_from(bindings, people, people.c.record_id == bindings.c.record_id).where(people.c.company_unit_id == company)
        pending = select(grants.c.user_id).where(grants.c.company_unit_id == company, grants.c.user_id.not_in(select(bindings.c.user_id)))
        stmt = stmt.where(or_(UserRow.id.in_(bound), UserRow.id.in_(pending)))
    return stmt.order_by(UserRow.created_at, UserRow.id).offset(offset).limit(limit)
