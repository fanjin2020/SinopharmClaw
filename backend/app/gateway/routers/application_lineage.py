"""应用管理员查看已发布依赖，不访问业务库。"""

from fastapi import APIRouter, Depends, Query

from app.gateway.applications.lineage_view import MAX_OFFSET, Result, read
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(prefix="/api/v1/admin/applications", dependencies=[Depends(require_database_source_admin), Depends(_private)], route_class=SensitiveInputRoute)


@router.get("/{aid}/sources/{sid}/lineage", response_model=Result)
async def lineage(
    aid: str,
    sid: str,
    table: str = Query("", max_length=128),
    column: str = Query("", max_length=128),
    offset: int = Query(0, ge=0, le=MAX_OFFSET),
    revision: int | None = Query(None, ge=0),
    snapshot: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
):
    return await _run(read(aid, sid, table, column, offset, revision, snapshot))
