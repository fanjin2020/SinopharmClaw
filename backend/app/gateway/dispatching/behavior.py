"""按已受理的运行号采集最小行为。只保存类别和时间，绝不保存聊天原文、业务结果或个人字段。"""

import logging
from collections import Counter, defaultdict
from datetime import timedelta

import sqlalchemy as sa

from app.enterprise.router_v3.validation import behavioral_signal
from app.gateway.data_sources import database
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.governance import as_utc, now
from sinopharm.persistence.intelligence_router import behaviors, choice_cards, traces

from . import manager

logger = logging.getLogger(__name__)


async def add(db, row, kind, nonce, *, same=True):
    elapsed = max(0, int((now() - as_utc(row["created_at"])).total_seconds()))
    if elapsed > 600 and kind not in {"good", "wrong", "remove_vote"}:
        return False
    key = digest([row["id"], kind, nonce])
    if await db.scalar(sa.select(behaviors.c.id).where(behaviors.c.dedup == key)):
        return False
    await db.execute(behaviors.insert().values(run_id=row["id"], kind=kind, elapsed=elapsed, same_scope=same, dedup=key))
    if kind in {"cancel", "reask", "download", "drilldown", "changed"}:
        # 迟到的负向信号也能撤回同轮锚点，不能只在管理员查看时显示冲突。
        from app.enterprise.router_v3.reward_scorer import refresh

        await refresh(db, row["id"], row["user_id"])
    return True


async def signal(uid, run_id, kind, *, proof="", app="", skill="", agent=""):
    """只接受网关已确认成功的动作。没有明确运行归属的下载不做归因。"""
    if not uid or kind not in {"download", "cancel", "good", "wrong", "remove_vote"}:
        return False
    try:
        async with database.require_session_factory().begin() as db:
            if not (await manager.policy(db))[0].collect_signals:
                return False
            query = sa.select(traces).where(traces.c.user_id == str(uid))
            if kind == "download":
                if not proof or not skill or not agent or not app:
                    return False
                rows = (await db.execute(query.where(traces.c.created_at >= now() - timedelta(seconds=600), traces.c.skill == skill, traces.c.agent_id == agent))).mappings()
                matches = [r for r in rows if r["context"].get("app") == app and (r["context"].get("verified_delivery") or {}).get("receipt") == digest(proof)]
                if len(matches) != 1:
                    return False
                row = matches[0]
            else:
                if not run_id:
                    return False
                row = (await db.execute(query.where(traces.c.id == run_id))).mappings().first()
            if not row:
                return False
            return await add(db, row, kind, run_id or digest(proof))
    except (sa.exc.SQLAlchemyError, database.DatabaseSourceError, OSError, RuntimeError) as exc:
        # 取消、投票或下载已由网关完成。采集库断连或关闭不应让调用方重试业务操作。
        logger.warning("行为未写入，类型=%s", type(exc).__name__)
        return False


async def observe(choice, run_id):
    """同一账号、同一会话向前关联一轮。改条件与原样重提分开统计。"""
    try:
        async with database.require_session_factory().begin() as db:
            cfg, _, _ = await manager.policy(db)
            if not cfg.collect_signals:
                return
            current = (await db.execute(sa.select(traces).where(traces.c.id == run_id, traces.c.user_id == choice.user))).mappings().first()
            if not current:
                return
            if choice.operation == "selection":
                await add(db, current, "selection", run_id)
            if not choice.thread or not cfg.inherit or not cfg.history_limit:
                return
            prev = (
                (
                    await db.execute(
                        sa.select(traces)
                        .where(traces.c.user_id == choice.user, traces.c.thread_id == choice.thread, traces.c.created_at < current["created_at"], traces.c.created_at >= now() - timedelta(seconds=600))
                        .order_by(traces.c.created_at.desc(), traces.c.id.desc())
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if not prev or prev["state"] not in {"agent", "skill"}:
                return
            old = prev["context"]
            if choice.state == "cancelled":
                await add(db, prev, "cancel", run_id)
                return
            if (prev["agent_id"], prev["skill"], old.get("app")) != (choice.agent, choice.skill, choice.app):
                return
            same = all(old.get(k, "") == getattr(choice, k) for k in ("period", "company", "group"))
            if choice.signal_stamp and old.get("signal_stamp") == choice.signal_stamp and same:
                await add(db, prev, "reask", run_id)
            elif choice.inherited or choice.operation == "follow":
                # 只有服务端已核验的同范围下钻才标为正向待核，其余保留条件变化或中性追问。
                verified = bool(old.get("verified_delivery"))
                if verified and choice.group and choice.group != old.get("group") and choice.period == old.get("period") and choice.company == old.get("company") and choice.operation == "follow":
                    await add(db, prev, "drilldown", run_id)
                else:
                    await add(db, prev, "followup" if same else "changed", run_id, same=same)
    except (sa.exc.SQLAlchemyError, database.DatabaseSourceError) as exc:
        logger.warning("行为关联未完成，类型=%s", type(exc).__name__)


async def summary(db, agents):
    allowed = {(a.app, a.id, s) for a in agents for s in ("", *a.skills)}
    query = (
        sa.select(traces.c.id.label("run_id"), behaviors.c.kind, behaviors.c.elapsed, behaviors.c.same_scope, traces.c.agent_id, traces.c.skill, traces.c.context, traces.c.reward_detail)
        .select_from(traces.outerjoin(behaviors, traces.c.id == behaviors.c.run_id))
        .where(sa.func.coalesce(behaviors.c.created_at, traces.c.created_at) >= now() - timedelta(days=30), traces.c.agent_id.in_({a.id for a in agents}))
        .order_by(sa.func.coalesce(behaviors.c.created_at, traces.c.created_at).desc())
        .limit(5000)
    )
    events = Counter()
    per = defaultdict(list)
    votes = {}
    selected = set()
    for row in (await db.execute(query)).mappings():
        if (row["context"].get("app"), row["agent_id"], row["skill"]) not in allowed:
            continue
        kind = row["kind"]
        key = row["run_id"]
        if kind:
            events[kind] += 1
        if kind == "selection":
            selected.add(key)
        votes[key] = row["reward_detail"] or {}
        if kind in {"cancel", "reask", "drilldown", "download", "changed"}:
            per[key].append((kind, row["elapsed"], row["same_scope"]))
    signals = {key: behavioral_signal(per[key], detail.get("vote"), detail.get("business", [])) for key, detail in votes.items()}
    # 仅输出白名单内的分类，不返回内部执行上下文。
    details = {
        key: dict(
            chat=detail.get("vote", ""),
            business=detail.get("business", []),
            actions=sorted({kind for kind, _, _ in per[key]}),
            reasons=detail.get("reasons", []),
            owners=detail.get("owners", []),
            confirmed=detail.get("confirmed", False),
            reviewed=detail.get("reviewed", False),
        )
        for key, detail in votes.items()
        if detail.get("vote") or detail.get("business") or per[key]
    }
    for key in selected:
        if signals[key] == "silent":
            signals[key] = "selected"
    # 这是全局系统管理员可见的发卡与确认统计。临时卡未启用采集时不计入分母。
    when = now()
    status = sa.case((sa.and_(choice_cards.c.outcome == "issued", choice_cards.c.expires_at <= when), "expired"), else_=choice_cards.c.outcome)
    counts = dict((await db.execute(sa.select(status, sa.func.count()).where(choice_cards.c.outcome != "", choice_cards.c.created_at >= when - timedelta(days=30)).group_by(status))).tuples().all())
    cards = dict(issued=sum(counts.values()), selected=counts.get("selected", 0), pending=counts.get("issued", 0), expired=counts.get("expired", 0))
    return dict(cards=cards, events=dict(events), signals=dict(Counter(signals.values())), details=details, review={key: value for key, value in signals.items() if value != "silent"})
