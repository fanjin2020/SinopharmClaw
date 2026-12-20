"""对发布的字段编译只读聚合。列名来自目录，条件使用绑定参数，禁止模型提交 SQL。"""

import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import catalog
from app.gateway.data_sources.query import ORGANIZATION_UNITS, _allowed_people, _directories
from deerflow.mcp.personal_network import personal_httpx_client_factory
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.tools.hr_database import HRDatabaseQuery


def _safe(value):
    return re.sub(r"([\\\x60*_<>\[\]|])", r"\\\1", " ".join(str(value).split())[:400])


def operation(text):
    if re.search("去重|不重复", text):
        return "去重数"
    if re.search("非空|有值|已填写", text):
        return "非空数"
    for terms, op in [("平均|均值", "平均值"), ("最高|最大", "最大值"), ("最低|最小", "最小值"), ("合计|总额|总和|求和|累计", "合计"), ("多少条|条数|数量|计数|记录数", "计数")]:
        if re.search(terms, text):
            return op
    return "分布"


def metric_operation(text, field):
    op = operation(text)
    preferred = field.get("calculation", "自动")
    if op == "分布" and preferred != "自动" and not re.search(r"分布|占比|分组", text):
        op = "计数" if preferred == "记录数" else preferred
    if op == "最大值" and "最高学历" in text and not field["numeric"]:
        return "分布"
    return op


def aggregate(plan, text, scope, schema):
    row, table, col, group = plan
    pub = row["published"]
    tables = pub["tables"]
    attrs = tables[table]["fields"]
    numeric = attrs[col]["numeric"]
    op = metric_operation(text, attrs[col])
    if op not in ("计数", "非空数", "去重数", "分布") and not numeric:
        raise ValueError("该指标不是数值字段，请选择计数或分布")
    metadata, main, expr, conditions, _ = bound_source(row, table, scope, schema)
    return _aggregate_columns(row, table, col, group, attrs, op, metadata, main, expr, conditions)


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
    from itertools import batched

    conditions = [sa.or_(*(sa.cast(scope_field, sa.String(255)).in_(batch) for batch in batched(values, 900))) if values else sa.false()]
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
    from itertools import batched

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
        alternatives.append(sa.and_(predicate, sa.or_(*(sa.cast(dept, sa.String(255)).in_(batch) for batch in batched(allowed, 900)))))
    if not alternatives:
        raise PermissionError("没有可用的授权范围")
    return sa.or_(*alternatives)


def _apply_hr_scope(metadata, table, path, scope, scope_field, conditions, as_of, movement, department_ids):
    """人力系统强制执行主职、历史工资归属及组织有效性校验。"""
    # 不能通过修改公司键使系统表绕过有效主职和组织归属校验。
    if "personnel_records" in metadata.tables:
        people = metadata.tables["personnel_records"]
        today = as_of or datetime.now(ZoneInfo("Asia/Shanghai")).date()
        req = HRDatabaseQuery(action="movement", start_date=movement[0], end_date=movement[1]) if movement else HRDatabaseQuery(action="headcount")
        _, departments = _directories(ORGANIZATION_UNITS, ORGANIZATION_UNITS.c.id.in_(list(scope)), req, department_scope=ORGANIZATION_UNITS.c.id.in_(department_ids))
        if table == "payroll_records":
            # 已发的工资归于工资单绑定的历史任职。调出、离职不能令合法的历史金额消失。
            if not path or catalog._edges(path[0]) != ("payroll_records", "record_id", "personnel_records", "record_id"):
                raise ValueError("工资单必须关联到唯一的历史任职记录")
            allowed = sa.select(personnel_records.c.record_id).join(departments, sa.and_(personnel_records.c.department_unit_id == departments.c.id, personnel_records.c.company_unit_id == departments.c.company_id))
            conditions.extend([people.c.record_id.in_(allowed), scope_field == people.c.company_unit_id])
        else:
            allowed = _allowed_people(personnel_records, departments, req, today)
            conditions.append(people.c.record_id.in_(sa.select(allowed.c.record_id)))
    if "organization_units" in metadata.tables:
        units = metadata.tables["organization_units"]
        conditions.extend([units.c.active.is_(True), sa.or_(units.c.id.in_(list(scope)), sa.and_(units.c.company_id.in_(list(scope)), units.c.id.in_(department_ids)))])
    if "payroll_records" in metadata.tables and "personnel_records" not in metadata.tables:
        raise ValueError("薪酬必须通过任职记录关联公司")


def _aggregate_columns(row, table, col, group, attrs, op, metadata, main, expr, conditions):
    key = main.c[col]
    metrics = {"计数": sa.func.count, "平均值": sa.func.avg, "最大值": sa.func.max, "最小值": sa.func.min, "合计": sa.func.sum}
    metric = sa.func.count() if op in ("计数", "分布") else sa.func.count(sa.distinct(key)) if op == "去重数" else metrics.get(op, sa.func.count)(key)
    if row["config"]["connection"] == "system-hr" and table == "payroll_records":
        from deerflow.persistence.organization.payroll import MONEY

        if op == "分布" or group or col not in MONEY:
            raise ValueError("系统薪酬仅支持已授权的金额汇总")
        if op not in ("计数", "非空数", "去重数"):
            metric = metric / 100
    group = col if op == "分布" else group
    minimum = max(attrs[col].get("minimum", 1), attrs[group].get("minimum", 1) if group else 1)
    if group:
        dimension = main.c[group]
        stmt = sa.select(dimension, metric).select_from(expr).where(*conditions).group_by(dimension).order_by(metric.desc(), dimension).limit(10001)
    else:
        stmt = sa.select(metric).select_from(expr).where(*conditions)
    if minimum > 1:
        sample = sa.func.count(key if op not in ("计数", "分布") else sa.literal(1))
        if row["config"]["connection"] == "system-hr" and "personnel_records" in metadata.tables:
            # 同一员工的多月薪资只能贡献一个样本，金额为空时不计入披露人数。
            person = metadata.tables["personnel_records"].c.psncode
            sample = sa.func.count(sa.distinct(person if op in ("计数", "分布") else sa.case((key.is_not(None), person))))
        stmt = stmt.having(sample >= minimum)
    return stmt, op, group


def number(v):
    if v is None:
        return "无有效记录"
    if isinstance(v, (Decimal, float)):
        return f"{v:,.2f}"
    return _safe(v)


async def query(plan, text, scope):
    from app.gateway.applications.api_catalog import translate

    row, table, col, group = plan
    scope = translate(row, scope)
    fields = row["published"]["tables"][table]["fields"]
    async with catalog.connection(row) as (conn, schema):
        stmt, op, group = aggregate(plan, text, scope, schema)
        result = (await conn.execute(stmt)).all()
    if len(result) > 10000:
        return "分组超过一万，未生成不完整报表。请缩小范围。"
    label = fields[col]["label"]
    unit = fields[col].get("unit", "") if op in ("合计", "平均值", "最大值", "最小值") else ""
    minimum = max(fields[col].get("minimum", 1), fields[group].get("minimum", 1) if group else 1)
    prefix = f"**{_safe(label)}{op}** · {_safe(row['name'])} · 授权范围内 {len(scope)} 家公司"
    if unit:
        prefix += " · 单位 " + _safe(unit)
    if minimum > 1:
        prefix += f" · 少于 {minimum} 条有效样本的结果已隐藏"
    if not group:
        return prefix + ("\n\n" + number(result[0][0]) if result else "\n\n未达到披露条件。")
    heading = _safe(fields[group]["label"])
    lines = [prefix, "", f"| {heading} | {'记录数' if op == '分布' else op} |", "| --- | ---: |"]
    lines.extend(f"| {_safe(k) if k is not None else '未记录'} | {number(value)} |" for k, value in result)
    if not result:
        lines.append("没有符合条件的数据。")
    return "\n".join(lines)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.lines = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden = max(self.hidden - 1, 0)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.lines.append(data.strip())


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


def _project(row, body, scope, text):
    cfg = row["config"]
    if row["kind"] == "web":
        page = _Text()
        page.feed(body)
        keys = [k for k in cfg["keywords"] if k in text]
        hits = [i for i, line in enumerate(page.lines) if any(k in line for k in keys)]
        if not hits:
            return "该网页中未找到匹配内容。"
        lines = page.lines[hits[0] : hits[0] + 6]
        return f"**网页摘录 · {_safe(row['name'])}**\n\n" + "\n\n".join("> " + _safe(line) for line in lines)[:1600]
    return project_api(row, api_rows(cfg, body), scope, text)


def api_rows(cfg, body):
    payload = json.loads(body)
    root = payload
    if cfg.get("path"):
        for part in cfg["path"].split("."):
            if not isinstance(payload, dict):
                raise ValueError("接口路径不是对象")
            payload = payload.get(part)
    if not isinstance(payload, list) or any(not isinstance(v, dict) or cfg["company_field"] not in v or v[cfg["company_field"]] in ("", None) for v in payload):
        raise ValueError("接口返回值缺少公司编码")
    if isinstance(root, dict):
        total = root.get(cfg.get("total_field") or "total")
        if root.get("has_more") or root.get("next") or (total is not None and str(total) != str(len(payload))) or (cfg.get("total_field") and total is None):
            raise ValueError("接口结果存在未读取的分页，禁止使用部分数据统计")
    return payload


def project_api(row, payload, scope, text):
    from collections import Counter

    cfg = row["config"]
    codes = set(scope.values())
    items = [x for x in payload if str(x[cfg["company_field"]]) in codes]
    field = cfg.get("value_field")
    op = operation(text)
    prefix = f"**{_safe(row['name'])}** · 本次接口返回的授权记录共 {len(items)} 条。"
    if op == "计数":
        return prefix
    if op == "分布":
        dim = cfg.get("group_field")
        if not dim:
            return prefix + "尚未配置分组字段，无法展示分布。"
        if any(dim not in item for item in items):
            raise ValueError("接口分组字段缺失，已停止统计")
        counts = Counter(str(x[dim]) if x[dim] is not None else "未记录" for x in items)
        if len(counts) > 10000:
            raise ValueError("分组超出上限")
        return prefix + "\n\n| 分组 | 记录数 |\n| --- | ---: |\n" + "\n".join(f"| {_safe(k)} | {n} |" for k, n in counts.most_common())
    if not field:
        raise ValueError("未指定接口数值字段")
    try:
        values = [x[field] for x in items if x[field] is not None]
        if op in ("非空数", "去重数"):
            return prefix + f" {_safe(field)}{op}为 " + str(len(values) if op == "非空数" else len(set(values)))
        nums = [Decimal(str(x)) for x in values]
        if any(not x.is_finite() or abs(x.adjusted()) > 40 for x in nums):
            raise ValueError
    except (KeyError, ValueError, InvalidOperation, TypeError):
        raise ValueError("接口数值字段异常") from None
    if not nums:
        return "授权范围内无有效数值。"
    v = {"合计": sum, "最大值": max, "最小值": min, "平均值": lambda n: sum(n) / len(n)}[op](nums)
    return f"{prefix} {_safe(field)}{op}为 {number(v)}，有效 {len(values)} 条。"


async def online(row, text, scope):
    if row["kind"] == "api":
        from app.gateway.applications.api_catalog import fetch_rows, translate

        external = translate(row, scope)
        return project_api(row, await fetch_rows(row), external, text)
    return await run_in_threadpool(_project, row, await _fetch(row), scope, text)
