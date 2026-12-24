"""管理端发布口径试算，复用当前账号的授权查询计划。"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.gateway.applications import metric_read, runtime
from app.gateway.data_sources import database
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute
from sinopharm.tools.hr_database import MetricRequest

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}/sources/{sid}/metric-preview",
    tags=["已发布指标试算"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str = Field(min_length=1, max_length=100)
    company_code: str | None = Field(default=None, max_length=255)
    start: int | None = Field(None, ge=190001, le=219912)
    end: int = Field(ge=190001, le=219912)
    mode: Literal["普通", "同比", "环比", "财年累计", "QTD", "LTM"] = "普通"
    closed_only: bool = False
    comparison: Literal["", "同比", "环比"] = ""
    group: Literal["", "公司"] = ""
    monthly: bool = False


@router.get("")
async def options(request: Request, aid: str, sid: str):
    uid = str(request.state.user.id)

    async def describe():
        try:
            return await metric_read.describe(uid, aid, sid)
        except PermissionError:
            raise HTTPException(403, "当前账号缺少应用或组织范围权限。") from None

    data = await _run(describe())
    async with database.require_session_factory()() as db:
        policy = await runtime._policy(db, uid, aid)
    return {
        "metrics": next((row["metrics"] for row in data["sources"] if row["id"] == sid), []),
        "companies": [{"code": code, "name": name} for _, code, name in policy[1]] if policy else [],
    }


@router.post("")
async def trial(request: Request, aid: str, sid: str, body: Preview):
    if body.mode == "财年累计" and body.start is not None and not 0 <= (body.end // 100 - body.start // 100) * 12 + body.end % 100 - body.start % 100 < 12:
        raise HTTPException(422, "财年累计需明确财年起始月与截止月，且区间最多十二个月。")
    mode = body.mode if body.mode in ("QTD", "LTM") or (body.mode == "财年累计" and body.start is None) else ""
    if body.comparison and not mode:
        raise HTTPException(422, "请通过期间口径选择同比或环比。")
    try:
        query = MetricRequest(
            metrics=[body.metric],
            company_code=body.company_code,
            period_start=body.start,
            period_end=body.end,
            period_mode=mode,
            closed_only=body.closed_only,
            group=body.group,
            monthly=body.monthly,
        )
    except ValidationError:
        raise HTTPException(422, "请核对指标和起止年月。") from None

    async def read():
        try:
            return await metric_read.read(
                str(request.state.user.id),
                aid,
                query,
                source_id=sid,
                comparison=body.mode if body.mode in ("同比", "环比") else body.comparison,
                preview=True,
            )
        except PermissionError:
            raise HTTPException(403, "当前账号缺少查询该指标或组织范围的权限。") from None

    return await _run(read())
