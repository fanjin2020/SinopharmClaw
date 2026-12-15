"""先构造当前用户能用的应用目录，再按问题选择智能体及其绑定的技能。"""

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from time import perf_counter

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import federation, metrics
from app.gateway.applications.catalog import fresh_enough
from app.gateway.applications.runtime import SALARY, _policy
from app.gateway.authz import _route_authz_context
from app.gateway.data_sources import database
from app.gateway.data_sources.payroll import business_access
from app.gateway.dispatching import engine, manager
from deerflow.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization, skill_activation_allowed
from deerflow.config.agents_config import ASSIGNED_AGENT_PREFIX
from deerflow.config.app_config import get_app_config
from deerflow.persistence.agents.base import parse_agent_config
from deerflow.persistence.agents.grants import AgentGrantStore
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import app_agents, applications, member_apps
from deerflow.persistence.intelligence import joint_rules, terms
from deerflow.persistence.intelligence_router import models, traces
from deerflow.skills.storage import get_or_new_user_skill_storage
from deerflow.utils.messages import get_original_user_content_text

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
        if not policy[0].intersection(rule["roles"]) or (questions and not any(n in q for q in questions for n in names)):
            continue
        decision = await federation.choose(db, uid, aid, rule["name"], policy)
        if isinstance(decision, tuple) and decision[1].rule.name == rule["name"]:
            for name in names:
                result[name] = [part["source_id"] for part in rule["parts"]]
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
        rights = {}
        for aid in {e[1] for e in entries}:
            policy = await _policy(db, uid, aid)
            if not policy or not policy[0]:
                continue
            aliases = (await db.execute(sa.select(terms).where(terms.c.app_id == aid))).mappings().all() if policy[1] else []
            current = [r for r in policy[2] if fresh_enough(r)]
            sources[aid] = available_sources(current, aliases) if policy[1] else {}
            names[aid] = {r["id"]: r["name"] for r in current if r["id"] in sources[aid]}
            joints[aid] = await _joints(db, uid, aid, policy, questions)
            if aid == "hr":
                rights["payroll-report"] = await business_access(db, uid, payroll=True)
                rights["hr-organization-personnel-report"] = await business_access(db, uid)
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
                if any((name == k or name.startswith(k + "-v")) and (aid != "hr" or not rights.get(k)) for k in ("payroll-report", "hr-organization-personnel-report")):
                    continue
                skills[name] = descriptions[name]
        result.append(engine.Agent(row.id, aid, cfg.display_name or row.name, " ".join([title, *(words or []), cfg.description])[:800], skills, reference, cfg.database_follow_up_context, sources[aid], joints[aid], names[aid]))
    return result


async def plan(request, text, *, thread="", lock="", preview=False, previous_question="", model_id=""):
    start = perf_counter()
    uid = str(request.state.user.id)
    async with database.require_session_factory()() as db:
        cfg, version, _ = await manager.policy(db)
        if not preview and (not cfg.enabled or (not lock and not cfg.auto_agents)):
            return engine.Choice(state="off")
        previous = None
        if thread and cfg.inherit and not preview:
            previous = await db.scalar(sa.select(traces.c.context).where(traces.c.user_id == uid, traces.c.thread_id == thread, traces.c.created_at >= datetime.now(UTC) - timedelta(hours=6)).order_by(traces.c.created_at.desc()).limit(1))
        if preview and model_id:
            version = "" if model_id == "builtin" else model_id
        weights = await db.scalar(sa.select(models.c.weights).where(models.c.id == version)) if version else None
        if preview and version and not weights:
            raise ValueError("试问版本不存在，请刷新后重试")
    agents = await catalog(request, lock, (text, previous_question))
    if previous and not any(a.id == previous.get("agent") and a.app == previous.get("app") and (not previous.get("skill") or previous["skill"] in a.skills) for a in agents):
        previous = None
    # 无薪资角色时不推荐薪酬技能。明确的工资问题仍交给获授权的人力应用，由查询层返回缺少权限的提示。
    if not lock and SALARY.search(text) and not any("payroll-report" in a.skills for a in agents):
        hr = [a for a in agents if a.app == "hr"]
        if len(hr) == len(agents) == 1:
            lock = hr[0].reference
    locked = next((a.id for a in agents if lock and a.reference == lock), "")
    settings = dict(model=weights, threshold=cfg.threshold, margin=cfg.margin, inherit=cfg.inherit)
    if preview and previous_question and cfg.inherit:
        # 试问只在当前请求中回放上一轮，既不读取真实会话，也不创建聊天记录。
        prior = await asyncio.to_thread(engine.route, previous_question, agents, **settings)
        previous = prior.context() if prior.state in {"agent", "skill"} else None
    choice = await asyncio.to_thread(engine.route, text, agents, previous=previous, locked=locked, **settings)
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
    if not preview:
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
    if not text or text.startswith("/") or len(text) > 3000:
        return None
    try:
        from app.gateway.routers.agents import _require_agents_api_enabled

        _require_agents_api_enabled()
        async with asyncio.timeout(6):
            use_history = getattr(preferences, "chat_history_turns", None) != 0
            return await plan(request, text, thread=thread if use_history else "", lock=reference)
    except (HTTPException, TimeoutError, sa.exc.SQLAlchemyError, OSError, ValueError, database.DatabaseSourceError) as exc:
        logger.warning("调度不可用，沿用用户原始入口，类型=%s", type(exc).__name__)
        return None


async def record(choice, run_id):
    if not choice or not choice.tracked:
        return
    try:
        async with database.require_session_factory().begin() as db:
            await db.execute(
                traces.insert().values(id=run_id, user_id=choice.user, thread_id=choice.thread, agent_id=choice.agent, skill=choice.skill, score=choice.score, version=choice.version, state=choice.state, context=choice.context())
            )
    except (sa.exc.SQLAlchemyError, database.DatabaseSourceError) as exc:
        logger.warning("未写入本轮调度结果，类型=%s", type(exc).__name__)
