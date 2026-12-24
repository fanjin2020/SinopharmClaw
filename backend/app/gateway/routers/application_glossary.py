"""仅对系统管理员开放企业术语维护和手动引用。"""

from typing import Literal

from fastapi import APIRouter, Depends, Request

from app.gateway.applications import glossary
from app.gateway.applications.contracts import Version
from app.gateway.authz import authorize_model_use
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute
from sinopharm.config import get_app_config

router = APIRouter(
    prefix="/api/v1/admin/enterprise-glossary",
    tags=["企业术语库"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


@router.get("")
async def listing():
    return await _run(glossary.listing())


@router.post("")
async def create(request: Request, body: glossary.Edit):
    return await _run(glossary.save(str(request.state.user.id), body))


@router.post("/sources/{aid}/{sid}/suggest")
async def suggest(aid: str, sid: str, body: glossary.Suggestion):
    return await _run(glossary.cold_start(aid, sid, body))


@router.post("/sources/{aid}/{sid}/alignment")
async def alignment(request: Request, aid: str, sid: str, body: glossary.Suggestion):
    return await _run(glossary.align(str(request.state.user.id), aid, sid, body))


@router.post("/sources/{aid}/{sid}/explain")
async def explain(request: Request, aid: str, sid: str, body: glossary.Explain):
    authorize_model_use(request.state.user, None, is_internal=False, app_config=get_app_config())
    return await _run(glossary.explain(aid, sid, body), timeout_seconds=65)


@router.put("/{key}")
async def edit(request: Request, key: str, body: glossary.Edit):
    return await _run(glossary.save(str(request.state.user.id), body, key))


@router.post("/{key}/state/{action}")
async def change(request: Request, key: str, action: Literal["publish", "disable"], body: Version):
    return await _run(glossary.change(str(request.state.user.id), key, body.revision, action))


@router.get("/{key}/versions/{version}")
async def reference(key: str, version: int):
    return await _run(glossary.reference(key, version))
