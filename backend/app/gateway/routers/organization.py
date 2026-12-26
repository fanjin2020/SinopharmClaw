"""平台管理员的组织导入、查询和维护接口。"""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.gateway.deps import require_admin_user
from app.gateway.organization.controls import audit
from app.gateway.organization.employees import EmployeeForm, EmployeePage, EmployeeRecord, EmployeeUpdate, delete_employee, save_employee
from app.gateway.organization.importing import OrganizationImport, OrganizationImportError, prepare_import_records, validate_retained_company_codes
from app.gateway.organization.maintenance import OrganizationChangeError, delete_record, save_record
from app.gateway.routers.auth import require_session_source
from app.gateway.sensitive_input import SensitiveInputRoute
from sinopharm.persistence.engine import get_session_factory
from sinopharm.persistence.organization.catalog import OrganizationCatalogRepository, SourceValue
from sinopharm.persistence.organization.fields import SOURCE_FIELDS, SourceField
from sinopharm.persistence.organization.model import OrganizationKind
from sinopharm.persistence.organization.sql import OrganizationRepository


class OrganizationRoute(SensitiveInputRoute):
    """同时保护校验错误、业务拒绝和直接返回的删除响应。"""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "private, no-store"}
                raise
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return handler


async def _require_organization_admin(request: Request) -> None:
    await require_admin_user(request, detail="组织架构仅对系统管理员开放")
    require_session_source(request)


router = APIRouter(
    prefix="/api/v1/admin/organization",
    tags=["organization"],
    route_class=OrganizationRoute,
    dependencies=[Depends(_require_organization_admin)],
)


def get_organization_repository() -> OrganizationCatalogRepository:
    sessions = get_session_factory()
    if sessions is None:
        raise HTTPException(status_code=503, detail="组织架构需要配置 SQL 数据库")
    return OrganizationCatalogRepository(sessions)


class OrganizationImportResult(BaseModel):
    companies: int
    departments: int


class OrganizationNodeResponse(BaseModel):
    id: str
    kind: OrganizationKind
    code: str
    name: str
    set_id: str | None
    parent_id: str | None
    company_id: str | None
    active: bool
    has_children: bool


class OrganizationPage(BaseModel):
    items: list[OrganizationNodeResponse]
    next_offset: int | None


class OrganizationDirectoryEntry(BaseModel):
    id: str
    code: str
    name: str
    set_id: str | None
    active: bool
    parent_name: str | None
    company_name: str | None


class OrganizationDirectoryPage(BaseModel):
    items: list[OrganizationDirectoryEntry]
    next_offset: int | None


class OrganizationDetailsResponse(BaseModel):
    id: str
    fields: dict[str, SourceValue]


Catalog = Annotated[OrganizationCatalogRepository, Depends(get_organization_repository)]


def _details_response(unit_id: str, fields: dict[str, SourceValue]) -> OrganizationDetailsResponse:
    # 浏览器按文本读取来源 ID，避免把大整数转成 JavaScript 浮点数。
    if isinstance(fields.get("id"), int):
        fields = {**fields, "id": str(fields["id"])}
    return OrganizationDetailsResponse(id=unit_id, fields=fields)


@router.post("/import")
async def import_organization(
    request: Request,
    batch: OrganizationImport,
    repository: Catalog,
) -> OrganizationImportResult:
    """校验并导入组织批次，发布时覆盖批次中对应的来源记录。"""
    try:
        records = await run_in_threadpool(prepare_import_records, batch)
        async with repository.write() as catalog:
            await validate_retained_company_codes(catalog, records)
            await catalog.persist(records)
            # 一个导入批次对应一条审计记录，不落库请求体及人员字段。
            await audit(catalog.session, "导入组织", uuid4(), actor_id=request.state.user.id, company_count=len(batch.companies), department_count=len(batch.departments))
    except OrganizationImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return OrganizationImportResult(companies=len(batch.companies), departments=len(batch.departments))


@router.get("/units")
async def list_organization_units(
    repository: Annotated[OrganizationRepository, Depends(get_organization_repository)],
    parent_id: UUID | None = None,
    departments_only: bool = True,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> OrganizationPage:
    """按页读取直属下级，省略上级参数时读取根节点。"""
    rows = await repository.list_children(str(parent_id) if parent_id is not None else None, offset, limit + 1, departments_only=departments_only)
    return OrganizationPage(
        items=[
            OrganizationNodeResponse(
                id=row.id,
                kind=row.kind,
                code=row.code,
                name=row.name,
                set_id=row.set_id,
                parent_id=None if departments_only and parent_id is None else row.parent_id,
                company_id=row.company_id,
                active=row.active,
                has_children=has_children,
            )
            for row, has_children in rows[:limit]
        ],
        next_offset=offset + limit if len(rows) > limit else None,
    )


@router.get("/directory")
async def list_organization_directory(
    repository: Annotated[OrganizationRepository, Depends(get_organization_repository)],
    kind: OrganizationKind,
    q: Annotated[str, Query(max_length=255)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    department_id: UUID | None = None,
) -> OrganizationDirectoryPage:
    """按公司或部门分页检索，部门同时支持所属公司名称和编码。"""
    rows = await repository.list_directory(kind, q.strip(), offset, limit + 1, department_id=str(department_id) if department_id else None)
    return OrganizationDirectoryPage(
        items=[OrganizationDirectoryEntry.model_validate(row) for row in rows[:limit]],
        next_offset=offset + limit if len(rows) > limit else None,
    )


@router.get("/fields/{kind}")
async def organization_fields(kind: OrganizationKind) -> tuple[SourceField, ...]:
    return SOURCE_FIELDS[kind]


@router.get("/records/{kind}/{unit_id}")
async def organization_record(kind: OrganizationKind, unit_id: UUID, repository: Catalog) -> OrganizationDetailsResponse:
    fields = await repository.record(kind, str(unit_id))
    if fields is None:
        raise HTTPException(status_code=404, detail="找不到该组织")
    return _details_response(str(unit_id), fields)


@router.post("/records/{kind}", status_code=201)
async def create_organization_record(request: Request, kind: OrganizationKind, fields: dict[str, object], repository: Catalog) -> OrganizationDetailsResponse:
    try:
        unit_id, saved = await save_record(repository, kind, fields, actor_id=str(request.state.user.id))
    except OrganizationChangeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return _details_response(unit_id, saved)


@router.patch("/records/{kind}/{unit_id}")
async def update_organization_record(request: Request, kind: OrganizationKind, unit_id: UUID, fields: dict[str, object], repository: Catalog) -> OrganizationDetailsResponse:
    try:
        _, saved = await save_record(repository, kind, fields, actor_id=str(request.state.user.id), unit_id=str(unit_id))
    except OrganizationChangeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return _details_response(str(unit_id), saved)


@router.delete("/records/{kind}/{unit_id}", status_code=204)
async def delete_organization_record(request: Request, kind: OrganizationKind, unit_id: UUID, repository: Catalog) -> Response:
    try:
        await delete_record(repository, kind, str(unit_id), actor_id=str(request.state.user.id))
    except OrganizationChangeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return Response(status_code=204)


class EmployeeDepartment(BaseModel):
    id: str
    kind: OrganizationKind
    name: str
    code: str
    parent_id: str | None
    set_id: str | None
    active: bool
    company_id: str
    company_name: str
    company_code: str
    company_active: bool


@router.get("/employee-departments")
async def employee_departments(
    repository: Catalog, q: Annotated[str, Query(max_length=128)] = "", parent_id: UUID | None = None, roots: bool = False, offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int | None, Query(ge=1, le=500)] = None
) -> list[EmployeeDepartment]:
    """提供部门树和所属公司，停用节点只供定位历史档案。"""
    return [EmployeeDepartment.model_validate(row) for row in await repository.employee_departments(q=q.strip(), parent_id=str(parent_id) if parent_id else "" if roots else None, offset=offset, limit=limit)]


@router.get("/employees")
async def list_employees(
    repository: Catalog,
    q: Annotated[str, Query(max_length=128)] = "",
    company_id: UUID | None = None,
    department_id: UUID | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> EmployeePage:
    rows = await repository.list_employees(q.strip(), offset, limit + 1, company_id=str(company_id) if company_id else None, department_id=str(department_id) if department_id else None)
    return EmployeePage(items=[EmployeeRecord.model_validate(row) for row in rows[:limit]], next_offset=offset + limit if len(rows) > limit else None)


@router.get("/employees/{employee_id}")
async def get_employee(employee_id: UUID, repository: Catalog) -> EmployeeRecord:
    row = await repository.employee(str(employee_id))
    if row is None:
        raise HTTPException(404, "员工档案不存在")
    return EmployeeRecord.model_validate(row)


@router.post("/employees", status_code=201)
async def create_employee(request: Request, form: EmployeeForm, repository: Catalog) -> EmployeeRecord:
    return await save_employee(repository, form, actor_id=request.state.user.id)


@router.put("/employees/{employee_id}")
async def update_employee(request: Request, employee_id: UUID, form: EmployeeUpdate, repository: Catalog) -> EmployeeRecord:
    return await save_employee(repository, form, actor_id=request.state.user.id, employee_id=employee_id)


@router.delete("/employees/{employee_id}", status_code=204)
async def remove_employee(request: Request, employee_id: UUID, revision: Annotated[int, Query(ge=1)], repository: Catalog) -> Response:
    await delete_employee(repository, employee_id, revision, actor_id=request.state.user.id)
    return Response(status_code=204)
