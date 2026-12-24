"""在生成时记录业务权限指纹，历史读、引用与导出使用同一校验。"""

import asyncio
import hashlib
import json

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import disclosure
from app.gateway.auth_disabled import is_explicit_production_environment
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from sinopharm.config.app_config import peek_loaded_app_config
from sinopharm.persistence.applications import app_sources, applications, member_apps
from sinopharm.persistence.engine import get_engine
from sinopharm.persistence.governance import fields, policies, results
from sinopharm.persistence.organization.access import department_ids
from sinopharm.persistence.organization.business import business_roles, employee_accounts
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.role_scope import assigned_roles, role_resources
from sinopharm.persistence.user.model import UserRow


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


async def current(db, uid, aid, *, linked=True):
    if not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid, UserRow.disabled.is_(False), employment_ok(uid))):
        return None
    if not aid or not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
        return None
    roles = [tuple(r) for r in await db.execute(sa.select(business_roles.c.id, business_roles.c.people_access, business_roles.c.payroll_access).where(business_roles.c.id.in_(assigned_roles(uid, aid))).order_by(business_roles.c.id))]
    resources = [tuple(r) for r in await db.execute(sa.select(role_resources).where(role_resources.c.role_id.in_([r[0] for r in roles])).order_by(*role_resources.c))]
    columns = [tuple(r) for r in await db.execute(sa.select(fields).where(fields.c.role_id.in_([r[0] for r in roles])).order_by(fields.c.role_id, fields.c.source_id, fields.c.table_key))]
    keys = ["user/" + uid, *["role/" + r[0] for r in roles]]
    rules = dict((await db.execute(sa.select(policies).where(policies.c.key.in_(keys)))).all())
    sources = app_sources.c
    # 自动刷新草稿不影响历史权限，仅比较发布版本。
    published = {key: digest([enabled, {k: v for k, v in (pub or {}).items() if k != "scanned_at"}]) for key, enabled, pub in await db.execute(sa.select(sources.id, sources.enabled, sources.published).where(sources.app_id == aid))}
    # 只展开一层已发布联合指标。输入限定为来源基础或复合指标，禁止应用之间循环借权。
    if linked:
        from sinopharm.persistence.intelligence import joint_rules

        ids = {r[0] for r in roles}
        targets = set()
        for key, item in await db.execute(sa.select(joint_rules.c.id, joint_rules.c.published).where(joint_rules.c.app_id == aid, joint_rules.c.published.is_not(None))):
            if ids.intersection(item["rule"]["roles"]):
                published["joint/" + key] = digest(item)
                targets.update(p["app_id"] for p in item["rule"]["parts"] if p["app_id"] != aid)
        for target in sorted(targets):
            published["linked/" + target] = digest(await current(db, uid, target, linked=False))
    return dict(
        employee=await db.scalar(sa.select(employee_accounts.c.record_id).where(employee_accounts.c.user_id == uid)),
        departments=sorted(set(await db.scalars(department_ids(uid)))),
        roles=digest(roles),
        resources=digest([resources, columns]),
        rules=rules,
        sources=published,
    )


def agent_scope(config):
    """仅比较权限相关配置。修改说明、排序或模型参数不会使旧结果失效。"""
    return digest(
        {
            "owner": getattr(config, "_assigned_owner_id", None),
            "sources": sorted(set(config.database_source_ids)),
            "skills": sorted(set(config.skills)) if config.skills is not None else None,
            "guidance": config.database_capabilities.skill_guidance,
        }
    )


def denied():
    return HTTPException(403, "原业务结果的权限已变化或无法核实，请新建会话按当前权限重新查询。")


def history_store_expected() -> bool:
    """已启用持久化的网关不能因会话工厂暂时不可用而退回内存模式。"""
    config = peek_loaded_app_config()
    backend = getattr(getattr(config, "database", None), "backend", None)
    return get_engine() is not None or backend in ("postgres", "sqlite") or is_explicit_production_environment()


async def uses_protected_source(db, aid, recorded, configured, releases=()):
    source = app_sources.c
    stmt = sa.select(source.app_id, source.id, source.config, source.published)
    if recorded is not None:
        if not recorded:
            return False
        stmt = stmt.where(source.id.in_({sid for _, sid in recorded}))
    else:
        stmt = stmt.where(source.app_id == aid)
        if configured:
            stmt = stmt.where(source.id.in_(configured))
    rows = await db.execute(stmt)
    known = {(app, sid): disclosure.protected_source(config, published) for app, sid, config, published in rows}
    if recorded is not None:
        return any(known.get((app, sid), True) for app, sid in recorded)
    if any(known.values()):
        return True
    if not releases:
        return False
    from sinopharm.persistence.intelligence import joint_rules

    joints = joint_rules.c
    published = list(await db.scalars(sa.select(joints.published).where(joints.app_id == aid, joints.id.in_(releases))))
    if len(published) != len(releases) or any(item is None for item in published):
        return True
    parts = {(part["app_id"], part["source_id"]) for item in published for part in item["rule"]["parts"]}
    return await uses_protected_source(db, aid, parts, ())


async def authorize_history(thread_id, uid, *, run_id=None, required=False, export=False, executing=False, report_text=None, report_format=None, report_charts=(), log_export=True):
    try:
        await _check_history(thread_id, uid, run_id=run_id, required=required, export=export, executing=executing, report_text=report_text, report_format=report_format, report_charts=report_charts, log_export=log_export)
    except sa.exc.SQLAlchemyError:
        raise HTTPException(503, "暂时无法核实历史数据权限，请稍后重试。") from None


async def _check_history(thread_id, uid, *, run_id, required, export, executing, report_text, report_format, report_charts, log_export):
    factory = database.get_session_factory()
    if not uid and required:
        raise denied()
    if factory is None:
        if history_store_expected():
            raise HTTPException(503, "历史权限存储暂不可用，请稍后重试。")
        if required:
            raise denied()
        return
    from app.gateway.services import _load_scope_agent_config

    async with factory.begin() as db:
        # 先按原会话和运行定位授权记录，再校验调用者。按空账号过滤会把受保护记录误判成普通聊天。
        q = sa.select(results).where(results.c.thread_id == thread_id)
        if run_id:
            q = q.where(results.c.run_id == run_id)
        rows = (await db.execute(q)).mappings().all()
        if required and not rows:
            raise denied()
        cache = {}
        agents = {}
        available = {}
        used_apps = set()
        used_sources = set()
        complete = True
        # 一个运行只保存一条记录。组合查询的每个智能体与技能都必须通过历史复核。
        expanded = []
        for row in rows:
            saved = dict(row["scope"])
            additional = saved.pop("bindings", [])
            expanded.append({**row, "scope": saved})
            for extra in additional:
                expanded.append({**row, "app_id": extra["app_id"], "agent": extra["agent"], "scope": extra["scope"]})
        for row in expanded:
            if not uid or row["user_id"] != str(uid) or not row["app_id"] or row["scope"].get("legacy"):
                raise denied()
            aid = row["app_id"]
            if row["agent"] not in agents:
                config = await _load_scope_agent_config(assistant_id=row["agent"], user_id=str(uid))
                if not config or not config.database_capabilities.data_query or (getattr(config, "_application_id", None) or "") != aid:
                    raise denied()
                agents[row["agent"]] = (aid, config)
            original_app, config = agents[row["agent"]]
            if original_app != aid:
                raise denied()
            if aid not in cache:
                cache[aid] = await current(db, str(uid), aid)
            # 不修改缓存。一个会话可能引用同一应用的不同智能体。
            saved = dict(row["scope"])
            # 查询留痕与权限指纹分开。旧结果只知道主应用，不将全部有权访问的应用冒充为实际来源。
            used_apps.add(aid)
            complete = complete and "used_sources" in saved
            recorded = saved.pop("used_sources", None)
            previous_policy = saved.pop("disclosure_policy", None)
            if previous_policy != disclosure.POLICY_VERSION:
                releases = [key.removeprefix("joint/") for key in saved.get("sources", {}) if key.startswith("joint/")]
                if await uses_protected_source(db, aid, recorded, config.database_source_ids, releases):
                    raise denied()
            for source_app, source_id in recorded or ():
                used_apps.add(source_app)
                used_sources.add(source_id)
            if "agent_scope" in saved and saved.pop("agent_scope") != agent_scope(config):
                raise denied()
            # 技能所有者控制启停，调用人的授权决定能否使用。每次读历史都重新核验。
            studio = saved.pop("studio", None)
            if studio:
                from app.gateway.skill_studio import release

                item = await release.resolve(db, str(uid), aid, studio["agent"], studio["key"], history=None if executing else studio)
                if item["stamp"] != studio["stamp"]:
                    raise denied()
                if item.get("protected") and previous_policy != disclosure.POLICY_VERSION:
                    raise denied()
                if export and (not item["export_allowed"] or not report_text or studio.get("export_proof") != digest([report_text, report_charts]) or report_format not in config.database_capabilities.export_formats):
                    raise denied()
                if executing:
                    from app.gateway.skill_studio import delivery
                    from app.gateway.skill_studio.contracts import Blueprint

                    await delivery.check(db, aid, Blueprint.model_validate(item["body"]), studio["month"])
            skill = saved.pop("selected_skill", None)
            skill_names = set(saved.pop("used_skills", []))
            if skill:
                skill_names.add(skill)
            if skill_names:
                from app.gateway.dispatching.runtime import enabled_skills

                if not config.database_capabilities.skill_guidance or not skill_names <= set(config.skills or ()):
                    raise denied()
                owner = getattr(config, "_assigned_owner_id", None) or str(uid)
                if owner not in available:
                    viewer = await db.get(UserRow, str(uid))
                    if viewer is None or viewer.disabled:
                        raise denied()
                    available[owner] = await asyncio.to_thread(enabled_skills, owner, viewer)
                if not skill_names <= set(available[owner]):
                    raise denied()
            if not cache[aid] or cache[aid] != saved:
                raise denied()
        if rows and export and log_export:
            await audit(db, "导出授权通过", run_id or thread_id, actor_id=uid, account=str(uid), app_ids=sorted(used_apps), source_ids=sorted(used_sources), source_history_complete=complete)


async def record_studio_export(run_id, uid, stamp, report_text, report_charts):
    """保存已核验正文与图表的摘要，导出时重新核对同一结果和当前权限。"""
    async with database.require_session_factory().begin() as db:
        where = sa.and_(results.c.run_id == run_id, results.c.user_id == str(uid))
        scope = await db.scalar(sa.select(results.c.scope).where(where).with_for_update())
        if not scope or scope.get("studio", {}).get("stamp") != stamp:
            raise denied()
        snapshot = {**scope["studio"], "export_proof": digest([report_text, report_charts])}
        await db.execute(results.update().where(where).values(scope={**scope, "studio": snapshot}))


async def record_sources(db, run_id, uid, aid, sources, *, reference=None, skill=None, position=None, skills=()):
    """在成功查询的审计事务内登记来源。运行编号来自网关，来源取自执行计划。"""
    # 先写入审计记录后再调用本函数，SQLite 此时已持有写锁。PostgreSQL 按运行行串行合并并发取数。
    where = sa.and_(results.c.run_id == run_id, results.c.user_id == str(uid))
    row = (await db.execute(sa.select(results.c.app_id, results.c.agent, results.c.scope).where(where).with_for_update())).first()
    if not row:
        raise denied()
    root = row.scope
    entries = [dict(app_id=row.app_id, agent=row.agent, scope=root), *root.get("bindings", [])]
    # 同一应用的不同智能体或技能各自记录来源。身份不明确时停止交付。
    if position is not None:
        entries = entries[position : position + 1] if position >= 0 else []
    candidates = [e["scope"] for e in entries if e["app_id"] == aid and (reference is None or e["agent"] == reference) and (skill is None or e["scope"].get("selected_skill") == skill)]
    if len(candidates) != 1 or "used_sources" not in candidates[0]:
        raise denied()
    snapshot = candidates[0]
    used = {tuple(pair) for pair in snapshot["used_sources"]}
    for app_id, source_id in sources:
        if not source_id or (app_id != aid and "linked/" + app_id not in snapshot["sources"]):
            raise denied()
        used.add((app_id, source_id))
    snapshot["used_sources"] = sorted(used)
    if skills:
        snapshot["used_skills"] = sorted(set(snapshot.get("used_skills", ())).union(skills))
    await db.execute(results.update().where(where).values(scope=root))


async def freeze(run_id, thread_id, uid, reference, aid, *, config=None, skill=None, bindings=(), studio=None):
    async with database.require_session_factory().begin() as db:
        scope = await current(db, uid, aid)
        if scope is None:
            raise denied()
        scope["used_sources"] = []
        scope["disclosure_policy"] = disclosure.POLICY_VERSION
        if config is not None:
            scope["agent_scope"] = agent_scope(config)
        if studio:
            scope["studio"] = studio
        elif skill:
            scope["selected_skill"] = skill
        if bindings:
            scope["bindings"] = []
            for other_ref, other_app, other_skill, other_config in bindings:
                attached = await current(db, uid, other_app)
                if not attached or not other_skill or getattr(other_config, "_application_id", None) != other_app:
                    raise denied()
                attached.update(used_sources=[], disclosure_policy=disclosure.POLICY_VERSION, agent_scope=agent_scope(other_config), selected_skill=other_skill)
                scope["bindings"].append(dict(agent=other_ref, app_id=other_app, scope=attached))
        await db.execute(results.insert().values(run_id=run_id, thread_id=thread_id, user_id=uid, app_id=aid, agent=reference, scope=scope))
        await audit(db, "业务会话授权", run_id, actor_id=uid, account=uid, app_id=aid, department_count=len(scope["departments"]))
