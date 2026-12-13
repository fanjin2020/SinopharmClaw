"""Admin user-management surface: provision, list and update user accounts.

RFC #4063 / issue #3462 gap 2: the RBAC provider accepts arbitrary configured
role names (``guest``, ...), but no surface could assign them to real users —
``User.system_role`` was pinned to admin/user at the API layer while the DB
column stayed a plain string for exactly this future. This router is that
surface: admin-only (§12 Q6 — management surfaces stay admin-gated), role
names validated against the provider's configured roles, and the last
remaining admin cannot be demoted (bootstrap lockout protection).

Enforcement is unchanged: the assignment only changes which role the
principal carries; the Gateway's ``@require_permission`` route guards and the
runtime provider decisions remain the single enforcement points.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.auth.models import User, UserResponse
from app.gateway.auth.password import hash_password_async
from app.gateway.auth.repositories.base import LastActiveAdminError, LastAdminRemainsError, UserNotFoundError
from app.gateway.authz import assignable_role_names
from app.gateway.deps import get_user_repository
from app.gateway.organization.accounts import EmployeeAssignment, bind_employee, remove_account
from app.gateway.organization.management import check_account, check_assignment, managed_users, regional, require_manager
from app.gateway.routers.auth import NewLocalAccount, require_session_source
from app.gateway.sensitive_input import SensitiveInputRoute
from deerflow.persistence.user.model import UserRow

if TYPE_CHECKING:
    from app.gateway.auth.repositories.sqlite import SQLiteUserRepository

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin-users"])


class CreateUserAccount(NewLocalAccount):
    """管理员为员工设置邮箱和初始密码。"""

    assignment: EmployeeAssignment | None = None

    model_config = ConfigDict(extra="forbid")


class AccountCreationRoute(SensitiveInputRoute):
    validation_detail = "Check the email address and password requirements."


class UserAccountUpdate(BaseModel):
    """只更新本次提交的角色和启停状态，不接受凭据字段。"""

    model_config = ConfigDict(extra="forbid")

    system_role: str | None = Field(None, min_length=1, max_length=16, description="Built-in (admin/user) or a role configured in the authorization provider's roles mapping")
    disabled: bool | None = Field(None, description="Suspend (true) or restore (false) the account; every authentication surface rejects a disabled account")


def _to_response(user) -> UserResponse:
    return UserResponse(
        id=str(user.id),
        email=str(user.email),
        system_role=str(user.system_role),
        needs_setup=bool(getattr(user, "needs_setup", False)),
        oauth_provider=getattr(user, "oauth_provider", None),
        disabled=bool(getattr(user, "disabled", False)),
    )


async def create_user_account(request: Request, body: CreateUserAccount, repository: SQLiteUserRepository = Depends(get_user_repository)) -> UserResponse:
    """使用管理员会话创建普通本地账号。"""
    await require_manager(request, detail="account creation requires an admin credential")
    require_session_source(request)
    if not body.assignment:
        raise HTTPException(422, "请选择公司、员工和业务角色")
    user = User(email=body.email, password_hash=await hash_password_async(body.password), system_role=body.assignment.system_role or "user", needs_setup=False)
    try:
        async with repository._sf.begin() as session:
            await repository._serialize_account_role_mutation(session)
            await check_assignment(session, regional(request), body.assignment)
            await repository._insert_user(session, user)
            try:
                from app.gateway.organization.controls import actor

                await actor(request)
                await bind_employee(session, str(user.id), body.assignment, creating=True)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        raise HTTPException(409, "员工或账号已被绑定") from None
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=AuthErrorResponse(code=AuthErrorCode.EMAIL_ALREADY_EXISTS, message="Email already registered").model_dump(),
        ) from None
    return _to_response(user)


router.add_api_route("", create_user_account, methods=["POST"], status_code=status.HTTP_201_CREATED, route_class_override=AccountCreationRoute)


@router.get("")
async def list_users(request: Request, repository: SQLiteUserRepository = Depends(get_user_repository), company: str = "", offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1, le=201)) -> list[UserResponse]:
    """List all users with their system role (admin-only)."""
    await require_manager(request, detail="admin user listing requires an admin credential")
    if isinstance(limit, int):
        from sqlalchemy import select

        from app.gateway.organization.accounts import page_users

        ids = page_users(regional(request), company, offset, limit)
        async with repository._sf() as db:
            rows = await db.scalars(select(UserRow).where(UserRow.id.in_(ids.subquery().select())).order_by(UserRow.created_at, UserRow.id))
            return [_to_response(row) for row in rows]
    if uid := regional(request):
        from sqlalchemy import select

        async with repository._sf() as session:
            rows = await session.scalars(select(UserRow).where(UserRow.id.in_(managed_users(uid))).order_by(UserRow.email))
            return [_to_response(row) for row in rows]
    users = await repository.list_users()
    return [_to_response(user) for user in users]


@router.patch("/{user_id}")
async def update_user_account(
    request: Request,
    user_id: UUID,
    update: UserAccountUpdate,
    repository: SQLiteUserRepository = Depends(get_user_repository),
) -> UserResponse:
    """Update a user's account: assign a role and/or enable/disable (admin-only).

    The role must be a built-in ("admin"/"user") or declared in the
    authorization provider's roles configuration — an unknown name would make
    the user's principal fall through to ``default_role`` on every decision,
    which is never what an operator intended. Demoting the last remaining
    admin, and disabling the last remaining ACTIVE admin, are both rejected
    so a deployment cannot lock itself out of management.
    """
    await require_manager(request, detail="account updates require an admin credential")
    from app.gateway.organization.controls import actor, advance, audit

    await actor(request)

    if update.system_role is None and update.disabled is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="nothing to update: provide system_role and/or disabled")

    if uid := regional(request):
        if update.system_role is not None:
            raise HTTPException(403, "分级管理员不能变更系统身份")
        async with repository._sf.begin() as session:
            await repository._serialize_account_role_mutation(session)
            await check_account(session, uid, str(user_id))
            row = await session.get(UserRow, str(user_id), with_for_update=True)
            if not row or row.system_role != "user":
                raise HTTPException(404, "找不到普通账号")
            if row.disabled != update.disabled:
                row.disabled = update.disabled
                row.token_version += 1
                await advance(session, "user/" + str(user_id))
                await audit(session, "账号启停", user_id, 停用=update.disabled)
            return _to_response(row)
    if update.system_role is not None:
        assignable = assignable_role_names()
        if update.system_role not in assignable:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"unknown role '{update.system_role}'; assignable roles: {sorted(assignable)}",
            )

    try:
        user = await repository.update_account_access(str(user_id), system_role=update.system_role, disabled=update.disabled)
    except UserNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found") from None
    except LastAdminRemainsError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="cannot demote the last remaining admin") from None
    except LastActiveAdminError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="cannot disable the last remaining active admin") from None

    return _to_response(user)


@router.delete("/{user_id}")
async def delete_user_account(request: Request, user_id: UUID, repository: SQLiteUserRepository = Depends(get_user_repository)):
    await require_manager(request, detail="删除账号需要管理员权限")
    require_session_source(request)
    if str(request.state.user.id) == str(user_id):
        raise HTTPException(409, "无法删除自己的账号")
    try:
        async with repository._sf.begin() as session:
            await repository._serialize_account_role_mutation(session)
            await check_account(session, regional(request), str(user_id))
            from app.gateway.organization.controls import actor, audit

            await actor(request)
            await remove_account(session, str(user_id))
            await audit(session, "删除用户", str(user_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    except IntegrityError:
        raise HTTPException(409, "账号仍有关联数据，请保留禁用状态") from None
    return {"success": True}
