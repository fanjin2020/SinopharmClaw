"""调度效果仅关联同一账号、同一轮的执行状态和评分，不保存评价文字和查询结果。"""

import logging

import sqlalchemy as sa

from sinopharm.persistence.intelligence import observations
from sinopharm.persistence.intelligence_router import anchors, behaviors, dpo_pairs, traces

from .validation import behavioral_signal

REVIEW_OWNER = {"system": "dispatch", "skill": "dispatch", "conditions": "metrics", "metric": "metrics", "stale": "metrics", "expression": "reports"}


def decode_rating(value):
    """沿用业务评价列的短枚举，旧值没有细分原因，不能推断错派。"""
    rating, _, reason = (value or "").partition(":")
    return rating, reason if rating == "wrong" and reason in REVIEW_OWNER else ""


# 空结果、读取故障和数据字典变更需要分别定位，不能作为改选智能体的训练证据。
_SOURCE_FAILURES = {"timeout": "TIMEOUT", "read_error": "READ_ERROR", "drift": "DRIFT", "empty": "EMPTY", "no_data": "EMPTY"}


def score(trace, rows, vote="", events=()):
    outcomes = [r["outcome"] for r in rows]
    ratings = [decode_rating(r["rating"]) for r in rows]
    business = [rating for rating, _ in ratings if rating]
    reasons = sorted({reason for _, reason in ratings if reason})
    owners = {REVIEW_OWNER[reason] for reason in reasons}
    if "suggest" in business or ("wrong", "") in ratings:
        owners.add("metrics")
    if vote == "wrong":
        owners.add("reports")
    confirmed = {reason for (_, reason), row in zip(ratings, rows, strict=True) if reason in {"system", "skill"} and row.get("review") == "accepted"}
    conflict = behavioral_signal(events, vote, business) == "conflict"
    negative = bool({vote, *business} & {"wrong", "suggest"})
    good = "good" in business
    valid = trace["state"] in {"agent", "skill", "multi_app_dag"} or trace["state"] == "multi_task" and trace["context"].get("composed", False)
    denied = "denied" in outcomes
    execution = outcomes.count("ok") / len(rows) if rows else 0
    # 沉默或下载不证明答对。执行再顺利也不能凭静默通过锚点门槛。
    feedback = 0 if confirmed else 1 if good and not negative and not conflict else 0.50
    retries = trace["l0_retries"]
    efficiency = 1 / (1 + retries)
    failure = ""
    source_failure = next((code for item, code in _SOURCE_FAILURES.items() if item in outcomes), "")
    if denied:
        failure = "DENIED"
    elif trace["context"].get("invalid_plan"):
        failure = "INVALID_PLAN"
    elif source_failure:
        failure = source_failure
    elif not rows and trace["state"] in {"cancelled", "clarify", "general"}:
        # 这几类本来就无需取数。保留显式反馈，但不计为漏选业务应用。
        failure = ""
    elif confirmed:
        failure = "MISS_APP" if "system" in confirmed else "WRONG_SKILL"
    elif negative or conflict:
        # 口径、时效、表达和未复核的纠错均不支持惩罚路由。
        failure = ""
    elif not valid:
        failure = "BAD_DAG" if trace["state"] == "multi_task" else "MISS_APP"
    elif "miss" in outcomes or "condition" in outcomes:
        failure = "QUERY_REVIEW"
    elif retries:
        failure = "OVER_CALL"
    # 未发生取数不能推断业务成功。明确负反馈与权限拒绝均不能形成正样本。
    value = 0.2 * max(0, int(valid) - 0.25 * retries) + 0.35 * execution + 0.30 * feedback + 0.15 * efficiency - int(denied) - 0.25 * bool(confirmed)
    if not rows or not valid or confirmed or source_failure or failure == "INVALID_PLAN":
        value = min(value, 0.25)
    reviewed = bool(reasons) and all(r.get("review") in {"accepted", "dismissed"} for r in rows if r["rating"].startswith("wrong"))
    detail = dict(execution=execution, feedback=feedback, efficiency=efficiency, vote=vote, observations=len(rows), business=business, reasons=reasons, owners=sorted(owners), conflict=conflict, confirmed=bool(confirmed), reviewed=reviewed)
    return dict(reward_score=round(max(-1, min(value, 1)), 4), failure_type=failure, reward_detail=detail)


async def refresh(db, run_id, uid, vote=None):
    if not run_id or not uid:
        return
    where = (traces.c.id == run_id) & (traces.c.user_id == uid)
    trace = (await db.execute(sa.select(traces).where(where).with_for_update())).mappings().first()
    if not trace:
        return
    if vote is None:
        vote = (trace["reward_detail"] or {}).get("vote", "")
    rows = (
        (await db.execute(sa.select(observations.c.outcome, observations.c.rating, observations.c.review, observations.c.app_id, observations.c.source_id).where(observations.c.run_id == run_id, observations.c.user_id == uid)))
        .mappings()
        .all()
    )
    history = await db.execute(sa.select(behaviors.c.kind, behaviors.c.elapsed, behaviors.c.same_scope).where(behaviors.c.run_id == run_id, behaviors.c.kind.in_(["download", "cancel", "drilldown", "reask", "changed"])))
    values = score(trace, rows, vote, history.tuples().all())
    await db.execute(traces.update().where(where).values(**values))
    if values["reward_score"] < 0.90 or values["failure_type"]:
        await db.execute(anchors.update().where(anchors.c.source_run_id == run_id).values(active=False))
    else:
        from .anchor_memory import learn

        step = (trace["plan_json"] or {}).get("steps", [])
        expected = step[0].get("source_id") if len(step) == 1 else ""
        if rows and all(r["app_id"] == trace["context"].get("app") and (not expected or r["source_id"] == expected) for r in rows):
            await learn(db, trace, values["reward_score"])
    if values["reward_score"] >= 0.3 or values["failure_type"] not in {"MISS_APP", "WRONG_SKILL", "FALSE_INHERIT", "BAD_DAG"}:
        await db.execute(dpo_pairs.update().where(dpo_pairs.c.source_run_id == run_id).values(approved=False, review="withdrawn"))


async def sync_vote(uid, run_id, rating):
    """反馈仓库可能独立部署。统计失败不影响已经提交的用户评价。"""
    from app.gateway.data_sources import database

    try:
        async with database.require_session_factory().begin() as db:
            await refresh(db, run_id, uid, {1: "good", -1: "wrong"}.get(rating, ""))
        from app.gateway.dispatching.behavior import signal

        await signal(uid, run_id, {1: "good", -1: "wrong"}.get(rating, "remove_vote"))
    except Exception as exc:
        logging.getLogger(__name__).warning("调度评分同步失败，类型=%s", type(exc).__name__)
