"""管理端以本人授权试算已发布联合指标。"""

from fastapi import APIRouter, Depends, HTTPException, Request

from app.gateway.applications import joint_preview
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications/{aid}/joint/{key}/preview/monthly",
    tags=["联合指标月序列试算"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)


async def checked(operation):
    try:
        return await operation
    except PermissionError:
        raise HTTPException(403, "当前账号没有完整的联合指标取数权限，或查询期间授权已变化") from None


@router.get("")
async def describe(request: Request, aid: str, key: str):
    return await _run(checked(joint_preview.describe(str(request.state.user.id), aid, key)))


@router.post("")
async def read(request: Request, aid: str, key: str, body: joint_preview.Preview):
    return await _run(checked(joint_preview.read(str(request.state.user.id), aid, key, body, require_admin=True)))
