"""在同一事务内保存登录账号、任职记录、业务角色和所属公司的数据授权。"""

from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, insert, or_, select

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
    role_ids: list[str] = Field(min_length=1, max_length=32)


class BusinessRole(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    people_access: bool = False
    payroll_access: bool = False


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
        .where(Unit.kind == "company", Unit.active.is_(True), p.company_unit_id == str(company_id), p.effstatus == "有效", p.ismainjob == "主职", p.record_id == current, or_(p.enddate.is_(None), p.enddate >= today))
    )


async def bind_employee(session, user_id: str, assignment: EmployeeAssignment):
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
    previous = await session.scalar(select(bindings.c.record_id).where(bindings.c.user_id == uid))
    await session.execute(delete(links).where(links.c.user_id == uid))
    await session.execute(delete(bindings).where(bindings.c.user_id == uid))
    await session.execute(insert(bindings).values(user_id=uid, record_id=employee.record_id, psncode=employee.psncode))
    await session.execute(insert(links), [{"user_id": uid, "role_id": key} for key in sorted(selected)])
    drop = delete(grants).where(grants.c.user_id == uid)
    if previous == employee.record_id:
        drop = drop.where(grants.c.company_unit_id == cid)
    await session.execute(drop)
    await session.execute(insert(grants).values(user_id=uid, company_unit_id=cid, include_descendants=assignment.include_descendants))


async def directory(session):
    """批量读取账号摘要，员工候选单独按公司检索，避免加载全员明细。"""
    units = (await session.execute(select(Unit.id, Unit.kind, Unit.name, Unit.code, Unit.set_id, Unit.parent_id, Unit.company_id, Unit.active).order_by(Unit.code, Unit.name))).mappings().all()
    catalog = (await session.execute(select(roles).order_by(roles.c.name))).mappings().all()
    p = people.c
    b = bindings.c
    stmt = select(b.user_id, b.record_id, b.psncode, p.psnname, p.deptname, p.company_unit_id.label("company_id"), grants.c.include_descendants).select_from(
        bindings.join(people, p.record_id == b.record_id).outerjoin(grants, and_(b.user_id == grants.c.user_id, p.company_unit_id == grants.c.company_unit_id))
    )
    accounts = {item["user_id"]: {**item, "role_ids": []} for item in (await session.execute(stmt)).mappings()}
    # 存量账号没有员工记录。只有单一公司授权时才可预填，避免把多公司中的任意一家当成所属公司。
    pending = {}
    for uid, company, includes in await session.execute(select(grants.c.user_id, grants.c.company_unit_id, grants.c.include_descendants)):
        if uid not in accounts:
            pending[uid] = (company, includes) if uid not in pending else ("", False)
    for uid, (company, includes) in pending.items():
        accounts[uid] = {"user_id": uid, "company_id": company, "include_descendants": includes, "record_id": None, "role_ids": []}
    for uid, role in await session.execute(select(links)):
        if uid in accounts:
            accounts[uid]["role_ids"].append(role)
    return {"units": units, "roles": catalog, "accounts": accounts}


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
