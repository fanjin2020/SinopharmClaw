"""将已发布的业务术语、查询期间和组织范围编译成查询计划。授权不足时不改查其他来源。"""

import re
from dataclasses import dataclass, replace
from decimal import Decimal

import sqlalchemy as sa

from app.gateway.applications import catalog, derived_dimensions, disclosure, metric_units, metrics, periods
from app.gateway.data_sources.access import business_access
from sinopharm.persistence.applications import fiscal_calendars
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit


@dataclass(frozen=True)
class Completeness:
    status: str
    complete: bool = False
    closed_through: int | None = None
    epoch: str | None = None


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
    period_evidence: tuple[Completeness, ...] = ()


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
    for item in pub.get("derived_dimensions", []):
        if item["name"] != label:
            continue
        rule = derived_dimensions.DIMENSION.validate_python(item)
        for t, edge in routes:
            if t == rule.table and pub["tables"][t]["fields"].get(rule.field, {}).get("enabled"):
                found.append((t, rule.field, edge, rule))
    if len(found) != 1:
        raise ValueError("分组字段不在已审核路径中或存在重名，请指定唯一的分组名称")
    return found[0]


LIMITS = {"大于": ">", "超过": ">", "高于": ">", "低于": "<", "小于": "<", "不低于": ">=", "不高于": "<=", "至少": ">=", "至多": "<=", "等于": "="}
UNIT_NAMES = "|".join(re.escape(unit) for unit in sorted((*metric_units.SCALES, "％"), key=len, reverse=True))
THRESHOLD = re.compile(r"(不低于|不高于|至少|至多|超过|大于|小于|高于|低于|等于|>=|<=|=|>|<)\s*(-?\d{1,15}(?:\.\d{1,6})?)\s*(" + UNIT_NAMES + r")?")


def shape(rest, derived_names=()):
    group = ""
    if derived_names:
        options = "|".join(re.escape(name) for name in sorted(derived_names, key=len, reverse=True))
        pattern = r"按\s*(" + options + r")(?=统计|分组|汇总|分析|对比|拆分|拆|展示|列出|看看|查询|呢|的|\s|[，。、？！,?!]|$)"
        found = list(re.finditer(pattern, rest))
        if len(found) > 1:
            raise ValueError("一次仅支持一个派生分组")
        if found:
            match = found[0]
            group = match[1]
            rest = rest[: match.start()] + " " + rest[match.end() :]
    monthly = bool(re.search(r"按月(?:份)?|逐月|每月|各月|分月", rest))
    rest = re.sub(r"按月(?:份)?|逐月|每月|各月|分月", " ", rest)
    rest = re.sub(r"各(?:家)?公司|分公司统计|按公司", "按公司", rest)
    rest = re.sub(r"各二级公司", "按二级公司", rest)
    if m := re.search(r"按\s*([^\s，、。？,?]{1,40}?)(?=统计|分组|汇总|分析|对比|拆分|拆|展示|列出|看看|查询|呢|的|\s|[，。？,?]|$)", rest):
        if group:
            raise ValueError("一次仅支持一个分组")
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


def _read_count(graph, required, period, monthly):
    if monthly:
        total = len(required) * period.length
    else:
        total = len(required)
        if period.length > 1:
            total += sum(period.length - 1 for n in required if graph.items[n].aggregation and graph.items[n].aggregation.time == "月均")
    return total * (2 if period.comparison else 1)


def read_count(plan, row):
    return _read_count(metrics.Graph(row["published"]["metrics"]), plan.required, plan.period, plan.monthly)


def build(row, names, period, *, fixed_group=None, fixed_monthly=False, company_count=1, check_aggregation=True, graph=None):
    pub = row["published"]
    if graph is None:
        graph = metrics.Graph(pub["metrics"])
    required = tuple(dict.fromkeys(k for name in names for k in graph.leaves(name)))
    threshold = None
    residual = period.rest
    if match := THRESHOLD.search(residual):
        if len(names) != 1 or period.comparison:
            raise ValueError("请指定一个指标筛选当前值，比较期间请另行查询")
        op, num, unit = match.groups()
        m = graph.items[names[0]]
        expected = m.unit
        unit = (unit or (m.units.display if m.units else expected)).replace("％", "%")
        amount = Decimal(num)
        if m.units:
            amount = metric_units.convert(amount, unit, expected)
        elif unit != expected:
            if unit not in ("万元", "亿元") or expected != "元":
                raise ValueError("比较单位与已发布指标不一致")
            amount = metric_units.convert(amount, unit, expected)
        threshold = (LIMITS.get(op, op), amount)
        residual = residual[: match.start()] + " " + residual[match.end() :]
    monthly, group = shape(residual, [rule["name"] for rule in pub.get("derived_dimensions", [])]) if fixed_group is None else (fixed_monthly, fixed_group)
    if monthly and not period.start:
        raise ValueError("按月分析请提供年度、季度或月份区间")
    if check_aggregation:
        metrics.check_aggregation(graph, names, period, monthly=monthly, group=group, company_count=company_count)
    count = _read_count(graph, required, period, monthly)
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
            t, k, edge = dims[name][:3]
            if len(dims[name]) == 4:
                derived_dimensions.field_check(dims[name][3], pub, derived_dimensions.adapter(row))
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
        # 六位金额也可能恰好符合年月或法人编码格式，先提取阈值，再识别期间和范围。
        conditions = THRESHOLD.findall(rest)
        if len(conditions) > 1:
            raise ValueError("一次仅支持一个汇总值筛选条件")
        rest = THRESHOLD.sub(" ", rest)
        fiscal = re.findall(r"财年累计|QTD|LTM", rest, flags=re.IGNORECASE)
        closed = "仅已关账" in rest
        for phrase in fiscal:
            rest = rest.replace(phrase, " ")
        if fiscal:
            rest = re.sub(r"截至|截止(?:到)?", " ", rest)
        rest = rest.replace("仅已关账", " ")
        period = periods.parse(rest)
        if fiscal:
            if len(fiscal) != 1 or period.length != 1:
                raise ValueError("财年累计、QTD 和 LTM 需要单独指定截止月份")
            period = await cumulative(db, row, fiscal[0].upper(), period.start, comparison=period.comparison, rest=period.rest, closed_only=closed)
        elif closed:
            if not period.start:
                raise ValueError("已关账查询需要指定年月")
            period = replace(period, closed_only=True, token=period.token + "仅已关账")
        company_text = period.rest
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


async def authorized(db, uid, row, names, period, limited, *, group=None, monthly=False, check_completeness=True, graph=None, catalog_checks=None):
    """结构化计划和自然语言计划共用同一套表、字段及公司匹配检查。"""
    if not limited or not row["permissions"] or not catalog.fresh_enough(row):
        raise PermissionError
    if graph is None:
        graph = metrics.Graph(row["published"]["metrics"])
    plan, tables = build(row, names, period, fixed_group=group, fixed_monthly=monthly, company_count=len(limited), check_aggregation=False, graph=graph)
    for metric, floor, salary in disclosure.plan_leaves(row, plan, graph=graph):
        disclosure.check_publication(
            floor,
            metric,
            period,
            plan.group,
            len(limited),
            partial=bool(row.get("_partial_companies", set()).intersection(limited)),
            monthly=plan.monthly,
            salary=salary,
        )
        if floor > 1 and not row.get("studio_person_key"):
            _, path = catalog.scope_path(row["published"]["tables"], row["published"]["relations"], metric.table, metric.route)
            if row["config"].get("connection") != "system-hr" or "personnel_records" not in {metric.table, *(edge["right"] for edge in path)}:
                raise PermissionError("缺少可核验的人员去重键")
    # 先执行所有入口共用的披露检查，再判断该指标能否在已授权单元上组合。
    metrics.check_aggregation(graph, names, period, monthly=plan.monthly, group=plan.group, company_count=len(limited))
    if row["config"].get("connection") == "system-hr":
        if "payroll_records" in tables:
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
            if table not in tables:
                continue
            key = (uid, table)
            if catalog_checks is None or key not in catalog_checks:
                granted = await business_access(db, uid, payroll=table == "payroll_records")
                if catalog_checks is not None:
                    catalog_checks[key] = granted
            else:
                granted = catalog_checks[key]
            if not granted:
                raise PermissionError
    if any(row["published"]["tables"][t]["mode"] == "code" for t in tables):
        from .sql_bounds import in_batches

        conflict_key = (uid, "company-conflict", frozenset(limited.values()))
        if catalog_checks is None or conflict_key not in catalog_checks:
            conflict = sa.select(Unit.code).where(Unit.kind == "company", Unit.active.is_(True), in_batches(Unit.code, limited.values())).group_by(Unit.code).having(sa.func.count() > 1).limit(1)
            duplicate = await db.scalar(conflict) is not None
            if catalog_checks is not None:
                catalog_checks[conflict_key] = duplicate
        else:
            duplicate = catalog_checks[conflict_key]
        if duplicate:
            return {"deny": "公司编码重复，无法安全匹配数据。"}
    policy_comparison = period.comparison and any(graph.items[n].aggregation and graph.items[n].aggregation.time != "禁止" for n in (*plan.names, *plan.required))
    if check_completeness and period.start and (period.mode or period.closed_only or policy_comparison):
        from app.gateway.applications.closing import read_watermark

        base = period.baseline()
        if monthly and period.comparison == "环比":
            base = periods.Period(periods.shift(period.start, -1), periods.shift(period.end, -1))
        evidence = []
        for window in (period, base) if period.comparison else (period,):
            value = await read_watermark(db, row, sorted(set(limited.values())), window.start, periods.shift(window.end, -1))
            evidence.append(Completeness(value["status"], value["complete"], value["closed_through"], value["epoch"]))
        if period.closed_only and not all(e.complete for e in evidence):
            raise ValueError("该期间尚无覆盖所选公司的有效关账确认")
        plan = replace(plan, period_evidence=tuple(evidence))
    return row, plan, limited


async def cumulative(db, row, mode, through, **options):
    history = await db.scalar(sa.select(fiscal_calendars.c.calendars).where(fiscal_calendars.c.app_id == row["app_id"]))
    return periods.cumulative(mode, through, history or [], **options)
