"""已发布指标的样本阈值与时间披露粒度。"""


def minimum(row, fields, *, salary=False):
    """取适用规则中最高的阈值，兼容旧版字典中仅标注敏感的字段。"""
    floor = max(5 if salary else 1, row.get("minimum_people", 1))
    published = (max(2 if field.get("sensitive") else 1, field.get("minimum", 1)) for field in fields)
    return max(floor, max(published, default=1))


def check_period(threshold, time_key, period, *, monthly=False):
    if threshold > 1 and time_key and (not period.start or (period.length != 1 and not monthly)):
        raise ValueError("受保护指标请指定月份，多月请按月查询")
