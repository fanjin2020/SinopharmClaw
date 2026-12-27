"""所有派生值仅使用已通过披露检查的证据格。比较期不会作为当前值累加。"""

from decimal import Decimal, localcontext

from fastapi import HTTPException

from app.gateway.applications import disclosure, metrics, periods

from .diagnostics import append_diagnostics
from .slots import month


def windows(trial):
    start = int(trial.month.replace("-", ""))
    end = int((trial.end_month or trial.month).replace("-", ""))
    # 与指标查询共用左闭右开区间。多月环比取紧邻的等长区间，不混用逐月环比。
    baseline = periods.Period(start, periods.shift(end, 1), trial.comparison).baseline().start
    current = []
    reference = {}
    while start <= end:
        key = month(start)
        current.append(key)
        if trial.comparison:
            reference[key] = month(baseline)
            baseline = periods.shift(baseline, 1)
        start = periods.shift(start, 1)
    return current, reference


def split_change(total0, count0, total1, count1, method="midpoint"):
    """总额等于数量乘单价。按对称法分摊交互项或用对数平均分解。"""
    with localcontext() as ctx:
        ctx.prec = 56
        a, n, b, m = map(Decimal, (total0, count0, total1, count1))
        if min(n, m) <= 0:
            return None
        if method == "lmdi":
            if min(a, b) <= 0:
                return None
            avg = a if a == b else (b - a) / (b.ln() - a.ln())
            first = avg * (m / n).ln()
        else:
            first = (m - n) * (a / n + b / m) / 2
        first = first.quantize(Decimal("0.0000000001"))
        return first, b - a - first


def as_text(x):
    v = format(x, "f")
    return v.rstrip("0").rstrip(".") if "." in v else v


def additive(plan):
    if plan.joint or plan.step.group != "公司":
        return False
    m = metrics.Graph(plan.row["published"]["metrics"]).items[plan.plan.names[0]]
    return not m.formula and m.operation == "合计" and plan.info["minimum_people"] == 1 and all(floor == 1 for _, floor, _ in disclosure.plan_leaves(plan.row, plan.plan)) and (m.aggregation is None or m.aggregation.organization == "可加")


def build(plans, trial, raw):
    current, reference = windows(trial)
    output = []
    with localcontext() as ctx:
        ctx.prec = 56
        for index, plan in enumerate(plans, 1):
            step = plan.step
            key = step.asset_id
            unit = plan.info["unit"]
            title = plan.info["name"]
            serial = 0

            def emit(label, group, value, kind="base", state=None, display_unit=None):
                nonlocal serial
                serial += 1
                if not state:
                    state = "value" if value is not None else "undefined"
                output.append(
                    dict(
                        id=f"s{index}.{serial}",
                        asset_id=key,
                        version=step.version,
                        label=label,
                        period=period,
                        dimension=step.group,
                        group=str(group or ""),
                        unit=display_unit or unit,
                        state=state,
                        value=as_text(value) if value is not None else None,
                        kind=kind,
                    )
                )
                if len(output) > 2000:
                    raise HTTPException(422, "结果超过两千个单元格，请缩小范围。")

                return output[-1]

            if step.diagnostics and (step.ranking or not additive(plan)):
                raise HTTPException(422, "诊断仅支持未截断的公司分组合计，不能使用比率或人数。")
            for period in current:
                begin = len(output)
                rows = raw[period, key]
                base = reference.get(period)
                prior = {g: Decimal(v) for g, s, v in raw.get((base, key), []) if s == "value"}
                present = [(g, Decimal(v)) for g, s, v in rows if s == "value"]
                complete = len(rows) == len(present) and bool(rows)
                if step.distribution and not additive(plan):
                    raise HTTPException(422, "多视图仅支持按公司分组的可加合计，不能累加人数、比率或受抑制组。")
                if step.ranking and not step.group:
                    raise HTTPException(422, "排名需要指定已审核的分组维度。")
                if (step.ranking or step.distribution) and not complete and present:
                    raise HTTPException(422, "存在不可披露或未结账的分组，不能据此排名或计算占比。")
                if step.distribution and complete:
                    if set(g for g, _ in present) != set(plan.scope.values()):
                        raise HTTPException(422, "组织覆盖不完整，不提供总计或结构。")
                    total = sum(v for _, v in present)
                    emit(title + " · 合计", "", total, "total")
                if (step.ranking or step.distribution) and complete:
                    rows = sorted(rows, key=lambda x: (Decimal(x[2]) * (1 if step.ranking == "bottom" else -1), str(x[0])))
                accumulated = Decimal(0)
                for pos, (group, state, amount) in enumerate(rows, 1):
                    value = Decimal(amount) if amount is not None else None
                    if step.ranking and complete and pos > step.limit:
                        continue
                    cell = emit(title, group, value, state=state)
                    if state == "pending":
                        # 与取数前的两道关账检查同序，不展示受限公司的名称或来源细节。
                        through = plan.info.get("closed_through")
                        cell["pending_reason"] = "所选月份超出指标已关账期间" if through and period > through else "所选范围内的来源尚未完成关账"
                    if state != "value":
                        continue
                    if step.distribution and complete:
                        accumulated += value
                        valid = total > 0 and all(v >= 0 for _, v in present)
                        for component, label, num in [("share", "占比", value), ("cumulative", "累计占比", accumulated)]:
                            emit(title + " · " + label, group, round(100 * num / total, 6) if valid else None, "share", display_unit="%")["component"] = component
                    if base:
                        old = prior.get(group)
                        delta = value - old if old is not None else None
                        rate = round(100 * delta / old, 6) if old and old > 0 else None
                        tag = title + " · " + trial.comparison
                        if old is not None:
                            emit(tag + "基期 " + base, group, old, "baseline")
                        emit(tag + "变化额", group, delta, "delta")
                        emit(tag + "变化率", group, rate, "rate", display_unit="%")
                        if step.factor_asset and old is not None:

                            def factor(k):
                                return next((Decimal(v) for g, s, v in raw[k, step.factor_asset] if g == group and s == "value"), None)

                            n, m = factor(base), factor(period)
                            parts = split_change(old, n, value, m, step.method) if n is not None and m is not None else None
                            for j, (component, label) in enumerate((("quantity", "数量贡献"), ("unit", "单位量贡献"))):
                                emit(tag + label, group, parts[j] if parts else None, "factor")["component"] = component
                if step.ranking and complete and len(rows) > step.limit and additive(plan):
                    rest = rows[step.limit :]
                    emit(title, f"其余 {len(rest)} 家合计", sum(Decimal(r[2]) for r in rest), "other")
                if step.diagnostics:
                    # 基期公司完整并无重复时，才对两期的净变化求占比。
                    old_rows = raw.get((base, key), [])
                    aligned = bool(base) and len(old_rows) == len(prior) == len(plan.scope) and set(prior) == set(plan.scope.values())
                    append_diagnostics(emit, output[begin:], list(plan.scope.values()), aligned)
    return output
