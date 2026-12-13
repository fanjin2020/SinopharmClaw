"""系统管理员管理全局，分级管理员只能管理授权公司中的普通账号。"""

from fastapi import HTTPException, Request
from sqlalchemy import and_, select

from app.gateway.deps import require_admin_user
from app.gateway.routers.auth import require_session_source
from deerflow.persistence.applications import app_users, member_apps
from deerflow.persistence.organization.access import grant_active
from deerflow.persistence.organization.access import organization_user_grants as grants
from deerflow.persistence.organization.business import employee_accounts as bindings
from deerflow.persistence.organization.business import user_business_roles as links
from deerflow.persistence.organization.employment import employment_ok
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.organization.personnel import personnel_records as people
from deerflow.persistence.user.model import UserRow

REGIONAL = "regional_admin"


def regional(request: Request):
    user = getattr(request.state, "user", None)
    return str(user.id) if user and user.system_role == REGIONAL and not user.disabled else None


async def require_manager(request: Request, *, detail: str):
    if regional(request):
        require_session_source(request)
    else:
        await require_admin_user(request, detail=detail)


def managed_companies(uid: str):
    # 分级管理根节点只取本人绑定公司的授权，其他业务查询授权不能扩张管理范围。
    u = OrganizationUnitRow.__table__
    roots = (
        select(u.c.id, grants.c.include_descendants, grants.c.valid_until)
        .select_from(
            u.join(grants, grants.c.company_unit_id == u.c.id)
            .join(bindings, bindings.c.user_id == grants.c.user_id)
            .join(people, and_(people.c.record_id == bindings.c.record_id, people.c.psncode == bindings.c.psncode, people.c.company_unit_id == u.c.id))
            .join(UserRow, UserRow.id == bindings.c.user_id)
        )
        .where(grant_active(), UserRow.id == uid, UserRow.disabled.is_(False), UserRow.system_role == REGIONAL, u.c.active.is_(True), u.c.kind == "company", employment_ok(uid))
    )
    tree = roots.cte("managed_company", recursive=True)
    child = u.alias("managed_child")
    tree = tree.union(select(child.c.id, tree.c.include_descendants, tree.c.valid_until).join(tree, child.c.parent_id == tree.c.id).where(tree.c.include_descendants.is_(True), child.c.kind == "company", child.c.active.is_(True)))
    return tree


def managed_users(uid: str):
    tree = managed_companies(uid)
    return (
        select(UserRow.id)
        .join(bindings, UserRow.id == bindings.c.user_id)
        .join(people, and_(people.c.record_id == bindings.c.record_id, people.c.psncode == bindings.c.psncode))
        .where(UserRow.system_role == "user", UserRow.id != uid, employment_ok(UserRow.id), people.c.company_unit_id.in_(select(tree.c.id)))
    )


async def check_account(session, uid: str | None, target: str):
    if uid and not await session.scalar(managed_users(uid).where(UserRow.id == target)):
        raise HTTPException(404, "账号不存在或不在管理范围")


async def check_assignment(session, uid, assignment, target=None):
    if not uid:
        return
    tree = managed_companies(uid)
    row = (await session.execute(select(tree).where(tree.c.id == str(assignment.company_id)))).first()
    if row is None or ((assignment.scope_action == "tree" or assignment.include_descendants) and not row.include_descendants and (not target or assignment.scope_action != "keep")):
        raise HTTPException(403, "不能超出本人的公司或下级授权")
    if row.valid_until and (assignment.scope_action in ("company", "tree") or (not target and assignment.scope_action == "keep")) and (not assignment.valid_until or assignment.valid_until > row.valid_until):
        raise HTTPException(403, "公司授权期限不能超过分级管理员自身截止日")
    if assignment.system_role not in (None, "user"):
        raise HTTPException(403, "只有系统管理员可以设置管理员身份")
    if assignment.app_ids is not None:
        allowed_apps = set(await session.scalars(member_apps(uid)))
        current = set(await session.scalars(select(app_users.c.app_id).where(app_users.c.user_id == target))) if target else set()
        if (set(assignment.app_ids) ^ current) - allowed_apps:
            raise HTTPException(403, "不能调整本人范围外的应用")
    # 只能转授自己当前有权使用的应用角色。不能借修改其他信息增删范围外角色。
    allowed = set(await session.scalars(grantable_roles(uid)))
    existing = set(await session.scalars(select(links.c.role_id).where(links.c.user_id == target))) if target else set()
    if (set(assignment.role_ids) ^ existing) - allowed:
        raise HTTPException(403, "不能调整超出本人权限的业务角色")


def grantable_roles(uid):
    from deerflow.persistence.organization.role_scope import role_apps

    return select(links.c.role_id).join(role_apps, role_apps.c.role_id == links.c.role_id).where(links.c.user_id == uid, role_apps.c.app_id.in_(member_apps(uid)))


async def set_account_role(session, row, role):
    if not role or role == row.system_role:
        return
    if row.system_role == "admin" and not row.disabled:
        other = select(UserRow.id).where(UserRow.system_role == "admin", UserRow.id != row.id, UserRow.disabled.is_(False))
        if not await session.scalar(other):
            raise HTTPException(409, "请保留至少一名启用中的系统管理员")
    row.system_role = role
    row.token_version += 1
