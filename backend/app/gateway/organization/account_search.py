"""授权选择器的候选账号只在管理范围内分页，人员信息不作为授权主键。"""

import json
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.organization.management import grantable_roles, managed_companies, managed_users
from sinopharm.persistence.applications import app_departments, app_users, applications, member_apps
from sinopharm.persistence.organization.access import active_department, department_scope
from sinopharm.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.personnel import personnel_records
from sinopharm.persistence.organization.role_scope import role_apps
from sinopharm.persistence.user.model import UserRow


class AccountSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    q: str = Field("", max_length=100)
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=100)
    binding: Literal["any", "bound", "unbound"] = "any"
    department_id: UUID | None = None
    department_kind: Literal["employment", "grant"] = "employment"
    descendants: bool = False
    app_id: str = Field("", max_length=36)
    role_id: str = Field("", max_length=36)
    selected: list[UUID] | None = Field(None, max_length=100000)


def app_members(app_id, eligible):
    """当前应用的直接成员和经有效部门授权继承的成员。"""
    scope = department_scope(users=eligible)
    direct = sa.select(app_users.c.user_id).where(app_users.c.app_id == app_id, app_users.c.user_id.in_(eligible))
    inherited = sa.select(scope.c.user_id).join(app_departments, app_departments.c.department_unit_id == scope.c.id).where(app_departments.c.app_id == app_id)
    return direct.union(inherited)


async def search_accounts(db, manager, body: AccountSearch):
    u = Unit.__table__
    units = sa.select(u.c.id, u.c.kind, u.c.name, u.c.code, u.c.parent_id, u.c.company_id, u.c.set_id, u.c.active).where(u.c.kind == "department")
    roles = sa.select(business_roles.c.id, business_roles.c.name, role_apps.c.app_id).join_from(business_roles, role_apps)
    apps = sa.select(applications.c.id, applications.c.name, applications.c.enabled)
    eligible = managed_users(manager) if manager else sa.select(UserRow.id)
    if manager:
        units = units.where(u.c.id.in_(sa.select(managed_companies(manager).c.id)))
        roles = roles.where(business_roles.c.id.in_(grantable_roles(manager)))
        apps = apps.where(applications.c.id.in_(member_apps(manager)))
    nodes = {x.id: dict(x._mapping) for x in await db.execute(units.order_by(u.c.code, u.c.name))}
    for node in nodes.values():
        if node["parent_id"] not in nodes:
            node["parent_id"] = None
    options = [dict(x._mapping) for x in await db.execute(apps.order_by(applications.c.name))]
    catalog = [dict(x._mapping) for x in await db.execute(roles.order_by(business_roles.c.name))]
    if body.selected is not None:
        # 大名单只传一个参数，避免超过 SQLite 或 PostgreSQL 的占位符上限。
        selected = json.dumps([str(uid) for uid in body.selected])
        values = sa.select(sa.func.json_array_elements_text(sa.cast(sa.literal(selected), sa.JSON))) if db.get_bind().dialect.name == "postgresql" else sa.select(sa.func.json_each(selected).table_valued("value").c.value)
        eligible = eligible.where(UserRow.id.in_(values))
    b, p = employee_accounts.c, personnel_records.c
    stmt = (
        sa.select(UserRow.id, UserRow.email, UserRow.system_role, UserRow.disabled, p.psncode, p.psnname)
        .select_from(UserRow)
        .outerjoin(employee_accounts, b.user_id == UserRow.id)
        .outerjoin(personnel_records, sa.and_(p.record_id == b.record_id, p.psncode == b.psncode))
        .where(UserRow.id.in_(eligible))
    )
    if body.q:
        stmt = stmt.where(sa.or_(*(col.icontains(body.q, autoescape=True) for col in (UserRow.email, p.psncode, p.psnname))))
    if body.binding != "any":
        stmt = stmt.where(b.user_id.is_(None) if body.binding == "unbound" else b.user_id.is_not(None))
    if body.app_id:
        if body.app_id not in {app["id"] for app in options}:
            stmt = stmt.where(sa.false())
        stmt = stmt.where(UserRow.id.in_(app_members(body.app_id, eligible)))
    if body.role_id:
        if body.role_id not in {role["id"] for role in catalog if not body.app_id or role["app_id"] == body.app_id}:
            stmt = stmt.where(sa.false())
        stmt = stmt.where(UserRow.id.in_(sa.select(user_business_roles.c.user_id).where(user_business_roles.c.role_id == body.role_id)))
    if body.department_id:
        root = str(body.department_id)
        departments = sa.select(u.c.id).where(u.c.id == root, active_department(u), sa.literal(root in nodes)).cte(recursive=True)
        if body.descendants:
            child = u.alias()
            departments = departments.union(sa.select(child.c.id).join(departments, child.c.parent_id == departments.c.id).where(active_department(child)))
        # 查看下级只控制查询范围，不写入任何账号的 include_descendants。
        if body.department_kind == "grant":
            scope = department_scope(users=eligible)
            stmt = stmt.where(UserRow.id.in_(sa.select(scope.c.user_id).where(scope.c.id.in_(sa.select(departments.c.id)))))
        else:
            stmt = stmt.where(p.department_unit_id.in_(sa.select(departments.c.id)))
    rows = (await db.execute(stmt.order_by(UserRow.created_at, UserRow.id).offset(body.offset).limit(body.limit + 1))).mappings().all()
    return dict(items=rows[: body.limit], has_more=len(rows) > body.limit, units=list(nodes.values()), applications=options, roles=catalog)
