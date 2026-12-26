"""已审核业务量纲的精确单位换算。"""

from decimal import ROUND_HALF_UP, Decimal, localcontext

# 系数以各量纲的基础单位为准。不同币种各用自己的基准。
SCALES = {
    "分": ("CNY", "0.01"),
    "元": ("CNY", "1"),
    "万元": ("CNY", "10000"),
    "亿元": ("CNY", "100000000"),
    "美元": ("USD", "1"),
    "万美元": ("USD", "10000"),
    "人": ("people", "1"),
    "人次": ("visits", "1"),
    "笔": ("transactions", "1"),
    "单": ("orders", "1"),
    "比例": ("ratio", "1"),
    "%": ("ratio", "0.01"),
    "元/人": ("CNY/people", "1"),
    "万元/人": ("CNY/people", "10000"),
    "美元/人": ("USD/people", "1"),
}


def kind(unit):
    return SCALES.get(unit, (None, None))[0]


def scale(unit):
    return Decimal(SCALES[unit][1])


def convert(value, origin, target):
    if kind(origin) is None or kind(origin) != kind(target):
        raise ValueError("单位的量纲、币种或比例尺度不兼容")
    if not value.is_finite():
        raise ValueError("单位换算需要有限数值")
    # 当前批准的换算系数均为 10 的整数次幂。平移小数点不会提前舍入高精度金额。
    shift = scale(origin).adjusted() - scale(target).adjusted()
    parts = value.as_tuple()
    return Decimal((parts.sign, parts.digits, parts.exponent + shift))


def calculation(metric, value, *, normalized_unit=None):
    if value is None or metric.units is None:
        return value
    # 已由来源适配器精确换算的值从其输出单位继续转换。
    return convert(value, normalized_unit or metric.units.storage, metric.unit)


def display(metric, value):
    if value is None or metric.units is None:
        return value, metric.unit
    result = convert(value, metric.unit, metric.units.display)
    with localcontext() as ctx:
        ctx.prec = max(38, result.adjusted() + metric.units.precision + 2)
        rounded = result.quantize(Decimal(1).scaleb(-metric.units.precision), rounding=ROUND_HALF_UP)
    return (rounded.copy_abs() if rounded == 0 else rounded), metric.units.display
