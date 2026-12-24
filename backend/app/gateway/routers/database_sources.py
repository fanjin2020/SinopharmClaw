"""管理员登记智能体可绑定的人力数据库连接。"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from app.gateway.data_sources.database import (
    SYSTEM_HR_SOURCE_ID,
    DatabaseConnection,
    DatabaseSourceConflict,
    DatabaseSourceError,
    DatabaseSourceSummary,
    list_database_sources,
    register_database_source,
    save_system_database_source,
    verify_system_database_source,
)
from app.gateway.data_sources.grants import AccountGrants, GrantCompany, list_grant_companies, load_account_grants, save_account_grants
from app.gateway.deps import require_admin_user
from app.gateway.routers.auth import require_session_source
from app.gateway.sensitive_input import SensitiveInputRoute
from sinopharm.utils.file_io import await_drained

router = APIRouter(prefix="/api/v1/admin/database-sources", tags=["数据库数据源"], route_class=SensitiveInputRoute)


async def require_database_source_admin(request: Request) -> None:
    await require_admin_user(request, detail="只有系统管理员可管理数据库数据源")
    require_session_source(request)
    from app.gateway.organization.controls import actor

    await actor(request)


@router.get("", response_model=list[DatabaseSourceSummary])
async def list_sources(request: Request) -> list[DatabaseSourceSummary]:
    await require_database_source_admin(request)
    try:
        return await list_database_sources()
    except DatabaseSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


@router.post("", response_model=DatabaseSourceSummary, status_code=201)
async def create_source(body: DatabaseConnection, request: Request) -> DatabaseSourceSummary:
    await require_database_source_admin(request)
    try:
        return await register_database_source(body)
    except DatabaseSourceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except DatabaseSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get(f"/{SYSTEM_HR_SOURCE_ID}/verify", response_model=DatabaseSourceSummary)
async def verify_system_source(request: Request) -> DatabaseSourceSummary:
    await require_database_source_admin(request)
    try:
        return await verify_system_database_source()
    except DatabaseSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


@router.put(f"/{SYSTEM_HR_SOURCE_ID}", response_model=DatabaseSourceSummary)
async def save_system_source(request: Request) -> DatabaseSourceSummary:
    await require_database_source_admin(request)
    try:
        return await await_drained(save_system_database_source())
    except DatabaseSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


@router.get("/authorization/companies", response_model=list[GrantCompany])
async def list_companies_for_authorization(request: Request) -> list[GrantCompany]:
    await require_database_source_admin(request)
    return await list_grant_companies()


@router.get("/authorization/users/{user_id}", response_model=AccountGrants)
async def get_user_database_authorization(user_id: UUID, request: Request) -> AccountGrants:
    await require_database_source_admin(request)
    try:
        return await load_account_grants(str(user_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.put("/authorization/users/{user_id}", response_model=AccountGrants)
async def update_user_database_authorization(user_id: UUID, body: AccountGrants, request: Request) -> AccountGrants:
    await require_database_source_admin(request)
    try:
        return await save_account_grants(str(user_id), body.model_copy(update={"revision": body.revision or 0}))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
