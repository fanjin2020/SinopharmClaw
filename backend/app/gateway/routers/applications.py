"""系统管理员配置应用，应用成员只通过当前智能体使用受限读取器。"""

import asyncio
import ssl
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.gateway.applications import api_catalog, database_access, database_browser, execute, impact, learning_jobs, lineage, profile_benchmark, profiling, service
from app.gateway.applications.contracts import Advice, Application, BrowseDatabase, DatabaseTarget, Inspection, Knowledge, Removal, Source, TableSelection, Trial
from app.gateway.data_sources import database
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute
from sinopharm.persistence.applications import app_sources


async def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/v1/admin/applications", tags=["系统应用管理"], dependencies=[Depends(require_database_source_admin), Depends(_private)], route_class=SensitiveInputRoute)


async def _run(operation, *, timeout_seconds=30):
    try:
        async with asyncio.timeout(timeout_seconds):
            return await operation
    except HTTPException:
        raise
    except IntegrityError:
        raise HTTPException(409, "名称已使用，或智能体已经属于其他应用") from None
    except (ValueError, database.DatabaseSourceError) as exc:
        message = str(exc) if type(exc) in (ValueError, database.DatabaseSourceError) and len(str(exc)) <= 90 else "请检查连接或字段配置"
        raise HTTPException(422, message) from None
    except (ssl.SSLError, SQLAlchemyError, ConnectionError, TimeoutError) as exc:
        raise HTTPException(422, database_browser.safe_error(exc)) from None
    except (OSError, ImportError):
        # 驱动异常可能包含主机、连接串或响应文本，不能返回给客户端。
        raise HTTPException(422, "操作失败，请核查数据源、只读权限和配置版本。") from None


@router.get("")
async def list_apps():
    return await _run(service.listing())


@router.post("")
async def create_app(body: Application):
    return await _run(service.save_app(body))


@router.put("/{aid}")
async def update_app(aid: str, body: Application):
    return await _run(service.save_app(body, aid))


@router.post("/{aid}/sources")
async def create_source(aid: str, body: Source):
    return await _run(service.save_source(aid, body))


@router.put("/{aid}/sources/{sid}")
async def update_source(aid: str, sid: str, body: Source):
    return await _run(service.save_source(aid, body, sid))


@router.post("/{aid}/sources/{sid}/remove")
async def remove_source(aid: str, sid: str, body: Removal):
    from app.gateway.organization.controls import audit

    async with database.require_session_factory()() as db, db.begin():
        row = await service.source_row(db, aid, sid)
        await impact.confirm(db, row, body.impact_stamp)
        await service._withdraw(db, aid, sid)
        await audit(db, "删除数据源", sid, 应用=aid)
        if not (await db.execute(app_sources.delete().where(app_sources.c.app_id == aid, app_sources.c.id == sid, app_sources.c.revision == body.revision))).rowcount:
            service.conflict()
    return {"removed": True}


@router.put("/{aid}/database-targets")
async def authorize_target(aid: str, body: DatabaseTarget):
    return await _run(database_access.decide(aid, body))


@router.post("/{aid}/sources/{sid}/impact")
async def publishing_impact(aid: str, sid: str, body: Knowledge):
    async def inspect():
        async with database.require_session_factory()() as db:
            row = await service.source_row(db, aid, sid)
            return await impact.overview(db, row, service.reviewed(row, body))

    return await _run(inspect())


@router.get("/{aid}/sources/{sid}/impact")
async def preview_impact(aid: str, sid: str, revision: int):
    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
        if row["revision"] != revision:
            service.conflict()
        return await impact.overview(db, row)


@router.post("/{aid}/sources/{sid}/browse")
async def browse_database(aid: str, sid: str, body: BrowseDatabase):
    return await _run(service.browse_database(aid, sid, body.db_schema))


@router.put("/{aid}/sources/{sid}/selection")
async def select_tables(aid: str, sid: str, body: TableSelection):
    return await _run(service.select_tables(aid, sid, body))


@router.post("/{aid}/sources/{sid}/verify")
async def verify_source(aid: str, sid: str):
    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)

    async def check():
        if row["kind"] == "database":
            return await database_browser.verify(row)
        if row["kind"] == "api":
            rows = await api_catalog.fetch_rows(row)
            for field in ("value_field", "group_field"):
                key = row["config"].get(field)
                if key and any(key not in item for item in rows):
                    raise ValueError("结果缺少已配置的数值或分组字段")
            if not rows:
                raise ValueError("接口可连接，但暂无样本供字段验证")
            return {"message": "接口结构和公司编码字段通过检查，请在上线前核对公司映射和业务总数。"}
        if not await execute._fetch(row):
            raise ValueError("来源返回空内容")
        return {"message": "网页可访问，未保存响应正文"}

    return await _run(check())


@router.post("/api-catalog")
async def import_api(body: dict):
    import json

    from starlette.concurrency import run_in_threadpool

    if len(json.dumps(body, ensure_ascii=False).encode()) > 2_000_000:
        raise HTTPException(422, "请按业务域拆分文档，单次最大 2 MB")
    return await _run(run_in_threadpool(api_catalog.parse_spec, body))


@router.post("/{aid}/sources/{sid}/learn")
async def learn_source(aid: str, sid: str, mode: Literal["full", "incremental"] | None = None, revision: int | None = None):
    if mode and revision is None:
        raise HTTPException(422, "请提供当前连接版本")
    return await _run(service.review_source(aid, sid, mode=mode, revision=revision), timeout_seconds=40)


@router.get("/{aid}/sources/{sid}/knowledge")
async def draft(request: Request, aid: str, sid: str):
    from app.gateway.applications import glossary

    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
        warnings = await glossary.check(db, row["draft"] or {})
        progress = await learning_jobs.latest(db, row, str(request.state.user.id))
        return {**service.describe(row["draft"], row["revision"]), "glossary_warnings": warnings, "learning_progress": progress}


@router.post("/{aid}/sources/{sid}/advice")
async def suggestions(request: Request, aid: str, sid: str, body: Advice):
    from app.gateway.organization.model_meter import attribution

    with attribution(str(request.state.user.id), aid, "字段建议"):
        return await _run(service.suggest(aid, sid, body), timeout_seconds=65)


@router.post("/{aid}/sources/{sid}/inspect")
async def inspect_rules(aid: str, sid: str, body: Inspection):
    return await _run(service.inspect_rules(aid, sid, body))


@router.put("/{aid}/sources/{sid}/draft")
async def save_draft(aid: str, sid: str, body: Knowledge):
    return await _run(service.save_draft(aid, sid, body))


@router.post("/{aid}/sources/{sid}/trial")
async def trial(request: Request, aid: str, sid: str, body: Trial):
    from app.gateway.applications import runtime

    # 试问只针对已发布版本，使用当前登录人自己的授权。不得使用应用创建者的权限。
    return await _run(runtime.trial(str(request.state.user.id), aid, sid, body))


@router.put("/{aid}/sources/{sid}/knowledge")
async def publish(request: Request, aid: str, sid: str, body: Knowledge):
    return await _run(service.publish(aid, sid, body, uid=str(request.state.user.id)))


@router.post("/{aid}/sources/{sid}/learning-jobs")
async def learning_job(request: Request, aid: str, sid: str, body: learning_jobs.RequestBody):
    return await _run(learning_jobs.run(aid, sid, str(request.state.user.id), body), timeout_seconds=65)


@router.get("/{aid}/sources/{sid}/concepts")
async def versioned_terms(aid: str, sid: str):
    return await _run(lineage.history(aid, sid))


@router.post("/{aid}/sources/{sid}/recommend")
async def semantic_columns(aid: str, sid: str, body: learning_jobs.RequestBody):
    return await _run(learning_jobs.recommend(aid, sid, body))


@router.post("/{aid}/sources/{sid}/profile-benchmark")
async def profile_benchmark_source(aid: str, sid: str, body: profile_benchmark.Benchmark):
    # 仅管理端可提交。每批串行执行，沿用已批准的来源和只读预算。
    return await _run(profile_benchmark.measure(aid, sid, body), timeout_seconds=body.repeats * 12 + 4)


@router.post("/{aid}/sources/{sid}/profile")
async def profile_source(aid: str, sid: str, body: profiling.Profile):
    return await _run(profiling.run(aid, sid, body), timeout_seconds=14)
