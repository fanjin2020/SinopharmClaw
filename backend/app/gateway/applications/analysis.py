"""按已确认的关联路径先聚合再组合。基础指标使用同一只读连接，缺少基期或分母时不补零。"""

import operator
from contextlib import AsyncExitStack
from datetime import timedelta
from decimal import Decimal, localcontext
from itertools import batched

import sqlalchemy as sa

from app.gateway.applications import catalog, derived_dimensions, disclosure, execute, metric_units, metrics, periods
from app.gateway.data_sources.system_dictionary import ALLOWED_AGGREGATES, HISTORY, amount_policy

OPS = {"=": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}


def statement(row, m, period, group, dim, scope, schema, *, driver=None, month_slices=()):
    pub = row["published"]
    tables = pub["tables"]
    fields = tables[m.table]["fields"]
    snapshot = m.time_mode in ("期初在职", "期末在职")
    instant = None
    if snapshot:
        instant = period.last if m.time_mode == "期末在职" else periods.first(period.start) - timedelta(days=1)
    movement = (periods.first(period.start), period.last) if m.time_mode == "变动事件" else None
    metadata, main, expr, conditions, company = execute.bound_source(row, m.table, scope, schema, as_of=instant, movement=movement, route=m.route)
    system = row["config"]["connection"] == "system-hr"
    policy = amount_policy(m.table, system)
    salary = policy is not None
    slice_key = None
    if month_slices:
        # 仅普通外部年月数值列共用扫描。按原来的左闭右开区间逐段筛选，跳过没有请求的月份。
        date = main.c[m.time_key]
        ranges = [sa.and_(date >= item.start, date < item.end) for item in month_slices]
        conditions.append(sa.or_(*ranges))
        slice_key = sa.case(*((condition, index) for index, condition in enumerate(ranges)))
    elif period.start and not snapshot:
        date = main.c[m.time_key]
        field = fields[m.time_key]
        if m.time_mode == "年月" or (m.time_mode == "自动" and field["numeric"]):
            start, end = period.start, period.end
            if not field["numeric"]:
                start, end = str(start), str(end)
        else:
            start, end = periods.first(period.start), periods.first(period.end)
            if not any(x in field["type"].upper() for x in ("DATE", "TIME")):
                start, end = start.isoformat(), end.isoformat()
        conditions.extend([date >= start, date < end])
    used = [fields[m.field], *(fields[c.field] for c in m.filters)]
    if period.start and m.time_key:
        used.append(fields[m.time_key])
    for c in m.filters:
        value = Decimal(c.value) if fields[c.field]["numeric"] else c.value
        conditions.append(OPS[c.op](main.c[c.field], value))
    key = main.c[m.field]
    op = m.operation
    if op == "记录数":
        metric = sa.func.count()
    elif op == "去重数":
        metric = sa.func.count(sa.distinct(key))
    else:
        metric = {"合计": sa.func.sum, "平均值": sa.func.avg, "最大值": sa.func.max, "最小值": sa.func.min, "非空数": sa.func.count}[op](key)
    if salary and op not in ALLOWED_AGGREGATES:
        raise PermissionError("系统薪酬不允许按个人极值或金额去重披露")
    # 金额先保留整数分。均值用精确的分子和分母，避免 SQLite AVG 提前转为浮点。
    if salary and op == "平均值":
        metric = sa.func.sum(key)
    dimension = None
    if group == "公司":
        dimension = company
    elif dim:
        if dim[2] and row.get("_partial_companies", set()).intersection(scope):
            raise PermissionError("局部部门不可跨路径读取维度")
        t, col, edge = dim[:3]
        if edge:
            target = sa.Table(t, metadata, *(sa.Column(k) for k in tables[t]["fields"]), schema=schema)
            origin = next(obj for obj in metadata.tables.values() if obj.name == edge["left"])
            expr = expr.join(target, sa.and_(origin.c[edge["column"]] == target.c[edge["target"]], target.c[tables[t]["company_key"]] == company))
        used.append(tables[t]["fields"][col])
        dimension_table = next(obj for obj in metadata.tables.values() if obj.name == t)
        dimension = dimension_table.c[col]
        if len(dim) == 4:
            dimension = derived_dimensions.sql_expression(dim[3], dimension, driver or derived_dimensions.adapter(row))
    columns = [dimension, metric] if dimension is not None else [metric]
    if salary and op == "平均值":
        columns.append(sa.func.count(key))
    if slice_key is not None:
        columns.insert(0, slice_key)
    stmt = sa.select(*columns).select_from(expr).where(*conditions)
    if slice_key is not None:
        # 首列为月份序号。先分月再计算人数和披露门槛，不能把多个月的人数合并。
        stmt = stmt.group_by(sa.literal_column("1"))
    if dimension is not None:
        # 按首个选择列归组，SQL 中的 CASE 只绑定一次。这里的列序号是编译器常量。
        stmt = stmt.group_by(sa.literal_column("1") if dim and len(dim) == 4 else dimension)
    # 汇总空集不能充当已知零值。系统人力及薪酬始终按不同员工人数核验披露阈值。
    sample = sa.func.count() if op == "记录数" else sa.func.count(key)
    if system and "personnel_records" in metadata.tables:
        person = sa.func.trim(metadata.tables["personnel_records"].c[HISTORY["key"]])
        sample = sa.func.count(sa.distinct(person if op == "记录数" else sa.case((key.is_not(None), person))))
    if person_key := row.get("studio_person_key"):
        person = sa.func.trim(sa.cast(main.c[person_key], sa.String))
        used.append(fields[person_key])
        # 无效人员键不能计入人数，也不能让相应金额混入合计。
        valid = sa.func.length(person) > 0
        stmt = stmt.having(sa.func.count(sa.case((valid, 1))) == sa.func.count())
        sample = sa.func.count(sa.distinct(person if op == "记录数" else sa.case((key.is_not(None), person))))
    minimum = disclosure.minimum(row, used, salary=salary)
    partial = bool(row.get("_partial_companies", set()).intersection(scope))
    for item in month_slices or (period,):
        disclosure.check_publication(minimum, m, item, group, len(scope), partial=partial, salary=salary)
    if minimum > 1 and not (person_key or system and "personnel_records" in metadata.tables):
        raise ValueError("缺少可核验的人员去重键")
    if minimum > 1 and not person_key:
        stmt = stmt.having(sa.func.count(sa.case((sa.func.length(person) > 0, 1))) == sa.func.count())
    if policy and not any(f.field == policy["category"] for f in m.filters):
        # 未按工资类型筛选时，各非空类型必须分别达到阈值，防止以合计减去公开类型推回小组。
        for kind in policy["choices"]:
            included = main.c[policy["category"]] == kind
            if op != "记录数":
                included = sa.and_(included, key.is_not(None))
            n = sa.func.count(sa.distinct(sa.case((included, person))))
            stmt = stmt.having(sa.or_(n == 0, n >= minimum))
    stmt = stmt.having(sample >= minimum)
    scale = metric_units.scale(policy["output"]) / metric_units.scale(policy["storage"]) if policy and op in ("合计", "平均值") else None
    # 每月单独执行 _groups 的分组上限检查，多取一行以识别截断。
    return stmt.limit(row.get("_breakdown_limit", 10000) * max(1, len(month_slices)) + 1), scale


async def aggregate(conn, schema, row, m, period, group, dim, scope):
    from app.gateway.applications.query_budget import execute_metric

    stmt, scale = statement(row, m, period, group, dim, scope, schema, driver=conn.dialect.name)
    result = (await execute_metric(conn, row, stmt)).all()
    return _groups(result, row, m, group, dim, scope, scale)


def _groups(result, row, m, group, dim, scope, scale):
    if len(result) > row.get("_breakdown_limit", 10000):
        raise ValueError("结果分组超过上限，请缩小查询范围")
    out = {}
    for record in result:
        k = record[0] if group else ""
        if group == "公司":
            k = scope.get(str(k), str(k))
            if k not in scope.values():
                raise ValueError("公司编码与授权目录不一致")
        if dim and len(dim) == 4:
            if k not in range(len(dim[3].labels)):
                raise ValueError("数据库分桶字段不是有限数值")
            k = dim[3].labels[k]
        if k in out:
            raise ValueError("分组编码不唯一，请核对来源映射")
        if scale and m.operation == "平均值":
            total, count = record[-2:]
            out[k] = Decimal(total) / (scale * count) if total is not None and count else None
        else:
            v = record[-1]
            out[k] = None if v is None else Decimal(str(v)) / (scale or 1)
    return out


def _binding_count(conn, stmt):
    compiled = stmt.compile(dialect=conn.dialect, compile_kwargs={"render_postcompile": True})
    return len(compiled.positiontup or compiled.params)


def _shared_scan(conn, row, metric, months, group, dim):
    """只合并时间边界以外语义完全一致的月份。时点、事件及人力库仍独立编译。"""
    if conn.dialect.name not in ("sqlite", "postgresql") or row["config"]["connection"] == "system-hr":
        return False
    if len(months) > 24 or dim or group not in ("", "公司") or not metric.time_key or metric.time_mode not in ("年月", "自动"):
        return False
    field = row["published"]["tables"][metric.table]["fields"][metric.time_key]
    return field["numeric"] and len({month.start for month in months}) == len(months) and all(month.end == periods.shift(month.start, 1) for month in months)


def _unpack_months(result, scales, row, metric, group, dim, scope):
    parts = [[] for _ in scales]
    for record in result:
        parts[record[0]].append(record[1:])
    return [_groups(records, row, metric, group, dim, scope, scale) for records, scale in zip(parts, scales, strict=True)]


async def _aggregate_months(conn, schema, row, metric, months, group, dim, scope):
    """只合并同一基础指标的同粒度月切片，避免 UNION 隐式转换不同金额精度或分组类型。"""
    from app.gateway.applications.query_budget import execute_metric

    if len(months) == 1:
        return [await aggregate(conn, schema, row, metric, months[0], group, dim, scope)]

    if _shared_scan(conn, row, metric, months, group, dim):
        stmt, scale = statement(row, metric, months[0], group, dim, scope, schema, driver=conn.dialect.name, month_slices=months)
        if _binding_count(conn, stmt) <= 900:
            result = await execute_metric(conn, row, stmt)
            return _unpack_months(result, [scale] * len(months), row, metric, group, dim, scope)

    def branch(index, period):
        # 逐月独立编译公司、部门、时点、人数阈值及分组上限，外层序号只用于还原所属切片。
        stmt, scale = statement(row, metric, period, group, dim, scope, schema, driver=conn.dialect.name)
        result = stmt.subquery()
        return sa.select(sa.literal(index), *result.c), scale

    # 同一指标、相同授权的每月绑定数量一致。展开 IN 后估计单分支参数量，大范围保留单月执行。
    sample, _ = branch(0, months[0])
    bindings = _binding_count(conn, sample)
    size = min(24, max(1, 900 // max(bindings, 1)))
    output = []
    for chunk in batched(months, size):
        if len(chunk) == 1:
            output.append(await aggregate(conn, schema, row, metric, chunk[0], group, dim, scope))
            continue
        branches = [branch(index, period) for index, period in enumerate(chunk)]
        result = await execute_metric(conn, row, sa.union_all(*(stmt for stmt, _ in branches)))
        output.extend(_unpack_months(result, [scale for _, scale in branches], row, metric, group, dim, scope))
    return output


def fmt(value):
    if value is None:
        return "不可计算"
    return f"{value:,.4f}".rstrip("0").rstrip(".")


def windows(plan):
    return plan.period.months() if plan.monthly else [plan.period]


def leaf_windows(metric, window):
    policy = metric.aggregation
    if not policy or window.length <= 1:
        return [window]
    if policy.time == "期末":
        return [periods.Period(periods.shift(window.end, -1), window.end)]
    if policy.time == "月均":
        return window.months()
    return [window]


def complete_mean(groups):
    with localcontext() as context:
        context.prec = 38
        keys = set.intersection(*(set(g) for g in groups))
        return {k: sum(g[k] for g in groups) / len(groups) for k in keys if all(g[k] is not None for g in groups)}


def _evaluate(graph, plan, scope, data):
    keys = set().union(*(set(v) for v in data.values()))
    if plan.group == "公司":
        keys.update(scope.values())
    elif not plan.group:
        keys.add("")
    if len(keys) * len(plan.names) > 10000:
        raise ValueError("结果分组过多，请缩小范围")
    return {name: {k: graph.value(name, {ref: g.get(k) for ref, g in data.items()}) for k in keys} for name in plan.names}


async def collect_batch(row, plans, scope, *, policies=None):
    """按已授权的单月计划顺序返回结果。缺月不扩展，基础指标按相同分组、期间和披露规则复用。"""
    from starlette.concurrency import run_in_threadpool

    from app.gateway.applications import api_catalog, api_metrics

    graph = metrics.Graph(row["published"]["metrics"])
    batches = {}
    if policies is None:
        policies = [(row.get("minimum_people", 1), row.get("studio_person_key"))] * len(plans)
    for index, (plan, protection) in enumerate(zip(plans, policies, strict=True)):
        if not plan.period.start or plan.period.length != 1 or plan.period.comparison:
            raise ValueError("合并读取仅接受逐月确认的独立计划")
        for key in plan.required:
            dim, targets = batches.setdefault((key, plan.group, protection), (plan.dimensions[key], {}))
            if dim != plan.dimensions[key]:
                raise ValueError("分组定义发生变化")
            targets.setdefault(plan.period, []).append(index)
    if not batches:
        return []
    external = api_catalog.translate(row, scope)
    codes = {value: scope[k] for k, value in external.items()}
    leaves = [{} for _ in plans]
    async with AsyncExitStack() as stack:
        if row["kind"] == "api":
            records = api_metrics.restrict(row, scope, await api_catalog.fetch_rows(row))
        else:
            conn, schema = await stack.enter_async_context(catalog.connection(row))
        for (key, group, (minimum, person)), (dim, targets) in batches.items():
            # 同一来源的不同资产可以有更严的人数要求，不能把第一个资产的阈值套给其他指标。
            protected = {**row, "minimum_people": minimum, "studio_person_key": person}
            metric = graph.items[key]
            policy = amount_policy(metric.table, row["config"].get("connection") == "system-hr")
            unit = policy["output"] if policy and metric.operation in ("合计", "平均值") else None
            if row["kind"] == "api":
                slices = [await run_in_threadpool(api_metrics.aggregate, records, protected, metric, month, group, dim, scope=scope) for month in targets]
            else:
                slices = await _aggregate_months(conn, schema, protected, metric, list(targets), group, dim, external)
            for groups, indices in zip(slices, targets.values(), strict=True):
                if row["kind"] != "api" and group == "公司":
                    groups = {codes[k]: v for k, v in groups.items()}
                values = {k: metric_units.calculation(metric, v, normalized_unit=unit) for k, v in groups.items()}
                for index in indices:
                    leaves[index][key] = values
    return [{(plan.period.start, plan.period.end): _evaluate(graph, plan, scope, data)} for plan, data in zip(plans, leaves, strict=True)]


async def collect(row, plan, scope):
    """按期间和维度产出结构化结果。联合分析仅接收授权汇总值，不传递明细、模型文本或查询语句。"""

    from starlette.concurrency import run_in_threadpool

    from app.gateway.applications import api_catalog, api_metrics

    graph = metrics.Graph(row["published"]["metrics"])
    periods_to_read = windows(plan)
    output = {}
    external = api_catalog.translate(row, scope)
    codes = {value: scope[k] for k, value in external.items()}
    async with AsyncExitStack() as stack:
        if row["kind"] == "api":
            records = api_metrics.restrict(row, scope, await api_catalog.fetch_rows(row))
        else:
            conn, schema = await stack.enter_async_context(catalog.connection(row))
        for period in [*periods_to_read, *(p.baseline() for p in periods_to_read if p.comparison)]:
            pair = (period.start, period.end)
            if pair in output:
                continue
            data = {}
            for key in plan.required:
                m = graph.items[key]
                policy = amount_policy(m.table, row["config"].get("connection") == "system-hr")
                normalized_unit = policy["output"] if policy and m.operation in ("合计", "平均值") else None
                slices = []
                for leaf in leaf_windows(m, period):
                    if row["kind"] == "api":
                        groups = await run_in_threadpool(api_metrics.aggregate, records, row, m, leaf, plan.group, plan.dimensions[key], scope=scope)
                    else:
                        groups = await aggregate(conn, schema, row, m, leaf, plan.group, plan.dimensions[key], external)
                        if plan.group == "公司":
                            groups = {codes[k]: v for k, v in groups.items()}
                    slices.append({k: metric_units.calculation(m, v, normalized_unit=normalized_unit) for k, v in groups.items()})
                data[key] = slices[0] if len(slices) == 1 else complete_mean(slices)
            output[pair] = _evaluate(graph, plan, scope, data)
    return output


async def run(row, plan, scope, measurement=None):
    data = await collect(row, plan, scope)
    return render(row, plan, scope, data, measurement)


def render(row, plan, scope, results, measurement=None):
    graph = metrics.Graph(row["published"]["metrics"])
    lines = []
    for current in windows(plan):
        data = results[(current.start, current.end)]
        base_period = current.baseline() if current.comparison else None
        baseline = results[(base_period.start, base_period.end)] if base_period else {}
        keys = set().union(*(set(v) for v in data.values()), *(set(v) for v in baseline.values()))
        if plan.group == "公司":
            keys.update(scope.values())
        elif not plan.group:
            keys.add("")
        if len(lines) + len(keys) * len(plan.names) > 10000:
            raise ValueError("分组或指标过多，未生成截断结果，请缩小范围")
        for key in derived_dimensions.ordered(keys, plan.dimensions):
            present = {k: v.get(key) for k, v in data.items()}
            previous = {k: v.get(key) for k, v in baseline.items()}
            for name in plan.names:
                value = present.get(name)
                if plan.threshold and (value is None or not OPS[plan.threshold[0]](value, plan.threshold[1])):
                    continue
                if measurement is not None:
                    measurement.setdefault("values", []).append(value)
                label = graph.items[name]
                parts = [current.label]
                if plan.group:
                    parts.append(execute._safe(str(key) if key is not None else "未记录"))
                parts.append(execute._safe(name))
                shown, unit = metric_units.display(label, value)
                parts.append(display_text(label, shown, unit))
                if current.comparison:
                    base = previous.get(name)
                    parts.extend([current.baseline().label, display_text(label, *metric_units.display(label, base))])
                    with localcontext() as ctx:
                        ctx.prec = 38
                        comparable = not plan.period_evidence or all(e.complete for e in plan.period_evidence)
                        parts.append(fmt((value - base) / base * 100) + "%" if comparable and value is not None and base is not None and base > 0 else "无可比基期")
                lines.append("| " + " | ".join(parts) + " |")
    header = ["期间"] + ([execute._safe(plan.group)] if plan.group else []) + ["指标", "结果"]
    if plan.period.comparison:
        header += ["基期", "基期值", plan.period.comparison + "变化率"]
    rules = [f"{execute._safe(name)} = {execute._safe(graph.items[name].formula)}" for name in plan.names if graph.items[name].formula]
    output = [f"**{execute._safe(row['name'])}** · 授权范围内 {len(scope)} 家公司 · {plan.period.label}", ""]
    if plan.period.mode:
        effective, start_month = plan.period.calendar
        output.append(f"{plan.period.mode} · 财年起始月 {start_month} · 财历版本自 {effective} 生效")
    if plan.period_evidence:
        output.append("；".join(f"{label}：{e.status}" + (f"（已确认至 {e.closed_through}）" if e.closed_through else "") for label, e in zip(("当前期间", "比较期间"), plan.period_evidence)))
    if lines:
        output += ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |", *lines]
    else:
        output.append("没有符合条件且允许披露的数据。")
    if rules:
        output += ["", "计算口径  " + "、".join(rules)]
    if any("不可计算" in line for line in lines):
        output += ["", "缺少记录、样本不足或分母为零时不推算。"]
    return "\n".join(output)


def display_text(metric, value, unit):
    if value is None:
        return "不可计算"
    number = f"{value:,.{metric.units.precision}f}" if metric.units else fmt(value)
    return number + execute._safe(unit)
