"""系统管理员配置联合口径与审核建议，反馈接口只接收当前登录账号的实际查询。"""

from typing import Literal

from fastapi import APIRouter, Depends, Request

from app.gateway.applications import experiences, federation
from app.gateway.applications.contracts import Version
from app.gateway.deps import get_current_user_from_request
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.auth import require_session_source
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(prefix="/api/v1/admin/applications/{aid}", tags=["联合分析与质量管理"], dependencies=[Depends(require_database_source_admin), Depends(_private)], route_class=SensitiveInputRoute)
personal = APIRouter(prefix="/api/v1/analysis", dependencies=[Depends(_private)], route_class=SensitiveInputRoute)


@personal.post("/feedback/{key}")
async def feedback(request: Request, key: str, body: experiences.Feedback):
    user = await get_current_user_from_request(request)
    require_session_source(request)
    return await _run(experiences.feedback(str(user.id), key, body))


@router.get("/joint")
async def joint(aid: str):
    return await _run(federation.listing(aid))


@router.post("/joint")
async def create(aid: str, body: federation.Definition):
    return await _run(federation.save(aid, body))


@router.post("/joint/proposals/{key}/draft")
async def draft_from_proposal(aid: str, key: str, body: federation.Definition):
    return await _run(federation.save(aid, body, proposal=key))


@router.put("/joint/{key}")
async def edit(aid: str, key: str, body: federation.Definition):
    return await _run(federation.save(aid, body, key))


@router.post("/joint/{key}/{action}")
async def change(aid: str, key: str, action: Literal["publish", "disable", "remove"], body: Version):
    return await _run(federation.publish(aid, key, body.revision, disable=action == "disable", remove=action == "remove"))


@router.get("/quality")
async def quality(request: Request, aid: str):
    return await _run(experiences.dashboard(str(request.state.user.id), aid))


@router.post("/quality/review/{key}")
async def review(aid: str, key: str, body: experiences.Decision):
    return await _run(experiences.decide(aid, key, body))


@router.post("/quality/terms/{key}/remove")
async def remove_term(aid: str, key: str):
    return await _run(experiences.discard(aid, key))


@router.post("/quality/cases")
async def new_case(request: Request, aid: str, body: experiences.Case):
    return await _run(experiences.add_case(str(request.state.user.id), aid, body))


@router.post("/quality/cases/{key}/{action}")
async def test_case(request: Request, aid: str, key: str, action: Literal["run", "remove"]):
    uid = str(request.state.user.id)
    if action == "run":
        return await _run(experiences.run_case(uid, aid, key))
    return await _run(experiences.discard(aid, key, owner=uid))
