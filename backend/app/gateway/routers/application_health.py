"""管理员按应用读取分项体检。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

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
async def health(aid: str, after: Annotated[str, Query(max_length=64)] = ""):
    return await _run(health_scorecard.summarize(aid, after=after) if after else health_scorecard.summarize(aid))
