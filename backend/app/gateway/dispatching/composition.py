"""为一次组合查询绑定真实账号。每一步由已授权的 Skill 发起，不接受调用人提供的应用、来源和执行器。"""

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import HTTPException

from app.enterprise.router_v3.dag_executor import Result, execute
from app.enterprise.router_v3.schemas import Plan, targets, validate
from app.gateway.applications import analysis, planner
from app.gateway.applications import runtime as apps
from app.gateway.data_sources import database
from app.gateway.organization import result_scope
from app.gateway.organization.controls import audit
from deerflow.config.browser_run_preferences import MAX_SKILL_CONTEXT_KIB
from deerflow.persistence.applications import app_sources
from deerflow.tools.hr_routing import decide_turn


def eligible(choice):
    """只自动组合可以对应到本轮独立子句的内部只读技能，外部引用及联合公式走原有专门入口。"""
    if choice.state != "multi_task" or not choice.plan_json or choice.invalid_plan:
        return False
    plan = Plan.model_validate(choice.plan_json)
    if not 2 <= len(plan.steps) == len(choice.parts):
        return False
    for step, text in zip(plan.steps, choice.parts, strict=True):
        app, _, skill = step.target.split("::")
        if not skill or decide_turn(text).kind in {"personal", "rewrite", "recall", "export"}:
            return False
        # 具名来源必须与本轮子句一起出现。仅内置人力汇总允许通过既有读取器取数。
        if step.source_kind == "skill":
            if app != "hr":
                return False
        elif step.source_kind not in {"database", "api"} or not step.source_id or not text:
            return False
    return True


async def execute_bound(plan, queries, refresh, read):
    """完整映射通过后再执行，失败时整轮丢弃。依赖只表示先后，不把一家应用的数据转发给另一家。"""
    by_id = {q.step_id: q for q in queries}
    if len(queries) != len(by_id) or set(by_id) != {s.step_id for s in plan.steps}:
        return Result("condition")

    async def invoke(step, parents):
        data = await read(step, by_id[step.step_id])
        if not data or data.get("error"):
            return {"outcome": "denied"}
        if not any(data.get(k) for k in ("summary", "values", "rows", "totals")):
            return {"outcome": "no_data"}
        return {"outcome": "ok", "data": data}

    return await execute(plan, refresh, invoke, timeout=25)


async def _published(uid, aid, step, text, run_id):
    """由原始子句匹配发布指标，直接使用授权后的结构化聚合，绝不调用试算答复。"""
    if not step.source_id or not text:
        raise PermissionError()
    async with database.require_session_factory()() as db:
        decision = await apps._choose(db, uid, aid, text, "data", None, only=step.source_id)
        if not isinstance(decision, tuple):
            raise PermissionError()
        row, fields, scope = decision
        if row["id"] != step.source_id or not isinstance(fields, planner.Plan) or row["kind"] != step.source_kind or not scope:
            raise PermissionError()
        row = dict(row)
        row["secret"] = await db.scalar(sa.select(app_sources.c.secret).where(app_sources.c.id == step.source_id, app_sources.c.app_id == aid))
    from app.gateway.operations import window

    async with asyncio.timeout(15) as deadline:
        with window.query(deadline):
            data = await analysis.collect(row, fields, scope)
    async with database.require_session_factory().begin() as db:
        fresh = await apps._choose(db, uid, aid, text, "data", None, only=step.source_id)
        if not isinstance(fresh, tuple) or fresh[0]["id"] != step.source_id or fresh[0]["revision"] != row["revision"] or fresh[0]["columns"] != row["columns"] or fresh[1:] != decision[1:]:
            raise PermissionError()
        await audit(db, "组合技能只读查询", run_id, actor_id=uid, app_id=aid, source_id=step.source_id)
        await result_scope.record_sources(db, run_id, uid, aid, [(aid, step.source_id)])
    values = []
    for period in analysis.windows(fields):
        for name, groups in data[(period.start, period.end)].items():
            for group, value in groups.items():
                if value is None or fields.threshold and not analysis.OPS[fields.threshold[0]](value, fields.threshold[1]):
                    continue
                cell = dict(metric=name, period=period.label, group=group, value=str(value))
                if period.comparison:
                    prior = period.baseline()
                    old = data[(prior.start, prior.end)][name].get(group)
                    cell["baseline"] = str(old) if old is not None else None
                values.append(cell)
    return {"values": values}


@dataclass
class BoundPlan:
    uid: str
    thread: str
    plan: Plan
    bindings: list
    parts: list = field(repr=False)
    guidance: str = field(repr=False)
    refresh: object = field(repr=False)
    signature: dict = field(repr=False)
    run_id: str = ""
    receipt: str = ""
    started: bool = False

    async def checked(self):
        agents = await self.refresh()
        validate(self.plan, agents, executable=True)
        allowed = targets(agents)
        if any(allowed[s.target][0].signatures != self.signature[s.step_id] for s in self.plan.steps):
            raise PermissionError()
        return agents

    async def verify(self, content):
        if not self.receipt or hashlib.sha256(content.encode()).hexdigest() != self.receipt:
            return False
        try:
            await self.checked()
            await result_scope.authorize_history(self.thread, self.uid, run_id=self.run_id, required=True)
        except (ValueError, HTTPException, PermissionError):
            return False
        return True

    async def query(self, queries, run_id):
        from app.gateway.services import _prepare_hr_database_reader

        fail = '{"error":"组合查询未完整通过授权、执行或结果校验，已丢弃本轮数据。"}'
        if not run_id or self.started:
            return fail
        self.run_id = run_id
        self.started = True
        within = {s.step_id: (binding, text) for s, binding, text in zip(self.plan.steps, self.bindings, self.parts, strict=True)}

        async def read(step, query):
            (reference, aid, _, _), part = within[step.step_id]
            await result_scope.authorize_history(self.thread, self.uid, run_id=run_id, required=True)
            if query.action == "metric":
                return await _published(self.uid, aid, step, part, run_id)
            if aid != "hr" or step.source_kind != "skill":
                raise PermissionError()
            reader = _prepare_hr_database_reader(reference, self.uid, self.thread)
            reader.run_id = run_id
            if await reader.application_route(part, "data"):
                raise PermissionError()
            return await reader(query.aggregate())

        outcome = await execute_bound(self.plan, queries, self.checked, read)
        if outcome.outcome != "ok" or outcome.external_ref_blocks:
            return fail
        raw = json.dumps({"blocks": outcome.internal_data_blocks}, ensure_ascii=False, default=str, allow_nan=False)
        if len(raw.encode()) > 256 * 1024:
            return fail
        self.receipt = hashlib.sha256(raw.encode()).hexdigest()
        return raw if await self.verify(raw) else fail


async def prepare(choice, uid, thread, preferences):
    """重新按登录人核对全部目标，再按各自创建者查找正文。能力说明不能扩展可调用工具。"""
    from app.gateway.deps import get_local_provider
    from app.gateway.dispatching.runtime import catalog
    from app.gateway.services import _load_scope_agent_config
    from deerflow.agents.lead_agent.prompt import load_bound_skill_guidance
    from deerflow.config.app_config import get_app_config

    async def refresh():
        user = await get_local_provider().get_user(uid)
        if user is None or user.disabled:
            raise PermissionError()
        return await catalog(SimpleNamespace(state=SimpleNamespace(user=user)), questions=tuple(choice.parts))

    agents = await refresh()
    plan = validate(Plan.model_validate(choice.plan_json), agents, executable=True)
    directory = targets(agents)
    bindings = []
    instructions = []
    signatures = {}
    budget = preferences.skill_context_bytes or MAX_SKILL_CONTEXT_KIB * 1024
    config = get_app_config()
    for step in plan.steps:
        agent, skill = directory[step.target]
        if skill.startswith("studio-"):
            raise PermissionError()
        cfg = await _load_scope_agent_config(assistant_id=agent.reference, user_id=uid)
        if budget <= 0 or not cfg or getattr(cfg, "_application_id", None) != agent.app or not cfg.database_capabilities.data_query or not cfg.database_capabilities.skill_guidance or skill not in (cfg.skills or ()):
            raise PermissionError()
        owner = getattr(cfg, "_assigned_owner_id", None) or uid
        _, docs, large = await asyncio.to_thread(load_bound_skill_guidance, {skill}, app_config=config, user_id=owner, max_context_bytes=budget)
        if large or not docs.get(skill):
            raise PermissionError()
        budget -= len(docs[skill].encode())
        if budget < 0:
            raise PermissionError()
        signatures[step.step_id] = agent.signatures.copy()
        bindings.append((agent.reference, agent.app, skill, cfg))
        kind = "仅允许已发布指标 metric" if step.source_id else "仅允许结构化人力汇总"
        instructions.append(f"{step.step_id} · {agent.name} · {skill} · {kind} · 依赖 {','.join(step.depends_on) or '无'}\n{docs[skill]}")
    if choice.inherited:
        instructions.append("当前可继承的条件 " + " ".join([choice.period, choice.company, choice.group]))
    return BoundPlan(uid, thread, plan, bindings, choice.parts, "\n\n".join(instructions), refresh, signatures)
