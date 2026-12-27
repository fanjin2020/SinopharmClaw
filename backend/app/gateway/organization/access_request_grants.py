"""单项角色和部门补权。沿用账号编辑的授权约束，只有明确审批的单行可写入。"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.organization.accounts import EmployeeAssignment
from app.gateway.organization.controls import advance, revision
from app.gateway.organization.management import check_account, check_assignment, grantable_roles, managed_companies
from sinopharm.persistence.applications import agent_departments, app_departments, applications, member_apps
from sinopharm.persistence.organization.access import active_department, department_ids, expand_departments
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.business import user_business_roles as links
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.role_scope import assigned_roles, role_apps
from sinopharm.persistence.user.model import UserRow


class SingleItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    user_id: UUID
    label: str = Field(min_length=1, max_length=80)


class RoleOffer(SingleItem):
    kind: Literal["role"]
    app: str = Field(min_length=1, max_length=36)
    role_id: str = Field(min_length=1, max_length=36)


class DepartmentOffer(SingleItem):
    kind: Literal["department"]
    department_id: UUID
    include_descendants: bool = False
    valid_until: date | None = None


def kind(row):
    return (row["plan"] or {}).get("kind")


def role_choices(uid):
    r = business_roles.c
    return (
        sa.select(r.id, r.name, role_apps.c.app_id, applications.c.name.label("application"))
        .join_from(business_roles, role_apps, role_apps.c.role_id == r.id)
        .join(applications, applications.c.id == role_apps.c.app_id)
        .where(role_apps.c.app_id.in_(member_apps(uid)), r.id.not_in(sa.select(links.c.role_id).where(links.c.user_id == uid)))
    )


def department_choices(uid):
    owned = sa.select(grants.c.department_unit_id).where(grants.c.user_id == uid)
    company = Unit.__table__.alias()
    return sa.select(Unit.id, Unit.name, Unit.code, company.c.name.label("company")).join(company, company.c.id == Unit.company_id).where(active_department(Unit.__table__), Unit.id.not_in(owned), Unit.id.not_in(department_ids(uid)))


async def options(db, uid, manager):
    await check_account(db, manager, uid)
    if not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid, UserRow.system_role == "user", UserRow.disabled.is_(False))):
        return dict(roles=[], departments=[])
    roles = role_choices(uid)
    departments = department_choices(uid)
    if manager:
        tree = managed_companies(manager)
        roles = roles.where(business_roles.c.id.in_(grantable_roles(manager)))
        departments = departments.where(Unit.id.in_(sa.select(tree.c.id)))
    return {
        "roles": (await db.execute(roles.order_by(business_roles.c.name))).mappings().all(),
        "departments": (await db.execute(departments.order_by(Unit.name, Unit.code))).mappings().all(),
    }


async def delegated(db, manager, uid, request):
    if not manager:
        return
    await check_account(db, manager, uid)
    current = set(await db.scalars(sa.select(links.c.role_id).where(links.c.user_id == uid)))
    allowed = set(await db.scalars(grantable_roles(manager)))
    fields = {}
    if isinstance(request, RoleOffer):
        if request.role_id not in allowed:
            raise HTTPException(403, "此角色不在本人可转授范围")
        current.add(request.role_id)
        # 防止已绑定账号借新增角色使用分级管理员不可管理的其他部门。
        tree = managed_companies(manager)
        outside = department_ids(uid).except_(sa.select(tree.c.id))
        if (await db.execute(outside.limit(1))).first():
            raise HTTPException(403, "跨辖区账号请转系统管理员")
    else:
        fields = dict(company_id=request.department_id, scope_action="tree" if request.include_descendants else "company", valid_until=request.valid_until)
    if len(current) > 128:
        raise HTTPException(409, "超出账号角色数量限制")
    # 先查本人范围，不能从不同拒绝原因探测辖区外的部门继承关系。
    await check_assignment(db, manager, EmployeeAssignment(role_ids=sorted(current), **fields), uid)
    if isinstance(request, DepartmentOffer):
        # 部门还可隐式赋予应用和智能体使用资格。存在继承关系或他人角色时一律转上级。
        roots = sa.select(Unit.id, sa.literal(uid).label("user_id"), sa.literal(request.include_descendants).label("include_descendants"), sa.literal(request.valid_until, type_=sa.Date).label("valid_until")).where(
            Unit.id == str(request.department_id)
        )
        scope = expand_departments(roots)
        for table in (app_departments, agent_departments):
            if await db.scalar(sa.select(table.c.department_unit_id).where(table.c.department_unit_id.in_(sa.select(scope.c.id))).limit(1)):
                raise HTTPException(403, "涉及继承权限，请转系统管理员")
        if current - allowed:
            raise HTTPException(403, "涉及其他业务角色，请转系统管理员")


async def validate(db, manager, uid, request):
    await delegated(db, manager, uid, request)
    if not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid, UserRow.system_role == "user")):
        raise HTTPException(403, "此处只能为普通账号申请单项业务权限")
    if isinstance(request, RoleOffer):
        row = (await db.execute(role_choices(uid).where(business_roles.c.id == request.role_id, role_apps.c.app_id == request.app).with_for_update())).first()
        if not row:
            raise HTTPException(409, "账号须已属于指定应用，且未持有此业务角色")
        count = await db.scalar(sa.select(sa.func.count()).select_from(links).where(links.c.user_id == uid))
        if count >= 128:
            raise HTTPException(409, "超出账号角色数量限制")
        return row.name, await revision(db, "role/" + request.role_id)
    if request.valid_until and request.valid_until < datetime.now(ZoneInfo("Asia/Shanghai")).date():
        raise HTTPException(409, "授权截止日已过")
    unit = (await db.execute(department_choices(uid).where(Unit.id == str(request.department_id)).with_for_update())).first()
    if not unit:
        raise HTTPException(409, "部门不可用或已持有该部门授权")
    return f"{unit.company} / {unit.name} · {unit.code}", 0


def from_row(row):
    plan = row["plan"]
    params = dict(user_id=row["user_id"], label=row["label"], **{k: v for k, v in plan.items() if k != "name"})
    return (RoleOffer if plan["kind"] == "role" else DepartmentOffer).model_validate(params)


async def ready(db, row):
    uid, plan = row["user_id"], row["plan"]
    if plan["kind"] == "role":
        query = assigned_roles(uid, plan["app"]).where(role_apps.c.role_id == plan["role_id"])
    else:
        scope = department_ids(uid)
        query = scope.where(scope.selected_columns.id == plan["department_id"])
    return bool(await db.scalar(query))


async def apply(db, manager, row):
    request = from_row(row)
    uid = row["user_id"]
    name, version = await validate(db, manager, uid, request)
    if name != row["plan"]["name"] or version != row["revision"]:
        raise HTTPException(409, "权限定义已变化，请重新开放申请")
    await advance(db, "user/" + uid)
    if isinstance(request, RoleOffer):
        await db.execute(links.insert().values(user_id=uid, role_id=request.role_id))
    else:
        await db.execute(grants.insert().values(user_id=uid, department_unit_id=str(request.department_id), include_descendants=request.include_descendants, valid_until=request.valid_until))
    if not await ready(db, row):
        raise HTTPException(409, "单项授权未通过实时预检，未保存变更")
    return request.kind + "_ready"
