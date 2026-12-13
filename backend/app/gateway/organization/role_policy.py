"""账号只分配应用和对应角色。可查询的资源属于角色，查询范围沿用公司授权。"""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, insert, select, update

from app.gateway.organization.controls import advance, audit, versions_for
from deerflow.persistence.applications import app_companies, app_sources, app_users, applications, company_ids
from deerflow.persistence.governance import fields
from deerflow.persistence.organization.access import grant_active
from deerflow.persistence.organization.access import organization_user_grants as grants
from deerflow.persistence.organization.business import business_roles
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.organization.role_scope import role_apps, role_resources


class Resource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=36)
    table_key: str = Field(default="", max_length=255)
    permissions: dict[str, list[Literal["aggregate", "group", "export"]]] | None = None


class BusinessRole(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    app_id: str = Field(default="hr", min_length=1, max_length=36)
    people_access: bool = False
    payroll_access: bool = False
    revision: int = Field(default=0, ge=0)
    resources: list[Resource] = Field(default_factory=list, max_length=4096)


async def resources(db, aid=None):
    s = app_sources.c
    stmt = select(s.id, s.name, s.app_id, s.kind, s.published, s.config).order_by(s.name)
    if aid:
        stmt = stmt.where(s.app_id == aid)
    result = []
    for key, name, app, kind, knowledge, config in await db.execute(stmt):
        if kind == "database" or (kind == "api" and (knowledge or config.get("require_dictionary"))):
            for table, item in (knowledge or {}).get("tables", {}).items():
                if item["enabled"]:
                    result.append(
                        dict(app_id=app, source_id=key, table_key=table, name=name + " · " + item["label"], columns={col: {"label": v["label"], "sensitive": v.get("sensitive", False)} for col, v in item["fields"].items() if v["enabled"]})
                    )
        else:
            result.append(dict(app_id=app, source_id=key, table_key="", name=name))
    return result


async def save_role(db, key, body, *, create=False):
    app = body.app_id
    if not await db.scalar(select(applications.c.id).where(applications.c.id == app).with_for_update()):
        raise HTTPException(422, "请选择有效应用")
    if app != "hr" and (body.people_access or body.payroll_access):
        raise HTTPException(422, "人员与薪资权限仅属于人力资源系统")
    await advance(db, "role/" + key, body.revision)
    requested = {(r.source_id, r.table_key) for r in body.resources}
    if len(requested) != len(body.resources):
        raise HTTPException(422, "请勿重复授权同一资源")
    grants_by_field = []
    if requested:
        available = {(r["source_id"], r["table_key"]): r.get("columns", {}) for r in await resources(db, app)}
        if not requested <= available.keys():
            raise HTTPException(422, "只能选择本应用已发布的业务表、网页和接口")
        for r in body.resources:
            if not r.table_key:
                continue
            columns = available[(r.source_id, r.table_key)]
            # 未明确勾选用途的列均不可用，旧版表单也不能自动授权新增字段。
            permissions = r.permissions or {}
            if not permissions.keys() <= columns.keys():
                raise HTTPException(409, "包含未发布字段，请刷新后重新授权")
            grants_by_field.append(dict(role_id=key, source_id=r.source_id, table_key=r.table_key, permissions=permissions))
    old = [list(r) for r in await db.execute(select(role_resources.c.source_id, role_resources.c.table_key).where(role_resources.c.role_id == key))]
    await db.execute(delete(fields).where(fields.c.role_id == key))
    if grants_by_field:
        await db.execute(insert(fields), grants_by_field)
    await audit(db, "创建角色" if create else "修改角色", key, 原资源=old, 现资源=sorted(requested), 人员=body.people_access, 薪资=body.payroll_access, 字段=grants_by_field)
    values = body.model_dump(include={"name", "people_access", "payroll_access"})
    if create:
        await db.execute(insert(business_roles).values(id=key, **values))
        await db.execute(insert(role_apps).values(role_id=key, app_id=app))
    else:
        old = await db.scalar(select(role_apps.c.app_id).where(role_apps.c.role_id == key).with_for_update())
        if not old:
            raise HTTPException(404, "角色不存在")
        if old != app:
            raise HTTPException(409, "不能转移已有角色的所属应用，请在目标应用中新建角色")
        await db.execute(update(business_roles).where(business_roles.c.id == key).values(**values))
        await db.execute(delete(role_resources).where(role_resources.c.role_id == key))
    if requested:
        await db.execute(insert(role_resources), [dict(role_id=key, source_id=s, table_key=t) for s, t in sorted(requested)])


async def account_apps(db, uid, app_ids, selected):
    """保存直接授权。公司继承的入口单独生效，不把继承资格固化成个人授权。"""
    role_map = dict((await db.execute(select(role_apps.c.role_id, role_apps.c.app_id).where(role_apps.c.role_id.in_(selected)).with_for_update())).all())
    current = set(await db.scalars(select(app_users.c.app_id).where(app_users.c.user_id == uid)))
    # 老版表单没有应用字段，不能通过旧请求新增应用成员。
    wanted = current if app_ids is None else set(app_ids)
    inherited = set(await db.scalars(select(app_companies.c.app_id).where(app_companies.c.company_unit_id.in_(company_ids(uid)))))
    if set(role_map) != selected or not set(role_map.values()) <= wanted | inherited:
        raise ValueError("业务角色与所选应用不匹配")
    added = wanted - current
    removed = current - wanted
    if added != set(await db.scalars(select(applications.c.id).where(applications.c.id.in_(added), applications.c.enabled.is_(True)).with_for_update())):
        raise ValueError("应用已停用或不存在，请刷新后重试")
    if removed:
        await db.execute(delete(app_users).where(app_users.c.user_id == uid, app_users.c.app_id.in_(removed)))
    if added:
        await db.execute(insert(app_users), [dict(user_id=uid, app_id=app) for app in sorted(added)])
    if added or removed:
        await db.execute(update(applications).where(applications.c.id.in_(added | removed)).values(revision=applications.c.revision + 1))


async def role_directory(db, accounts, *, managed=None):
    catalog = {r.id: dict(r._mapping, resources=[]) for r in await db.execute(select(business_roles, role_apps.c.app_id).join(role_apps).order_by(business_roles.c.name))}
    versions = await versions_for(db, "role/")
    for rid, r in catalog.items():
        r["revision"] = versions.get(rid, 0)
    grants_map = {(role, source, table): perm for role, source, table, perm in await db.execute(select(fields))} if managed is None else {}
    for role, source, table in await db.execute(select(role_resources)) if managed is None else ():
        if role in catalog:
            catalog[role]["resources"].append(dict(source_id=source, table_key=table, permissions=grants_map.get((role, source, table), {})))
    app_query = select(app_users.c.user_id, app_users.c.app_id)
    if managed is not None:
        app_query = app_query.where(app_users.c.user_id.in_(managed))
    for uid, app in await db.execute(app_query):
        if uid in accounts:
            accounts[uid]["app_ids"].append(app)
    # 一次递归取得公司继承的应用，避免逐账号调用权限接口。
    for item in accounts.values():
        item["inherited_app_ids"] = []
    g = grants.c
    scope = (
        select(g.user_id, g.company_unit_id.label("cid"), g.include_descendants)
        .join(Unit, Unit.id == g.company_unit_id)
        .where(grant_active(), Unit.active.is_(True), Unit.kind == "company")
        .where(g.user_id.in_(managed) if managed is not None else True)
        .cte(recursive=True)
    )
    scope = scope.union(select(scope.c.user_id, Unit.id, scope.c.include_descendants).join(Unit, Unit.parent_id == scope.c.cid).where(scope.c.include_descendants.is_(True), Unit.active.is_(True), Unit.kind == "company"))
    for uid, aid in await db.execute(select(scope.c.user_id, app_companies.c.app_id).join(app_companies, app_companies.c.company_unit_id == scope.c.cid).distinct()):
        if uid in accounts:
            accounts[uid]["inherited_app_ids"].append(aid)
    apps = (await db.execute(select(applications.c.id, applications.c.name, applications.c.enabled).order_by(applications.c.name))).mappings().all()
    return dict(roles=list(catalog.values()), applications=apps)
