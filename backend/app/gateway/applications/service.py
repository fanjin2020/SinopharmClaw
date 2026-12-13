"""集中维护应用、成员和数据连接。凭据只进入加密列，不能通过管理接口读回。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from itertools import batched
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import catalog, execute
from app.gateway.applications.contracts import EXTERNAL_DATABASES, Application, Knowledge, Source
from app.gateway.data_sources import database
from app.gateway.organization.controls import advance_many, audit
from deerflow.config.credentials_key import get_credentials_cipher
from deerflow.persistence.agents.access_model import agent_account_grants
from deerflow.persistence.agents.grants import AgentGrantStore
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import agent_companies, app_agents, app_companies, app_sources, app_users, applications, member_apps
from deerflow.persistence.governance import fields as column_grants
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.organization.role_scope import role_resources
from deerflow.persistence.user.model import UserRow


async def _check(db, col, ids, condition=sa.true()):
    for batch in batched(sorted(set(ids)), 400):
        found = set(await db.scalars(sa.select(col).where(col.in_(batch), condition)))
        if set(batch) != found:
            raise ValueError("账号、公司、角色或智能体已失效，请刷新后重试")


async def listing():
    async with database._session_factory()() as db:
        apps = {r["id"]: {**r, "user_ids": [], "company_ids": [], "agents": {}, "sources": []} for r in (await db.execute(sa.select(applications).order_by(applications.c.name))).mappings()}
        for table, key in [(app_users, "user_ids"), (app_companies, "company_ids")]:
            for aid, value in await db.execute(sa.select(table)):
                if aid in apps:
                    apps[aid][key].append(value)
        for agent, aid, enabled in await db.execute(sa.select(app_agents)):
            if aid in apps:
                apps[aid]["agents"][agent] = enabled
                apps[aid].setdefault("selections", {})[agent] = {"user_ids": [], "company_ids": []}
        for table, key, column in [(agent_account_grants, "user_ids", agent_account_grants.c.user_id), (agent_companies, "company_ids", agent_companies.c.company_unit_id)]:
            query = sa.select(app_agents.c.app_id, app_agents.c.agent_id, column).join_from(app_agents, table, table.c.agent_id == app_agents.c.agent_id)
            for aid, agent, target in await db.execute(query):
                if aid in apps and agent in apps[aid]["agents"]:
                    apps[aid]["selections"][agent][key].append(target)
        for row in (await db.execute(sa.select(app_sources).order_by(app_sources.c.name))).mappings():
            if row["app_id"] not in apps:
                continue
            config = dict(row["config"])
            config.pop("builtin_hr", None)
            config.pop("role_ids", None)
            apps[row["app_id"]]["sources"].append({**config, **{k: row[k] for k in ("name", "id", "revision", "enabled", "kind")}, "has_secret": bool(row["secret"]), "has_draft": bool(row["draft"]), "published": bool(row["published"])})
        return list(apps.values())


def conflict():
    raise HTTPException(409, "配置已变更，请刷新后重新操作")


async def save_app(body: Application, aid=None):
    key = aid or str(uuid4())
    users = {str(x) for x in body.user_ids}
    companies = {str(x) for x in body.company_ids}
    values = body.model_dump(include={"name", "keywords", "description", "enabled"})
    async with database._session_factory()() as db, db.begin():
        if aid:
            update = applications.update().where(applications.c.id == aid, applications.c.revision == body.revision)
            if not (await db.execute(update.values(**values, revision=body.revision + 1))).rowcount:
                conflict()
        else:
            await db.execute(applications.insert().values(id=key, **values))
        await _check(db, UserRow.id, users)
        await _check(db, OrganizationUnitRow.id, companies, (OrganizationUnitRow.kind == "company") & OrganizationUnitRow.active.is_(True))
        await _check(db, AgentRow.id, body.agents)
        if not set(body.selections) <= set(body.agents):
            raise ValueError("分配名单只能修改本应用的智能体")
        old_agents = set(await db.scalars(sa.select(app_agents.c.agent_id).where(app_agents.c.app_id == key)))
        previous_users = set(await db.scalars(sa.select(app_users.c.user_id).where(app_users.c.app_id == key)))
        previous_companies = set(await db.scalars(sa.select(app_companies.c.company_unit_id).where(app_companies.c.app_id == key)))
        await advance_many(db, ["user/" + uid for uid in users ^ previous_users])
        # 移除关联前在同一事务清空两类名单，避免落入个人分享的兼容分支。
        for removed in sorted(old_agents - set(body.agents)):
            await db.scalar(sa.select(AgentRow.id).where(AgentRow.id == removed).with_for_update())
            await db.run_sync(AgentGrantStore.write_lists, removed, [], set())
        await audit(
            db,
            "应用授权变更",
            key,
            移除智能体=sorted(old_agents - set(body.agents)),
            新增智能体=sorted(set(body.agents) - old_agents),
            新增用户=sorted(users - previous_users),
            撤销用户=sorted(previous_users - users),
            新增公司=sorted(companies - previous_companies),
            撤销公司=sorted(previous_companies - companies),
            启用=body.enabled,
        )
        for agent, selection in body.selections.items():
            owner = await db.scalar(sa.select(AgentRow.user_id).where(AgentRow.id == agent).with_for_update())
            recipients = sorted({str(x) for x in selection.user_ids} - {owner})
            await db.run_sync(AgentGrantStore.write_lists, agent, recipients, {str(x) for x in selection.company_ids})
        for table, values in [
            (app_users, [dict(app_id=key, user_id=v) for v in users]),
            (app_companies, [dict(app_id=key, company_unit_id=v) for v in companies]),
            (app_agents, [dict(app_id=key, agent_id=k, all_members=v) for k, v in body.agents.items()]),
        ]:
            await db.execute(table.delete().where(table.c.app_id == key))
            if values:
                await db.execute(table.insert(), values)
    return {"id": key}


async def access(uid, refs):
    keys = [ref[4:] for ref in refs if ref.startswith("app:")]
    async with database._session_factory()() as db:
        return list(await db.scalars(member_apps(uid).where(applications.c.id.in_(keys))))


async def source_row(db, aid, sid):
    row = (await db.execute(sa.select(app_sources).where(app_sources.c.id == sid, app_sources.c.app_id == aid))).mappings().first()
    if not row:
        raise HTTPException(404, "应用数据源不存在")
    return row


async def _update(db, aid, sid, revision, **values):
    change = app_sources.update().where(app_sources.c.id == sid, app_sources.c.app_id == aid, app_sources.c.revision == revision)
    if not (await db.execute(change.values(**values, revision=revision + 1))).rowcount:
        conflict()


async def save_source(aid, body: Source, sid=None):
    key = sid or str(uuid4())
    config = body.model_dump(exclude={"kind", "name", "secret", "clear_secret", "enabled", "revision"})
    if body.kind == "database" and body.connection not in EXTERNAL_DATABASES:
        await database.check_database_sources([body.connection])
    token = body.secret.get_secret_value() if body.secret else ""
    secret = await run_in_threadpool(lambda: get_credentials_cipher().encrypt_text(token)) if token else None
    async with database._session_factory()() as db, db.begin():
        if not await db.scalar(sa.select(applications.c.id).where(applications.c.id == aid)):
            raise ValueError("应用不存在")
        old = await source_row(db, aid, sid) if sid else None
        previous = old["config"] if old else {}
        if previous.get("builtin_hr"):
            # 首次升级的内置连接只存了必要信息。编辑名称或关键词时不清空已审核字典。
            defaults = Source(name=old["name"], kind="database", connection=previous["connection"])
            previous = {**defaults.model_dump(include=set(config)), **previous}
        # 新增可选字段为空时保持旧数据源语义。
        if old:
            previous = {"group_field": "", "total_field": "", **previous}
        if old and body.kind != old["kind"]:
            raise ValueError("更换来源类型请新建连接")
        # 变更目标地址不能继续使用旧密钥，防止误把凭证发送到别处。
        same = all(previous.get(k) == config[k] for k in ["host", "port", "username", "database", "url", "connection"])
        if old and old["secret"] and not secret and not body.clear_secret:
            if not same:
                raise ValueError("目标变更请重新输入密钥或明确清除密钥")
            secret = old["secret"]
        if body.kind == "database" and body.connection in EXTERNAL_DATABASES and not secret:
            raise ValueError("请填写数据库密码")
        if body.kind == "database" and body.connection not in EXTERNAL_DATABASES and aid == "hr" and (not body.tables or previous.get("builtin_hr")):
            config["builtin_hr"] = True
        values = dict(kind=body.kind, config=config, name=body.name, secret=secret, enabled=body.enabled)
        if token and body.clear_secret:
            raise ValueError("不能同时填写新凭据并清除凭据")
        if sid:
            changed = any(previous.get(k) != config.get(k) for k in set(config) | set(previous) if k not in {"role_ids", "keywords"})
            if token and not changed and old["secret"]:
                # 同一个数据库主体必须先用新口令核对已批准的表结构。校验错误整笔回滚。
                candidate = {**old, **values}
                if body.kind == "database" and body.connection in EXTERNAL_DATABASES:
                    fresh = await catalog.discover(candidate)
                    if old["published"] and not catalog.compatible(old["published"], fresh):
                        raise ValueError("目标库结构或关联已变化，未切换凭据")
                elif body.kind == "api":
                    execute.api_rows(config, await execute._fetch(candidate))
                    # 不透明令牌无法证明仍属原主体，保留资源清单以供重新审核。
                    changed = True
                else:
                    raise ValueError("该来源不支持设置口令")
            if changed or body.clear_secret:
                previous_roles = [list(r) for r in await db.execute(sa.select(role_resources.c.role_id, role_resources.c.table_key).where(role_resources.c.source_id == sid))]
                await advance_many(db, ["role/" + role for role, _ in previous_roles])
                await audit(db, "来源变更待复核", sid, 原资源=previous_roles, 应用=aid)
                await db.execute(column_grants.delete().where(column_grants.c.source_id == sid))
                values.update(draft=None, published=None)
                await db.execute(role_resources.delete().where(role_resources.c.source_id == sid))
            await _update(db, aid, sid, body.revision, **values)
        else:
            await db.execute(app_sources.insert().values(id=key, app_id=aid, **values))
        await audit(db, "维护数据源", key, 应用=aid, 类型=body.kind, 轮换凭据=bool(token), 启用=body.enabled)
    return {"id": key}


async def learn(aid, sid, *, automatic=False):
    async with database._session_factory()() as db:
        row = await source_row(db, aid, sid)
    if automatic and row["draft"] and datetime.fromisoformat(row["draft"]["scanned_at"]) > datetime.now(UTC) - timedelta(hours=24):
        return None
    draft = await catalog.discover(row)
    async with database._session_factory()() as db, db.begin():
        # 使用乐观锁，防止扫描过程中用旧结果覆盖管理员刚刚修改的连接。
        updates = {"draft": draft}
        if row["published"] and not catalog.compatible(row["published"], draft):
            updates["published"] = None
            await db.execute(column_grants.delete().where(column_grants.c.source_id == sid))
            await advance_many(db, ["role/" + r for r in await db.scalars(sa.select(role_resources.c.role_id).where(role_resources.c.source_id == sid))])
            await audit(db, "结构变更暂停发布", sid, 应用=aid)
            await db.execute(role_resources.delete().where(role_resources.c.source_id == sid))
        elif row["published"]:
            # 扫描只更新核验时间，新增字段和关联仍需显式发布。
            updates["published"] = {**row["published"], "scanned_at": draft["scanned_at"]}
        await _update(db, aid, sid, row["revision"], **updates)
    return {**draft, "revision": row["revision"] + 1}


async def publish(aid, sid, body: Knowledge):
    async with database._session_factory()() as db, db.begin():
        row = await source_row(db, aid, sid)
        if not row["draft"] or body.revision != row["revision"]:
            conflict()
        checked = catalog.review(row["draft"], body)
        # 取消发布的表不保留旧许可，重新开放前需由角色管理员复核。
        enabled = [name for name, t in checked["tables"].items() if t["enabled"]]
        await advance_many(db, ["role/" + r for r in await db.scalars(sa.select(role_resources.c.role_id).where(role_resources.c.source_id == sid))])
        await db.execute(role_resources.delete().where(role_resources.c.source_id == sid, role_resources.c.table_key.not_in(enabled)))
        # 字段取消发布、含义或敏感度变化时立即回收原用途，重新启用仍然需要逐列授权。
        old_tables = (row["published"] or {}).get("tables", {})
        for grant in (await db.execute(sa.select(column_grants).where(column_grants.c.source_id == sid))).mappings():
            name = grant["table_key"]
            prior = old_tables.get(name, {}).get("fields", {})
            new = checked["tables"].get(name, {}).get("fields", {})

            def path_signature(data):
                if not data or not data["tables"].get(name, {}).get("enabled"):
                    return None
                anchor, edges = catalog.scope_path(data["tables"], data["relations"], name)
                root = data["tables"][anchor]
                return anchor, root.get("mode"), root.get("company_key"), [catalog._edges(e) for e in edges]

            same_scope = path_signature(checked) == path_signature(row["published"])
            kept = {c: ops for c, ops in grant["permissions"].items() if same_scope and c in new and new[c]["enabled"] and new[c] == prior.get(c)}
            where = (column_grants.c.source_id == sid) & (column_grants.c.role_id == grant["role_id"]) & (column_grants.c.table_key == name)
            if name not in enabled:
                await db.execute(column_grants.delete().where(where))
            elif kept != grant["permissions"]:
                await db.execute(column_grants.update().where(where).values(permissions=kept))
        await audit(db, "发布指标字典", sid, 版本=body.revision + 1, 应用=aid, 表=enabled)
        await _update(db, aid, sid, body.revision, draft=checked, published=checked)
        return {"revision": body.revision + 1}


async def refresh_catalogs():
    """每日按需刷新已启用的数据库，绝不自动发布。各进程的重复扫描由版本号保护。"""
    sources = app_sources.c
    async with database._session_factory()() as db:
        candidates = (await db.execute(sa.select(sources.app_id, sources.id).join(applications, applications.c.id == sources.app_id).where(sources.enabled.is_(True), applications.c.enabled.is_(True), sources.kind == "database"))).all()
    for app, key in candidates:
        try:
            async with asyncio.timeout(30):
                await learn(app, key, automatic=True)
        except Exception as exc:
            logging.getLogger(__name__).warning("应用元数据更新未完成，来源=%s，类型=%s", key, type(exc).__name__)


async def watch_catalogs():
    """在现有网关生命周期内低频检查。失败不影响启动、其他应用和正常问答。"""
    await asyncio.sleep(90)
    while True:
        try:
            if database.get_session_factory() is not None:
                await refresh_catalogs()
        except Exception as exc:
            logging.getLogger(__name__).warning("未完成应用目录检查，类型=%s", type(exc).__name__)
        await asyncio.sleep(3600)
