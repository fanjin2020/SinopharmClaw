"""单一指标的可复算诊断。只消费已经通过披露核验的完整证据，禁止跨口径推断因果。"""

from decimal import Decimal, localcontext
from statistics import median

from fastapi import HTTPException


def anomaly(values):
    if len(values) < 5 or any(not x.is_finite() for x in values):
        return None
    with localcontext() as ctx:
        ctx.prec = 56
        mid = median(values)
        mad = median(abs(x - mid) for x in values)
        if not mad:
            return None
        return {"median": mid, "mad": mad, "scores": [Decimal("0.6745") * (x - mid) / mad for x in values]}


def contributions(deltas):
    with localcontext() as ctx:
        ctx.prec = 56
        net = sum(deltas.values(), Decimal(0))
        if not net:
            return None
        return {k: 100 * v / net for k, v in deltas.items()}


def append_diagnostics(emit, cells, scope, comparison):
    """不完整或存在被隐藏的公司时只保留基础结果，不据局部数据推断总量。"""

    def keyed(kind):
        rows = [x for x in cells if x["kind"] == kind]
        index = {x["group"]: x for x in rows}
        if len(index) != len(rows) or set(index) != set(scope) or len(index) != len(scope) or any(x["state"] != "value" for x in rows):
            return {}
        return index

    current = keyed("base")
    if not current:
        return
    groups = sorted(current)
    values = [Decimal(current[k]["value"]) for k in groups]
    ids = [current[k]["id"] for k in groups]
    stats = anomaly(values)
    if stats:
        for key, z in zip(groups, stats["scores"], strict=True):
            if abs(z) <= Decimal("3.5"):
                continue
            item = emit(current[key]["label"] + " · 统计偏离待复核", key, round(z, 6), "anomaly", display_unit="修正 Z")
            item.update(evidence=ids, method="mad-v1", median=str(stats["median"]), mad=str(stats["mad"]), threshold="3.5", sample_size=len(groups))
    else:
        for item in current.values():
            item["diagnostic_note"] = "样本不足五组或绝对中位差为零，无法估计偏离。"
    previous = keyed("baseline")
    changes = keyed("delta")
    if not comparison or not previous or not changes:
        return
    observed = {g: Decimal(changes[g]["value"]) for g in groups}
    if any(observed[g] != Decimal(current[g]["value"]) - Decimal(previous[g]["value"]) for g in groups):
        raise HTTPException(422, "贡献与两期基础证据不一致。")
    rates = contributions(observed)
    if not rates:
        for cell in changes.values():
            cell["diagnostic_note"] = "净变化为零，仅显示变化额。"
        return
    for group, value in rates.items():
        item = emit(current[group]["label"] + " · 占净变化比例", group, round(value, 6), "attribution", display_unit="%")
        item.update(evidence=[current[group]["id"], previous[group]["id"], changes[group]["id"]], method="signed-net-v1", net=str(sum(observed.values())), denominator="本步同期间全部可比公司变化额之和")
