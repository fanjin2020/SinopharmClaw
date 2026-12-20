"""轻量分类、锚点和本地规划共用同一授权目录，不在调度阶段执行取数。"""

import asyncio
from dataclasses import replace

import httpx

from app.gateway.dispatching import engine

from . import calibrator, slm_planner
from .schemas import Plan, from_choice, targets, validate


def apply(choice, plan, agents, confidence, tier):
    allowed = targets(agents)
    tasks = []
    for item in plan.steps:
        a, skill = allowed[item.target]
        tasks.append(dict(agent=a.id, app=a.app, skill=skill, sources=[item.source_id] if item.source_id else []))
    result = engine.Choice(score=confidence, candidates=choice.candidates, routing_tier=tier, plan_json=plan.model_dump())
    if len(tasks) == 1:
        a, skill = allowed[plan.steps[0].target]
        result.agent, result.app, result.skill, result.reference = a.id, a.app, skill, a.reference
        result.state = "skill" if skill else "agent"
        result.sources = tasks[0]["sources"]
        if a.id == choice.agent and a.app == choice.app:
            result.period, result.company, result.inherited = choice.period, choice.company, choice.inherited
            result.group, result.depth = choice.group, choice.depth
    elif tasks:
        result.parts = choice.parts
        result.sequential = plan.mode == "multi_app_dag"
        result.period, result.company, result.group = choice.period, choice.company, choice.group
        result.inherited, result.depth = choice.inherited, choice.depth
        result.tasks = tasks
        result.state = "multi_task"
    else:
        result.state = "general" if plan.mode == "general" else "ambiguous"
    result.reasons = ["命中已核验锚点" if tier == "anchor" else "本地受限规划"]
    return result


def accept_plan(choice, dag, agents, text):
    """本地规划器可补充依赖，不允许偷换已识别的目标、来源或执行次序。"""
    if choice.state != "multi_task":
        return True
    expected = from_choice(choice, agents, text)
    if [(s.target, s.source_kind, s.source_id) for s in expected.steps] != [(s.target, s.source_kind, s.source_id) for s in dag.steps]:
        return False
    return not choice.sequential or all(a.depends_on == b.depends_on for a, b in zip(expected.steps, dag.steps, strict=True))


async def select(text, agents, cfg, weights=None, *, previous=None, locked="", anchor=None):
    if locked:
        agents = [a for a in agents if a.id == locked]
    if not cfg.auto_skills:
        agents = [replace(a, skills={}) for a in agents]
    if not cfg.inherit:
        previous = None
    if not cfg.router_v3 and weights and weights.get("semantic"):
        weights = {**weights, "semantic": False}
    if any(a.joint_blocked for a in agents):
        return engine.Choice(state="ambiguous", reasons=["联合口径未通过当前授权或版本校验"])
    if cfg.router_v3 and not weights:
        weights = {**engine.fit([]), "semantic": True}
    choice = await asyncio.to_thread(engine.route, text, agents, model=weights, previous=previous, locked=locked, threshold=cfg.threshold, margin=cfg.margin, inherit=cfg.inherit)
    if choice.state in {"cancelled", "clarify"} or choice.operation in {"follow", "correction", "general", "control", "reset"}:
        choice.plan_json = from_choice(choice, agents, text).model_dump()
        return choice
    if not cfg.router_v3 or not agents:
        return choice
    joint = any(k in text for a in agents for k in a.joints)
    if not (joint or choice.exact) and cfg.auto_skills:
        if anchor and choice.state not in {"multi_task", "general"} and not choice.inherited:
            try:
                return apply(choice, validate(anchor, agents, executable=True), agents, 1.0, "anchor")
            except ValueError:
                pass
        if (weights or {}).get("gated"):
            from .ranker import refine

            choice = await asyncio.to_thread(refine, choice, agents, text, weights["gated"], cfg, previous)
        if choice.routing_tier != "bge" and cfg.local_planner and calibrator.use_slm(choice, text, previous, (weights or {}).get("calibration")):
            try:
                priority = [c["id"] for c in choice.candidates] + [item["agent"] for item in choice.tasks]
                if previous:
                    priority.append(previous["agent"])
                candidates = sorted(agents, key=lambda a: a.id not in priority)[:12]
                async with asyncio.timeout(slm_planner.timeout_budget() + 0.5):
                    dag, confidence = await slm_planner.plan_with_local_slm(text, candidates, previous, model=weights.get("adapter", ""))
                validate(dag, candidates)
                # 多目标问题不允许被低置信度计划静默缩成单目标。
                if confidence >= 0.70 and accept_plan(choice, dag, candidates, text):
                    return apply(choice, dag, agents, round(confidence, 4), "stage2_slm")
                choice.reasons.append("本地规划置信度不足或目标不全")
            except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, IndexError, ArithmeticError):
                choice.invalid_plan = True
                choice.reasons.append("本地规划不可用或未通过校验，沿用授权目录")
    try:
        choice.plan_json = from_choice(choice, agents, text).model_dump()
    except ValueError:
        return engine.Choice(state="ambiguous", invalid_plan=True, reasons=["请缩小调度范围"])
    return choice


async def preflight(choice, refresh):
    """只并发确认技能仍可用，实际执行继续经过原有技能加载、应用权限和工具校验。"""
    from .dag_executor import execute

    if not choice.plan_json:
        return choice
    plan = Plan.model_validate(choice.plan_json)
    if not plan.steps or any(s.source_kind == "joint_metric" for s in plan.steps):
        return choice
    if any(not s.target.split("::")[-1] for s in plan.steps):
        try:
            validate(plan, await refresh())
        except ValueError:
            return engine.Choice(state="ambiguous", reasons=["目标授权已变化"])
        return choice

    async def confirm(step, parents):
        allowed = targets(await refresh())
        if step.target not in allowed:
            return {"outcome": "denied"}
        agent, skill = allowed[step.target]
        return {"outcome": "ok" if skill in agent.skills and not agent.joint_blocked else "denied"}

    result = await execute(plan, refresh, confirm, timeout=3)
    if result.outcome != "ok":
        return engine.Choice(state="ambiguous", reasons=["调度期间权限或来源发生变化，请重新确认"])
    return choice
