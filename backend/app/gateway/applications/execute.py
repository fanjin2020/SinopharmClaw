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
    for terms, op in [("平均|均值", "平均值"), ("最高|最大", "最大值"), ("最低|最小", "最小值"), ("合计|总额|总和|求和|累计", "合计"), ("多少条|条数|数量|计数|记录数", "计数")]:
        if re.search(terms, text):
            return op
    return "分布"


def aggregate(plan, text, scope, schema):
    row, table, col, group = plan
    pub = row["published"]
    tables = pub["tables"]
    anchor, path = catalog.scope_path(tables, pub["relations"], table)
    attrs = tables[table]["fields"]
    numeric = attrs[col]["numeric"]
    op = operation(text)
    if op == "最大值" and "最高学历" in text and not numeric:
        op = "分布"
    if op not in ("计数", "分布") and not numeric:
        raise ValueError("该指标不是数值字段，请选择计数或分布")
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
        # 不能通过修改公司键使系统表绕过有效主职和组织归属校验。
        if "personnel_records" in metadata.tables:
            people = metadata.tables["personnel_records"]
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            req = HRDatabaseQuery(action="headcount")
            _, departments = _directories(ORGANIZATION_UNITS, ORGANIZATION_UNITS.c.id.in_(list(scope)), req)
            allowed = _allowed_people(personnel_records, departments, req, today)
            conditions.append(people.c.record_id.in_(sa.select(allowed.c.record_id)))
        if "organization_units" in metadata.tables:
            units = metadata.tables["organization_units"]
            conditions.extend([units.c.active.is_(True), sa.or_(units.c.id.in_(list(scope)), units.c.company_id.in_(list(scope)))])
        if "payroll_records" in metadata.tables and "personnel_records" not in metadata.tables:
            raise ValueError("薪酬必须通过任职记录关联公司")
    key = main.c[col]
    metrics = {"计数": sa.func.count, "平均值": sa.func.avg, "最大值": sa.func.max, "最小值": sa.func.min, "合计": sa.func.sum}
    metric = metrics.get(op, sa.func.count)(key) if op != "分布" else sa.func.count()
    if row["config"]["connection"] == "system-hr" and table == "payroll_records":
        from deerflow.persistence.organization.payroll import MONEY

        if op == "分布" or group or col not in MONEY:
            raise ValueError("系统薪酬仅支持已授权的金额汇总")
        if op != "计数":
            metric = metric / 100
    group = col if op == "分布" else group
    if group:
        dimension = main.c[group]
        stmt = sa.select(dimension, metric).select_from(expr).where(*conditions).group_by(dimension).order_by(metric.desc(), dimension).limit(51)
    else:
        stmt = sa.select(metric).select_from(expr).where(*conditions)
    return stmt, op, group


def number(v):
    if v is None:
        return "无有效记录"
    if isinstance(v, (Decimal, float)):
        return f"{v:,.2f}"
    return _safe(v)


async def query(plan, text, scope):
    row, table, col, group = plan
    fields = row["published"]["tables"][table]["fields"]
    async with catalog.connection(row) as (conn, schema):
        stmt, op, group = aggregate(plan, text, scope, schema)
        result = (await conn.execute(stmt)).all()
    label = fields[col]["label"]
    prefix = f"**{_safe(label)}{op}** · {_safe(row['name'])} · 授权范围内 {len(scope)} 家公司"
    if not group:
        return f"{prefix}\n\n{number(result[0][0])}"
    heading = _safe(fields[group]["label"])
    lines = [prefix, "", f"| {heading} | {'记录数' if op == '分布' else op} |", "| --- | ---: |"]
    lines.extend(f"| {_safe(k) if k is not None else '未记录'} | {number(value)} |" for k, value in result[:50])
    if not result:
        lines.append("没有符合条件的数据。")
    if len(result) > 50:
        lines.append("\n仅显示前 50 组，请缩小查询范围。")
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


async def _fetch(row):
    cfg = row["config"]
    headers = {"Accept-Encoding": "identity"}
    if row["secret"] and row["kind"] == "api":
        headers["Authorization"] = "Bearer " + await catalog.credential(row)
    # 固定地址、解析后固定目标 IP、禁用重定向，绝不把原问题、账号和内部信息附在 URL 上。
    client = await run_in_threadpool(personal_httpx_client_factory, headers=headers, timeout=7)
    async with client, client.stream("GET", cfg["url"]) as r:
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
    payload = json.loads(body)
    if cfg["path"]:
        for part in cfg["path"].split("."):
            if not isinstance(payload, dict):
                raise ValueError("接口路径不是对象")
            payload = payload.get(part)
    if not isinstance(payload, list) or any(not isinstance(v, dict) or cfg["company_field"] not in v for v in payload):
        raise ValueError("接口返回值缺少公司编码")
    codes = set(scope.values())
    items = [x for x in payload if str(x[cfg["company_field"]]) in codes]
    field = cfg.get("value_field")
    op = operation(text)
    if op in ("分布", "计数"):
        return f"**{_safe(row['name'])}** · 本次接口返回的授权记录共 {len(items)} 条。"
    if not field:
        raise ValueError("未指定接口数值字段")
    try:
        nums = [Decimal(str(x[field])) for x in items]
        if any(not x.is_finite() or abs(x.adjusted()) > 40 for x in nums):
            raise ValueError
    except (KeyError, ValueError, InvalidOperation):
        raise ValueError("接口数值字段异常") from None
    if not nums:
        return "授权范围内无匹配记录。"
    v = {"合计": sum, "最大值": max, "最小值": min, "平均值": lambda n: sum(n) / len(n)}[op](nums)
    return f"**{_safe(row['name'])}** · 授权范围内本次返回 {len(items)} 条，{_safe(field)}{op}为 {number(v)}。"


async def online(row, text, scope):
    return await run_in_threadpool(_project, row, await _fetch(row), scope, text)
