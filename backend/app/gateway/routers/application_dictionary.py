"""系统管理员可交换指定数据源的字段说明，审批与发布仍沿用草稿流程。"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import dictionary_exchange, service
from app.gateway.data_sources import database
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(
    prefix="/api/v1/admin/applications",
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
    route_class=SensitiveInputRoute,
)
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def draft(aid, sid):
    async with database.require_session_factory()() as db:
        source = await service.source_row(db, aid, sid)
    if not source["draft"]:
        raise HTTPException(422, "请先准备来源字典")
    return source["revision"], source["draft"]["tables"]


@router.get("/{aid}/sources/{sid}/dictionary-workbook")
async def download(aid: str, sid: str):
    revision, tables = await _run(draft(aid, sid))
    try:
        data = await run_in_threadpool(dictionary_exchange.export_dictionary, aid, sid, revision, tables)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(data, media_type=MIME, headers={"Content-Disposition": 'attachment; filename="field-dictionary.xlsx"', "Cache-Control": "private, no-store"})


@router.post("/{aid}/sources/{sid}/dictionary-workbook/preview")
async def preview(aid: str, sid: str, request: Request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > dictionary_exchange.LIMIT:
            raise HTTPException(413, "工作簿不能超过 2 MiB")
        body.extend(chunk)
    revision, tables = await _run(draft(aid, sid))
    try:
        changes = await run_in_threadpool(dictionary_exchange.preview_dictionary, bytes(body), aid, sid, revision, tables)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception:
        raise HTTPException(422, "无法读取字段字典工作簿") from None
    return {"revision": revision, "changes": changes}
