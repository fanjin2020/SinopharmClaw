"""只在管理员显式选择时创建投影候选。审批、回归、旁路和切换有独立的事务边界。"""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import sqlalchemy as sa

from app.enterprise.router_v3 import experimental, ranker, rollout, trainer_pipeline
from app.gateway.data_sources import database
from app.gateway.organization.controls import operator
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.governance import as_utc, now
from sinopharm.persistence.intelligence_router import behaviors, choice_cards, choice_limits, models, options, traces

from . import manager


async def grouped(db, rows):
    """关联有来源事件的审批记录，只传递会话摘要。手填样本继续按问法模板去重。"""
    result = [dict(row) for row in rows]
    events = {r["origin_event"]: r for r in result if r.get("origin_event")}
    keys = list(events)
    for start in range(0, len(keys), 400):
        stmt = sa.select(traces.c.id, traces.c.user_id, traces.c.thread_id).where(traces.c.id.in_(keys[start : start + 400]))
        for key, user, thread in await db.execute(stmt):
            if user and thread:
                events[key]["_thread"] = digest([user, thread])
    return result


def identities(rows):
    return sorted(digest([r["id"], r["revision"], r.get("_thread")]) for r in rows if not r["validation"] and r["intent"] == "route" and r["skill"])


def snapshot(rows, pairs, agents):
    return digest(
        [
            sorted((r["id"], r["revision"], r["validation"], r.get("_thread")) for r in rows),
            sorted((x["id"], x["sample_revision"]) for x in pairs),
            sorted((a.app, a.id, a.name, a.signatures, a.skills, a.asset_views, a.sources, a.source_kinds, a.follow, a.joints, a.description) for a in agents),
        ]
    )


async def current_snapshot(db, agents):
    current = await grouped(db, await manager.approved_samples(db, agents))
    return snapshot(current, await trainer_pipeline.pairs(db, agents), agents)


def curated(rows, agents, held):
    """在字符分类、提示词与投影拟合前统一留出同会话、同模板和冲突项。"""
    keys = {a.id + "/" + k for a in agents for k in a.skills}

    def target(row):
        return row["intent"] == "route" and bool(row["skill"])

    training = [dict(r, validation=r["validation"] or r["id"] in held) for r in rows if target(r)]
    groups, _ = experimental.partitions(training, keys)
    valid = {(q, k) for group in groups[:3] for q, k in group}
    return [r for r in rows if r["id"] not in held and (r["validation"] or not target(r) or (r["question"].strip(), r["agent_id"] + "/" + r["skill"]) in valid)]


async def incremental(db, rows, pairs):
    """增量用于决定是否建新候选。训练重放仍获准的旧类，避免只记住新问题。"""
    previous = await db.scalar(sa.select(models.c.weights).where(models.c.engine_type == "sc_router_bge").order_by(models.c.created_at.desc()).limit(1))
    known = set((previous or {}).get("reviewed", []))
    approved = {p["sample_id"] for p in pairs if not p["used_in_model_id"] and p["review"] == "approved" and trainer_pipeline.confusion([p])}
    used = [r for r in rows if not r["validation"] and r["intent"] == "route" and r["skill"]]
    return len(set(identities(used)) - known), {r["id"] for r in used} & approved


async def verify(db, row, agents):
    if row["engine_type"] != "sc_router_bge":
        return
    weights = row["weights"]
    if not weights.get("gated") or weights["gated"]["encoder"] != await asyncio.to_thread(ranker.encoder_stamp):
        raise ValueError("候选编码器不可用或版本已变化，请重新训练。")
    if weights.get("snapshot") != await current_snapshot(db, agents):
        raise ValueError("训练样本、目录或审批已变化，请重新训练。")


async def release():
    """一次只推进一个阶段。配置人失权、未完成回归或无真实对比时均不能上线。"""
    from app.gateway.dispatching.runtime import catalog
    from sinopharm.persistence.user.model import UserRow

    async with database.require_session_factory()() as db:
        cfg, active, revision = await manager.policy(db)
        if not all((cfg.enabled, cfg.router_v3, cfg.auto_skills, cfg.scheduled, cfg.train_gated, cfg.auto_evaluate, cfg.auto_release, cfg.auto_rollback)):
            return False
        uid = await db.scalar(sa.select(options.c.schedule_user).where(options.c.id == 1))
        user = await db.get(UserRow, uid) if uid else None
        if not user or user.disabled or user.system_role != "admin":
            return False
        actor = SimpleNamespace(id=uid, system_role=user.system_role, oauth_provider=user.oauth_provider, oauth_id=user.oauth_id)
        shadow = (await db.execute(sa.select(models).where(models.c.status == "shadow"))).mappings().first()
        row = shadow or (await db.execute(sa.select(models).where(models.c.status == "candidate", models.c.parent_id == active, models.c.engine_type == "sc_router_bge").order_by(models.c.created_at.desc()).limit(1))).mappings().first()
        if not row or row["engine_type"] != "sc_router_bge" or row["parent_id"] != active or not row["summary"].get("automatic") or row["summary"].get("release_paused"):
            return False
        last = await rollout.latest(db, row["id"])
        if not last or not last["passed_gate"]:
            return False
        if shadow:
            if not row["shadow_at"] or as_utc(row["shadow_at"]) > now() - timedelta(hours=24):
                return False
            stats = await rollout.stats(db, row, cfg)
            if not stats["ready"]:
                return False
    token = operator.set(uid)
    try:
        agents = await catalog(SimpleNamespace(state=SimpleNamespace(user=actor)))
        if not shadow:
            await rollout.start(row["id"], agents, revision)
            return "shadow"
        await manager.activate(row["id"], agents, revision)
        return "active"
    finally:
        operator.reset(token)


async def clean_expired():
    async with database.require_session_factory().begin() as db:
        await expire_cards(db)
        await db.execute(behaviors.delete().where(behaviors.c.created_at < now() - timedelta(days=30)))
    await rollout.recover_adapters()


async def expire_cards(db):
    """关采集时清除过期卡片。开采集时只保留不含用户和内容的确认状态。"""
    when = now()
    expired = choice_cards.c.expires_at <= when
    await db.execute(choice_cards.delete().where(sa.or_(sa.and_(expired, choice_cards.c.outcome == ""), choice_cards.c.created_at < when - timedelta(days=30))))
    await db.execute(choice_cards.update().where(expired, choice_cards.c.outcome == "issued").values(binding="", members=[], actor_key=None, outcome="expired"))
    await db.execute(choice_limits.delete().where(choice_limits.c.window_start < int(when.timestamp()) // 60 - 10))
