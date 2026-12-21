"""接口记录仅在本次查询内使用。先过滤公司，再依照审核后的字段定义计算。"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from app.gateway.applications import api_catalog, disclosure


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


def aggregate(records, row, metric, period, group, dim):
    from app.gateway.applications.analysis import OPS

    fields = row["published"]["tables"]["rows"]["fields"]
    used = {metric.field, *(f.field for f in metric.filters)}
    if dim:
        used.add(dim[1])
    if period.start:
        used.add(metric.time_key)
    # 工坊可明确指定受审人员键。行数和员工人数不能互相替代，缺失键必须拒绝。
    person = row.get("studio_person_key")
    if row.get("minimum_people", 1) > 1 and not person:
        raise ValueError("缺少人员去重键")
    if person:
        used.add(person)
    minimum = disclosure.minimum(row, (fields[k] for k in used))
    disclosure.check_period(minimum, metric.time_key, period)
    subjects = defaultdict(set)
    groups = defaultdict(list)
    company_subjects = defaultdict(lambda: defaultdict(set))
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
        if metric.operation == "记录数" or entry[metric.field] is not None:
            identity = len(groups[k])
            if person:
                identity = entry[person]
                if isinstance(identity, bool) or not isinstance(identity, (str, int)) or not str(identity).strip():
                    raise ValueError("接口人员键缺失或无效")
                identity = str(identity).strip()
                subjects[k].add(identity)
            if minimum > 1 and group != "公司":
                company_subjects[k][company].add(identity)
            groups[k].append(entry[metric.field])
    result = {}
    for k, values in groups.items():
        if (len(subjects[k]) if person else len(values)) < minimum:
            continue
        if any(len(samples) < minimum for samples in company_subjects.get(k, {}).values()):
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
        result[k] = Decimal(v)
    return result
