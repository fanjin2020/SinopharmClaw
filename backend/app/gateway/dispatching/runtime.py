"""先构造当前用户能用的应用目录，再按问题选择智能体及其绑定的技能。"""

import asyncio
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from random import random
from time import perf_counter

import sqlalchemy as sa
from fastapi import HTTPException

from app.enterprise.router_v3 import anchor_memory, rollout, routing
from app.gateway.applications import federation, metrics
from app.gateway.applications.catalog import fresh_enough
from app.gateway.applications.runtime import SALARY, _policy, _visible
from app.gateway.authz import _route_authz_context
from app.gateway.data_sources import database
from app.gateway.data_sources.access import business_access
from app.gateway.dispatching import engine, manager
from app.gateway.organization.result_scope import digest
from sinopharm.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization, skill_activation_allowed
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX
from sinopharm.config.app_config import get_app_config
from sinopharm.persistence.agents.base import parse_agent_config
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, applications, member_apps
from sinopharm.persistence.intelligence import joint_rules, terms
from sinopharm.persistence.intelligence_router import models, traces
from sinopharm.skills.storage import get_or_new_user_skill_storage
from sinopharm.tools.dispatch_intent import classify, needs_previous
from sinopharm.utils.messages import get_original_user_content_text

logger = logging.getLogger(__name__)


def enabled_skills(owner, user):
    # 从绑定人目录读取启用状态与公开描述，激活权限始终按实际提问账号计算。技能正文由运行层另行加载。
    config = get_app_config()
    context = _route_authz_context(user, is_internal=False)
    auth = resolve_skill_authorization(context, config)
    storage = get_or_new_user_skill_storage(owner, app_config=config)
    entries = {s.name: s.description for s in storage.load_skills(enabled_only=True)}
    allowed = filter_available_skills_by_authorization(set(entries), context=context, app_config=config, authorization=auth)
    return {k: (entries[k] or "")[:500] for k in (allowed or ()) if k in entries and skill_activation_allowed(auth, k)}


def _aliases(item):
    return [s for s in re.split(r"[,，、;；\s]+", item.get("aliases", "")) if len(s) > 1]


def _metrics(row):
    pub = row["published"] or {}
    items = pub.get("metrics", [])
    visible = set()
    for item in items:
        if item.get("formula"):
            continue
        table = item.get("table")
        meta = pub.get("tables", {}).get(table, {})
        if table not in row["permissions"] or not meta.get("enabled"):
            continue
        fields = [item.get("field"), item.get("time_key"), *(f.get("field") for f in item.get("filters", []))]
        if all(meta.get("fields", {}).get(k, {}).get("enabled") and "aggregate" in row["columns"].get((table, k), set()) for k in fields if k):
            visible.add(item["name"])
            yield item
    if any(item.get("formula") for item in items):
        # 复用已发布公式的依赖图，所有底层指标同时有权时才开放复合名称和别名。
        graph = metrics.Graph(items)
        for item in items:
            if item.get("formula") and set(graph.leaves(item["name"])) <= visible:
                yield item


def source_kind(row):
    """来源字典只证明字段已审核。内部接口还需在部署环境按来源编号明确标识。"""
    if row["kind"] == "web":
        return "web_reference"
    if row["kind"] == "api":
        internal = {k.strip() for k in os.getenv("SC_ROUTER_INTERNAL_API_IDS", "").split(",") if k.strip()}
        return "api" if row["published"] and row["id"] in internal else "external_api"
    return row["kind"]


def available_sources(rows, reviewed=()):
    """只用已发布且可见的字段说明。原始值、草稿与连接凭据不进入目录。"""
    sources = {}
    for r in rows:
        if not r["permissions"] or r["kind"] not in {"database", "api"}:
            continue
        tags = [r["name"], *r["config"].get("keywords", [])]
        pub = r["published"] or {}
        for table, meta in pub.get("tables", {}).items():
            if not meta.get("enabled") or table not in r["permissions"]:
                continue
            for key, info in meta.get("fields", {}).items():
                if info.get("enabled") and r["columns"].get((table, key)):
                    tags.extend([info.get("label", ""), *_aliases(info)])
        metrics = {m["name"]: m for m in _metrics(r)}
        for name, m in metrics.items():
            tags.extend([name, *_aliases(m)])
        if reviewed and metrics:
            signature = federation.signature(pub)
            tags.extend(t["alias"] for t in reviewed if t["source_id"] == r["id"] and t["signature"] == signature and t["metric"] in metrics)
        sources[r["id"]] = list(dict.fromkeys(t for t in tags if len(t) > 1 and t not in engine.GENERIC))
    return sources


async def _joints(db, uid, aid, policy, questions):
    """复用联合指标只读规划，校验每个来源的角色、公司、字典版本和字段权限，绝不执行取数。"""
    result = {}
    if not policy[1]:
        return result
    live = await db.scalars(sa.select(joint_rules.c.published).where(joint_rules.c.app_id == aid, joint_rules.c.published.is_not(None)))
    for item in live:
        rule = item["rule"]
        names = [rule["name"], *_aliases(rule)]
        if not policy[0].intersection(rule["roles"]):
            continue
        checks = [q for q in questions if any(name in q for name in names)] if questions else [rule["name"]]
        for phrase in checks:
            # 保留实际提问中的月份和分组，必要的统计条件也是权限检查的一部分。
            decision = await federation.choose(db, uid, aid, phrase, policy)
            if isinstance(decision, tuple) and decision[1].rule.name == rule["name"]:
                for name in names:
                    result[name] = [part["source_id"] for part in rule["parts"]]
                break
    return result


async def catalog(request, lock="", questions=()):
    user = request.state.user
    uid = str(user.id)
    if getattr(user, "disabled", False):
        return []
    async with database.require_session_factory()() as db:
        # 同一条授权查询同时覆盖账号直授、公司授权和应用全员。创建者也必须是有效应用成员。
        linked = AgentGrantStore._for_recipient(sa.select(AgentRow.id), uid).subquery()
        stmt = (
            sa.select(AgentRow, applications.c.id, applications.c.name, applications.c.keywords)
            .join(app_agents, app_agents.c.agent_id == AgentRow.id)
            .join(applications, applications.c.id == app_agents.c.app_id)
            .where(applications.c.id.in_(member_apps(uid)), sa.or_(AgentRow.user_id == uid, AgentRow.id.in_(sa.select(linked.c.id))))
            .order_by(AgentRow.id)
        )
        entries = (await db.execute(stmt)).all()
        sources = {}
        joints = {}
        names = {}
        kinds = {}
        signatures = {}
        blocked = set()
        rights = {}
        for aid in {e[1] for e in entries}:
            policy = await _policy(db, uid, aid)
            if not policy or not policy[0]:
                continue
            aliases = (await db.execute(sa.select(terms).where(terms.c.app_id == aid))).mappings().all() if policy[1] else []
            current = [r for r in policy[2] if fresh_enough(r)]
            sources[aid] = available_sources(current, aliases) if policy[1] else {}

            kinds[aid] = {}
            signatures[aid] = {"@scope": digest([sorted(policy[0]), sorted(r[0] for r in policy[1])])}
            for r in current:
                if not policy[1] or not _visible(r, policy[0]):
                    continue
                sid = r["id"]
                if r["kind"] == "web" or r["kind"] == "api" and not r["published"]:
                    sources[aid][sid] = [r["name"], *r["config"].get("keywords", [])]
                if sid not in sources[aid]:
                    continue
                kinds[aid][sid] = source_kind(r)
                signatures[aid][sid] = digest([kinds[aid][sid], federation.published_stamp(r), sorted(r["permissions"]), sorted((k, sorted(v)) for k, v in r["columns"].items())])
            names[aid] = {r["id"]: r["name"] for r in current if r["id"] in sources[aid]}
            # 命中已发布公式但底层鉴权失败时禁止把问题再拆分给模型。
            if questions and questions[0]:
                decision = await federation.choose(db, uid, aid, questions[0], policy)
                if decision is not None and not isinstance(decision, tuple):
                    blocked.add(aid)
            joints[aid] = await _joints(db, uid, aid, policy, questions)
            if questions and questions[0] and isinstance(decision, tuple) and not any(k in questions[0] for k in joints[aid]):
                # 联合指标服务还支持英文大小写和别名匹配。没有精确交集时宁可澄清。
                blocked.add(aid)
            if aid == "hr":
                rights["payroll-report"] = await business_access(db, uid, payroll=True)
                rights["hr-organization-personnel-report"] = await business_access(db, uid)
        from app.gateway.skill_studio.execution import catalog as studio_catalog

        published = await studio_catalog(db, uid, list(sources), automatic=True)
    owners = {}
    result = []
    for row, aid, title, words in entries:
        reference = row.name if uid == row.user_id else ASSIGNED_AGENT_PREFIX + row.id
        if lock and lock != reference:
            continue
        if aid not in sources:
            continue
        cfg = parse_agent_config(row.config or {}, row.name)
        capabilities = cfg.database_capabilities
        if not capabilities.data_query or not capabilities.auto_route:
            continue
        skills = {}
        if cfg.skills and capabilities.skill_guidance:
            if row.user_id not in owners:
                owners[row.user_id] = await asyncio.to_thread(enabled_skills, row.user_id, user)
            descriptions = owners[row.user_id]
            for name in cfg.skills:
                if name not in descriptions:
                    continue
                if any((engine.family(name) == k or name.startswith(k + "-v")) and (aid != "hr" or not rights.get(k)) for k in ("payroll-report", "hr-organization-personnel-report")):
                    continue
                skills[name] = descriptions[name]
        stamps = []
        asset_views = {}
        if capabilities.skill_guidance:
            for item in published:
                if item["agent_id"] == row.id:
                    body = item["body"]
                    skills[item["skill"]] = " ".join([body["title"], body["purpose"]])[:800]
                    asset_views[item["skill"]] = item.get("asset_view", "")
                    stamps.append(item["stamp"])
        result.append(
            engine.Agent(
                row.id,
                aid,
                cfg.display_name or row.name,
                " ".join([title, *(words or []), cfg.description])[:800],
                skills,
                reference,
                cfg.database_follow_up_context,
                sources[aid],
                joints[aid],
                names[aid],
                kinds[aid],
                {**signatures[aid], "@agent": digest([aid, row.id, skills, cfg.display_name, *sorted(stamps)])},
                aid in blocked,
                asset_views,
            )
        )
    return result


async def plan(request, text, *, thread="", lock="", preview=False, previous_question="", model_id="", history_limit=None, previous_questions=(), proposal=None):
    start = perf_counter()
    uid = str(request.state.user.id)
    async with database.require_session_factory()() as db:
        cfg, version, _ = await manager.policy(db)
        if not preview and (not cfg.enabled or (not lock and not cfg.auto_agents)):
            return engine.Choice(state="off")
        previous = None
        limit = cfg.history_limit if history_limit is None else min(cfg.history_limit, history_limit)
        if thread and cfg.inherit and limit and not preview:
            previous = await db.scalar(
                sa.select(traces.c.context)
                .where(traces.c.user_id == uid, traces.c.thread_id == thread, traces.c.created_at >= datetime.now(UTC) - timedelta(hours=cfg.history_hours))
                .order_by(traces.c.created_at.desc(), traces.c.id.desc())
                .limit(1)
            )
            if previous and (previous.get("cleared") or previous.get("depth", 0) >= limit):
                previous = None
        if preview and model_id:
            version = "" if model_id == "builtin" else model_id
        weights = await db.scalar(sa.select(models.c.weights).where(models.c.id == version)) if version else None
        if preview and version and not weights:
            raise ValueError("试问版本不存在，请刷新后重试")
    operation = classify(text)
    effective = operation.text if operation.kind == "correction" else text
    history = [*previous_questions, *([previous_question] if previous_question else [])][-limit:] if preview and cfg.inherit and limit else []
    agents = await catalog(request, lock, (effective, *history)) if proposal is None else proposal
    if proposal is not None:
        cfg = cfg.model_copy(update={"local_planner": False})
    anchor = sample = None
    shadow_id = ""
    if cfg.router_v3 and agents and cfg.auto_skills:
        async with database.require_session_factory().begin() as db:
            if cfg.learn_routes and operation.kind == "normal" and not needs_previous(text, engine.PERIOD.sub(" ", text)):
                anchor = await anchor_memory.lookup(db, agents, text, count=not preview and proposal is None)
                if not preview and proposal is None:
                    sample = await anchor_memory.linked_sample(db, text)
            if not preview and proposal is None and random() < 0.20:
                shadow_id = await db.scalar(sa.select(models.c.id).where(models.c.status == "shadow", models.c.parent_id == version))
    if previous and not any(a.id == previous.get("agent") and a.app == previous.get("app") and (not previous.get("skill") or previous["skill"] in a.skills) for a in agents):
        previous = None
    # 无薪资角色时不推荐薪酬技能。明确的工资问题仍交给获授权的人力应用，由查询层返回缺少权限的提示。
    if not lock and operation.kind not in {"cancel", "general"} and SALARY.search(effective) and not any(engine.family(skill) == "payroll-report" for a in agents for skill in a.skills):
        hr = [a for a in agents if a.app == "hr"]
        if len(hr) == len(agents) == 1:
            lock = hr[0].reference
    locked = next((a.id for a in agents if lock and a.reference == lock), "")
    for earlier in history:
        prior = await routing.select(earlier, agents, cfg, weights, locked=locked, previous=previous)
        previous = prior.context() if prior.state in {"agent", "skill"} else None
    choice = await routing.select(text, agents, cfg, weights, locked=locked, previous=previous, anchor=anchor)
    if choice.routing_tier in {"anchor", "stage2_slm"} or choice.routing_tier == "bge" and choice.state == "skill" or choice.tasks and cfg.router_v3:
        choice = await routing.preflight(choice, lambda: catalog(request, lock, (effective,)))
    if cfg.router_v3 and cfg.auto_compose and cfg.auto_skills and choice.tasks:
        from app.gateway.dispatching.composition import eligible

        choice.compose = eligible(choice)
        if choice.compose:
            choice.reasons.append("准备按已授权技能组合查询")
    if sample:
        choice.sample_id = sample["id"]
        choice.sample_revision = sample["revision"]
        choice.signatures = next((a.signatures for a in agents if a.id == choice.agent), {})
    if shadow_id:

        async def compare():
            # 只保存候选的结构和差异。旁路不执行技能，不写查询台账，不改变正式选择。
            async with database.require_session_factory()() as db:
                row = (await db.execute(sa.select(models.c.weights, models.c.engine_type).where(models.c.id == shadow_id, models.c.status == "shadow", models.c.parent_id == version))).first()
            if row and row.weights:
                alternative = await routing.select(text, agents, cfg, row.weights, previous=previous, locked=locked, anchor=anchor)
                summary = dict(plan=alternative.plan_json, invalid=alternative.invalid_plan, changed=alternative.plan_json != choice.plan_json, **rollout.participation(alternative, shadow_id, row.engine_type))
                # 只对在役旁路的单任务比较八特征排序，失败不得污染原候选的门禁结果。
                if choice.state == "skill" and choice.skill and not choice.tasks and operation.kind == "normal":
                    from app.enterprise.router_v3.experimental import shadow_summary

                    evidence = await shadow_summary(agents, text, choice, locked, previous)
                    if evidence:
                        summary["experimental"] = evidence
                return shadow_id, summary

        choice.shadow_version = shadow_id
        choice.shadow = compare
    if preview and choice.skill.startswith("studio-"):
        from app.gateway.skill_studio import release, slots
        from app.gateway.skill_studio.contracts import Blueprint

        try:
            candidate = await release.bound(uid, choice.app, choice.agent, choice.skill.removeprefix("studio-"), automatic=True)
            trial = await slots.preflight(uid, choice.app, Blueprint.model_validate(candidate["body"]), text)
            choice.reasons.append("执行预检通过 · " + trial.month + (" 至 " + trial.end_month if trial.end_month else "") + trial.comparison)
        except HTTPException as exc:
            choice.reasons.append("预检未通过 · " + str(exc.detail))
            choice.state = "clarify" if exc.status_code == 422 else "unmatched"
    if preview:
        names = {sid: name for a in agents for sid, name in a.source_names.items()}
        choice.source_names = [names[sid] for sid in choice.sources if sid in names]
    choice.elapsed_ms = round((perf_counter() - start) * 1000, 2)
    if not cfg.auto_skills and not preview:
        choice.skill = ""
        if choice.agent:
            choice.state = "agent"
    choice.version, choice.user, choice.thread = version, uid, thread
    choice.tracked = bool(agents)
    if not preview and proposal is None:
        if cfg.collect_signals and choice.tracked and thread and limit:
            current = next((a for a in agents if a.id == choice.agent and a.app == choice.app), None)
            if current:
                choice.signal_stamp = digest([uid, thread, text.strip(), current.signatures])
        from app.gateway.operations import window

        window.decision(choice.state in {"agent", "skill"}, choice.elapsed_ms)
    return choice


async def admit(request, message, thread, reference, *, preferences=None):
    """仅调度新提交的网页文本。手动选技能、附件、斜杠命令和重放都沿用原流程。"""
    if not message or not isinstance(message.content, str) and not isinstance(message.content, list):
        return None
    if any(message.additional_kwargs.get(k) for k in ("skill_references", "referenced_message_contexts", "human_input_response", "files")):
        return None
    text = get_original_user_content_text(message.content, message.additional_kwargs).strip()
    if "sc_dispatch_choice" in message.additional_kwargs:
        from app.gateway.routers.agents import _require_agents_api_enabled

        from .choices import consume

        _require_agents_api_enabled()
        # 卡片已失效时明确中止。禁止重新猜测一个不同的目标继续执行。
        return await consume(request, text, thread, reference, message.additional_kwargs["sc_dispatch_choice"], use_history=getattr(preferences, "chat_history_turns", None) != 0)
    if text.startswith("/studio-"):
        from app.gateway.routers.agents import _require_agents_api_enabled
        from app.gateway.skill_studio.execution import manual

        if len(text) > 3000:
            raise HTTPException(422, "技能请求过长。")
        _require_agents_api_enabled()
        if text.startswith("/studio-confirm "):
            from app.gateway.skill_studio.followup import confirm

            return await confirm(str(request.state.user.id), thread, reference, text, getattr(preferences, "chat_history_turns", None))
        choice = await manual(request, text, reference)
        choice.thread = thread
        return choice
    if not text or text.startswith("/") or len(text) > 3000:
        return None
    try:
        from app.gateway.routers.agents import _require_agents_api_enabled

        _require_agents_api_enabled()
        async with asyncio.timeout(6):
            use_history = getattr(preferences, "chat_history_turns", None) != 0
            if not use_history:
                return await plan(request, text, thread="", lock=reference)
            return await plan(request, text, thread=thread, lock=reference, history_limit=getattr(preferences, "chat_history_turns", None))
    except (HTTPException, TimeoutError, sa.exc.SQLAlchemyError, OSError, ValueError, database.DatabaseSourceError) as exc:
        logger.warning("调度不可用，沿用用户原始入口，类型=%s", type(exc).__name__)
        return None


async def record(choice, run_id):
    if not choice or not choice.tracked:
        return
    context = choice.context()
    if choice.signal_stamp:
        context["signal_stamp"] = choice.signal_stamp
    context.update(inherited=choice.inherited, operation=choice.operation, composed=choice.compose, invalid_plan=choice.invalid_plan)
    if choice.sample_id:
        context.update(sample_id=choice.sample_id, sample_revision=choice.sample_revision, signatures=choice.signatures, inherited=choice.inherited)
    try:
        async with database.require_session_factory().begin() as db:
            await db.execute(
                traces.insert().values(
                    id=run_id,
                    user_id=choice.user,
                    thread_id=choice.thread,
                    agent_id=choice.agent,
                    skill=choice.skill,
                    score=choice.score,
                    version=choice.version,
                    state=choice.state,
                    failure_type="INVALID_PLAN" if choice.invalid_plan else "",
                    context=context,
                    plan_json=choice.plan_json,
                    # 先记录抽中的样本。超时、队列已满或中途重启均不能把缺失的对比当成通过。
                    shadow_version=choice.shadow_version,
                    shadow_plan_json=_incomplete(choice, "pending") if choice.shadow_version else None,
                    routing_tier=choice.routing_tier,
                    l0_retries=choice.l0_retries,
                    elapsed_ms=choice.elapsed_ms,
                    inherited=choice.inherited,
                )
            )
        if choice.signal_stamp or choice.operation in {"cancel", "selection", "follow"}:
            from .behavior import observe

            await observe(choice, run_id)
        if choice.shadow_version:
            if choice.shadow and len(_comparisons) < 8:
                task = asyncio.create_task(_compare(choice, run_id, choice.shadow))
                _comparisons.add(task)
                task.add_done_callback(_comparisons.discard)
            else:
                await _save_comparison(choice, run_id, _incomplete(choice, "skipped"))
    except (sa.exc.SQLAlchemyError, database.DatabaseSourceError) as exc:
        logger.warning("未写入本轮调度结果，类型=%s", type(exc).__name__)
    finally:
        # 旁路任务接管临时输入后，受信读取器无需保留用户问题的闭包。
        choice.shadow = None


_comparisons = set()


def _incomplete(choice, status):
    # 未完成时只有正式路由给出的应用和题型可供诊断，绝不算作候选实际参与。
    return dict(rollout.participation(choice, choice.shadow_version, ""), status=status, rule_hit=None, ranked=False)


async def _save_comparison(choice, run_id, plan):
    async with database.require_session_factory().begin() as db:
        await db.execute(traces.update().where(traces.c.id == run_id, traces.c.user_id == choice.user, traces.c.version == choice.version, traces.c.shadow_version == choice.shadow_version).values(shadow_plan_json=plan))


async def _compare(choice, run_id, compare):
    plan = _incomplete(choice, "failed")
    try:
        async with asyncio.timeout(5):
            outcome = await compare()
            if outcome and outcome[0] == choice.shadow_version:
                plan = dict(outcome[1], status="complete")
    except TimeoutError:
        plan = _incomplete(choice, "timeout")
    except Exception as exc:
        logger.warning("旁路对比失败，类型=%s", type(exc).__name__)
    try:
        async with asyncio.timeout(5):
            await _save_comparison(choice, run_id, plan)
    except (sa.exc.SQLAlchemyError, database.DatabaseSourceError, TimeoutError) as exc:
        logger.warning("旁路结果未能落库，保留待处理状态，类型=%s", type(exc).__name__)
