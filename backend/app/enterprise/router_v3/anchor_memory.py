"""只复用经审核和真实取数验证的单技能路径。撤销样本、字典改版或授权变化立即失效。"""

import asyncio
import os
from hashlib import sha256

import sqlalchemy as sa

from sinopharm.persistence.intelligence_router import anchors, samples

from . import embedder
from .schemas import Plan, targets, validate


def safe(text):
    from app.gateway.dispatching.manager import validate_question

    try:
        validate_question(text)
    except ValueError:
        return False
    return True


async def linked_sample(db, text):
    from app.gateway.dispatching.engine import clean

    if len(text) > 300 or not safe(text):
        return None
    # 除指纹外核对原问题，防止去标点后不同含义的两个算式发生混用。
    return (await db.execute(sa.select(samples).where(samples.c.fingerprint == sha256(clean(text).encode()).hexdigest(), samples.c.approved.is_(True), samples.c.validation.is_(False), samples.c.question == text))).mappings().first()


async def approved(db, ctx):
    if not ctx.get("sample_id"):
        return None
    row = (await db.execute(sa.select(samples).where(samples.c.id == ctx["sample_id"], samples.c.revision == ctx["sample_revision"], samples.c.approved.is_(True), samples.c.validation.is_(False)))).mappings().first()
    return row if row and safe(row["question"]) else None


async def learn(db, trace, reward):
    ctx = trace["context"]
    if trace["l0_retries"] or not trace["plan_json"] or not ctx.get("signatures") or not trace["skill"]:
        return
    sample = await approved(db, ctx)
    if not sample or (sample["app_id"], sample["agent_id"], sample["skill"]) != (ctx["app"], trace["agent_id"], trace["skill"]):
        return
    plan = Plan.model_validate(trace["plan_json"])
    if plan.mode != "single" or plan.steps[0].source_kind not in {"skill", "database", "api"}:
        return
    values = dict(
        sample_id=sample["id"],
        sample_revision=sample["revision"],
        sanitized_query=sample["question"],
        app_ids=[ctx["app"]],
        source_signatures=ctx["signatures"],
        source_run_id=trace["id"],
        verified_dag=plan.model_dump(),
        reward_score=reward,
        active=True,
    )
    where = anchors.c.fingerprint == sample["fingerprint"]
    if (await db.execute(anchors.update().where(where).values(**values))).rowcount == 0:
        await db.execute(anchors.insert().values(**values, fingerprint=sample["fingerprint"], embedding_json=await asyncio.to_thread(embedder.encode, sample["question"])))


async def lookup(db, agents, text, *, count=True):
    allowed = targets(agents)
    from sinopharm.tools.dispatch_intent import classify

    if not allowed or classify(text).kind != "normal" or not safe(text):
        return None
    query = sa.select(anchors).join(samples, (samples.c.id == anchors.c.sample_id) & (samples.c.revision == anchors.c.sample_revision)).where(anchors.c.active, samples.c.approved, ~samples.c.validation)
    vector = await asyncio.to_thread(embedder.encode, text)
    if not vector:
        query = query.where(anchors.c.sanitized_query == text)
    hits = []
    order = anchors.c.created_at.desc()
    if vector and db.get_bind().dialect.name == "postgresql" and os.getenv("SC_ROUTER_PGVECTOR") == "1":
        # 仅部署了可选索引的实例才使用向量距离，查询向量始终作为参数传给驱动。
        query = query.where(sa.func.json_array_length(anchors.c.embedding_json) == 512)
        order = sa.text("CAST(CAST(sc_dispatch_anchors.embedding_json AS text) AS vector(512)) <=> CAST(:embedding AS vector(512))").bindparams(embedding=str(vector))
    rows = (await db.execute(query.order_by(order).limit(256))).mappings()
    for row in rows:
        try:
            plan = validate(Plan.model_validate(row["verified_dag"]), agents, executable=True)
        except ValueError:
            continue
        if plan.mode != "single":
            continue
        a, _ = allowed[plan.steps[0].target]
        if not a.signatures or a.signatures != row["source_signatures"]:
            continue
        score = 1 if text == row["sanitized_query"] else embedder.similarity(vector, row["embedding_json"])
        if score >= 0.94:
            hits.append((score, plan, row["id"]))
    hits.sort(key=lambda h: -h[0])
    if not hits or any(h[1].steps[0].target != hits[0][1].steps[0].target and hits[0][0] - h[0] < 0.03 for h in hits):
        return None
    if count:
        await db.execute(anchors.update().where(anchors.c.id == hits[0][2]).values(hit_count=anchors.c.hit_count + 1))
    return hits[0][1]
