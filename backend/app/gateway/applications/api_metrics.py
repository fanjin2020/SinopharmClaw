"""接口记录仅在本次查询内使用。先过滤公司，再依照审核后的字段定义计算。"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from app.gateway.applications import api_catalog, derived_dimensions, disclosure


def restrict(row, scope, rows):
    external = api_catalog.translate(row, scope)
    reverse = {ext: scope[uid] for uid, ext in external.items()}
    key = row["config"]["company_field"]
    records = []
    for entry in rows:
        code = reverse.get(str(entry[key]))
        if code is not None:
            records.append((code, entry))
    return records


def _month(value, mode, numeric):
    if mode == "年月" or mode == "自动" and numeric:
        n = int(value)
        if n % 100 not in range(1, 13) or str(n) != str(value):
            raise ValueError("接口月份格式错误")
        return n
    d = date.fromisoformat(str(value)[:10])
    return d.year * 100 + d.month


def aggregate(records, row, metric, period, group, dim, *, scope=None):
    from app.gateway.applications.analysis import OPS

    fields = row["published"]["tables"]["rows"]["fields"]
    used = {metric.field, *(f.field for f in metric.filters)}
    if dim:
        used.add(dim[1])
    if period.start:
        used.add(metric.time_key)
    # 工坊可明确指定受审人员键。行数和员工人数不能互相替代，缺失键必须拒绝。
    person = row.get("studio_person_key")
    if person:
        used.add(person)
    minimum = disclosure.minimum(row, (fields[k] for k in used))
    companies = len(scope) if scope is not None else len({company for company, _ in records})
    partial = bool(scope is not None and row.get("_partial_companies", set()).intersection(scope))
    disclosure.check_publication(minimum, metric, period, group, companies, partial=partial)
    if minimum > 1 and not person:
        raise ValueError("缺少可核验的人员去重键")
    subjects = defaultdict(set)
    groups = defaultdict(list)
    invalid_groups = set()
    for company, entry in records:
        for key in used:
            if key not in entry:
                raise ValueError("接口缺少已发布字段")
            value = entry[key]
            if value is not None and (fields[key]["numeric"] and type(value) not in (int, Decimal) or fields[key]["type"] == "TEXT" and not isinstance(value, str) or fields[key]["type"] == "BOOL" and type(value) is not bool):
                raise ValueError("接口字段类型发生变化")
        if period.start:
            value = entry[metric.time_key]
            if value is None or not period.start <= _month(value, metric.time_mode, fields[metric.time_key]["numeric"]) < period.end:
                continue
        if any(entry[f.field] is None or not OPS[f.op](entry[f.field], Decimal(f.value) if fields[f.field]["numeric"] else f.value) for f in metric.filters):
            continue
        k = company if group == "公司" else entry[dim[1]] if dim else ""
        if dim and len(dim) == 4:
            k = derived_dimensions.ordinal(dim[3], k)
        if k not in groups and len(groups) >= row.get("_breakdown_limit", 10000):
            raise ValueError("结果分组超过上限，请缩小查询范围")
        values = groups[k]
        identity = entry[person] if person else None
        if person and (isinstance(identity, bool) or not isinstance(identity, str | int) or not str(identity).strip()):
            invalid_groups.add(k)
            continue
        if metric.operation == "记录数" or entry[metric.field] is not None:
            if person:
                subjects[k].add(str(identity).strip())
            values.append(entry[metric.field])
    result = {}
    for k, values in groups.items():
        if k in invalid_groups:
            continue
        if (len(subjects[k]) if person else len(values)) < minimum:
            continue
        op = metric.operation
        if op == "合计":
            v = sum(values, Decimal(0))
        elif op == "平均值":
            v = sum(values, Decimal(0)) / len(values)
        elif op == "最大值":
            v = max(values)
        elif op == "最小值":
            v = min(values)
        else:
            v = len(set(values)) if op == "去重数" else len(values)
        label = dim[3].labels[k] if dim and len(dim) == 4 else k
        result[label] = Decimal(v)
    return result
