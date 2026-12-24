"""按当前可用目录剪裁诊断。报告不含提问、取数结果或用户身份。"""

import asyncio
from collections import Counter
from datetime import timedelta
from hashlib import sha256

import sqlalchemy as sa
from fastapi import HTTPException

from app.enterprise.router_v3 import experimental, trainer_pipeline
from app.gateway.data_sources import database
from sinopharm.persistence.evolution import conformal_states, queue
from sinopharm.persistence.governance import now
from sinopharm.persistence.intelligence_router import samples, traces


def targets(agents):
    return {(a.app, a.id, k) for a in agents for k in a.skills}


def stages(row):
    if not row:
        return []
    ctx = row["context"]
    proof = ctx.get("verified_delivery") or {}
    return [
        ("目录", "当前仍可见"),
        ("调度", row["state"]),
        ("条件", "已校验" if proof else "有历史条件，未确认" if ctx.get("period") else "未记录"),
        ("取数", "已返回" if proof else "无执行凭证"),
        ("证据", str(proof["cells"]) + " 个结果单元" if proof else "未记录"),
        ("交付", "工具已核验，终端展示未记录" if proof else "未记录"),
    ]


def practice(agents):
    titles = list(dict.fromkeys((a.name, k) for a in agents for k in sorted(a.skills)))
    if not titles:
        return []
    patterns = ["用{}看上个月的月报", "{}的同比有多少", "请取消{}的查询", "如何查看{}的说明", "{}按公司对比", "{}只看本月", "{}上一季度趋势", "{}换成去年同期", "{}不要取数", "打开{}的配置说明"]
    return [patterns[i % 10].format(" · ".join(titles[(i + i // 10) % len(titles)])) for i in range(30)]


async def report(agents, run="", build=False):
    allowed = targets(agents)
    async with database.require_session_factory().begin() as db:
        query = (
            sa.select(traces.c.id, traces.c.agent_id, traces.c.skill, traces.c.context, traces.c.failure_type, traces.c.state)
            .where(traces.c.created_at >= now() - timedelta(days=30), traces.c.agent_id.in_({a.id for a in agents}))
            .order_by(traces.c.created_at.desc(), traces.c.id.desc())
            .limit(5000)
        )
        if run:
            query = query.where(traces.c.id == run)
        rows = []
        counts = Counter()
        for e in (await db.execute(query)).mappings():
            key = (e["context"].get("app"), e["agent_id"], e["skill"])
            if key not in allowed:
                continue
            rows.append(e)
            reason = e["failure_type"] or ("需澄清" if e["state"] == "clarify" else "")
            if reason:
                counts[key, reason] += 1
        if build:
            for ((app, agent, skill), reason), count in counts.most_common(20):
                fingerprint = sha256(str((agent, skill, reason, now().date().isoformat()[:7])).encode()).hexdigest()
                where = sa.and_(queue.c.app_id == app, queue.c.fingerprint == fingerprint)
                summary = dict(count=count, agent=agent, skill=skill)
                if await db.scalar(sa.select(queue.c.id).where(where)):
                    await db.execute(queue.update().where(where).values(summary=summary))
                else:
                    await db.execute(queue.insert().values(app_id=app, fingerprint=fingerprint, reason=reason, status="open", reviewer="", summary=summary))
        tasks = []
        for item in (await db.execute(sa.select(queue).where(queue.c.status == "open", queue.c.app_id.in_({a.app for a in agents})).order_by(queue.c.created_at.desc()))).mappings():
            s = item["summary"]
            if (item["app_id"], s.get("agent"), s.get("skill")) in allowed:
                tasks.append(dict(id=item["id"], reason=item["reason"], skill=s["skill"], count=s["count"]))
        return dict(count=len(rows), stages=stages(rows[0] if rows else None), tasks=tasks[:20], practice=practice(agents))


async def finish(agents, uid, key):
    async with database.require_session_factory().begin() as db:
        where = sa.and_(queue.c.id == key, queue.c.status == "open")
        row = (await db.execute(sa.select(queue).where(where))).mappings().first()
        if not row or (row["app_id"], row["summary"].get("agent"), row["summary"].get("skill")) not in targets(agents):
            raise HTTPException(404, "复核任务不可用")
        await db.execute(queue.update().where(where).values(status="reviewed", reviewer=uid))
    return {"reviewed": True}


async def experiment(agents, question="", *, probe=""):
    if not targets(agents):
        return {"reason": "当前目录暂无可见目标，请先发布并授权技能。"}
    if question:
        return await asyncio.to_thread(experimental.compare, agents, question)
    valid = targets(agents)
    async with database.require_session_factory()() as db:
        # 用来源事件关联会话。只有摘要用于隔离划分，实验不保留账号或会话原值。
        query = (
            sa.select(samples, traces.c.user_id, traces.c.thread_id)
            .outerjoin(traces, samples.c.origin_event == traces.c.id)
            .where(samples.c.approved.is_(True), samples.c.intent == "route", samples.c.agent_id.in_({a.id for a in agents}))
            .order_by(samples.c.id)
            .limit(2001)
        )
        review = await trainer_pipeline.review_training(db, agents)
        data = []
        for row in (await db.execute(query)).mappings():
            if (row["app_id"], row["agent_id"], row["skill"]) not in valid:
                continue
            item = {c.name: row[c.name] for c in samples.c}
            if row["thread_id"] and row["user_id"]:
                item["_thread"] = sha256(str((row["user_id"], row["thread_id"])).encode()).hexdigest()
            data.append(item)
    if not data or len(data) > 2000:
        return {"reason": "请先准备已审核的技能样本与独立盲测题。单次实验上限 2000 题。"}
    result = await asyncio.to_thread(experimental.evaluate, agents, data, probe)
    result["training_review"] = review
    state = result.get("conformal")
    if state:
        # 只存匿名实验摘要。跨应用联合目录不可当作单应用阈值复用。
        from app.gateway.organization.result_scope import digest

        split = digest(sorted((x["id"], x["revision"], x["validation"], x.get("_thread")) for x in data))
        catalogue = digest(sorted((a.app, a.id, a.name, sorted(a.skills.items()), a.signatures, a.asset_views, a.sources) for a in agents))
        model = digest([split, catalogue, result["projection"], result["model_stamp"], state["scorer"]])
        apps = {a.app for a in agents}
        async with database.require_session_factory().begin() as db:
            await db.execute(conformal_states.delete().where(conformal_states.c.created_at < now() - timedelta(days=30)))
            await db.execute(
                conformal_states.insert().values(
                    app_id=next(iter(apps)) if len(apps) == 1 else "",
                    model_id=model,
                    catalog_stamp=catalogue,
                    split_stamp=split,
                    status="offline" if state["available"] else "insufficient",
                    **{k: state[k] for k in ("n", "k", "alpha", "scorer", "cutoff")},
                )
            )
    return result
