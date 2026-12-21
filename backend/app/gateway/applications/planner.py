"""将已发布的业务术语、查询期间和组织范围编译成查询计划。授权不足时不改查其他来源。"""

import re
from dataclasses import dataclass, replace
from decimal import Decimal

import sqlalchemy as sa

from app.gateway.applications import catalog, disclosure, metrics, periods
from app.gateway.data_sources.access import business_access
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit


@dataclass(frozen=True)
class Plan:
    names: tuple[str, ...]
    period: periods.Period
    monthly: bool
    group: str
    dimensions: dict
    required: tuple[str, ...]
    export: bool
    threshold: tuple[str, Decimal] | None = None


def matches(text, items):
    """长名称优先，避免净收入同时命中收入，保留用户明确要求的多个指标。"""
    terms = {term: m["name"] for m in items for term in [m["name"], *filter(None, re.split(r"[,，、;；\s]+", m.get("aliases", "")))]}
    found = []
    for key in sorted(terms, key=len, reverse=True):
        pattern = re.escape(key)
        if key.isascii() and key.replace("_", "").isalnum():
            pattern = r"(?<![A-Za-z0-9_])" + pattern + r"(?![A-Za-z0-9_])"
        text, count = re.subn(pattern, " ", text, flags=re.I)
        if count:
            found.append((terms[key], len(key)))
    return tuple(dict.fromkeys(k for k, _ in found)), text, sum(n for _, n in found)


def dimension(pub, chain, label):
    if label in ("", "公司"):
        return None
    found = []
    # 主链没有经过的维表只能经确认过的多对一边连接，并须能在同一公司编码体系内再次校验。
    routes = [(t, None) for t in chain]
    for edge in pub["relations"]:
        dest = pub["tables"][edge["right"]]
        if edge["enabled"] and edge["left"] in chain and edge["right"] not in chain and dest["enabled"] and dest["company_key"] and dest["mode"] == pub["tables"][chain[-1]]["mode"]:
            routes.append((edge["right"], edge))
    for t, edge in routes:
        for k, f in pub["tables"][t]["fields"].items():
            if f["enabled"] and label in (k, f["label"], *re.split(r"[,，、;；\s]+", f["aliases"])):
                found.append((t, k, edge))
    if len(found) != 1:
        raise ValueError("分组字段不在已审核路径中或存在重名，请指定唯一的分组名称")
    return found[0]


LIMITS = {"大于": ">", "超过": ">", "高于": ">", "低于": "<", "小于": "<", "不低于": ">=", "不高于": "<=", "至少": ">=", "至多": "<=", "等于": "="}
THRESHOLD = re.compile(r"(不低于|不高于|至少|至多|超过|大于|小于|高于|低于|等于|>=|<=|=|>|<)\s*(-?\d{1,15}(?:\.\d{1,6})?)\s*(万元|亿元|元|人|笔|单|%|％)?")


def shape(rest):
    monthly = bool(re.search(r"按月(?:份)?|逐月|每月|各月|分月", rest))
    rest = re.sub(r"按月(?:份)?|逐月|每月|各月|分月", " ", rest)
    group = ""
    rest = re.sub(r"各(?:家)?公司|分公司统计|按公司", "按公司", rest)
    rest = re.sub(r"各二级公司", "按二级公司", rest)
    if m := re.search(r"按\s*([^\s，、。？,?]{1,40}?)(?=统计|分组|汇总|分析|对比|拆分|拆|展示|列出|看看|查询|呢|的|\s|[，。？,?]|$)", rest):
        group = m[1]
        rest = rest[: m.start()] + rest[m.end() :]
    # 未识别的业务条件不能被静默丢弃，否则会把局部统计答成全量。
    residue = re.sub(
        r"请问|请帮我|帮我|麻烦|统计|查询|查一下|查下|查|一下|看看|分析|展示|汇总|列出|对比|比较|分别|分组|情况|是多少|多少|如何|怎么样|变化|增长率|增幅|结果|数据|指标|授权范围内|所有公司|全部公司|全集团|以及|和|与|及|的|呢|那|[，。、？！：,?!\s]",
        "",
        rest,
    )
    if residue:
        raise ValueError("还有未识别的条件。请使用已发布的指标、期间、公司和分组字段，未使用全量数据代替。")
    return monthly, group


def build(row, names, period, *, fixed_group=None, fixed_monthly=False):
    pub = row["published"]
    graph = metrics.Graph(pub["metrics"])
    required = tuple(dict.fromkeys(k for name in names for k in graph.leaves(name)))
    threshold = None
    residual = period.rest
    if match := THRESHOLD.search(residual):
        if len(names) != 1 or period.comparison:
            raise ValueError("请指定一个指标筛选当前值，比较期间请另行查询")
        op, num, unit = match.groups()
        expected = graph.items[names[0]].unit
        weight = {"万元": 10000, "亿元": 100000000}
        if unit and unit.replace("％", "%") != expected and not (unit in weight and expected == "元"):
            raise ValueError("比较单位与已发布指标不一致")
        threshold = (LIMITS.get(op, op), Decimal(num) * (weight[unit] if unit in weight and expected == "元" else 1))
        residual = residual[: match.start()] + " " + residual[match.end() :]
    monthly, group = shape(residual) if fixed_group is None else (fixed_monthly, fixed_group)
    if monthly and not period.start:
        raise ValueError("按月分析请提供年度、季度或月份区间")
    count = len(required) * (period.length if monthly else 1) * (2 if period.comparison else 1)
    if count > 96 or len(names) > 12:
        raise ValueError("查询计划过大，请减少指标或月份")
    dims = {}
    export = True
    connected = set()
    for name in required:
        m = graph.items[name]
        _, edges = catalog.scope_path(pub["tables"], pub["relations"], m.table, m.route)
        chain = [m.table, *(e["right"] for e in edges)]
        connected.update(chain)
        if not set(chain) <= row["permissions"]:
            raise PermissionError
        if period.start and not m.time_key:
            raise ValueError("指标尚未配置时间字段，不能按指定期间统计")
        if not period.start and m.time_mode in ("期初在职", "期末在职", "变动事件"):
            raise ValueError("任职与异动指标需要指定统计期间")
        dims[name] = dimension(pub, chain, group)
        if row["config"].get("connection") == "system-hr" and m.table == "payroll_records" and dims[name]:
            raise ValueError("系统薪酬仅允许公司或月份汇总")
        uses = [(m.table, m.field, "aggregate")]
        if group == "公司":
            uses.append((m.table, m.field, "group"))
        if m.time_key and period.start:
            uses.append((m.table, m.time_key, "aggregate"))
            if monthly:
                uses.append((m.table, m.time_key, "group"))
        uses.extend((m.table, c.field, "aggregate") for c in m.filters)
        if dims[name]:
            t, k, edge = dims[name]
            if pub["tables"][t]["fields"][k].get("sensitive"):
                raise PermissionError("敏感字段不能作为报告分组")
            if t not in row["permissions"]:
                raise PermissionError
            if edge and row["config"].get("connection") == "system-hr":
                raise ValueError("系统人力数据仅允许沿已审核的公司链分组")
            connected.add(t)
            uses.append((t, k, "group"))
        for t, k, action in uses:
            grants = row["columns"].get((t, k), set())
            if action not in grants:
                raise PermissionError
            export &= "export" in grants
        disclosure_fields = [pub["tables"][t]["fields"][k] for t, k, _ in uses]
        if person_key := row.get("studio_person_key"):
            disclosure_fields.append(pub["tables"][m.table]["fields"][person_key])
        # 工资已有法人和月份规则。这里提前拒绝其他受保护指标的非月度发布计划。
        disclosure.check_period(disclosure.minimum(row, disclosure_fields), m.time_key, period, monthly=monthly)
    return Plan(names, period, monthly, group, dims, required, export, threshold), connected


async def choose(db, uid, text, sources, scope, resolve, rank, only=None):
    options = []
    for row in sources:
        if row["kind"] not in ("database", "api") or (only and row["id"] != only):
            continue
        items = (row["published"] or {}).get("metrics", [])
        if not items:
            continue
        names, rest, score = matches(text, items)
        if not names:
            continue
        priority = rank(text, [row["name"], *row["config"].get("keywords", [])])
        options.append(((score, priority), row, names, rest))
    if not options:
        return None
    best = max(o[0] for o in options)
    winners = [o for o in options if o[0] == best]
    if len(winners) != 1:
        return {"answer": "请补充数据源名称以区分同名指标。"}
    _, row, names, rest = winners[0]
    if not scope or not row["permissions"]:
        return {"deny": "当前账号没有该指标的业务权限或公司范围。"}
    if not catalog.fresh_enough(row):
        return {"answer": "数据源结构核验已过期，请管理员重新学习并审核。"}
    try:
        rest = rest.replace(row["name"], " ")
        period = periods.parse(rest)
        # 不把金额阈值误识别为公司编号。只屏蔽已完整解析的数值，稍后放回计划复核。
        conditions = THRESHOLD.findall(period.rest)
        if len(conditions) > 1:
            raise ValueError("一次仅支持一个汇总值筛选条件")
        company_text = THRESHOLD.sub(" ", period.rest)
        resolved = await resolve(db, company_text, scope)
        if isinstance(resolved, dict):
            return resolved
        limited, remaining = resolved
        row["target_codes"] = sorted(set(limited.values())) if company_text != remaining else []
        if conditions:
            remaining += " " + "".join(conditions[0])

        return await authorized(db, uid, row, names, replace(period, rest=remaining), limited)
    except PermissionError:
        return {"deny": "当前账号缺少该指标所需的角色、业务表或字段权限。"}
    except ValueError as exc:
        return {"answer": str(exc) if type(exc) is ValueError else "请重新核验已发布的指标口径。"}


async def authorized(db, uid, row, names, period, limited, *, group=None, monthly=False):
    """结构化计划和自然语言计划共用同一套表、字段及公司匹配检查。"""
    if not limited or not row["permissions"] or not catalog.fresh_enough(row):
        raise PermissionError
    plan, tables = build(row, names, period, fixed_group=group, fixed_monthly=monthly)
    if row["config"].get("connection") == "system-hr":
        if "payroll_records" in tables:
            graph = metrics.Graph(row["published"]["metrics"])
            if any(graph.items[name].table == "payroll_records" and graph.items[name].operation not in ("合计", "平均值", "记录数", "非空数") for name in plan.required):
                raise PermissionError("系统薪酬不允许按个人极值或金额去重披露")
            # 工资披露以完整获准的法人和独立月份为单位，禁止同时发布可相减的跨组小计。
            if row.get("_partial_companies", set()).intersection(limited):
                raise PermissionError("当前部门范围不满足薪酬披露条件")
            if len(limited) > 1 and plan.group != "公司":
                raise ValueError("多公司薪酬查询须按公司分组")
            if not period.start or period.length > 1 and not plan.monthly:
                raise ValueError("薪酬请指定月份，多月请按月查询")
        for table in ("payroll_records", "personnel_records"):
            if table in tables and not await business_access(db, uid, payroll=table == "payroll_records"):
                raise PermissionError
    if any(row["published"]["tables"][t]["mode"] == "code" for t in tables):
        from .sql_bounds import in_batches

        conflict = sa.select(Unit.code).where(Unit.kind == "company", Unit.active.is_(True), in_batches(Unit.code, limited.values())).group_by(Unit.code).having(sa.func.count() > 1).limit(1)
        if await db.scalar(conflict) is not None:
            return {"deny": "公司编码重复，无法安全匹配数据。"}
    return row, plan, limited
