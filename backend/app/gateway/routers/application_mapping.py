"""组织映射检查，沿用系统应用管理权限与私有响应。"""

from fastapi import APIRouter, Depends, Request

from app.gateway.applications import mapping_review
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications",
    tags=["组织映射自检"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


@router.post("/{aid}/sources/{sid}/mapping-check")
async def check_mapping(request: Request, aid: str, sid: str, body: mapping_review.MappingCheck):
    return await _run(mapping_review.run(str(request.state.user.id), aid, sid, body))
