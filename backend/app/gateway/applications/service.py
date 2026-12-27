"""集中维护应用、成员和数据连接。凭据只进入加密列，不能通过管理接口读回。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from itertools import batched
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import api_catalog, catalog, database_access, database_browser, impact, learning, lineage, metrics
from app.gateway.applications.contracts import EXTERNAL_DATABASES, Application, Knowledge, Metric, Source, SourceGovernance
from app.gateway.data_sources import database
from app.gateway.organization.controls import advance_many, audit
from sinopharm.config.credentials_key import get_credentials_cipher
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.audience import AudiencePatch
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import agent_departments, app_agents, app_departments, app_sources, app_users, applications, database_checks, fiscal_calendars, member_apps
from sinopharm.persistence.governance import fields as column_grants
from sinopharm.persistence.organization.access import active_department
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.organization.role_scope import role_resources
from sinopharm.persistence.user.model import UserRow


async def _check(db, col, ids, condition=sa.true()):
    for batch in batched(sorted(set(ids)), 400):
        found = set(await db.scalars(sa.select(col).where(col.in_(batch), condition)))
        if set(batch) != found:
            raise ValueError("账号、公司、角色或智能体已失效，请刷新后重试")


async def listing():
    from . import catalog_review

    async with database.require_session_factory()() as db:
        apps = {r["id"]: {**r, "user_ids": [], "company_ids": [], "agents": {}, "sources": []} for r in (await db.execute(sa.select(applications).order_by(applications.c.name))).mappings()}
        for aid, calendars in await db.execute(sa.select(fiscal_calendars)):
            if aid in apps:
                apps[aid]["fiscal_calendars"] = calendars
        for table, key in [(app_users, "user_ids"), (app_departments, "company_ids")]:
            for aid, value in await db.execute(sa.select(table)):
                if aid in apps:
                    apps[aid][key].append(value)
        for agent, aid, enabled in await db.execute(sa.select(app_agents)):
            if aid in apps:
                apps[aid]["agents"][agent] = enabled
                apps[aid].setdefault("selections", {})[agent] = {"user_ids": [], "company_ids": []}
        for table, key, column in [(agent_account_grants, "user_ids", agent_account_grants.c.user_id), (agent_departments, "company_ids", agent_departments.c.department_unit_id)]:
            query = sa.select(app_agents.c.app_id, app_agents.c.agent_id, column).join_from(app_agents, table, table.c.agent_id == app_agents.c.agent_id)
            for aid, agent, target in await db.execute(query):
                if aid in apps and agent in apps[aid]["agents"]:
                    apps[aid]["selections"][agent][key].append(target)
        states, instant = await catalog_review.states(db), catalog_review.now()
        for row in (await db.execute(sa.select(app_sources).order_by(app_sources.c.name))).mappings():
            if row["app_id"] not in apps:
                continue
            config = dict(row["config"])
            config.pop("builtin_hr", None)
            config.pop("role_ids", None)
            config.pop("require_dictionary", None)
            apps[row["app_id"]]["sources"].append({**config, **{k: row[k] for k in ("name", "id", "revision", "enabled", "kind")}, "has_secret": bool(row["secret"]), "has_draft": bool(row["draft"]), "published": bool(row["published"])})
            if catalog_review.monitored(row):
                state = states.get(catalog_review.review_key(row), {})
                apps[row["app_id"]]["sources"][-1]["review"] = catalog_review.status(row, state, instant)
            if row["kind"] == "database":
                draft = row["draft"] or {}
                item = apps[row["app_id"]]["sources"][-1]
                item.update(saved_at=draft.get("saved_at"), learned_at=draft.get("scanned_at"), learned_count=len(draft.get("tables", {})))
                if config["connection"] == "system-hr" and not item.get("tables"):
                    item["selected_count"] = len(catalog.SYSTEM_TABLES)
        await database_access.annotate(db, apps)
        return list(apps.values())


def conflict():
    raise HTTPException(409, "配置已变更，请刷新后重新操作")


async def save_app(body: Application, aid=None):
    key = aid or str(uuid4())
    users = {str(x) for x in body.user_ids}
    companies = {str(x) for x in body.company_ids}
    values = body.model_dump(include={"name", "keywords", "description", "enabled"})
    async with database.require_session_factory()() as db, db.begin():
        if aid:
            update = applications.update().where(applications.c.id == aid, applications.c.revision == body.revision)
            if not (await db.execute(update.values(**values, revision=body.revision + 1))).rowcount:
                conflict()
        else:
            await db.execute(applications.insert().values(id=key, **values))
        if body.fiscal_calendars is not None:
            calendars = [entry.model_dump() for entry in body.fiscal_calendars]
            months = [entry["effective_month"] for entry in calendars]
            old = await db.scalar(sa.select(fiscal_calendars.c.calendars).where(fiscal_calendars.c.app_id == key))
            if months != sorted(set(months)) or old and calendars[: len(old)] != old:
                raise ValueError("财历版本按生效年月递增，已发布版本须保留")
            if calendars and calendars != old:
                if old:
                    await db.execute(fiscal_calendars.update().where(fiscal_calendars.c.app_id == key).values(calendars=calendars))
                else:
                    await db.execute(fiscal_calendars.insert().values(app_id=key, calendars=calendars))
                await audit(db, "发布应用财历版本", key, 版本=len(calendars))
        await _check(db, UserRow.id, users)
        await _check(db, OrganizationUnitRow.id, companies, active_department(OrganizationUnitRow.__table__))
        await _check(db, AgentRow.id, body.agents)
        if not set(body.selections) <= set(body.agents):
            raise ValueError("分配名单只能修改本应用的智能体")
        old_agents = set(await db.scalars(sa.select(app_agents.c.agent_id).where(app_agents.c.app_id == key)))
        previous_users = set(await db.scalars(sa.select(app_users.c.user_id).where(app_users.c.app_id == key)))
        previous_companies = set(await db.scalars(sa.select(app_departments.c.department_unit_id).where(app_departments.c.app_id == key)))
        if body.delta is not None:
            if body.user_ids or body.company_ids:
                raise ValueError("名单更改不能同时提供差异与完整名单")
            changed_users, changed_departments = await db.run_sync(body.delta.apply, key, app_users, app_departments)
            users, companies = set(changed_users), set(changed_departments)
        await advance_many(db, ["user/" + uid for uid in users ^ previous_users])
        from app.gateway.organization import access_timeline

        # 移除关联前在同一事务清空两类名单，避免落入个人分享的兼容分支。
        for removed in sorted(old_agents - set(body.agents)):
            await db.scalar(sa.select(AgentRow.id).where(AgentRow.id == removed).with_for_update())
            previous = await access_timeline.recipients(db, removed)
            await db.run_sync(AgentGrantStore.write_lists, removed, [], set())
            await access_timeline.agent_changes(db, key, removed, previous, [])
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
            previous = await access_timeline.recipients(db, agent)
            if isinstance(selection, AudiencePatch):
                recipients, _ = await db.run_sync(AgentGrantStore.apply_delta, agent, owner, selection.delta)
            else:
                recipients = sorted({str(x) for x in selection.user_ids} - {owner})
                await db.run_sync(AgentGrantStore.write_lists, agent, recipients, {str(x) for x in selection.company_ids})
            await access_timeline.agent_changes(db, key, agent, previous, recipients)
        for table, values in [
            (app_users, [dict(app_id=key, user_id=v) for v in users]),
            (app_departments, [dict(app_id=key, department_unit_id=v) for v in companies]),
            (app_agents, [dict(app_id=key, agent_id=k, all_members=v) for k, v in body.agents.items()]),
        ]:
            if body.delta is not None and table is not app_agents:
                continue
            await db.execute(table.delete().where(table.c.app_id == key))
            if values:
                await db.execute(table.insert(), values)
    return {"id": key}


async def access(uid, refs):
    keys = [ref[4:] for ref in refs if ref.startswith("app:")]
    async with database.require_session_factory()() as db:
        return list(await db.scalars(member_apps(uid).where(applications.c.id.in_(keys))))


async def source_row(db, aid, sid):
    row = (await db.execute(sa.select(app_sources).where(app_sources.c.id == sid, app_sources.c.app_id == aid))).mappings().first()
    if not row:
        raise HTTPException(404, "应用数据源不存在")
    return row


async def _update(db, aid, sid, revision, *, scan_write=None, verification_only=False, **values):
    # revision 只在内容写入时推进。草稿内另存写入序号，扫描与保存交错时也不能回写旧的核验时间。
    change = app_sources.update().where(app_sources.c.id == sid, app_sources.c.app_id == aid, app_sources.c.revision == revision)
    if values.get("draft"):
        expected = values["draft"].get("_write_version", 0) if scan_write is None else scan_write
        change = change.where(sa.func.coalesce(app_sources.c.draft["_write_version"].as_integer(), 0) == expected)
        values["draft"] = {**values["draft"], "_write_version": expected + 1}
    if not (await db.execute(change.values(**values, revision=revision if verification_only else revision + 1))).rowcount:
        raise HTTPException(409, f"来源版本 {revision} 写入冲突，已有其他保存或核验完成。请刷新并核对后再提交。")


def _same_catalog(previous, current):
    # 不用字段名清单替代内容比对。字段属性、映射、约束、关联、指标或审核结论有变化都不能复用版本。
    if not previous:
        return False
    keys = ("tables", "metrics", "derived_dimensions", "editions", "saved_at")
    if any(previous.get(k) != current.get(k) for k in keys):
        return False

    # restore_workspace 会清掉空的表标记；这种清理不代表审核结论发生变化。
    def workspace(data):
        saved = data.get("workspace") or {}
        return saved.get("table"), {k: v for k, v in saved.get("decisions", {}).items() if v}

    if workspace(previous) != workspace(current):
        return False
    return sorted(previous["relations"], key=catalog._edges) == sorted(current["relations"], key=catalog._edges)


async def _withdraw(db, aid, sid):
    await lineage.sync(db, aid, sid, None)
    previous_roles = [list(r) for r in await db.execute(sa.select(role_resources.c.role_id, role_resources.c.table_key).where(role_resources.c.source_id == sid))]
    await advance_many(db, ["role/" + role for role, _ in previous_roles])
    await audit(db, "来源变更待复核", sid, 原资源=previous_roles, 应用=aid)
    await db.execute(column_grants.delete().where(column_grants.c.source_id == sid))
    await db.execute(role_resources.delete().where(role_resources.c.source_id == sid))


async def save_source(aid, body: Source, sid=None):
    key = sid or str(uuid4())
    config = body.model_dump(exclude={"kind", "name", "secret", "clear_secret", "enabled", "revision", "impact_stamp"})
    if body.kind == "database" and body.connection not in EXTERNAL_DATABASES:
        await database.check_database_sources([body.connection])
    token = body.secret.get_secret_value() if body.secret else ""
    secret = await run_in_threadpool(lambda: get_credentials_cipher().encrypt_text(token)) if token else None
    async with database.require_session_factory()() as db, db.begin():
        if not await db.scalar(sa.select(applications.c.id).where(applications.c.id == aid)):
            raise ValueError("应用不存在")
        old = await source_row(db, aid, sid) if sid else None
        if old:
            await impact.confirm(db, old, body.impact_stamp)
        previous = old["config"] if old else {}
        if previous.get("builtin_hr"):
            # 首次升级的内置连接只存了必要信息。编辑名称或关键词时不清空已审核字典。
            defaults = Source(name=old["name"], kind="database", connection=previous["connection"])
            previous = {**defaults.model_dump(include=set(config)), **previous}
        # 新增可选字段为空时保持旧数据源语义。
        if old:
            previous = {
                "group_field": "",
                "record_keys": [],
                "snapshot_field": "",
                "page_field": "",
                "total_field": "",
                "method": "GET",
                "readonly_post": False,
                "page_param": "",
                "size_param": "",
                "page_size": 500,
                "client_id": "",
                "token_path": "",
                "company_map": {},
                "api_labels": {},
                **previous,
            }
        if previous.get("require_dictionary"):
            # 已转入指标授权的接口不可因更换连接、重学或结构失效退回整接口授权。
            config["require_dictionary"] = True
        if old and body.kind != old["kind"]:
            raise ValueError("更换来源类型请新建连接")
        # 变更目标地址不能继续使用旧密钥，防止误把凭证发送到别处。
        same = all(previous.get(k) == config[k] for k in ["host", "port", "username", "database", "url", "connection", "client_id", "token_path"])
        if old and old["secret"] and not secret and not body.clear_secret:
            if not same:
                raise ValueError("目标变更请重新输入密钥或明确清除密钥")
            secret = old["secret"]
        if body.kind == "database" and body.connection in EXTERNAL_DATABASES and not secret:
            raise ValueError("请填写数据库密码")
        if body.token_path and not secret:
            raise ValueError("请填写 OAuth 客户端密钥")
        if body.kind == "database" and body.connection not in EXTERNAL_DATABASES and aid == "hr" and (not body.tables or previous.get("builtin_hr")):
            config["builtin_hr"] = True
        values = dict(kind=body.kind, config=config, name=body.name, secret=secret, enabled=body.enabled)
        if token and body.clear_secret:
            raise ValueError("不能同时填写新凭据并清除凭据")
        if config.get("governance") is None:
            if previous.get("governance"):
                config["governance"] = previous["governance"]
            else:
                config.pop("governance", None)
        if sid:
            changed = any(previous.get(k) != config.get(k) for k in set(config) | set(previous) if k not in {"role_ids", "keywords", "governance"})
            if body.kind == "api" and token and not old["secret"]:
                changed = True
            if token and not changed and old["secret"]:
                # 同一个数据库主体必须先用新口令核对已批准的表结构。校验错误整笔回滚。
                candidate = {**old, **values}
                if body.kind == "database" and body.connection in EXTERNAL_DATABASES:
                    if not old["published"] and not body.tables:
                        async with catalog.connection(candidate) as (conn, _):
                            await conn.execute(sa.select(1))
                        fresh = None
                    else:
                        fresh = await catalog.discover(candidate)
                    if old["published"] and not catalog.compatible(old["published"], fresh):
                        raise ValueError("目标库结构或关联已变化，未切换凭据")
                elif body.kind == "api":
                    await api_catalog.fetch_rows(candidate)
                    # 不透明令牌无法证明仍属原主体，保留资源清单以供重新审核。
                    changed = True
                else:
                    raise ValueError("该来源不支持设置口令")
            if changed or body.clear_secret:
                await _withdraw(db, aid, sid)
                values.update(draft=None, published=None)
            # 与验证、授权保持相同的写入顺序，先更新连接，再清理旧验证结果。
            await _update(db, aid, sid, body.revision, **values)
            if changed or token or body.clear_secret:
                await db.execute(database_checks.delete().where(database_checks.c.source_id == sid))
        else:
            await db.execute(app_sources.insert().values(id=key, app_id=aid, **values))
        await audit(db, "维护数据源", key, 应用=aid, 类型=body.kind, 轮换凭据=bool(token), 启用=body.enabled)
    return {"id": key}


async def save_governance(uid, aid, sid, revision: int, governance: SourceGovernance):
    async with database.require_session_factory()() as db, db.begin():
        row = await source_row(db, aid, sid)
        if row["revision"] != revision:
            conflict()
        cfg = dict(row["config"])
        if governance.closing_cache_enabled and (row["kind"] != "database" or cfg.get("connection") not in {"postgresql", "mysql", "dameng", "vastbase"}):
            raise ValueError("已结账缓存目前支持 PostgreSQL、MySQL、达梦、Vastbase 外部数据库来源")
        if governance.shadow_regression_enabled and (row["kind"] != "database" or cfg.get("builtin_hr") or cfg.get("connection") not in EXTERNAL_DATABASES):
            raise ValueError("发布前影子回归仅支持外部数据库来源")
        gov = governance.model_dump()
        cfg["governance"] = gov
        await _update(db, aid, sid, revision, config=cfg)
        await audit(db, "更新来源治理配置", sid, actor_id=uid, 应用=aid, **gov)
    return {"id": sid, "revision": revision + 1, "governance": gov}


async def browse_database(aid, sid, requested=None):
    async with database.require_session_factory()() as db:
        row = await source_row(db, aid, sid)
        risk = await impact.overview(db, row) if row["published"] else None
    result = await database_browser.browse(row, requested)
    if risk:
        result["impact"] = risk
    return result


async def select_tables(aid, sid, body):
    # 确认时重新读取目录，避免沿用另一个模式、旧地址或已删除的表。
    result = await browse_database(aid, sid, body.db_schema)
    if body.revision != result["revision"]:
        conflict()
    names = set(body.tables)
    if len(names) != len(body.tables) or not names <= {item["name"] for item in result["objects"]}:
        raise ValueError("只能选择当前模式可见且不重复的表或视图")
    async with database.require_session_factory()() as db, db.begin():
        row = await source_row(db, aid, sid)
        if row["revision"] != body.revision:
            conflict()
        await impact.confirm(db, row, body.impact_stamp)
        config = dict(row["config"])
        schema = result["db_schema"]
        switched = schema != result["saved_schema"]
        old = set(config.get("tables") or (row["draft"] or {}).get("tables", {}))
        config["tables"] = sorted(names)
        if schema and config["connection"] in EXTERNAL_DATABASES:
            config["db_schema"] = schema
            if config["connection"] == "dameng":
                config["database"] = schema
        values = dict(config=config)
        # 增加对象不动已有审核。换模式或移除对象时，同名字段也不能继承已发布权限。
        if switched or old - names:
            await _withdraw(db, aid, sid)
            values.update(draft=None, published=None)
        await _update(db, aid, sid, body.revision, **values)
        await audit(db, "选择业务表", sid, 应用=aid, 模式=schema, 表=config["tables"], 重新审核=bool(switched or old - names))
    return {"revision": body.revision + 1}


async def learn(aid, sid, *, automatic=False, mode=None, revision=None):
    async with database.require_session_factory()() as db:
        row = await source_row(db, aid, sid)
    if revision is not None and row["revision"] != revision:
        conflict()
    if mode and row["kind"] != "database":
        raise ValueError("只有数据库支持指定学习方式")
    if mode == "incremental" and not row["draft"]:
        raise ValueError("请先执行全量学习")
    if automatic and row["config"].get("connection") in EXTERNAL_DATABASES and not row["config"].get("tables"):
        return None
    if automatic and (not row["enabled"] or (row["kind"] == "api" and not row["draft"])):
        return None
    if automatic and row["draft"] and datetime.fromisoformat(row["draft"]["scanned_at"]) > datetime.now(UTC) - timedelta(hours=24):
        return None
    if row["kind"] == "api":
        if not row["enabled"]:
            raise ValueError("请先启用接口")
        draft = api_catalog.describe(row, await api_catalog.fetch_rows(row))
    else:
        # 全量重建候选，不把未发布的手工修改当成物理结构。历史版本保留，线上另行核验。
        draft = await catalog.discover({**row, "draft": None} if mode == "full" else row)
        if mode == "full" and row["draft"]:
            draft["editions"] = row["draft"].get("editions", [])
            draft["saved_at"] = datetime.now(UTC).isoformat()
    if mode != "full":
        catalog.restore_workspace(row["draft"], draft)
    if row["kind"] == "database":
        from .structure_remap import capture_grants, detect

        detect(row, draft)
    # 未发布草稿允许暂时取消字段或更换公司路径。兼容性只比较物理结构与线上版本。
    changes = catalog.differences(row["published"] or row["draft"], draft)
    if changes:
        draft["changes"] = changes
    elif not row["published"] and (row["draft"] or {}).get("changes"):
        draft["changes"] = row["draft"]["changes"]
    verification = draft
    if row["published"] and (mode == "full" or (row["draft"] or {}).get("saved_at")):
        verification = catalog.verify_published(row["published"], draft)
    async with database.require_session_factory()() as db, db.begin():
        # 使用乐观锁，防止扫描过程中用旧结果覆盖管理员刚刚修改的连接。
        updates = {"draft": draft}
        if row["kind"] == "database":
            await capture_grants(db, sid, draft)
        if mode:
            await audit(db, "学习数据库结构", sid, 应用=aid, 方式="全量" if mode == "full" else "增量", 表数=len(draft["tables"]))
        effect = lineage.assess(row["published"], verification) if row["published"] else None
        if effect and effect[0] and (row["kind"] != "database" or not row["published"].get("metrics") or len(effect[1]) == len(row["published"]["metrics"])):
            # 接口结构不稳定、无已核验指标或全部失效时，无法证明其余查询独立。
            effect = None
        if row["published"] and effect is None:
            await lineage.sync(db, aid, sid, None)
            updates["published"] = None
            await db.execute(column_grants.delete().where(column_grants.c.source_id == sid))
            await advance_many(db, ["role/" + r for r in await db.scalars(sa.select(role_resources.c.role_id).where(role_resources.c.source_id == sid))])
            await audit(db, "结构变更暂停发布", sid, 应用=aid)
            await db.execute(role_resources.delete().where(role_resources.c.source_id == sid))
        elif row["published"] and effect[0]:
            # 显式禁用受影响的物理列及依赖公式。恢复物理列不会恢复授权。
            pub = lineage.suspend(row["published"], effect)
            pub["scanned_at"] = draft["scanned_at"]
            updates["published"] = pub
            draft["suspended_metrics"] = effect[1]
            await lineage.sync(db, aid, sid, pub)
            grants = (await db.execute(sa.select(column_grants).where(column_grants.c.source_id == sid))).mappings().all()
            for grant in grants:
                kept = impact.retained(row["published"], pub, grant["table_key"], grant["permissions"])
                if kept != grant["permissions"]:
                    await db.execute(column_grants.update().where(column_grants.c.source_id == sid, column_grants.c.role_id == grant["role_id"], column_grants.c.table_key == grant["table_key"]).values(permissions=kept))
                    await advance_many(db, ["role/" + grant["role_id"]])
            await audit(db, "停用变更字段及其依赖指标", sid, 应用=aid, 数量=len(effect[1]))
        elif row["published"]:
            # 扫描只更新核验时间，新增字段和关联仍需显式发布。
            updates["published"] = {**row["published"], "scanned_at": draft["scanned_at"]}
        # 全量学习明确重建草稿。增量核验相同时沿用完整原稿，保留历史差异、审核记录和授权证据。
        unchanged = mode != "full" and (not row["published"] or effect is not None and not effect[0]) and _same_catalog(row["draft"], draft)
        if unchanged:
            draft = {**row["draft"], "scanned_at": draft["scanned_at"]}
            updates["draft"] = draft
        scan_write = (row["draft"] or {}).get("_write_version", 0)
        await _update(db, aid, sid, row["revision"], scan_write=scan_write, verification_only=unchanged, **updates)
    if not automatic:
        return describe(draft, row["revision"] if unchanged else row["revision"] + 1)


def describe(draft, revision):
    if not draft:
        return {"revision": revision}
    public = {k: v for k, v in draft.items() if k != "_write_version"}
    return {**public, "revision": revision, "insights": learning.infer(draft)}


def _review_conflict(row, body):
    current = (row["draft"] or {}).get("tables", {})
    differences = []
    for name in sorted(set(current) | set(body.tables)):
        new = current.get(name, {}).get("fields", {})
        submitted = body.tables.get(name)
        old = submitted.get("fields") if isinstance(submitted, dict) else None
        if not isinstance(old, dict):
            differences.append(name)
        else:
            differences.extend(f"{name}.{k}" for k in sorted(set(new) | set(old)) if new.get(k) != old.get(k))
        if len(differences) >= 8:
            break
    detail = "字段差异：" + "、".join(differences[:8]) if differences else "请核对来源配置、映射、授权及指标"
    raise HTTPException(409, f"保存冲突，提交版本 {body.revision}，当前版本 {row['revision']}。{detail}。未覆盖已保存内容，请刷新后核对。")


def reviewed(row, body):
    from . import derived_dimensions, glossary

    if not row["draft"] or body.revision != row["revision"]:
        _review_conflict(row, body)
    checked = catalog.review(row["draft"], body)
    if row["kind"] == "api":
        table = checked["tables"]["rows"]
        if table["company_key"] != row["config"]["company_field"] or table["mode"] != "code" or checked["relations"]:
            raise ValueError("接口必须使用连接中已核对的公司编码，不支持更改关联")
        if any(f["enabled"] and f["type"] in ("MIXED", "UNKNOWN") for f in table["fields"].values()):
            raise ValueError("类型未知或混合的字段不能启用，请复核接口结构")
        if not body.metrics:
            raise ValueError("请为接口添加一个可查询指标")
    if row["config"].get("company_map") and any(t["enabled"] and t["company_key"] and t["mode"] != "code" for t in checked["tables"].values()):
        raise ValueError("编码映射只能用于以公司编码过滤的来源")
    if (row["kind"] != "database" or row["config"].get("connection") == "system-hr") and (any(t.get("dept_key") for t in checked["tables"].values()) or any(e.get("route") for e in checked["relations"])):
        raise ValueError("命名路径与外部部门键仅支持已核验的外部数据库。")
    items = glossary.keep_metric_refs(checked.get("metrics", []), body.metrics)
    checked["metrics"] = metrics.validate(checked, items, row["config"].get("connection") == "system-hr", previous=(row["published"] or {}).get("metrics", []))
    if body.derived_dimensions is not None or checked.get("derived_dimensions"):
        rules = body.derived_dimensions if body.derived_dimensions is not None else derived_dimensions.DIMENSIONS.validate_python(checked["derived_dimensions"])
        checked["derived_dimensions"] = derived_dimensions.validate(checked, rules, derived_dimensions.adapter(row))
    return checked


async def save_draft(aid, sid, body: Knowledge):
    from . import glossary

    async with database.require_session_factory()() as db, db.begin():
        row = await source_row(db, aid, sid)
        if not row["draft"] or row["revision"] != body.revision:
            _review_conflict(row, body)
        data = catalog.review(row["draft"], body, publishing=False)
        data["metrics"] = [m.model_dump() for m in glossary.keep_metric_refs(data.get("metrics", []), body.metrics)] if body.metrics is not None else data.get("metrics", [])
        glossary_warnings = await glossary.check(db, data, row["draft"], write=True)
        if body.derived_dimensions is not None:
            data["derived_dimensions"] = [rule.model_dump(mode="json") for rule in body.derived_dimensions]
        data.update(editions=row["draft"].get("editions", []), saved_at=datetime.now(UTC).isoformat())
        await _update(db, aid, sid, body.revision, draft=data)
        await audit(db, "保存数据知识草稿", sid, 应用=aid, 指标数=len(data["metrics"]))
    # 用实际落库的草稿刷新前端，尤其是服务端规范化后的字段、保存时间与新版本。
    return {**describe(data, body.revision + 1), "glossary_warnings": glossary_warnings}


async def inspect_rules(aid, sid, body):
    """仅使用管理员输入的虚拟数值校验草稿，不能借助试算读取业务库。"""
    async with database.require_session_factory()() as db:
        row = await source_row(db, aid, sid)
        checked = reviewed(row, body)
        from . import glossary

        glossary_warnings = await glossary.check(db, checked, row["draft"], write=True)
    graph = metrics.Graph(checked["metrics"])
    previous = {m["name"]: Metric.model_validate(m).model_dump() for m in (row["published"] or {}).get("metrics", [])}
    changed = {k for k, m in graph.items.items() if previous.get(k) != m.model_dump()}
    affected = set(changed)
    for _ in range(len(graph.items)):
        more = {k for k, v in graph.dependencies.items() if affected.intersection(v)} - affected
        if not more:
            break
        affected.update(more)
    result = []
    for k, m in graph.items.items():
        links = []
        if m.table:
            anchor, edges = catalog.scope_path(checked["tables"], checked["relations"], m.table, m.route)
            links = [m.table, *(e["right"] for e in edges), checked["tables"][anchor]["company_key"]]
        value = graph.value(k, body.samples)
        result.append(dict(name=k, depends=graph.dependencies[k], path=links, value=None if value is None else format(value, "f"), status="变更" if k in changed else "受影响" if k in affected else "未变"))
    return {"checks": result, "removed": sorted(previous.keys() - graph.items.keys()), "glossary_warnings": glossary_warnings}


async def suggest(aid, sid, body):
    async with database.require_session_factory()() as db:
        row = await source_row(db, aid, sid)
        if not row["draft"] or row["revision"] != body.revision:
            conflict()
    hints = await learning.advise(row["draft"], body)
    async with database.require_session_factory().begin() as db:
        if (await source_row(db, aid, sid))["revision"] != body.revision:
            conflict()
        await audit(db, "生成字段建议", sid, 应用=aid, 建议数=len(hints["fields"]))
    return hints


async def publish(aid, sid, body: Knowledge, *, uid=None):
    from . import glossary

    async with database.require_session_factory()() as db, db.begin():
        row = await source_row(db, aid, sid)
        await impact.confirm(db, row, body.impact_stamp)
        if body.shadow_report_id:
            from .shadow_regression import confirm

            await confirm(db, row, body, uid)
        checked = reviewed(row, body)
        glossary_warnings = await glossary.check(db, checked, row["draft"], write=True, publishing=True, released=row["published"])
        checked["origin_version"] = (row["published"] or {}).get("origin_version") or str(uuid4())
        # 取消发布的表不保留旧许可，重新开放前需由角色管理员复核。
        enabled = [name for name, t in checked["tables"].items() if t["enabled"]]
        # 仅修改展示词和示例时，沿用已复核的授权代次。
        if not row["published"] or lineage.projection(row["published"]) != lineage.projection(checked):
            await advance_many(db, ["role/" + r for r in await db.scalars(sa.select(role_resources.c.role_id).where(role_resources.c.source_id == sid))])
        await db.execute(role_resources.delete().where(role_resources.c.source_id == sid, role_resources.c.table_key.not_in(enabled)))
        # 字段取消发布、含义或敏感度变化时立即回收原用途，重新启用仍然需要逐列授权。
        for grant in (await db.execute(sa.select(column_grants).where(column_grants.c.source_id == sid))).mappings():
            name = grant["table_key"]
            kept = impact.retained(row["published"], checked, name, grant["permissions"])
            where = (column_grants.c.source_id == sid) & (column_grants.c.role_id == grant["role_id"]) & (column_grants.c.table_key == name)
            if name not in enabled:
                await db.execute(column_grants.delete().where(where))
            elif kept != grant["permissions"]:
                await db.execute(column_grants.update().where(where).values(permissions=kept))
        # 口径版本只用于管理员比较和恢复草稿，不能直接恢复历史授权。
        history = row["draft"].get("editions", [])
        dimensions = checked.get("derived_dimensions", [])
        if not history or history[0]["metrics"] != checked["metrics"] or history[0].get("derived_dimensions", []) != dimensions:
            history = [dict(version=body.revision + 1, at=datetime.now(UTC).isoformat(), metrics=checked["metrics"], derived_dimensions=dimensions), *history[:9]]
        await audit(db, "发布指标字典", sid, 版本=body.revision + 1, 应用=aid, 表=enabled, 指标数=len(checked["metrics"]), 派生维度数=len(dimensions))
        # 撤销发布后重新启用的连接可能已换库，不能凭同名同类型复用旧的联合审批与别名。
        extra = {"config": {**row["config"], "require_dictionary": True}} if row["kind"] == "api" else {}
        # 审核标记只留在编辑草稿，避免影响字段权限比较或进入在线查询。
        workspace = checked.pop("workspace", None)
        write_version = checked.pop("_write_version", 0)
        checked.pop("suspended_metrics", None)
        checked.pop("remap", None)
        await lineage.sync(db, aid, sid, checked)
        draft = {**checked, "editions": history, "_write_version": write_version}
        if workspace:
            draft["workspace"] = workspace
        await _update(db, aid, sid, body.revision, draft=draft, published=checked, **extra)
        return {"revision": body.revision + 1, "glossary_warnings": glossary_warnings}


async def review_source(aid, sid, *, automatic=False, mode=None, revision=None):
    """复用原有增量学习和管理员权限，复检状态不写入字典或推进来源版本。"""
    from . import catalog_review

    async with database.require_session_factory()() as db:
        row = await source_row(db, aid, sid)
    if revision is not None and row["revision"] != revision:
        conflict()
    invalid_mode = mode and (row["kind"] != "database" or mode == "incremental" and not row["draft"])
    if not catalog_review.monitored(row) or invalid_mode:
        return await learn(aid, sid, automatic=automatic, mode=mode, revision=revision)
    lease = await catalog_review.claim(row, automatic=automatic)
    if not lease:
        return None
    try:
        async with asyncio.timeout(30):
            result = await learn(aid, sid, automatic=automatic, mode=mode, revision=row["revision"])
    except Exception as exc:
        await catalog_review.complete(row, lease, failure=exc)
        if not automatic and revision is not None and mode is None and not isinstance(exc, HTTPException):
            # 来源卡片的手工重试只反馈错误分类，避免把外库或接口诊断原文带回页面。
            raise HTTPException(422, f"来源核验未完成（{catalog_review.category(exc)}），请核对连接与字典。") from None
        raise
    await catalog_review.complete(row, lease)
    return result


async def refresh_catalogs():
    """每日按需刷新已启用的数据库和已学习的接口，绝不自动发布。各进程的重复扫描由版本号保护。"""
    sources = app_sources.c
    async with database.require_session_factory()() as db:
        candidates = (
            await db.execute(sa.select(sources.app_id, sources.id).join(applications, applications.c.id == sources.app_id).where(sources.enabled.is_(True), applications.c.enabled.is_(True), sources.kind.in_(["database", "api"])))
        ).all()
    for app, key in candidates:
        try:
            async with asyncio.timeout(40):
                await review_source(app, key, automatic=True)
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
