"""已发布二维组合与精确部门的管理端试算。"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.gateway.applications import breakdowns
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}/sources/{sid}/breakdowns",
    tags=["已发布二维试算"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


async def checked(operation):
    try:
        return await _run(operation)
    except PermissionError:
        raise HTTPException(403, "当前账号无权查询此指标、二维组合或组织节点。") from None


@router.get("")
async def options(
    request: Request,
    aid: str,
    sid: str,
    company: str | None = Query(default=None, max_length=36),
    parent: str | None = Query(default=None, max_length=36),
):
    return await checked(breakdowns.options(str(request.state.user.id), aid, sid, company, parent))


@router.post("")
async def trial(request: Request, aid: str, sid: str, body: breakdowns.Query):
    return await checked(breakdowns.run(str(request.state.user.id), aid, sid, body))
