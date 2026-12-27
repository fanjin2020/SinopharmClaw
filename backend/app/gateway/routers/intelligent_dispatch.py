"""系统管理员维护本地调度器，预览只计算匹配结果，不加载技能正文，不请求外部数据。"""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from app.enterprise.router_v3 import rollout, sandbox_replay, trainer_pipeline
from app.gateway.applications.contracts import Strict, Version
from app.gateway.data_sources import database
from app.gateway.dispatching import diagnostics, manager, runtime
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute

router = APIRouter(prefix="/api/v1/admin/dispatch", tags=["智能调度中心"], dependencies=[Depends(require_database_source_admin), Depends(_private)], route_class=SensitiveInputRoute)


class Trial(Strict):
    model_id: str = Field("", max_length=36)
    previous_questions: list[str] = Field(default_factory=list, max_length=12)
    previous_question: str = Field("", max_length=2000)
    question: str = Field(min_length=1, max_length=2000)


class Settings(Version):
    settings: manager.Policy


class Activation(Version):
    model_id: str = Field("", max_length=36)


@router.get("")
async def dashboard(request: Request):
    return await _run(manager.dashboard(await runtime.catalog(request)))


@router.get("/agent-stats")
async def agent_stats(days: int = Query(default=30, ge=1, le=90)):
    """按智能体汇总近 N 天调度命中、澄清率与平均耗时（不含提问或用户身份）。"""
    from datetime import timedelta

    import sqlalchemy as sa

    from sinopharm.persistence.governance import now
    from sinopharm.persistence.intelligence_router import traces

    async def collect():
        since = now() - timedelta(days=days)
        async with database.require_session_factory()() as db:
            rows = (await db.execute(sa.select(traces.c.agent_id, traces.c.state, traces.c.failure_type, traces.c.elapsed_ms).where(traces.c.created_at >= since).order_by(traces.c.created_at.desc()).limit(5000))).all()
        stats: dict[str, dict] = {}
        for agent_id, st, failure_type, elapsed_ms in rows:
            if not agent_id:
                continue
            item = stats.setdefault(agent_id, {"runs": 0, "clarify": 0, "failed": 0, "ms_sum": 0, "ms_count": 0})
            item["runs"] += 1
            if st in ("clarify", "ambiguous"):
                item["clarify"] += 1
            if failure_type:
                item["failed"] += 1
            if isinstance(elapsed_ms, (int, float)) and elapsed_ms >= 0:
                item["ms_sum"] += elapsed_ms
                item["ms_count"] += 1
        return {
            "days": days,
            "agents": {
                aid: {
                    "runs": v["runs"],
                    "clarify": v["clarify"],
                    "failed": v["failed"],
                    "avg_ms": round(v["ms_sum"] / v["ms_count"]) if v["ms_count"] else None,
                }
                for aid, v in stats.items()
            },
        }

    return await _run(collect())


@router.post("/preview")
async def preview(request: Request, body: Trial):
    from fastapi import HTTPException

    if any(not text.strip() or len(text) > 2000 for text in body.previous_questions) or body.previous_question and body.previous_questions:
        raise HTTPException(422, "历史问题格式不正确")
    result = await _run(runtime.plan(request, body.question, preview=True, previous_question=body.previous_question, previous_questions=body.previous_questions, model_id=body.model_id), timeout_seconds=55)
    return {
        k: getattr(result, k)
        for k in (
            "routing_tier",
            "operation",
            "group",
            "depth",
            "compose",
            "plan_json",
            "invalid_plan",
            "agent",
            "skill",
            "score",
            "period",
            "company",
            "intent",
            "state",
            "candidates",
            "version",
            "sources",
            "source_names",
            "app",
            "reasons",
            "elapsed_ms",
            "inherited",
            "tasks",
        )
    }


@router.put("/policy")
async def policy(request: Request, body: Settings):
    # 门槛限于配置人当前获授权的应用。沿用管理员鉴权、审计和策略版本锁。
    if body.settings.shadow_app_minimums:
        from fastapi import HTTPException

        visible = {a.app for a in await runtime.catalog(request)}
        if not set(body.settings.shadow_app_minimums) <= visible:
            # 失权应用保留原登记时不阻塞其他设置，禁止对该应用新增或调整门槛。
            async with database.require_session_factory()() as db:
                previous = (await manager.policy(db))[0].shadow_app_minimums
            if any(app not in visible and previous.get(app) != count for app, count in body.settings.shadow_app_minimums.items()):
                raise HTTPException(422, "仅可登记当前目录内应用的旁路门槛")

    async def apply():
        async with database.require_session_factory().begin() as db:
            from sinopharm.persistence.intelligence_router import models

            current, active, _ = await manager.policy(db)
            if current != body.settings:
                await db.execute(models.update().where(models.c.status == "shadow").values(status="candidate", shadow_at=None))
            return await manager.change_policy(db, body.settings, active, body.revision)

    return await _run(apply())


@router.post("/samples")
async def add_sample(request: Request, body: manager.Sample):
    return await _run(manager.sample(body, await runtime.catalog(request)))


@router.post("/corrections/{event_id}")
async def correction(event_id: str, request: Request, body: manager.Sample):
    return await _run(manager.sample(body, await runtime.catalog(request), event_id=event_id))


@router.get("/metrics")
async def metrics(request: Request, hours: int = Query(24, ge=1, le=720)):
    return await _run(manager.metrics(await runtime.catalog(request), hours))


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


class PairReview(Strict):
    ids: list[str] = Field(min_length=1, max_length=50)
    approve: bool


class Adapter(Strict):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


@router.post("/evolve/run")
async def evolve(request: Request):
    return await _run(sandbox_replay.evolve(await runtime.catalog(request), refresh=lambda: runtime.catalog(request)), timeout_seconds=300)


@router.get("/dpo-pairs")
async def pairs(request: Request, failure_type: str = Query("", max_length=32), offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return await _run(sandbox_replay.page(await runtime.catalog(request), failure_type, offset, limit))


@router.post("/dpo-pairs/approve")
async def review_pairs(request: Request, body: PairReview):
    return await _run(sandbox_replay.review(await runtime.catalog(request), body.ids, body.approve))


@router.post("/dpo-pairs/export")
async def export_pairs(request: Request):
    from app.gateway.organization.controls import audit

    async def export():
        agents = await runtime.catalog(request)
        async with database.require_session_factory().begin() as db:
            rows = await trainer_pipeline.dataset(db, agents)
            await audit(db, "导出本地调度训练集", "调度中心", 数量=len(rows))
            return dict(rows=rows)

    return await _run(export())


@router.post("/adapters")
async def register(request: Request, body: Adapter):
    return await _run(rollout.register(body.name, await runtime.catalog(request)), timeout_seconds=45)


@router.post("/eval-runs/{model_id}")
async def evaluate(model_id: str, request: Request):
    return await _run(rollout.evaluate(model_id, await runtime.catalog(request)), timeout_seconds=300)


@router.get("/eval-runs/{model_id}")
async def report(model_id: str):
    async with database.require_session_factory()() as db:
        row = await rollout.latest(db, model_id)
        return dict(report=row["report_json"] if row else None)


@router.post("/shadow/start")
async def start_shadow(request: Request, body: Activation):
    return await _run(rollout.start(body.model_id, await runtime.catalog(request), body.revision))


@router.post("/shadow/stop")
async def stop_shadow(body: Activation):
    return await _run(rollout.stop(body.model_id, body.revision))


@router.post("/rollback")
async def rollback(request: Request, body: Version):
    return await _run(rollout.rollback(await runtime.catalog(request), body.revision))


@router.get("/diagnostics")
async def diagnostics_view(request: Request, run_id: str = Query("", max_length=128)):
    return await _run(diagnostics.report(await runtime.catalog(request), run_id))


@router.post("/diagnostics/queue")
async def build_reviews(request: Request):
    return await _run(diagnostics.report(await runtime.catalog(request), build=True))


@router.post("/diagnostics/review/{key}")
async def close_review(request: Request, key: str):
    return await _run(diagnostics.finish(await runtime.catalog(request), str(request.state.user.id), key))


@router.post("/experiment")
async def compare_features(request: Request, body: Trial):
    return await _run(diagnostics.experiment(await runtime.catalog(request), body.question), timeout_seconds=90)


class OfflineTrial(Strict):
    question: str = Field("", max_length=2000)


@router.post("/evaluate-offline")
async def evaluate_offline(request: Request, body: OfflineTrial | None = None):
    return await _run(diagnostics.experiment(await runtime.catalog(request), probe=body.question.strip() if body else ""), timeout_seconds=360)
