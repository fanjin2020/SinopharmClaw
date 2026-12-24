"""在保存版检查组织映射，只对具有真实授权的发布路径作限量只读探测。"""

import asyncio

import sqlalchemy as sa
from pydantic import Field

from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

from . import api_catalog, catalog, execute, profile_policy, runtime
from .contracts import Name, Strict
from .service import conflict, database, source_row


class MappingCheck(Strict):
    table: Name
    revision: int = Field(ge=0)
    company_code: str = Field("", max_length=128)


def normalized(value):
    return value.strip().casefold()


def path_configuration(document, table):
    anchor, path = catalog.scope_path(document["tables"], document["relations"], table)
    node = document["tables"][anchor]
    return anchor, [catalog._edges(edge) for edge in path], node["mode"], node["company_key"], node.get("dept_key", ""), node.get("dept_map", {})


def inspect_scope(source, scope, departments, partial, configuration):
    _, _, mode, _, dept, dept_map = configuration
    company_map = source["config"].get("company_map") or {}
    if company_map and mode != "code":
        return "异构公司编码映射必须使用公司编码键。"
    if company_map and any(not company_map.get(code) for code in scope.values()):
        return "所选法人缺少来源公司编码映射。"
    if company_map and len({normalized(value) for value in company_map.values()}) != len(company_map):
        return "公司映射中存在重复的来源编码。"
    for company in partial.intersection(scope) | (scope.keys() if dept_map and dept else set()):
        if mode != "code" or not dept:
            return "所选法人仅有局部部门授权，需配置可核验的公司及部门编码。"
        values = [dept_map.get(node) if dept_map else code for node, code in departments.get(company, ())]
        if not values or any(not value or not normalized(value) for value in values):
            return "所选法人存在未映射部门。"
        if len({normalized(value) for value in values}) != len(values):
            return "所选法人存在重复部门编码。"
    return ""


def organization_grants(row, table, configuration, partial):
    anchor, path, _, company, dept, _ = configuration
    tables = row["published"]["tables"]
    required = {(anchor, company)}
    if partial:
        required.add((anchor, dept))
    for edge in row["published"]["relations"]:
        if catalog._edges(edge) in path:
            required.update(((edge["left"], edge["column"]), (edge["right"], edge["target"])))
    if table not in row["permissions"]:
        return False
    for name, field in required:
        if name not in row["permissions"] or "aggregate" not in row["columns"].get((name, field), set()):
            return False
    # 单列受保护的表不通过通用映射计数探测，避免生成新的披露口径。
    return all(not meta.get("sensitive") and not meta.get("minimum") for name in {table, anchor, *(name for name, _ in required)} for meta in tables[name]["fields"].values() if meta.get("enabled"))


async def run(uid, aid, sid, body):
    def result(state, message):
        return {"state": state, "message": message}

    async with database.require_session_factory()() as db:
        source = await source_row(db, aid, sid)
        if source["revision"] != body.revision:
            conflict()
        draft = source["draft"] or {}
        if body.table not in draft.get("tables", {}):
            raise ValueError("请选择已保存字典中的业务表。")
        try:
            configuration = path_configuration(draft, body.table)
        except ValueError:
            return result("invalid", "尚无可用公司过滤路径。请核对启用状态、公司键、关联方向、循环或多义路径。")
        policy = await runtime._policy(db, uid, aid) if body.company_code else None
        if not policy or not body.company_code:
            return result("structure", "保存字典的组织路径已核对。输入本人有权限的公司编码后可检查映射。")
        scope = {key: code for key, code, _ in policy[1] if code == body.company_code}
        row = next((item for item in policy[2] if item["id"] == sid), None)
        if len(scope) != 1 or not row:
            return result("structure", "组织路径已核对。该公司或来源不在当前授权范围，未读取业务库。")
        if configuration[2] == "code":
            duplicates = sa.select(Unit.code).where(Unit.kind == "company", Unit.active.is_(True), Unit.code == body.company_code).group_by(Unit.code).having(sa.func.count() > 1)
            if await db.scalar(duplicates) is not None:
                return result("invalid", "公司编码有歧义，未读取业务库。")
        department_map = row["_department_map"]
        if configuration[-1] and configuration[-2] and not row["_partial_companies"].intersection(scope):
            company_id = next(iter(scope))
            eligible = sa.select(Unit.id, Unit.code).where(Unit.kind == "department", Unit.active.is_(True), Unit.company_id == company_id)
            department_map = {company_id: (await db.execute(eligible)).all()}
        issue = inspect_scope(source, scope, department_map, row["_partial_companies"], configuration)
        if issue:
            return result("invalid", issue)
        engine = row["config"].get("connection")
        pub = row["published"]
        if row["kind"] != "database" or engine not in {*catalog.EXTERNAL_DATABASES, "postgres"} or not pub or not catalog.fresh_enough(row):
            return result("structure", "配置检查完成。实查仅适用连接已批准、口径有效的外部数据库。")
        try:
            same = configuration == path_configuration(pub, body.table)
        except ValueError:
            same = False
        partial = row["_partial_companies"].intersection(scope)
        if not same or not organization_grants(row, body.table, configuration, partial):
            return result("structure", "配置检查完成。组织路径尚未发布，或本人无所需发布字段用途权限，未读取业务库。")
        mapped = api_catalog.translate(row, scope)
        stored = dict(row, secret=source["secret"])

    try:
        async with asyncio.timeout(10), catalog.connection(stored) as (conn, schema):
            await profile_policy.configure_timeout(conn, "postgresql" if engine == "postgres" else engine)
            _, _, expr, filters, _ = execute.bound_source(stored, body.table, mapped, schema)
            bounded = sa.select(sa.literal(1)).select_from(expr).where(*filters).limit(20).subquery()
            matched = await conn.scalar(sa.select(sa.func.count()).select_from(bounded))
    except (TimeoutError, sa.exc.SQLAlchemyError, PermissionError, ValueError, OSError):
        return result("unchecked", "限定范围探测未完成，请检查连接、只读权限、映射或时间预算。")

    async with database.require_session_factory()() as db:
        current = await runtime._policy(db, uid, aid)
        if current != policy:
            return result("unchecked", "检查期间权限或发布信息变化，结果已丢弃。")
    if matched == 20:
        return result("matched", "已在本人授权的公司与部门组合内确认存在匹配数据。")
    return result("insufficient", "未确认可披露的匹配数据。可能无记录、未命中映射或样本不足。")
