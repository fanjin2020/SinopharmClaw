"""调度效果仅关联同一账号、同一轮的执行状态和评分，不保存评价文字和查询结果。"""

import logging

import sqlalchemy as sa

from sinopharm.persistence.intelligence import observations
from sinopharm.persistence.intelligence_router import anchors, dpo_pairs, traces

# 空结果、读取故障和数据字典变更需要分别定位，不能作为改选智能体的训练证据。
_SOURCE_FAILURES = {"timeout": "TIMEOUT", "read_error": "READ_ERROR", "drift": "DRIFT", "empty": "EMPTY", "no_data": "EMPTY"}


def score(trace, rows, vote=""):
    outcomes = [r["outcome"] for r in rows]
    negative = bool({vote, *(r["rating"] for r in rows)} & {"wrong", "suggest"})
    good = vote == "good" or any(r["rating"] == "good" for r in rows)
    valid = trace["state"] in {"agent", "skill", "multi_app_dag"} or trace["state"] == "multi_task" and trace["context"].get("composed", False)
    denied = "denied" in outcomes
    execution = outcomes.count("ok") / len(rows) if rows else 0
    # 沉默或下载不证明答对。执行再顺利也不能凭静默通过锚点门槛。
    feedback = 0 if negative else 1 if good else 0.50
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
    elif trace["context"].get("inherited") and negative:
        failure = "FALSE_INHERIT"
    elif not valid:
        failure = "BAD_DAG" if trace["state"] == "multi_task" else "MISS_APP"
    elif negative or "miss" in outcomes:
        failure = "WRONG_SKILL"
    elif "condition" in outcomes:
        failure = "BAD_DAG"
    elif retries:
        failure = "OVER_CALL"
    # 未发生取数不能推断业务成功。明确负反馈与权限拒绝均不能形成正样本。
    value = 0.2 * max(0, int(valid) - 0.25 * retries) + 0.35 * execution + 0.30 * feedback + 0.15 * efficiency - int(denied) - 0.25 * negative
    if not rows or not valid or negative or source_failure or failure == "INVALID_PLAN":
        value = min(value, 0.25)
    detail = dict(execution=execution, feedback=feedback, efficiency=efficiency, vote=vote, observations=len(rows))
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
    rows = (await db.execute(sa.select(observations.c.outcome, observations.c.rating, observations.c.app_id, observations.c.source_id).where(observations.c.run_id == run_id, observations.c.user_id == uid))).mappings().all()
    values = score(trace, rows, vote)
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
