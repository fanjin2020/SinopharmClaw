"""在生成时记录业务权限指纹，历史读、引用与导出使用同一校验。"""

import asyncio
import hashlib
import json

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from deerflow.persistence.applications import app_sources, company_ids, member_apps
from deerflow.persistence.governance import fields, policies, results
from deerflow.persistence.organization.business import business_roles, employee_accounts
from deerflow.persistence.organization.employment import employment_ok
from deerflow.persistence.organization.role_scope import assigned_roles, role_resources
from deerflow.persistence.user.model import UserRow


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


async def current(db, uid, aid, *, linked=True):
    if not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid, UserRow.disabled.is_(False), employment_ok(uid))):
        return None
    if aid and aid not in set(await db.scalars(member_apps(uid))):
        return None
    roles = [tuple(r) for r in await db.execute(sa.select(business_roles.c.id, business_roles.c.people_access, business_roles.c.payroll_access).where(business_roles.c.id.in_(assigned_roles(uid, aid or "hr"))).order_by(business_roles.c.id))]
    resources = [tuple(r) for r in await db.execute(sa.select(role_resources).where(role_resources.c.role_id.in_([r[0] for r in roles])).order_by(*role_resources.c))]
    columns = [tuple(r) for r in await db.execute(sa.select(fields).where(fields.c.role_id.in_([r[0] for r in roles])).order_by(fields.c.role_id, fields.c.source_id, fields.c.table_key))]
    keys = ["user/" + uid, *["role/" + r[0] for r in roles]]
    rules = dict((await db.execute(sa.select(policies).where(policies.c.key.in_(keys)))).all())
    sources = app_sources.c
    # 自动刷新草稿不影响历史权限，仅比较发布版本。
    published = {key: digest([enabled, {k: v for k, v in (pub or {}).items() if k != "scanned_at"}]) for key, enabled, pub in await db.execute(sa.select(sources.id, sources.enabled, sources.published).where(sources.app_id == aid))}
    # 只展开一层已发布联合指标。输入限定为来源基础或复合指标，禁止应用之间循环借权。
    if linked and aid:
        from deerflow.persistence.intelligence import joint_rules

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
        companies=sorted(set(await db.scalars(company_ids(uid)))),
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


async def authorize_history(thread_id, uid, *, run_id=None, required=False, export=False):
    factory = database.get_session_factory()
    if not uid or not factory:
        if required:
            raise denied()
        return
    from app.gateway.services import _load_scope_agent_config

    async with factory.begin() as db:
        q = sa.select(results).where(results.c.thread_id == thread_id, results.c.user_id == str(uid))
        if run_id:
            q = q.where(results.c.run_id == run_id)
        rows = (await db.execute(q)).mappings().all()
        if required and not rows:
            raise denied()
        cache = {}
        agents = {}
        available = {}
        for row in rows:
            if row["scope"].get("legacy"):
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
            if "agent_scope" in saved and saved.pop("agent_scope") != agent_scope(config):
                raise denied()
            # 技能所有者控制启停，调用人的授权决定能否使用。每次读历史都重新核验。
            skill = saved.pop("selected_skill", None)
            if skill:
                from app.gateway.dispatching.runtime import enabled_skills

                if not config.database_capabilities.skill_guidance or skill not in (config.skills or ()):
                    raise denied()
                owner = getattr(config, "_assigned_owner_id", None) or str(uid)
                if owner not in available:
                    viewer = await db.get(UserRow, str(uid))
                    if viewer is None or viewer.disabled:
                        raise denied()
                    available[owner] = await asyncio.to_thread(enabled_skills, owner, viewer)
                if skill not in available[owner]:
                    raise denied()
            if not cache[aid] or cache[aid] != saved:
                raise denied()
        if rows and export:
            await audit(db, "导出授权通过", run_id or thread_id, actor_id=uid, 账号=str(uid), 应用=rows[0]["app_id"])


async def freeze(run_id, thread_id, uid, reference, aid, *, config=None, skill=None):
    async with database._session_factory().begin() as db:
        scope = await current(db, uid, aid or "")
        if scope is None:
            raise denied()
        if config is not None:
            scope["agent_scope"] = agent_scope(config)
        if skill:
            scope["selected_skill"] = skill
        await db.execute(results.insert().values(run_id=run_id, thread_id=thread_id, user_id=uid, app_id=aid or "", agent=reference, scope=scope))
        await audit(db, "业务会话授权", run_id, actor_id=uid, 账号=uid, 应用=aid, 公司数量=len(scope["companies"]))
