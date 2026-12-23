"""管理会话维护状态来源审批与负责人确认。"""

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from app.gateway.applications import closing
from app.gateway.applications.closing_contract import Approval, Confirmation
from app.gateway.applications.contracts import Strict
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}/sources/{sid}/closing",
    tags=["关账状态探针"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


class Probe(Strict):
    config_revision: int = Field(ge=1)
    source_revision: int = Field(ge=1)


@router.get("")
async def detail(request: Request, aid: str, sid: str):
    return await _run(closing.review(aid, sid, str(request.state.user.id)))


@router.put("")
async def approve(request: Request, aid: str, sid: str, body: Approval):
    return await _run(closing.approve(aid, sid, str(request.state.user.id), body))


@router.post("/probe")
async def probe(request: Request, aid: str, sid: str, body: Probe):
    return await _run(
        closing.probe(
            aid,
            sid,
            uid=str(request.state.user.id),
            expected_revision=body.config_revision,
            source_revision=body.source_revision,
        ),
        timeout_seconds=25,
    )


@router.post("/confirm")
async def confirm(request: Request, aid: str, sid: str, body: Confirmation):
    return await _run(closing.confirm(aid, sid, str(request.state.user.id), body))
