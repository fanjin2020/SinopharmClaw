"""企业账号目录和业务角色管理，只接受管理员登录会话。"""

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import EmailStr
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_user_repository, require_admin_user
from app.gateway.organization.account_search import AccountSearch, search_accounts
from app.gateway.organization.accounts import EmployeeAssignment, active_employees, bind_employee, directory, links, people, roles
from app.gateway.organization.controls import actor, advance, audit
from app.gateway.organization.management import check_account, check_assignment, grantable_roles, managed_companies, managed_users, regional, require_manager, set_account_role
from app.gateway.organization.role_batches import BatchRef, BatchRequest, apply_batch, preview_batch
from app.gateway.organization.role_policy import BusinessRole, resources, role_detail, role_summary, save_role
from app.gateway.routers.auth import require_session_source
from sinopharm.persistence.applications import member_apps
from sinopharm.persistence.user.model import UserRow


async def _guard(request: Request, response: Response):
    await require_manager(request, detail="需要管理员身份")
    require_session_source(request)
    await actor(request)
    response.headers["Cache-Control"] = "private, no-store"


async def _role_guard(request: Request):
    await require_admin_user(request, detail="仅系统管理员可维护全局业务角色")


router = APIRouter(prefix="/api/v1/admin/directory", tags=["admin-users"], dependencies=[Depends(_guard)])


@router.get("")
async def list_directory(request: Request, repo: SQLiteUserRepository = Depends(get_user_repository), company: str = "", offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1, le=201)):
    async with repo.session_factory() as session:
        uid = regional(request)
        from app.gateway.organization.accounts import page_users

        page = page_users(uid, company, offset, limit).subquery().select() if isinstance(limit, int) else (managed_users(uid) if uid else None)
        result = await directory(session, managed=page, tree=managed_companies(uid) if uid else None)
        if uid:
            tree = managed_companies(uid)
            companies = set(await session.scalars(select(tree.c.id)))
            # 只复核当前页内的账号，避免分级管理员翻页时再读整个辖区。
            users = set(await session.scalars(page))
            result["units"] = [dict(unit, parent_id=unit["parent_id"] if unit["parent_id"] in companies else None) for unit in result["units"] if unit["id"] in companies]
            result["accounts"] = {key: value for key, value in result["accounts"].items() if key in users}
            result["grantable_roles"] = list(await session.scalars(grantable_roles(uid)))
            allowed = set(await session.scalars(member_apps(uid)))
            result["grantable_apps"] = sorted(allowed)
            visible = allowed | {app for account in result["accounts"].values() for app in account["app_ids"] + account["inherited_app_ids"]}
            result["applications"] = [a for a in result["applications"] if a["id"] in visible]
            known = set(result["grantable_roles"]) | {role for account in result["accounts"].values() for role in account["role_ids"]}
            result["roles"] = [{**r, "resources": []} for r in result["roles"] if r["id"] in known]
        else:
            result["resources"] = [] if isinstance(limit, int) else await resources(session)
        return result


@router.post("/search")
async def account_search(request: Request, body: AccountSearch, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await search_accounts(db, regional(request), body)


@router.post("/role-batches/preview")
async def preview_roles(request: Request, body: BatchRequest, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.account_transaction() as db:
        return await preview_batch(db, str(request.state.user.id), regional(request), body)


@router.post("/role-batches/apply")
async def apply_roles(request: Request, body: BatchRef, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.account_transaction() as db:
        return await apply_batch(db, str(request.state.user.id), regional(request), body.batch_id)


@router.post("/role-batches/undo")
async def undo_roles(request: Request, body: BatchRef, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.account_transaction() as db:
        return await apply_batch(db, str(request.state.user.id), regional(request), body.batch_id, undo=True)


@router.get("/employees")
async def employee_search(request: Request, company_id: UUID, q: str = Query("", max_length=100), repo: SQLiteUserRepository = Depends(get_user_repository)):
    query = active_employees(company_id)
    if q.strip():
        query = query.where(or_(people.c.psnname.contains(q.strip(), autoescape=True), people.c.psncode.contains(q.strip(), autoescape=True)))
    async with repo.session_factory() as session:
        if uid := regional(request):
            tree = managed_companies(uid)
            if not await session.scalar(select(tree.c.id).where(tree.c.id == str(company_id))):
                raise HTTPException(403, "部门不在授权范围")
        return (await session.execute(query.order_by(people.c.psncode).limit(40))).mappings().all()


class EditAccount(EmployeeAssignment):
    email: EmailStr


@router.put("/accounts/{user_id}")
async def edit_account(request: Request, user_id: UUID, body: EditAccount, repo: SQLiteUserRepository = Depends(get_user_repository)):
    try:
        async with repo.session_factory.begin() as session:
            await repo._serialize_account_role_mutation(session)
            await check_account(session, regional(request), str(user_id))
            await check_assignment(session, regional(request), body, str(user_id))
            row = await session.get(UserRow, str(user_id), with_for_update=True)
            if row is None:
                raise HTTPException(404, "账号不存在")
            email = body.email.lower()
            if row.email.lower() != email:
                if row.oauth_provider:
                    raise HTTPException(409, "单点登录邮箱由身份平台维护")
                if await session.scalar(select(UserRow.id).where(func.lower(UserRow.email) == email)):
                    raise HTTPException(409, "该邮箱已被使用")
                row.email = email
                row.token_version += 1
            await set_account_role(session, row, body.system_role)
            await bind_employee(session, str(user_id), body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        raise HTTPException(409, "账号或员工绑定发生冲突") from None
    return {"success": True}


@router.get("/roles", dependencies=[Depends(_role_guard)])
async def list_roles(repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as session:
        return await role_summary(session)


@router.get("/roles/{key}", dependencies=[Depends(_role_guard)])
async def read_role(key: str, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as session:
        return await role_detail(session, key)


@router.get("/role-resources", dependencies=[Depends(_role_guard)])
async def list_role_resources(app_id: str = Query(min_length=1, max_length=36), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as session:
        return await resources(session, app_id)


@router.post("/roles", status_code=201, dependencies=[Depends(_role_guard)])
async def create_role(body: BusinessRole, repo: SQLiteUserRepository = Depends(get_user_repository)):
    key = str(uuid4())
    try:
        async with repo.session_factory.begin() as session:
            await save_role(session, key, body, create=True)
    except IntegrityError:
        raise HTTPException(409, "角色名称已存在") from None
    return {"id": key}


@router.put("/roles/{key}", dependencies=[Depends(_role_guard)])
async def update_role(key: str, body: BusinessRole, repo: SQLiteUserRepository = Depends(get_user_repository)):
    try:
        async with repo.session_factory.begin() as session:
            await save_role(session, key, body)
    except IntegrityError:
        raise HTTPException(409, "角色名称已存在") from None
    return {"success": True}


@router.delete("/roles/{key}", dependencies=[Depends(_role_guard)])
async def remove_role(key: str, revision: int = Query(0, ge=0), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as session:
        await repo._serialize_account_role_mutation(session)
        if not await session.scalar(select(roles.c.id).where(roles.c.id == key).with_for_update()):
            raise HTTPException(404, "角色不存在")
        if await session.scalar(select(links.c.user_id).where(links.c.role_id == key).limit(1)):
            raise HTTPException(409, "仍有账号使用此角色，请先调整账号角色")
        await advance(session, "role/" + key, revision)
        from sinopharm.persistence.governance import fields

        await session.execute(delete(fields).where(fields.c.role_id == key))
        await audit(session, "删除业务角色", key)
        await session.execute(delete(roles).where(roles.c.id == key))
    return {"success": True}
