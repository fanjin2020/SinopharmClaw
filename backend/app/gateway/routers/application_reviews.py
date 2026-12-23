"""系统应用管理员的发布前回归和结构草稿复核。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from app.gateway.applications import service, shadow_regression, structure_remap
from app.gateway.applications.contracts import SourceGovernance, Strict
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}/sources/{sid}",
    tags=["系统应用管理"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


class Apply(structure_remap.Patch):
    impact_stamp: str = Field(min_length=64, max_length=64)


class GovernanceUpdate(Strict):
    revision: int = Field(ge=0)
    governance: SourceGovernance


@router.put("/governance")
async def update_governance(request: Request, aid: str, sid: str, body: GovernanceUpdate):
    return await _run(service.save_governance(str(request.state.user.id), aid, sid, body.revision, body.governance))


@router.get("/shadow-cases")
async def shadow_cases(request: Request, aid: str, sid: str):
    return await _run(shadow_regression.owned_cases(str(request.state.user.id), aid, sid))


@router.post("/shadow-regression")
async def shadow(request: Request, aid: str, sid: str, body: shadow_regression.Check):
    return await _run(shadow_regression.run(str(request.state.user.id), aid, sid, body))


@router.post("/shadow-regression/batch")
async def shadow_batch(request: Request, aid: str, sid: str, body: shadow_regression.BatchCheck):
    return await _run(shadow_regression.run_batch(str(request.state.user.id), aid, sid, body))


@router.get("/remap")
async def remaps(aid: str, sid: str, revision: int, table: Annotated[str | None, Query(max_length=255)] = None):
    return await _run(structure_remap.listing(aid, sid, revision, table))


@router.post("/remap/preview")
async def preview(request: Request, aid: str, sid: str, body: structure_remap.Patch):
    return await _run(structure_remap.run(str(request.state.user.id), aid, sid, body))


@router.post("/remap/apply")
async def apply(request: Request, aid: str, sid: str, body: Apply):
    return await _run(structure_remap.run(str(request.state.user.id), aid, sid, body, apply=True, stamp=body.impact_stamp))


@router.post("/drift-check")
async def drift_check(aid: str, sid: str):
    return await _run(structure_remap.drift_check(aid, sid))
