"""管理员按应用读取分项体检。"""

from fastapi import APIRouter, Depends

from app.gateway.applications import health_scorecard
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}",
    tags=["应用健康度"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


@router.get("/health")
async def health(aid: str):
    return await _run(health_scorecard.summarize(aid))
