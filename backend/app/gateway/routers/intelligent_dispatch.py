"""系统管理员维护本地调度器，预览只计算匹配结果，不请求模型、技能正文或外部数据。"""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from app.gateway.applications.contracts import Strict, Version
from app.gateway.data_sources import database
from app.gateway.dispatching import manager, runtime
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(prefix="/api/v1/admin/dispatch", tags=["智能调度中心"], dependencies=[Depends(require_database_source_admin), Depends(_private)], route_class=SensitiveInputRoute)


class Trial(Strict):
    model_id: str = Field("", max_length=36)
    previous_question: str = Field("", max_length=2000)
    question: str = Field(min_length=1, max_length=2000)


class Settings(Version):
    settings: manager.Policy


class Activation(Version):
    model_id: str = Field("", max_length=36)


@router.get("")
async def dashboard(request: Request):
    return await _run(manager.dashboard(await runtime.catalog(request)))


@router.post("/preview")
async def preview(request: Request, body: Trial):
    result = await _run(runtime.plan(request, body.question, preview=True, previous_question=body.previous_question, model_id=body.model_id))
    return {k: getattr(result, k) for k in ("agent", "skill", "score", "period", "company", "intent", "state", "candidates", "version", "sources", "source_names", "app", "reasons", "elapsed_ms", "inherited", "tasks")}


@router.put("/policy")
async def policy(body: Settings):
    async def apply():
        async with database.require_session_factory().begin() as db:
            _, active, _ = await manager.policy(db)
            return await manager.change_policy(db, body.settings, active, body.revision)

    return await _run(apply())


@router.post("/samples")
async def add_sample(request: Request, body: manager.Sample):
    return await _run(manager.sample(body, await runtime.catalog(request)))


@router.post("/samples/import")
async def import_samples(request: Request, body: manager.SampleBatch):
    return await _run(manager.import_samples(body, await runtime.catalog(request)))


@router.post("/samples/approve")
async def approve_samples(request: Request, body: manager.ReviewBatch):
    return await _run(manager.approve_batch(body, await runtime.catalog(request)))


@router.put("/samples/{key}")
async def update_sample(request: Request, key: str, body: manager.Sample):
    return await _run(manager.sample(body, await runtime.catalog(request), key))


@router.post("/samples/{key}/{action}")
async def review(request: Request, key: str, action: Literal["approve", "remove"], body: Version):
    return await _run(manager.review(key, action == "approve", await runtime.catalog(request), body.revision))


@router.post("/generate")
async def generate(request: Request):
    return await _run(manager.generate(await runtime.catalog(request)))


@router.post("/train")
async def train(request: Request):
    # 大批量训练还会计算三组验证结果。只延长此离线操作，线上试问与业务查询仍沿用原时限。
    return await _run(manager.train(await runtime.catalog(request)), timeout_seconds=300)


@router.post("/activate")
async def activate(request: Request, body: Activation):
    return await _run(manager.activate(body.model_id, await runtime.catalog(request), body.revision))
