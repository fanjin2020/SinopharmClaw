"""账号只分配应用和对应角色。可查询的资源属于角色，查询范围沿用公司授权。"""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, insert, select, update

from app.gateway.organization.controls import advance, audit
from deerflow.persistence.applications import app_companies, app_sources, app_users, applications, company_ids
from deerflow.persistence.governance import fields, policies
from deerflow.persistence.organization.access import grant_active
from deerflow.persistence.organization.access import organization_user_grants as grants
from deerflow.persistence.organization.business import business_roles, user_business_roles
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
    await audit(db, "创建角色" if create else "修改角色", key, old_resources=old, new_resources=sorted(requested), people_access=body.people_access, payroll_access=body.payroll_access, field_grants=grants_by_field)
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


def _role_rows():
    # 版本和角色在同一条查询中读取，防止旧表单带上其他管理员刚提交的新版本。
    return (
        select(business_roles, role_apps.c.app_id, func.coalesce(policies.c.revision, 0).label("revision"))
        .join_from(business_roles, role_apps)
        .outerjoin(policies, policies.c.key == "role/" + business_roles.c.id)
        .order_by(business_roles.c.name)
    )


async def _application_options(db):
    return (await db.execute(select(applications.c.id, applications.c.name, applications.c.enabled).order_by(applications.c.name))).mappings().all()


async def role_summary(db):
    """角色页只返回汇总。已停用的账号仍占用角色，统计口径与删除检查一致。"""
    stmt = _role_rows()
    # 先独立汇总两张一对多关系表，避免账号数和资源数相乘。
    for table, label in ((user_business_roles, "account_count"), (role_resources, "resource_count")):
        counts = select(table.c.role_id, func.count().label("total")).group_by(table.c.role_id).subquery()
        stmt = stmt.outerjoin(counts, counts.c.role_id == business_roles.c.id).add_columns(func.coalesce(counts.c.total, 0).label(label))
    return dict(roles=(await db.execute(stmt)).mappings().all(), applications=await _application_options(db))


async def _roles(db, *, key=None, include_resources=True):
    stmt = _role_rows()
    if key is not None:
        stmt = stmt.where(business_roles.c.id == key)
    catalog = {r.id: dict(r._mapping, resources=[]) for r in await db.execute(stmt)}
    if include_resources and catalog:
        r, f = role_resources.c, fields.c
        grants_query = select(role_resources, f.permissions).outerjoin(fields, and_(f.role_id == r.role_id, f.source_id == r.source_id, f.table_key == r.table_key))
        if key is not None:
            grants_query = grants_query.where(r.role_id == key)
        for role, source, table, permissions in await db.execute(grants_query):
            if role in catalog:
                catalog[role]["resources"].append(dict(source_id=source, table_key=table, permissions=permissions or {}))
    return catalog


async def role_detail(db, key):
    role = (await _roles(db, key=key)).get(key)
    if role is None:
        raise HTTPException(404, "角色不存在")
    return role


async def role_directory(db, accounts, *, managed=None):
    catalog = await _roles(db, include_resources=managed is None)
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
    return dict(roles=list(catalog.values()), applications=await _application_options(db))
