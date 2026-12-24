"""反事实重演只处理已复核问法。验证器由服务端提供，不执行模型生成的任意查询。"""

import sqlalchemy as sa

from sinopharm.persistence.intelligence_router import dpo_pairs, samples, traces

from .anchor_memory import approved, safe
from .schemas import Plan, Step, validate


def usable(pair, agents):
    try:
        validate(Plan.model_validate(pair["chosen_dag"]), agents, executable=True)
        validate(Plan.model_validate(pair["rejected_dag"]), agents)
        return safe(pair["prompt_messages"][0]["content"])
    except (ValueError, KeyError, IndexError):
        return False


def live():
    return sa.select(dpo_pairs).join(samples, (samples.c.id == dpo_pairs.c.sample_id) & (samples.c.revision == dpo_pairs.c.sample_revision)).where(samples.c.approved, ~samples.c.validation, dpo_pairs.c.sandbox_verified)


async def mine(db, agents, verify):
    query = (
        sa.select(traces)
        .where(traces.c.reward_score < 0.30, traces.c.failure_type.in_(["MISS_APP", "WRONG_SKILL", "FALSE_INHERIT", "BAD_DAG"]), traces.c.plan_json.is_not(None), ~sa.exists(sa.select(1).where(dpo_pairs.c.source_run_id == traces.c.id)))
        .order_by(traces.c.created_at.desc())
        .limit(200)
    )
    count = 0
    for row in (await db.execute(query)).mappings():
        sample = await approved(db, row["context"])
        if not sample or not sample["skill"]:
            continue
        target = "::".join(sample[k] for k in ("app_id", "agent_id", "skill"))
        chosen = Plan(mode="single", steps=[Step(step_id="s1", target=target, source_kind="skill")])
        try:
            rejected = validate(Plan.model_validate(row["plan_json"]), agents)
            validate(chosen, agents, executable=True)
        except ValueError:
            continue
        if any(s.target == target for s in rejected.steps) or not await verify(chosen, sample["question"]):
            continue
        await db.execute(
            dpo_pairs.insert().values(
                sample_id=sample["id"],
                sample_revision=sample["revision"],
                source_run_id=row["id"],
                failure_type=row["failure_type"],
                prompt_messages=[dict(role="user", content=sample["question"])],
                chosen_dag=chosen.model_dump(),
                rejected_dag=rejected.model_dump(),
                chosen_reward=1,
                rejected_reward=row["reward_score"],
                sandbox_verified=True,
            )
        )
        count += 1
    return count


async def evolve(agents, *, allow_cases=True, refresh=None):
    """在本地只读重演已通过的标准用例，或核对相同口径下已经执行成功的路径。"""
    from uuid import uuid4

    from app.gateway.applications.experiences import run_case
    from app.gateway.applications.runtime import check_skill_access
    from app.gateway.data_sources import database
    from app.gateway.organization.controls import audit, operator
    from sinopharm.persistence.intelligence import cases
    from sinopharm.persistence.intelligence_router import anchors

    from .schemas import targets

    job = str(uuid4())
    uid = operator.get()
    async with database.require_session_factory().begin() as db:

        async def verify(plan, text):
            a, skill = targets(agents)[plan.steps[0].target]
            access = await check_skill_access(uid, a.app, text, "data")
            if not access or access.get("deny") or not skill:
                return False
            prior = (await db.execute(sa.select(anchors).where(anchors.c.active, anchors.c.sanitized_query == text, anchors.c.reward_score >= 0.9))).mappings().first()
            if prior and prior["source_signatures"] == a.signatures and prior["verified_dag"]["steps"][0]["target"] == plan.steps[0].target:
                return True
            if not allow_cases:
                return False
            case = (await db.execute(sa.select(cases).where(cases.c.owner == uid, cases.c.app_id == a.app, cases.c.question == text))).mappings().first()
            if not case or case["expected"] in {"拒绝", "澄清"} or not (case["last_result"] or {}).get("passed"):
                return False
            if not refresh:
                return False
            from .dag_executor import execute

            async def run(step, parents):
                result = await run_case(uid, a.app, case["id"], persist=False)
                # 只接受真实通过的标准用例，数值不符合预期时不能沿用底层的成功状态。
                if result["passed"]:
                    return {"outcome": "ok"}
                return {"outcome": result["outcome"] if result["outcome"] != "ok" else "mismatch"}

            async def retry(current, reason):
                if reason != "timeout":
                    return Plan(mode="clarify", steps=[])
                return current

            result = await execute(plan, refresh, run, replan=retry, timeout=45)
            return result.outcome == "ok"

        count = await mine(db, agents, verify)
        await audit(db, "调度难例只读重演", job, 待审核=count)
    return dict(job_id=job, count=count)


async def page(agents, failure_type, offset, limit):
    from app.gateway.data_sources import database

    async with database.require_session_factory()() as db:
        stmt = live()
        if failure_type:
            stmt = stmt.where(dpo_pairs.c.failure_type == failure_type)
        rows = (await db.execute(stmt.order_by(dpo_pairs.c.created_at.desc()).offset(offset).limit(limit + 1))).mappings().all()
        return dict(items=[{k: r[k] for k in ("id", "review", "failure_type", "prompt_messages", "chosen_dag", "rejected_dag", "chosen_reward", "rejected_reward")} for r in rows[:limit] if usable(r, agents)], more=len(rows) > limit)


async def review(agents, ids, accept):
    from fastapi import HTTPException

    from app.gateway.data_sources import database
    from app.gateway.organization.controls import audit

    async with database.require_session_factory().begin() as db:
        where = dpo_pairs.c.id.in_(ids) & (dpo_pairs.c.review == "pending")
        rows = (await db.execute(live().where(where))).mappings().all()
        if len(rows) != len(ids) or not all(usable(r, agents) for r in rows):
            raise HTTPException(409, "偏好样本已复核或授权发生变化")
        result = await db.execute(dpo_pairs.update().where(where).values(approved=accept, review="approved" if accept else "rejected"))
        if result.rowcount != len(ids):
            raise HTTPException(409, "偏好样本已发生变化")
        await audit(db, "审核调度偏好对", "调度中心", 通过=accept, 编号=ids)
    return dict(count=len(ids))
