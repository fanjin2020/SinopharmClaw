"""版本门禁、旁路验证与回滚。候选只引用本机权重，在线变更沿用策略版本的乐观锁。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import httpx
import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import experiences
from app.gateway.data_sources import database
from app.gateway.dispatching import manager
from app.gateway.dispatching.engine import clean
from app.gateway.organization.controls import audit, operator
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.governance import as_utc
from sinopharm.persistence.intelligence import cases
from sinopharm.persistence.intelligence_router import eval_runs, models, traces

from . import regression_gate, slm_planner, trainer_pipeline

logger = logging.getLogger(__name__)


async def model(db, key):
    row = (await db.execute(sa.select(models).where(models.c.id == key))).mappings().first()
    if not row:
        raise ValueError("模型版本不存在")
    return row


async def evidence(db, agents, cfg):
    rows = await manager.approved_samples(db, agents)
    checks = [r for r in rows if r["validation"]]
    # 留出错题从训练时就隔离，不能拿分类器背过的整句充当修复证明。
    pairs = [r for r in await trainer_pipeline.pairs(db, agents) if trainer_pipeline.held_out(r["prompt_messages"][0]["content"])]
    prior = [r for r in (await db.execute(sa.select(cases).where(cases.c.owner == operator.get()).order_by(cases.c.id))).mappings() if (r["last_result"] or {}).get("passed")]
    signature = digest(
        [
            "source-and-follow-v3",
            operator.get(),
            cfg.model_dump(),
            sorted((a.id, a.app, a.description, a.name, a.signatures, a.skills, a.joints, a.follow, a.sources, a.source_kinds, a.asset_views) for a in agents),
            [(r["id"], r["revision"]) for r in rows],
            [p["id"] for p in pairs],
            [(r["id"], r["app_id"], r["question"], r["expected"], r["tolerance"], r["last_result"]) for r in prior],
        ]
    )
    return signature, checks, pairs, prior


async def latest(db, key):
    return (await db.execute(sa.select(eval_runs).where(eval_runs.c.model_id == key).order_by(eval_runs.c.created_at.desc()).limit(1))).mappings().first()


async def evaluate(key, agents):
    async with database.require_session_factory()() as db:
        cfg, active, revision = await manager.policy(db)
        row = await model(db, key)
        if not cfg.router_v3 or not cfg.auto_skills or row["status"] != "candidate" or row["parent_id"] != active or row["engine_type"] == "sc_router_2":
            raise ValueError("请启用第三版技能调度并使用基于当前版本训练的候选")
        from app.gateway.dispatching.learning import verify

        await verify(db, row, agents)
        if row["engine_type"] == "local_slm_lora" and not cfg.local_planner:
            raise ValueError("本地适配器需要先启用本地规划")
        signature, checks, pairs, prior = await evidence(db, agents, cfg)
        base = (await model(db, active))["weights"] if active else None
        old = await latest(db, active) if active else None
        fixed = set(old["report_json"].get("candidate", {}).get("fixed", [])) if old else set()

    async def measure(weights):
        quality = []
        for case in prior:
            # 基线与候选分别实测，保留原验收记录。权限变化或服务不可用时不放行。
            try:
                result = await experiences.run_case(case["owner"], case["app_id"], case["id"], persist=False)
                ok = result["passed"]
            except (HTTPException, TimeoutError):
                ok = None
            quality.append((case, ok))
        return await regression_gate.measure(cfg, agents, weights, checks, pairs, quality, fixed)

    baseline = await measure(base)
    candidate = await measure(row["weights"])
    verdict = regression_gate.check(candidate, baseline)
    names = {"golden": "独立验证题", "dag": "跨应用验证题", "quality": "已通过的本人标准用例", "errors": "独立错题"}
    missing = [name for k, name in names.items() if not candidate["totals"][k]]
    if missing:
        verdict["failures"].append("缺少" + "、".join(missing))
    tested = {r["question"] for r in checks} | {p["prompt_messages"][0]["content"] for p in pairs}
    if any(sha256(clean(q).encode()).hexdigest() in known for known in (row["weights"].get("exact", {}), row["weights"].get("controls", {}).get("exact", {})) for q in tested):
        verdict["failures"].append("验证题已参与候选训练，请重新划分样本并训练")
    if row["engine_type"] == "local_slm_lora" and not candidate["slm_calls"]:
        verdict["failures"].append("没有触发候选适配器的验证题")
    verdict["passed_gate"] = not verdict["failures"]
    report = dict(**verdict, candidate=candidate, baseline=baseline, signature=signature)
    async with database.require_session_factory().begin() as db:
        if (await manager.policy(db))[2] != revision or (await model(db, key))["status"] != "candidate":
            raise HTTPException(409, "评估期间策略或候选状态发生变化")
        await db.execute(
            eval_runs.insert().values(
                model_id=key,
                baseline_model_id=active,
                passed_gate=verdict["passed_gate"],
                report_json=report,
                p95_latency_ms=candidate["p95_ms"],
                **{k: candidate[k] for k in ("golden_acc", "dag_f1", "cases_pass_rate", "regression_fix_rate", "auth_leak_count")},
            )
        )
        await audit(db, "调度回归评估", key, 通过=verdict["passed_gate"])
    return report


async def require_gate(db, row, agents, cfg, active):
    from app.gateway.dispatching.learning import verify

    await verify(db, row, agents)
    report = await latest(db, row["id"])
    if not cfg.router_v3 or not report or not report["passed_gate"] or not report["report_json"].get("passed_gate") or row["parent_id"] != active or report["baseline_model_id"] != active:
        raise ValueError("当前候选未通过基线回归门禁")
    signature, *_ = await evidence(db, agents, cfg)
    if signature != report["report_json"]["signature"]:
        raise ValueError("授权目录、策略或回归集已变化，请重新评估")


async def stop(key, revision):
    async with database.require_session_factory().begin() as db:
        cfg, active, current = await manager.policy(db)
        if current != revision:
            raise HTTPException(409, "策略已变化")
        row = await model(db, key)
        # 管理员主动中止后，定时器不能在下一轮再把同一版本挂回旁路。
        summary = {**row["summary"], "release_paused": True}
        updated = await db.execute(models.update().where(models.c.id == key, models.c.status == "shadow").values(status="candidate", shadow_at=None, summary=summary))
        if updated.rowcount != 1:
            raise HTTPException(409, "候选未在旁路运行")
        await audit(db, "停止调度旁路对比", key)
        return await manager.change_policy(db, cfg, active, current)


async def start(key, agents, revision):
    async with database.require_session_factory().begin() as db:
        cfg, active, current = await manager.policy(db)
        row = await model(db, key)
        if current != revision or row["status"] != "candidate":
            raise HTTPException(409, "版本或策略已变化")
        await require_gate(db, row, agents, cfg, active)
        await db.execute(models.update().where(models.c.status == "shadow").values(status="candidate", shadow_at=None))
        await db.execute(models.update().where(models.c.id == key).values(status="shadow", shadow_at=datetime.now(UTC)))
        await audit(db, "开始调度旁路对比", key, 比例=20)
        return await manager.change_policy(db, cfg, active, current)


def comparison_stats(items, cfg):
    counts = dict(count=0, changed=0, invalid=0, valid=0, completed=0, skipped=0, pending=0, timeout=0, failed=0)
    for item in items:
        counts["count"] += 1
        item = item if isinstance(item, dict) else {}
        status = item.get("status")
        if status in ("skipped", "pending", "timeout", "failed"):
            counts[status] += 1
            continue
        # 旧版仅有 invalid=True 的占位记录无法证明模型已经执行。
        if status != "complete" and not (status is None and "plan" in item):
            counts["failed"] += 1
            continue
        counts["completed"] += 1
        counts["changed"] += int(item.get("changed") is True)
        counts["valid" if item.get("invalid") is False else "invalid"] += 1
    coverage = counts["completed"] / max(1, counts["count"])
    # 差异并不必然代表错误。差异过多需先人工复核，再启动新一轮旁路。
    change_rate = counts["changed"] / max(1, counts["completed"])
    return dict(**counts, coverage=coverage, change_rate=change_rate, ready=change_rate <= 0.20 and not counts["invalid"] and counts["valid"] >= cfg.shadow_min_samples and coverage >= cfg.shadow_min_coverage)


async def stats(db, row, cfg=None):
    if cfg is None:
        cfg = (await manager.policy(db))[0]
    if not row["shadow_at"]:
        return comparison_stats([], cfg)
    query = sa.select(traces.c.shadow_plan_json).where(traces.c.shadow_version == row["id"], traces.c.version == row["parent_id"], traces.c.created_at >= row["shadow_at"])
    return comparison_stats(await db.scalars(query), cfg)


async def promote(db, row, agents, cfg, active):
    if row["status"] != "shadow" or not row["shadow_at"] or as_utc(row["shadow_at"]) > datetime.now(UTC) - timedelta(hours=24):
        raise ValueError("候选必须通过门禁并完成至少 24 小时旁路对比")
    await require_gate(db, row, agents, cfg, active)
    summary = await stats(db, row, cfg)
    if not summary["ready"]:
        raise ValueError("旁路有效样本或覆盖率不足，存在无效计划或差异率超过 20%。请检查对比任务，必要时重新开始旁路。")
    await audit(db, "确认调度候选上线", row["id"], 对比=summary)


async def rollback(agents, revision, *, automatic=None):
    async with database.require_session_factory().begin() as db:
        cfg, active, current = await manager.policy(db)
        if not active or current != revision or automatic and not cfg.auto_rollback:
            raise HTTPException(409, "当前没有可回滚版本或策略已变化")
        row = await model(db, active)
        key = row["parent_id"]
        if key:
            parent = await model(db, key)
            if parent["status"] != "superseded" or any(not manager.eligible(agents, k, s, a) for a, k, s in parent["summary"]["targets"]):
                raise ValueError("上一代的授权目标已失效")
            await db.execute(models.update().where(models.c.id == key).values(status="active"))
        await db.execute(models.update().where(models.c.id == active).values(status="rolled_back"))
        await db.execute(models.update().where(models.c.status == "shadow").values(status="candidate", shadow_at=None))
        await audit(db, "自动回滚调度模型" if automatic else "回滚调度模型", active, 恢复版本=key or "内置", 触发条件=automatic)
        changed = await manager.change_policy(db, cfg, key, current)
    if row["engine_type"] == "local_slm_lora" and row["weights"].get("adapter"):
        await release_rolled_back(key=active, alias=row["weights"]["adapter"])
    return changed


async def release_rolled_back(key, alias):
    """仅回收已回滚的候选。保留正式版本及可用于回滚的上一代。"""
    try:
        await slm_planner.unload_adapter(alias)
        async with database.require_session_factory().begin() as db:
            row = await model(db, key)
            await db.execute(models.update().where(models.c.id == key, models.c.status == "rolled_back").values(summary={**row["summary"], "adapter_released": True}))
    except (httpx.HTTPError, ValueError, sa.exc.SQLAlchemyError):
        logger.warning("本地调度适配器回收待重试，版本=%s", key)


async def recover_adapters():
    """加载中的孤儿版本和回滚后未释放的版本均有持久化记录。"""
    async with database.require_session_factory().begin() as db:
        await db.execute(
            models.update()
            .where(
                models.c.status == "loading",
                models.c.engine_type == "local_slm_lora",
                models.c.created_at < datetime.now(UTC) - timedelta(minutes=10),
            )
            .values(status="rolled_back")
        )
        rows = (
            (
                await db.execute(
                    sa.select(models.c.id, models.c.weights)
                    .where(
                        models.c.engine_type == "local_slm_lora",
                        models.c.status == "rolled_back",
                        models.c.summary["adapter_released"].as_boolean().is_not(True),
                    )
                    .order_by(models.c.created_at)
                    .limit(10)
                )
            )
            .mappings()
            .all()
        )
    for row in rows:
        if alias := row["weights"].get("adapter"):
            await release_rolled_back(row["id"], alias)


async def discard_unregistered(key, alias):
    """仅清理未提交为候选的版本，保留已通过事务的候选。"""
    try:
        async with database.require_session_factory().begin() as db:
            changed = await db.execute(models.update().where(models.c.id == key, models.c.status == "loading").values(status="rolled_back"))
        if changed.rowcount == 1:
            await release_rolled_back(key, alias)
    except sa.exc.SQLAlchemyError:
        logger.warning("本地候选回收待核对，版本=%s", key)


async def register(name, agents):
    """加载独立候选别名，不修改正式请求使用的别名。"""
    async with database.require_session_factory()() as db:
        cfg, active, revision = await manager.policy(db)
        if not cfg.router_v3 or not cfg.local_planner or not agents:
            raise ValueError("请先开启第三版本地规划并绑定智能体")
        if active:
            parent = await model(db, active)
            weights, summary = dict(parent["weights"]), dict(parent["summary"])
        else:
            weights = manager.engine.fit([])
            summary = dict(size=0, targets=[], validation=manager.evaluate([], agents, None, cfg))
    key = str(uuid4())
    alias = "sc-" + key
    summary.pop("adapter_released", None)
    summary["algorithm"] = "SC-Router 3 · LoRA"
    weights["adapter"] = alias
    async with database.require_session_factory().begin() as db:
        if (await manager.policy(db))[2] != revision:
            raise HTTPException(409, "策略已发生变化")
        await db.execute(
            models.insert().values(id=key, status="loading", engine_type="local_slm_lora", base_model=slm_planner.base_name(), artifact_uri=name, parent_id=active, weights=weights, summary=summary, fingerprint=digest([active, name, alias]))
        )
    try:
        async with asyncio.timeout(40):
            await slm_planner.load_adapter(alias, name)
        async with database.require_session_factory().begin() as db:
            if (await manager.policy(db))[2] != revision:
                raise HTTPException(409, "策略已发生变化")
            changed = await db.execute(models.update().where(models.c.id == key, models.c.status == "loading").values(status="candidate"))
            if changed.rowcount != 1:
                raise HTTPException(409, "候选状态已变化")
            await audit(db, "注册本地调度适配器", key)
    except (Exception, asyncio.CancelledError) as exc:
        await asyncio.shield(discard_unregistered(key, alias))
        if isinstance(exc, (httpx.HTTPError, TimeoutError)):
            raise ValueError("本机推理服务未加载候选适配器") from None
        raise
    return dict(id=key)
