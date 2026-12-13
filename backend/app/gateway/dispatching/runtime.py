"""先构造当前用户能用的应用目录，再按问题选择智能体及其绑定的技能。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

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


def available_sources(rows):
    sources = {}
    for r in rows:
        if not r["permissions"] or r["kind"] == "web":
            continue
        tags = [r["name"], *r["config"].get("keywords", [])]
        for item in (r["published"] or {}).get("metrics", []):
            if "aggregate" in r["columns"].get((item.get("table"), item.get("field")), set()):
                tags.append(item["name"])
        sources[r["id"]] = tags
    return sources


async def catalog(request, lock=""):
    user = request.state.user
    uid = str(user.id)
    if getattr(user, "disabled", False):
        return []
    async with database._session_factory()() as db:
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
        rights = {}
        for aid in {e[1] for e in entries}:
            policy = await _policy(db, uid, aid)
            if not policy or not policy[0]:
                continue
            sources[aid] = available_sources(policy[2])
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
        result.append(engine.Agent(row.id, aid, cfg.display_name or row.name, " ".join([title, *(words or []), cfg.description])[:800], skills, reference, cfg.database_follow_up_context, sources[aid]))
    return result


async def plan(request, text, *, thread="", lock="", preview=False):
    uid = str(request.state.user.id)
    async with database._session_factory()() as db:
        cfg, version, _ = await manager.policy(db)
        if not preview and (not cfg.enabled or (not lock and not cfg.auto_agents)):
            return engine.Choice(state="off")
        previous = None
        if thread and cfg.inherit and not preview:
            previous = await db.scalar(sa.select(traces.c.context).where(traces.c.user_id == uid, traces.c.thread_id == thread, traces.c.created_at >= datetime.now(UTC) - timedelta(hours=6)).order_by(traces.c.created_at.desc()).limit(1))
        weights = await db.scalar(sa.select(models.c.weights).where(models.c.id == version)) if version else None
    agents = await catalog(request, lock)
    if previous and not any(a.id == previous.get("agent") and a.app == previous.get("app") and (not previous.get("skill") or previous["skill"] in a.skills) for a in agents):
        previous = None
    if weights:
        # 只把本轮可用标签送入分类器。旧版本的类别不能绕过解绑、停用或跨应用变更。
        labels = {label for a in agents for label in [a.id, *(a.id + "/" + k for k in a.skills)]}
        current_apps = {a.id: a.app for a in agents}
        weights = {**weights, "classes": {k: v for k, v in weights["classes"].items() if k in labels and weights["apps"].get(k.partition("/")[0]) == current_apps[k.partition("/")[0]]}}
    # 无薪资角色时不推荐薪酬技能。明确的工资问题仍交给获授权的人力应用，由查询层返回缺少权限的提示。
    if not lock and SALARY.search(text) and not any("payroll-report" in a.skills for a in agents):
        hr = [a for a in agents if a.app == "hr"]
        if len(hr) == len(agents) == 1:
            lock = hr[0].reference
    locked = next((a.id for a in agents if lock and a.reference == lock), "")
    choice = await asyncio.to_thread(engine.route, text, agents, model=weights, threshold=cfg.threshold, margin=cfg.margin, previous=previous, locked=locked, inherit=cfg.inherit)
    if not cfg.auto_skills and not preview:
        choice.skill = ""
        if choice.agent:
            choice.state = "agent"
    choice.version, choice.user, choice.thread = version, uid, thread
    choice.tracked = bool(agents)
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
    except Exception as exc:
        logger.warning("调度不可用，沿用用户原始入口，类型=%s", type(exc).__name__)
        return None


async def record(choice, run_id):
    if not choice or not choice.tracked:
        return
    try:
        async with database._session_factory().begin() as db:
            await db.execute(
                traces.insert().values(id=run_id, user_id=choice.user, thread_id=choice.thread, agent_id=choice.agent, skill=choice.skill, score=choice.score, version=choice.version, state=choice.state, context=choice.context())
            )
    except Exception as exc:
        logger.warning("未写入本轮调度结果，类型=%s", type(exc).__name__)
