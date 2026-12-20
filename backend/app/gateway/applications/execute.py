"""对发布的字段编译只读聚合。列名来自目录，条件使用绑定参数，禁止模型提交 SQL。"""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import catalog
from app.gateway.applications.sql_bounds import in_batches
from app.gateway.data_sources.query import ORGANIZATION_UNITS, _directories, scoped_assignments
from deerflow.mcp.personal_network import personal_httpx_client_factory
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.tools.hr_database import HRDatabaseQuery


def _safe(value):
    return re.sub(r"([\\\x60*_<>\[\]|])", r"\\\1", " ".join(str(value).split())[:400])


def bound_source(row, table, scope, schema, *, as_of=None, movement=None, route=""):
    """普通字段统计和复合指标共享逐表授权后的关联链和公司边界。"""
    pub = row["published"]
    tables = pub["tables"]
    anchor, path = catalog.scope_path(tables, pub["relations"], table, route)
    metadata = sa.MetaData()

    def relation(name):
        return sa.Table(name, metadata, *(sa.Column(k) for k in tables[name]["fields"]), schema=schema)

    main = relation(table)
    expr = main
    end = main
    for edge in path:
        target = relation(edge["right"])
        expr = expr.join(target, end.c[edge["column"]] == target.c[edge["target"]])
        end = target
    t = tables[anchor]
    values = list(scope.keys() if t["mode"] == "id" else scope.values())
    scope_field = end.c[t["company_key"]]
    # Oracle 的单个 IN 列表有长度限制，集团范围分组绑定参数。
    conditions = [in_batches(sa.cast(scope_field, sa.String(255)), values)]
    if row["config"]["connection"] == "system-hr":
        _apply_hr_scope(metadata, table, path, scope, scope_field, conditions, as_of, movement, row.get("_department_ids", ()))
    elif partial := row.get("_partial_companies", set()).intersection(scope):
        # 授权公司与部门必须成对匹配。不能对两个集合分别使用 IN 导致跨公司重码。
        dept = t.get("dept_key")
        if not dept or t["mode"] != "code":
            raise ValueError("当前路径未配置可核验的部门列")
        conditions.append(department_filter(row, scope, scope_field, end.c[dept], t.get("dept_map", {}), partial))
    return metadata, main, expr, conditions, scope_field


def department_filter(row, scope, company, dept, mapping, partial):
    authorized = row.get("_department_ids", ())
    alternatives = []
    for uid, external in scope.items():
        predicate = sa.cast(company, sa.String(255)) == external
        if uid not in partial:
            alternatives.append(predicate)
            continue
        pairs = row.get("_department_map", {}).get(uid, [])
        seen = set()
        allowed = []
        for node, code in pairs:
            # 映射以平台部门主键为准。配置异构映射时要求该公司覆盖完整，拒绝歧义。
            value = mapping.get(node) if mapping else code
            if not value or value.strip().casefold() in seen:
                raise ValueError("部门映射有缺失或重复，请复核。")
            seen.add(value.strip().casefold())
            if node in authorized:
                allowed.append(value)
        if not allowed:
            raise PermissionError("未确认任何可用部门")
        alternatives.append(sa.and_(predicate, in_batches(sa.cast(dept, sa.String(255)), allowed)))
    if not alternatives:
        raise PermissionError("没有可用的授权范围")
    return sa.or_(*alternatives)


def _apply_hr_scope(metadata, table, path, scope, scope_field, conditions, as_of, movement, department_ids):
    """人力系统强制执行主职、历史工资归属及组织有效性校验。"""
    # 不能通过修改公司键使系统表绕过有效主职和组织归属校验。
    if "personnel_records" in metadata.tables:
        people = metadata.tables["personnel_records"]
        today = as_of or datetime.now(ZoneInfo("Asia/Shanghai")).date()
        req = HRDatabaseQuery(action="departments")
        companies = in_batches(ORGANIZATION_UNITS.c.id, scope)
        nodes = in_batches(ORGANIZATION_UNITS.c.id, department_ids)
        _, departments = _directories(ORGANIZATION_UNITS, companies, req, department_scope=nodes)
        salary = table == "payroll_records"
        if salary and (not path or catalog._edges(path[0]) != ("payroll_records", "record_id", "personnel_records", "record_id")):
            raise ValueError("工资单必须关联到唯一的历史任职记录")
        allowed = scoped_assignments(personnel_records, departments, as_of=today, historical=salary or bool(movement))
        conditions.extend([people.c.record_id.in_(allowed), scope_field == people.c.company_unit_id])
    if "organization_units" in metadata.tables:
        units = metadata.tables["organization_units"]
        conditions.extend([units.c.active.is_(True), sa.or_(in_batches(units.c.id, scope), sa.and_(in_batches(units.c.company_id, scope), in_batches(units.c.id, department_ids)))])
    if "payroll_records" in metadata.tables and "personnel_records" not in metadata.tables:
        raise ValueError("薪酬必须通过任职记录关联公司")


async def _fetch(row, *, params=None, access_token=None):
    cfg = row["config"]
    from app.gateway.applications.targets import check_target

    check_target(row["app_id"], cfg)
    headers = {"Accept-Encoding": "identity"}
    if access_token:
        headers["Authorization"] = "Bearer " + access_token
    elif row["secret"] and row["kind"] == "api":
        if cfg.get("token_path"):
            raise ValueError("请先获取接口访问令牌")
        headers["Authorization"] = "Bearer " + await catalog.credential(row)
    # 固定地址、解析后固定目标 IP、禁用重定向，绝不把原问题、账号和内部信息附在 URL 上。
    client = await run_in_threadpool(personal_httpx_client_factory, headers=headers, timeout=7)
    method = cfg.get("method", "GET")
    if method == "POST" and not (row["kind"] == "api" and cfg.get("readonly_post")):
        raise ValueError("未确认只读用途的 POST 请求不能执行")
    opts = {"json": params or {}} if method == "POST" else {"params": params} if params else {}
    async with client, client.stream(method, cfg["url"], **opts) as r:
        r.raise_for_status()
        if r.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("暂不接受压缩内容")
        body = bytearray()
        async for block in r.aiter_bytes():
            body.extend(block)
            if len(body) > 2_000_000:
                raise ValueError("来源返回内容超过上限，请缩小接口结果")
    return body.decode("utf-8-sig")
