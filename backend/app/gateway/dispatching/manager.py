"""调度中心。标注、审核、离线训练、启用四步独立进行，定时训练不会自行上线。"""

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.dispatching import engine, network
from app.gateway.organization.controls import audit, operator
from app.gateway.organization.result_scope import digest
from deerflow.persistence.intelligence_router import models, options, samples, traces


class Policy(Strict):
    enabled: bool = True
    auto_agents: bool = True
    auto_skills: bool = True
    threshold: float = Field(0.44, ge=0.2, le=0.98)
    margin: float = Field(0.07, ge=0.01, le=0.35)
    inherit: bool = True
    scheduled: bool = False


class Sample(Strict):
    question: str = Field(min_length=2, max_length=300)
    agent_id: str = Field(min_length=1, max_length=64)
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
    values = dict(settings=settings.model_dump(), active=active, revision=revision + 1, schedule_user=operator.get() if settings.scheduled else "")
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


def checked(row, agents):
    return eligible(agents, row["agent_id"], row["skill"], row["app_id"]) is not None


def validate_question(q):
    if not engine.features(q):
        raise ValueError("请填写包含明确业务用语的完整问题")
    if re.search(r"@|(?:密码|密钥|身份证|手机号|银行卡|access_token|Bearer )|\d{8,}", q, re.I):
        raise ValueError("训练样本请使用脱敏的业务问法，不能含个人标识或凭据")


def values_for(body, agents):
    validate_question(body.question)
    target = eligible(agents, body.agent_id, body.skill)
    if not target:
        raise ValueError("目标智能体或技能未绑定、停用或当前不可用")
    return dict(question=body.question, agent_id=body.agent_id, skill=body.skill, app_id=target.app, fingerprint=hashlib.sha256(engine.clean(body.question).encode()).hexdigest(), approved=False, validation=body.validation)


async def sample(body, agents, key=None):
    values = values_for(body, agents)
    async with database.require_session_factory().begin() as db:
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
        if any(old[k] != new[k] for k in ("app_id", "agent_id", "skill", "validation")):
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
        if len(rows) != len(body.rows) or any(not checked(row, agents) for row in rows):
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
    correct = agent_hits = abstain = 0
    errors = Counter()
    for row in checks:
        result = engine.route(row["question"], agents, model=model, threshold=cfg.threshold, margin=cfg.margin)
        agent_hits += result.agent == row["agent_id"]
        if result.state in {"agent", "skill"} and (result.agent, result.skill) == (row["agent_id"], row["skill"]):
            correct += 1
        else:
            abstain += result.state not in {"agent", "skill"}
            errors[(row["agent_id"], row["skill"], result.agent, result.skill)] += 1
    return dict(total=len(checks), correct=correct, agent_hits=agent_hits, abstain=abstain, confusion=[[*key, n] for key, n in errors.most_common(15)])


def build(rows, agents, cfg):
    train = [e for e in rows if not e["validation"]]
    if not train:
        raise ValueError("请先审核至少一条训练样本")
    if len(rows) > 10000:
        raise ValueError("单次最多一万条样本，请精简重复问法")
    model = engine.train(train)
    legacy = {**model, "schema": 1, "network": {}}
    model_bytes = len(json.dumps(model, ensure_ascii=False, separators=(",", ":")).encode())
    if model_bytes > 100 * 1024 * 1024:
        raise ValueError("模型超过 100 MiB，请精简样本或减少重复业务类别")
    bindings = sorted({(e["app_id"], e["agent_id"], e["skill"]) for e in train})
    # 去掉日期或语气词后，有些验证题仍会退化为训练集中的相同向量，单独提示管理员。
    signatures = {frozenset(engine.features(r["question"])) for r in train}
    same = sum(frozenset(engine.features(r["question"])) in signatures for r in rows if r["validation"])
    brief = dict(
        same_features=same,
        algorithm=network.ALGORITHM,
        model_bytes=model_bytes,
        epochs=model["network"].get("epochs", 0),
        classes=len(model["classes"]),
        size=len(train),
        targets=bindings,
        centroid=evaluate(rows, agents, legacy, cfg),
        validation=evaluate(rows, agents, model, cfg),
        baseline=evaluate(rows, agents, None, cfg),
    )
    return model, brief


async def train(agents, *, automatic=False):
    async with database.require_session_factory()() as db:
        cfg, _, _ = await policy(db)
        rows = [r for r in (await db.execute(sa.select(samples).where(samples.c.approved.is_(True)).order_by(samples.c.id).limit(10001))).mappings() if checked(r, agents)]
    if automatic and not (cfg.scheduled and rows and any(not r["validation"] for r in rows)):
        return
    directory = sorted((a.id, a.app, a.name, a.description, sorted(a.skills.items()), a.sources, a.joints) for a in agents)
    fingerprint = digest([network.ALGORITHM, [(r["id"], r["revision"]) for r in rows], cfg.threshold, cfg.margin, directory, engine.EXAMPLES, engine.SKILL_HINTS])
    async with database.require_session_factory()() as db:
        existing = await db.scalar(sa.select(models.c.id).where(models.c.fingerprint == fingerprint))
        if existing:
            return {"id": existing, "reused": True}
    weights, brief = await asyncio.to_thread(build, rows, agents, cfg)
    key = str(uuid4())
    async with database.require_session_factory().begin() as db:
        await db.execute(models.insert().values(id=key, weights=weights, summary=brief, fingerprint=fingerprint))
        await audit(db, "训练调度模型", key, 数量=brief["size"], 定时=automatic)
    return dict(id=key, summary=brief)


async def activate(key, agents, revision=None):
    async with database.require_session_factory().begin() as db:
        cfg, _, current = await policy(db)
        if revision is not None and revision != current:
            raise HTTPException(409, "策略已发生变化")
        if key:
            info = await db.scalar(sa.select(models.c.summary).where(models.c.id == key))
            if not info or any(not eligible(agents, k, s, a) for a, k, s in info["targets"]):
                raise ValueError("此版本的目标已发生变化，请重新训练")
        return await change_policy(db, cfg, key, current)


async def dashboard(agents):
    async with database.require_session_factory()() as db:
        cfg, active, revision = await policy(db)
        versions = (await db.execute(sa.select(models.c.id, models.c.created_at, models.c.summary).order_by(models.c.created_at.desc()))).mappings().all()
        items = (await db.execute(sa.select(samples).order_by(samples.c.created_at.desc()).limit(10001))).mappings()
        examples = [{k: v for k, v in r.items() if k != "fingerprint"} for r in items if any(a.id == r["agent_id"] for a in agents)]
        recent = (
            (
                await db.execute(
                    sa.select(traces.c.created_at, traces.c.state, traces.c.score, traces.c.agent_id, traces.c.skill, traces.c.version)
                    .where(traces.c.agent_id.in_(["", *(a.id for a in agents)]))
                    .order_by(traces.c.created_at.desc())
                    .limit(100)
                )
            )
            .mappings()
            .all()
        )
    return dict(agents=[dict(id=a.id, app=a.app, name=a.name, description=a.description, skills=a.skills) for a in agents], settings=cfg.model_dump(), active=active, revision=revision, versions=versions, samples=examples, events=recent)


async def scheduled_training():
    """定时任务按配置人的当前身份重建目录。账号停用、降级或权限改变时不沿用历史授权。"""
    from types import SimpleNamespace

    from app.gateway.dispatching.runtime import catalog
    from deerflow.persistence.user.model import UserRow

    async with database.require_session_factory()() as db:
        cfg, _, _ = await policy(db)
        if not cfg.scheduled:
            return
        last = await db.scalar(sa.select(sa.func.max(models.c.created_at)))
        if last and last.replace(tzinfo=UTC) > datetime.now(UTC) - timedelta(days=1):
            return
        uid = await db.scalar(sa.select(options.c.schedule_user).where(options.c.id == 1))
        user = await db.get(UserRow, uid) if uid else None
        if not user or user.disabled or user.system_role != "admin":
            return
        actor = SimpleNamespace(id=uid, system_role=user.system_role, oauth_provider=user.oauth_provider, oauth_id=user.oauth_id)
    agents = await catalog(SimpleNamespace(state=SimpleNamespace(user=actor)))
    return await train(agents, automatic=True)


async def watch():
    """每小时检查一次。训练只产生候选版本，管理员确认前不切换线上模型。"""
    while True:
        await asyncio.sleep(3600)
        try:
            await scheduled_training()
        except Exception as exc:
            logging.getLogger(__name__).warning("定时训练未完成，类型=%s", type(exc).__name__)
