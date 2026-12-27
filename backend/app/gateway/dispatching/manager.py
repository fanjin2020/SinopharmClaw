"""调度中心。标注、审核、离线训练、启用独立进行。自动流程最多启动旁路，切换生产版本须管理员确认。"""

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.dispatching import engine, network
from app.gateway.organization.controls import audit, operator
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.intelligence_router import models, options, samples, traces


class Policy(Strict):
    enabled: bool = True
    auto_agents: bool = True
    auto_skills: bool = True
    threshold: float = Field(0.44, ge=0.2, le=0.98)
    margin: float = Field(0.07, ge=0.01, le=0.35)
    inherit: bool = True
    scheduled: bool = False
    router_v3: bool = False
    local_planner: bool = False
    learn_routes: bool = False
    auto_compose: bool = False
    auto_evaluate: bool = False
    auto_rollback: bool = False
    collect_signals: bool = False
    chat_choices: bool = True
    train_gated: bool = False
    auto_release: bool = False
    shadow_min_samples: int = Field(20, ge=1, le=1000000)
    # 仅登记业务负责人确认的应用，缺失视为尚未确认，不能以全局值代填。
    shadow_app_minimums: dict[Annotated[str, Field(min_length=1, max_length=36)], Annotated[int, Field(strict=True, ge=1, le=1000000)]] = Field(default_factory=dict, max_length=10000)
    shadow_min_coverage: float = Field(0.95, ge=0.01, le=1)
    history_limit: int = Field(12, ge=0, le=500)
    history_hours: int = Field(6, ge=1, le=168)


class Sample(Strict):
    question: str = Field(min_length=2, max_length=300)
    intent: Literal["route", "correction", "cancel", "clarify", "general"] = "route"
    agent_id: str = Field("", max_length=64)
    skill: str = Field("", max_length=256)
    validation: bool = False
    revision: int = Field(0, ge=0)


class SampleBatch(Strict):
    rows: list[Sample] = Field(min_length=1, max_length=1000)


class ReviewItem(Strict):
    id: str = Field(min_length=1, max_length=36)
    revision: int = Field(ge=1)


class ReviewBatch(Strict):
    rows: list[ReviewItem] = Field(min_length=1, max_length=20)


async def policy(db):
    item = (await db.execute(sa.select(options).where(options.c.id == 1))).mappings().first()
    return (Policy.model_validate(item["settings"]), item["active"], item["revision"]) if item else (Policy(), "", 0)


async def change_policy(db, settings, active, revision):
    if settings.train_gated and not (settings.router_v3 and settings.auto_skills):
        raise ValueError("训练 BGE 候选需同时启用第三版和自动技能。")
    if settings.auto_release and not all((settings.enabled, settings.router_v3, settings.auto_skills, settings.scheduled, settings.train_gated, settings.auto_evaluate, settings.auto_rollback)):
        raise ValueError("自动启动旁路需同时启用调度、第三版、自动技能、门控投影、定时训练、自动回归及回滚。")
    values = dict(settings=settings.model_dump(), active=active, revision=revision + 1, schedule_user=operator.get() if settings.scheduled or settings.auto_rollback else "")
    if revision:
        update = options.update().where(options.c.id == 1, options.c.revision == revision)
        if (await db.execute(update.values(**values))).rowcount != 1:
            raise HTTPException(409, "调度策略已更新，请刷新")
    else:
        await db.execute(options.insert().values(id=1, **values))
    await audit(db, "调整智能调度", active or "目录", 版本=revision + 1, 策略=settings.model_dump())
    return {"revision": revision + 1}


def eligible(agents, key, skill, aid=None):
    return next((a for a in agents if a.id == key and (aid is None or a.app == aid) and (not skill or skill in a.skills)), None)


CONTROL_STATES = {"cancel": "cancelled", "clarify": "clarify", "general": "general"}


def checked(row, agents):
    if row.get("intent") in CONTROL_STATES:
        return not (row["agent_id"] or row["skill"] or row["app_id"])
    return eligible(agents, row["agent_id"], row["skill"], row["app_id"]) is not None


def validate_question(q):
    if not engine.features(q):
        raise ValueError("请填写包含明确业务用语的完整问题")
    if re.search(r"@|://|(?:密码|密钥|身份证|手机号|银行卡|工号|员工编码|人员编码|姓名[为是：:]|住址|电话|令牌|password|secret|token|api[_ -]?key|Bearer\s|sk-)|(?:\d[\s-]*){7,}|[a-z]+[-_]?\d{4,}|\d[\d,.]*\s*(?:元|万元|人民币)", q, re.I):
        raise ValueError("训练样本请使用脱敏的业务问法，不能含个人标识或凭据")


def values_for(body, agents):
    validate_question(body.question)
    from sinopharm.tools.dispatch_intent import classify

    if body.intent in CONTROL_STATES:
        if body.agent_id or body.skill:
            raise ValueError("控制意图不能绑定业务目标")
        target = None
    else:
        if classify(body.question).kind in {"cancel", "general"}:
            raise ValueError("明确禁止取数的问法不能标为业务查询")
        target = eligible(agents, body.agent_id, body.skill)
    if not target and body.intent not in CONTROL_STATES:
        raise ValueError("目标智能体或技能未绑定、停用或当前不可用")
    return dict(
        question=body.question,
        agent_id=body.agent_id,
        skill=body.skill,
        app_id=target.app if target else "",
        intent=body.intent,
        fingerprint=hashlib.sha256(engine.clean(body.question).encode()).hexdigest(),
        approved=False,
        validation=body.validation,
    )


def feedback_blocked(detail):
    return bool(detail and not detail.get("confirmed") and (detail.get("conflict") or detail.get("owners")))


async def blocked_events(db, rows):
    """样本送审后如收到新的反向反馈，单条、批量审核和训练均须重新判断。"""
    keys = [row["origin_event"] for row in rows if row.get("origin_event")]
    blocked = set()
    for start in range(0, len(keys), 400):
        query = sa.select(traces.c.id, traces.c.reward_detail).where(traces.c.id.in_(keys[start : start + 400]))
        blocked.update(key for key, detail in await db.execute(query) if feedback_blocked(detail))
    return blocked


async def sample(body, agents, key=None, *, event_id=None):
    values = values_for(body, agents)
    async with database.require_session_factory().begin() as db:
        if event_id:
            # 纠错关联只使用事件编号和当时的调度目标，不读取聊天内容。
            event = (await db.execute(sa.select(traces.c.reward_detail).where(traces.c.id == event_id, traces.c.agent_id.in_(["", *(a.id for a in agents)])).with_for_update())).first()
            if not event or await db.scalar(sa.select(samples.c.id).where(samples.c.origin_event == event_id)):
                raise HTTPException(409, "调度记录已纠正或当前不可见")
            detail = event.reward_detail or {}
            if feedback_blocked(detail):
                raise HTTPException(409, "反馈须先在应用质量管理中复核，只有确认错派才可关联调度纠正")
            values["origin_event"] = event_id
        if key:
            stmt = samples.update().where(samples.c.id == key, samples.c.revision == body.revision)
            if (await db.execute(stmt.values(**values, revision=body.revision + 1))).rowcount != 1:
                raise HTTPException(409, "样本已变化，请刷新")
        else:
            key = str(uuid4())
            await db.execute(samples.insert().values(id=key, **values))
        await audit(db, "保存待审调度样本", key, 智能体=body.agent_id, 技能=body.skill)
    return dict(id=key)


async def import_samples(body, agents):
    """整批校验通过才写入。相同问法不能跨训练集和验证集，或被静默改标。"""
    pending = {}

    def check(old, new):
        if any(old[k] != new[k] for k in ("app_id", "agent_id", "skill", "validation", "intent")):
            raise ValueError("同一问法的目标或用途冲突，请在样本列表中核对")

    for sample in body.rows:
        item = values_for(sample, agents)
        fp = item["fingerprint"]
        if fp in pending:
            check(pending[fp], item)
        pending[fp] = item
    async with database.require_session_factory().begin() as db:
        for old in (await db.execute(sa.select(samples).where(samples.c.fingerprint.in_(list(pending))))).mappings():
            check(old, pending.pop(old["fingerprint"]))
        if pending:
            if (await db.scalar(sa.select(sa.func.count()).select_from(samples))) + len(pending) > 10000:
                raise ValueError("样本总量超过一万条，请先清理重复或过期样本")
            await db.execute(samples.insert(), list(pending.values()))
        await audit(db, "批量导入待审调度样本", "调度中心", 数量=len(pending))
    return dict(count=len(pending), skipped=len(body.rows) - len(pending))


async def approve_batch(body, agents):
    # 页面只提交本页可见的待审版本。并发修改或授权变化使整批回滚。
    match = sa.or_(*[sa.and_(samples.c.id == r.id, samples.c.revision == r.revision) for r in body.rows])
    clause = sa.and_(match, samples.c.approved.is_(False))
    async with database.require_session_factory().begin() as db:
        rows = (await db.execute(sa.select(samples).where(clause))).mappings().all()
        if len(rows) != len(body.rows) or any(not checked(row, agents) for row in rows) or await blocked_events(db, rows):
            raise HTTPException(409, "样本或授权已发生变化，请刷新后重新核对")
        changed = await db.execute(samples.update().where(clause).values(approved=True, revision=samples.c.revision + 1))
        if changed.rowcount != len(rows):
            raise HTTPException(409, "样本已发生变化，请重新核对")
        await audit(db, "批量审核调度样本", "调度中心", 样本=[r.id for r in body.rows])
    return dict(count=len(rows))


async def review(key, accept, agents, revision=None):
    async with database.require_session_factory().begin() as db:
        row = (await db.execute(sa.select(samples).where(samples.c.id == key))).mappings().first()
        if not row or revision is not None and revision != row["revision"]:
            raise HTTPException(409, "样本已发生变化")
        if accept and await blocked_events(db, [row]):
            raise HTTPException(409, "原事件有未确认错派的负反馈，请先复核")
        if accept and not checked(row, agents):
            raise ValueError("目标已失效，请先更新样本")
        where = (samples.c.id == key) & (samples.c.revision == row["revision"])
        stmt = samples.update().where(where).values(approved=True, revision=row["revision"] + 1) if accept else samples.delete().where(where)
        if (await db.execute(stmt)).rowcount != 1:
            raise HTTPException(409, "样本已发生变化")
        await audit(db, "审核调度样本" if accept else "删除调度样本", key)
    return {"ok": True}


async def generate(agents):
    """仅使用管理员可见的能力名称和检索词构造候选，不读取历史问题和技能正文。"""
    choices = {}
    for a in agents:
        for name in ["", *a.skills]:
            title = (engine.hints(name).split() or [name])[0] if name else a.name
            prompts = [f"请用{a.name}处理{title}相关问题", f"帮我分析{title}情况"]
            if not name:
                # 目录词可能同时对应多个智能体，冲突的草案统一丢弃，避免随机指定归属。
                tags = dict.fromkeys([*a.joints, *(tag for group in a.sources.values() for tag in group[:12])])
                prompts.extend(f"按月查看{tag}变化" for tag in list(tags)[:24])
            for q in prompts:
                if len(q) > 300:
                    continue
                try:
                    row = values_for(Sample(question=q, agent_id=a.id, skill=name), agents)
                except ValueError:
                    continue
                fp = row["fingerprint"]
                choices[fp] = None if fp in choices else row
    async with database.require_session_factory().begin() as db:
        existing = set(await db.scalars(sa.select(samples.c.fingerprint)))
        rows = [v for k, v in choices.items() if v and k not in existing][:500]
        if rows:
            await db.execute(samples.insert(), rows)
        await audit(db, "生成待审样本", "调度中心", 数量=len(rows))
    return dict(count=len(rows))


def evaluate(rows, agents, model, cfg):
    # 验证问题单独标记，既不参与词频统计，也不用于拟合分类器。
    checks = [e for e in rows if e["validation"]]
    correct = agent_hits = abstain = controls = control_errors = 0
    errors = Counter()
    for row in checks:
        result = engine.route(row["question"], agents, model=model, threshold=cfg.threshold, margin=cfg.margin)
        if (model or {}).get("gated") and cfg.auto_skills and not any(k in row["question"] for a in agents for k in a.joints):
            from app.enterprise.router_v3 import ranker

            result = ranker.refine(result, agents, row["question"], model["gated"], cfg)
        state = CONTROL_STATES.get(row.get("intent"))
        if state:
            controls += 1
            control_errors += int(result.state != state or bool(result.agent or result.tasks))
            continue
        agent_hits += result.agent == row["agent_id"]
        if result.state in {"agent", "skill"} and (result.agent, result.skill) == (row["agent_id"], row["skill"]):
            correct += 1
        else:
            abstain += result.state not in {"agent", "skill"}
            errors[(row["agent_id"], row["skill"], result.agent, result.skill)] += 1
    return dict(total=len(checks) - controls, controls=controls, control_errors=control_errors, correct=correct, agent_hits=agent_hits, abstain=abstain, confusion=[[*key, n] for key, n in errors.most_common(15)])


async def approved_samples(db, agents):
    """训练、快照和发布验证使用相同的顺序及容量边界。"""
    rows = (await db.execute(sa.select(samples).where(samples.c.approved.is_(True)).order_by(samples.c.id).limit(10001))).mappings().all()
    if len(rows) > 10000:
        raise ValueError("已审核样本超过一万条，请整理后重新训练和验证")
    blocked = await blocked_events(db, rows)
    return [row for row in rows if checked(row, agents) and row["origin_event"] not in blocked]


def build(rows, agents, cfg, hard_negatives=None):
    train = [e for e in rows if not e["validation"]]
    if not train:
        raise ValueError("请先审核至少一条训练样本")
    if len(rows) > 10000:
        raise ValueError("单次最多一万条样本，请精简重复问法")
    routes = [r for r in train if r.get("intent") not in CONTROL_STATES]
    controls = [dict(question=r["question"], agent_id=CONTROL_STATES[r["intent"]]) for r in train if r.get("intent") in CONTROL_STATES]
    model = engine.train(routes, hard_negatives)
    if controls:
        model["controls"] = engine.fit(controls)
    if cfg.router_v3:
        from app.enterprise.router_v3 import calibrator

        model.update(semantic=True, calibration=calibrator.fit(routes, agents, cfg))
        if cfg.train_gated:
            from app.enterprise.router_v3 import ranker

            model["gated"], details = ranker.freeze(agents, rows)
    legacy = {**model, "schema": 1, "network": {}, "gated": None}
    model_bytes = len(json.dumps(model, ensure_ascii=False, separators=(",", ":")).encode())
    if model_bytes > 100 * 1024 * 1024:
        raise ValueError("模型超过 100 MiB，请精简样本或减少重复业务类别")
    bindings = sorted({(e["app_id"], e["agent_id"], e["skill"]) for e in routes})
    # 去掉日期或语气词后，有些验证题仍会退化为训练集中的相同向量，单独提示管理员。
    signatures = {frozenset(engine.features(r["question"])) for r in train}
    same = sum(frozenset(engine.features(r["question"])) in signatures for r in rows if r["validation"])
    brief = dict(
        same_features=same,
        algorithm="SC-Router 2.5" if cfg.router_v3 else network.ALGORITHM,
        model_bytes=model_bytes,
        epochs=model["network"].get("epochs", 0),
        classes=len(model["classes"]),
        size=len(train),
        controls=len(controls),
        targets=bindings,
        centroid=evaluate(rows, agents, legacy, cfg),
        validation=evaluate(rows, agents, model, cfg),
        baseline=evaluate(rows, agents, None, cfg),
    )
    if "gated" in model:
        brief.update(algorithm="SC-Router BGE", projection=details)
    return model, brief


async def train(agents, *, automatic=False):
    from app.enterprise.router_v3 import ranker

    from . import learning

    gated = False
    update_count = 0
    used = set()
    async with database.require_session_factory()() as db:
        cfg, active, revision = await policy(db)
        gated = cfg.router_v3 and cfg.train_gated
        hard = {}
        if cfg.router_v3:
            from app.enterprise.router_v3 import trainer_pipeline

            pairs = await trainer_pipeline.pairs(db, agents)
            hard = trainer_pipeline.confusion(pairs)
        rows = await approved_samples(db, agents)
        if gated:
            rows = await learning.grouped(db, rows)
            stamp = learning.snapshot(rows, pairs, agents)
    if cfg.router_v3:
        # 错题只在审核通过后按问法分组留出。普通样本仍可用于冷启动。
        held = {r["sample_id"] for r in pairs if trainer_pipeline.held_out(r["prompt_messages"][0]["content"])}
        for row in rows:
            validate_question(row["question"])
        if gated:
            rows = learning.curated(rows, agents, held)
            eligible_ids = {r["id"] for r in rows if not r["validation"]}
            hard = trainer_pipeline.confusion([p for p in pairs if p["sample_id"] in eligible_ids])
        else:
            rows = [r for r in rows if r["id"] not in held]
    if automatic and not (cfg.scheduled and rows and any(not r["validation"] for r in rows)):
        return
    if gated:
        async with database.require_session_factory()() as db:
            update_count, used = await learning.incremental(db, rows, pairs)
            if automatic and (max(update_count, len(used)) < 10 or await db.scalar(sa.select(models.c.id).where(models.c.status == "shadow"))):
                return
        encoder = await asyncio.to_thread(ranker.encoder_stamp)
    directory = sorted((a.id, a.app, a.name, a.description, sorted(a.skills.items()), a.sources, a.joints, a.follow, a.source_kinds, a.signatures, a.asset_views) for a in agents)
    fingerprint = digest(
        ["dispatch-review-1", network.ALGORITHM, cfg.router_v3, hard, sorted(held) if cfg.router_v3 else [], [(r["id"], r["revision"]) for r in rows], cfg.threshold, cfg.margin, directory, engine.EXAMPLES, engine.SKILL_HINTS]
    )
    if gated:
        fingerprint = digest([fingerprint, ranker.VERSION, stamp, encoder])
    async with database.require_session_factory()() as db:
        # 每一代派生指纹都需复核状态，回滚多少次都不能复活旧的门禁结论。
        while True:
            existing = (await db.execute(sa.select(models.c.id, models.c.parent_id, models.c.status).where(models.c.fingerprint == fingerprint))).first()
            if not existing:
                break
            if (existing.id == active and existing.status == "active") or (existing.parent_id == active and existing.status in {"candidate", "shadow"}):
                return {"id": existing.id, "reused": True}
            fingerprint = digest([fingerprint, active, existing.id])
    weights, brief = await asyncio.to_thread(build, rows, agents, cfg, hard)
    key = str(uuid4())
    async with database.require_session_factory().begin() as db:
        if gated:
            from sinopharm.persistence.intelligence_router import dpo_pairs

            if (await policy(db))[2] != revision or weights["gated"]["encoder"] != encoder or await learning.current_snapshot(db, agents) != stamp:
                raise HTTPException(409, "训练期间策略、样本或编码器发生变化，未保存候选。")
            weights.update(snapshot=stamp, reviewed=learning.identities(rows))
            brief.update(automatic=automatic, increment=update_count, pair_count=len(used))
            # 仅本次实际重放过且审批仍有效的错派对可标为已使用。
            used_ids = [pair["id"] for pair in pairs if pair["sample_id"] in used and trainer_pipeline.confusion([pair])]
            if used_ids:
                await db.execute(dpo_pairs.update().where(dpo_pairs.c.id.in_(used_ids), dpo_pairs.c.approved, dpo_pairs.c.used_in_model_id == "").values(used_in_model_id=key))
        engine_type = "sc_router_bge" if gated else "sc_router_2_5" if cfg.router_v3 else "sc_router_2"
        try:
            await db.execute(models.insert().values(id=key, parent_id=active, engine_type=engine_type, weights=weights, summary=brief, fingerprint=fingerprint))
        except sa.exc.IntegrityError as exc:
            # 并发训练由唯一索引裁决，抛出异常让本事务连同错题占用一起回滚。
            raise HTTPException(409, "训练记录冲突，请刷新后重试。") from exc
        await audit(db, "训练调度模型", key, 数量=brief["size"], 定时=automatic)
    return dict(id=key, summary=brief)


async def activate(key, agents, revision=None):
    async with database.require_session_factory().begin() as db:
        from app.enterprise.router_v3 import rollout

        cfg, active, current = await policy(db)
        if revision is not None and revision != current:
            raise HTTPException(409, "策略已发生变化")
        if key == active:
            return {"revision": current}
        if key:
            row = await rollout.model(db, key)
            if any(not eligible(agents, k, s, a) for a, k, s in row["summary"]["targets"]):
                raise ValueError("此版本的目标已发生变化，请重新训练")
            if cfg.router_v3 or row["engine_type"] != "sc_router_2":
                await rollout.promote(db, row, agents, cfg, active)
        await db.execute(models.update().where(models.c.id == active).values(status="superseded"))
        await db.execute(models.update().where(models.c.status == "shadow").values(status="candidate", shadow_at=None))
        if key:
            summary = {**row["summary"], "activated_at": datetime.now(UTC).isoformat()}
            await db.execute(models.update().where(models.c.id == key).values(status="active", summary=summary))
        return await change_policy(db, cfg, key, current)


async def dashboard(agents):
    async with database.require_session_factory()() as db:
        cfg, active, revision = await policy(db)
        versions = (await db.execute(sa.select(models.c.id, models.c.created_at, models.c.summary, models.c.engine_type, models.c.status, models.c.parent_id, models.c.shadow_at).order_by(models.c.created_at.desc()))).mappings().all()
        from app.enterprise.router_v3 import rollout

        versions = [dict(r) for r in versions]
        for row in versions:
            if row["status"] == "shadow":
                row["comparison"] = await rollout.stats(db, row, cfg)
                row["window_complete"] = bool(row["shadow_at"] and row["shadow_at"].replace(tzinfo=UTC) <= datetime.now(UTC) - timedelta(hours=24))
                if row["shadow_at"]:
                    row["shadow_at"] = row["shadow_at"].replace(tzinfo=UTC)
        items = (await db.execute(sa.select(samples).order_by(samples.c.created_at.desc()).limit(10001))).mappings()
        examples = [{k: v for k, v in r.items() if k not in {"fingerprint", "origin_event"}} for r in items if r["intent"] in CONTROL_STATES or any(a.id == r["agent_id"] for a in agents)]
        recent = (
            (
                await db.execute(
                    sa.select(
                        traces.c.id,
                        traces.c.elapsed_ms,
                        traces.c.inherited,
                        sa.exists().where(samples.c.origin_event == traces.c.id).label("corrected"),
                        traces.c.created_at,
                        traces.c.state,
                        traces.c.score,
                        traces.c.agent_id,
                        traces.c.skill,
                        traces.c.version,
                        traces.c.routing_tier,
                        traces.c.reward_score,
                        traces.c.failure_type,
                        traces.c.l0_retries,
                    )
                    .where(traces.c.agent_id.in_(["", *(a.id for a in agents)]))
                    .order_by(traces.c.created_at.desc())
                    .limit(100)
                )
            )
            .mappings()
            .all()
        )
        from .behavior import summary

        signals = await summary(db, agents) if cfg.collect_signals else {}
        reviews = signals.pop("review", {})
        details = signals.pop("details", {})
        recent = [dict(item, signal=reviews.get(item["id"], ""), feedback=details.get(item["id"])) for item in recent]
    return dict(
        behavior=signals,
        agents=[dict(id=a.id, app=a.app, name=a.name, description=a.description, skills=a.skills) for a in agents],
        settings=cfg.model_dump(),
        active=active,
        revision=revision,
        versions=versions,
        samples=examples,
        events=recent,
    )


async def scheduled_training():
    """定时任务按配置人的当前身份重建目录。账号停用、降级或权限改变时不沿用历史授权。"""
    from types import SimpleNamespace

    from app.gateway.dispatching.runtime import catalog
    from sinopharm.persistence.user.model import UserRow

    async with database.require_session_factory()() as db:
        cfg, _, _ = await policy(db)
        if not cfg.scheduled or not cfg.enabled:
            return
        last = await db.scalar(sa.select(sa.func.max(models.c.created_at)))
        if not cfg.train_gated and last and last.replace(tzinfo=UTC) > datetime.now(UTC) - timedelta(days=1):
            return
        uid = await db.scalar(sa.select(options.c.schedule_user).where(options.c.id == 1))
        user = await db.get(UserRow, uid) if uid else None
        if not user or user.disabled or user.system_role != "admin":
            return
        actor = SimpleNamespace(id=uid, system_role=user.system_role, oauth_provider=user.oauth_provider, oauth_id=user.oauth_id)
    agents = await catalog(SimpleNamespace(state=SimpleNamespace(user=actor)))
    token = operator.set(uid)
    try:
        if cfg.router_v3 and cfg.learn_routes:
            from app.enterprise.router_v3.sandbox_replay import evolve

            # 后台只能核验既有成功证据，真实标准用例由管理员主动发起。
            await evolve(agents, allow_cases=False)
        result = await train(agents, automatic=True)
        if cfg.router_v3 and cfg.auto_evaluate and cfg.auto_skills and (result or cfg.train_gated):
            from app.enterprise.router_v3 import rollout

            async with database.require_session_factory()() as db:
                # 训练已入库但回归被中断时，只恢复同一基线的自动候选，不重复训练或接管手动候选。
                if not result:
                    from .learning import current_snapshot

                    _, active, _ = await policy(db)
                    candidate = (
                        (await db.execute(sa.select(models).where(models.c.status == "candidate", models.c.parent_id == active, models.c.engine_type == "sc_router_bge").order_by(models.c.created_at.desc()).limit(1))).mappings().first()
                    )
                    if not candidate or not candidate["summary"].get("automatic") or candidate["summary"].get("release_paused") or candidate["weights"].get("snapshot") != await current_snapshot(db, agents):
                        return
                    result = {"id": candidate["id"], "resumed": True}
                else:
                    candidate = await rollout.model(db, result["id"])
                old = await rollout.latest(db, result["id"])
                signature, *_ = await rollout.evidence(db, agents, cfg)
            if candidate["status"] == "candidate" and (not old or old["report_json"].get("signature") != signature):
                result["evaluation"] = await rollout.evaluate(result["id"], agents)
            elif result.get("resumed"):
                return
        return result
    finally:
        operator.reset(token)


async def scheduled_guard():
    """只统计当前版本上线后产生的无效计划，权限拒绝、普通问答和无标签不等同于错误。"""
    from types import SimpleNamespace

    from app.enterprise.router_v3 import rollout
    from app.gateway.dispatching.runtime import catalog
    from sinopharm.persistence.user.model import UserRow

    async with database.require_session_factory()() as db:
        cfg, active, revision = await policy(db)
        if not (cfg.enabled and cfg.auto_rollback and cfg.router_v3 and active):
            return False
        row = await rollout.model(db, active)
        when = row["summary"].get("activated_at")
        if not when or row["status"] != "active" or row["engine_type"] == "sc_router_2":
            return False
        start = datetime.fromisoformat(when)
        if not timedelta(0) <= datetime.now(UTC) - start <= timedelta(hours=24):
            return False
        events = list(await db.scalars(sa.select(traces.c.context).where(traces.c.version == active, traces.c.created_at >= start).order_by(traces.c.created_at.desc(), traces.c.id.desc()).limit(100)))
        invalid = sum(bool(e.get("invalid_plan")) for e in events)
        if len(events) < 20 or invalid * 5 < len(events):
            return False
        uid = await db.scalar(sa.select(options.c.schedule_user).where(options.c.id == 1))
        user = await db.get(UserRow, uid) if uid else None
        if not user or user.disabled or user.system_role != "admin":
            return False
        actor = SimpleNamespace(id=uid, system_role="admin", oauth_provider=user.oauth_provider, oauth_id=user.oauth_id)
    agents = await catalog(SimpleNamespace(state=SimpleNamespace(user=actor)))
    token = operator.set(uid)
    try:
        await rollout.rollback(agents, revision, automatic={"total": len(events), "invalid": invalid})
        return True
    finally:
        operator.reset(token)


async def scheduled_release():
    from .learning import release

    return await release()


async def watch():
    """每分钟检查回滚，每小时分别尝试训练和启动获批的旁路。"""
    ticks = 0
    while True:
        await asyncio.sleep(60)
        ticks += 1
        try:
            from .learning import expire_cards

            async with database.require_session_factory().begin() as db:
                await expire_cards(db)
        except Exception as exc:
            logging.getLogger(__name__).warning("候选清理未完成，类型=%s", type(exc).__name__)
        try:
            await scheduled_guard()
        except Exception as exc:
            logging.getLogger(__name__).warning("上线保护未完成，类型=%s", type(exc).__name__)
        if ticks % 60:
            continue
        from .learning import clean_expired

        for job in (clean_expired, scheduled_release):
            try:
                await job()
            except Exception as exc:
                logging.getLogger(__name__).warning("调度维护任务 %s 未完成，类型=%s", job.__name__, type(exc).__name__)
        try:
            await scheduled_training()
        except Exception as exc:
            logging.getLogger(__name__).warning("定时训练未完成，类型=%s", type(exc).__name__)


async def metrics(agents, hours=24):
    """只聚合当前目录可见的事件。命中与准确率必须分开，没有标签不能判成答对。"""
    from math import ceil

    from app.enterprise.router_v3.rollout import latest

    c = traces.c
    window = sa.and_(c.created_at >= datetime.now(UTC) - timedelta(hours=hours), c.agent_id.in_(["", *(a.id for a in agents)]))
    async with database.require_session_factory()() as db:
        cfg, active, _ = await policy(db)

        async def counts(column):
            return dict((await db.execute(sa.select(column, sa.func.count()).where(window).group_by(column))).all())

        states = await counts(c.state)
        tiers = await counts(c.routing_tier)
        failures = await counts(c.failure_type)
        failures.pop("", None)
        versions = await counts(c.version)
        total = sum(states.values())
        measured, avg, inherited = (await db.execute(sa.select(sa.func.count(c.elapsed_ms), sa.func.avg(c.elapsed_ms), sa.func.sum(sa.case((c.inherited, 1), else_=0))).where(window))).one()
        p95 = await db.scalar(sa.select(c.elapsed_ms).where(window, c.elapsed_ms.is_not(None)).order_by(c.elapsed_ms).offset(ceil(0.95 * measured) - 1).limit(1)) if measured else None
        last = await latest(db, active) if active else None
        summary = await db.scalar(sa.select(models.c.summary).where(models.c.id == active)) if active else None
        evaluation = (summary or {}).get("validation", {})
        acc = evaluation["correct"] / evaluation["total"] if evaluation.get("total") else None
        checked = int(evaluation.get("total", 0))
        if last:
            checked = last["report_json"].get("candidate", {}).get("totals", {}).get("golden", 0)
            acc = last["golden_acc"] if checked else None
        n = await db.scalar(sa.select(sa.func.count()).select_from(samples).where(samples.c.origin_event.in_(sa.select(c.id).where(window))))
    return dict(
        hours=hours,
        active=active,
        total=total,
        states=states,
        tiers=tiers,
        versions=versions,
        failures=failures,
        measured=measured,
        inherited=int(inherited or 0),
        mean_ms=round(avg, 2) if measured else None,
        p95_ms=p95,
        corrected=n,
        validation_accuracy=acc,
        validation_count=checked,
        scheduled=cfg.scheduled,
    )
