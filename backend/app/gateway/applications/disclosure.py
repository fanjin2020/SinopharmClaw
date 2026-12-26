"""已发布指标的样本阈值和首期固定发布切片。"""

from app.gateway.data_sources.system_dictionary import amount_policy, category_filter

POLICY_VERSION = "company-month-v1"


def protected_source(config, published):
    """旧回执只有来源编号时，按来源中可能产生的受保护内容复核。"""
    if config.get("connection") == "system-hr" and (not published or any(metric.get("table") == "payroll_records" for metric in published.get("metrics", ()))):
        return True
    return any(field.get("enabled") and minimum({}, [field]) > 1 for table in (published or {}).get("tables", {}).values() if table.get("enabled") for field in table.get("fields", {}).values())


def minimum(row, fields, *, salary=False):
    """取适用规则中最高的阈值，兼容旧版字典中仅标注敏感的字段。"""
    floor = max(5 if salary else 1, row.get("minimum_people", 1))
    published = (max(2 if field.get("sensitive") else 1, field.get("minimum", 1)) for field in fields)
    return max(floor, max(published, default=1))


def check_period(threshold, time_key, period, *, monthly=False):
    if threshold > 1 and time_key and (not period.start or (period.length != 1 and not monthly)):
        raise ValueError("受保护指标请指定月份，多月请按月查询")


def check_publication(threshold, metric, period, group, companies, *, partial=False, monthly=False, salary=False):
    """每个值限定为一个完整法人、一个独立月及已发布指标口径。"""
    if threshold <= 1:
        return
    if partial or group not in ("", "公司") or not group and companies != 1:
        raise PermissionError("受保护指标仅发布完整法人单元")
    if not metric.time_key or not period.start:
        raise ValueError("受保护指标需要独立的统计月份")
    check_period(threshold, metric.time_key, period, monthly=monthly)
    if metric.operation in ("最大值", "最小值"):
        raise PermissionError("受保护指标不发布个体极值")
    if metric.filters and not (salary and len(metric.filters) == 1 and all(category_filter(amount_policy(metric.table, True), f) for f in metric.filters)):
        raise PermissionError("受保护指标仅发布已明确划分的固定切片")


def plan_leaves(row, plan, *, graph=None):
    """获得每个基础指标的披露阈值，SQL、接口与计划入口使用相同的依据。"""
    from app.gateway.applications.metrics import Graph

    pub = row["published"]
    if graph is None:
        graph = Graph(pub["metrics"])
    for name in plan.required:
        metric = graph.items[name]
        fields = pub["tables"][metric.table]["fields"]
        keys = {metric.field, *(f.field for f in metric.filters)}
        if plan.period.start and metric.time_key:
            keys.add(metric.time_key)
        if person_key := row.get("studio_person_key"):
            keys.add(person_key)
        used = [fields[k] for k in keys]
        if dim := plan.dimensions[name]:
            used.append(pub["tables"][dim[0]]["fields"][dim[1]])
        salary = row["config"].get("connection") == "system-hr" and metric.table == "payroll_records"
        yield metric, minimum(row, used, salary=salary), salary
