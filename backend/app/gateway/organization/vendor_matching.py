"""只接收脱敏的结构化副本。厂商金额为折后实付，平台金额用核定费率乘折扣系数。"""

from collections import defaultdict
from datetime import datetime
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.gateway.organization.billing import MONTH, TZ, cost

# 不接收备注、账户资料、原始请求及密钥。标识只允许已替换的短代码。
Code = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[\w./:+-]+$")]
Reference = Annotated[str, Field(min_length=3, max_length=80, pattern=r"^[\w./-]+$")]
Tokens = Annotated[int, Field(strict=True, ge=0, le=10**12)]
MAX_ROWS = 1000


class Redacted(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Line(Redacted):
    line_id: Code
    request_id: Code | None = None
    timestamp: str = Field(pattern=r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(Z|[+-]\d\d:[0-5]\d)$")
    inputs: Tokens
    outputs: Tokens
    cache: Tokens
    # 只接受十进制字符串，防止浏览器在提交前把高精度账单值转成浮点数。
    amount: str = Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,14})?$")


class Link(Redacted):
    """由系统管理员依据独立日志提供的映射。内部运行号和调用号本身都不是厂商请求号。"""

    call_id: Code = Field(max_length=64)
    request_id: Code
    reference: Reference


class Bill(Redacted):
    month: str = Field(pattern=MONTH)
    provider: Code = Field(max_length=64)
    project: Code
    app_id: Code = Field(max_length=36)
    model: str = Field(min_length=1, max_length=256, pattern=r"^[\w./:+-]+$")
    timezone: str = Field(max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_+/-]*$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    discount: str = Field(pattern=r"^(0(\.\d{1,8})?|1(\.0{1,8})?)$")
    cache_included: StrictBool
    decimals: int = Field(strict=True, ge=0, le=8)
    rounding: Literal["half_up", "half_even"]
    reference: Reference
    rows: list[Line] = Field(max_length=MAX_ROWS)
    links: list[Link] = Field(default_factory=list, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def validate_scope(self):
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("时区名称无效") from None
        if len({r.line_id for r in self.rows}) != len(self.rows):
            raise ValueError("账单行号重复")
        if len({r.call_id for r in self.links}) != len(self.links) or len({r.request_id for r in self.links}) != len(self.links):
            raise ValueError("请求号与平台调用号的日志凭据须一一对应")
        for row in self.rows:
            stamp = datetime.fromisoformat(row.timestamp)
            if stamp.astimezone(zone).utcoffset() != stamp.utcoffset() or stamp.astimezone(TZ).strftime("%Y-%m") != self.month:
                raise ValueError("明细时间与所报时区或北京账期不符，请按北京时间分月")
            if self.cache_included and row.cache > row.inputs:
                raise ValueError("已含缓存时，输入量不能小于缓存量")
        return self


def _totals(rows, included=True):
    cache = sum(r["cache"] for r in rows)
    return dict(inputs=sum(r["inputs"] for r in rows) + (0 if included else cache), outputs=sum(r["outputs"] for r in rows), cache=cache)


def _check(bill, vendor, platform, rate, method):
    left, right = _totals(vendor, bill.cache_included), _totals(platform)
    result = dict(method=method, vendor=vendor, platform=platform, billed=left, measured=right, actual=None, expected=None)
    rounding = ROUND_HALF_UP if bill.rounding == "half_up" else ROUND_HALF_EVEN
    unit = Decimal(1).scaleb(-bill.decimals)
    # 原始行和平台调用都不先行取整，每个可比组只舍入一次。
    with localcontext() as context:
        context.prec = 60
        if vendor:
            actual = sum(Decimal(row["amount"]) for row in vendor)
            result["actual"] = format(actual.quantize(unit, rounding=rounding), "f")
        invalid = any(r.get("issue") or min(r["inputs"], r["outputs"], r["cache"]) < 0 or r["cache"] > r["inputs"] for r in platform)
        if platform and rate and not invalid and bill.currency == "CNY":
            amount = cost(rate, **right) * Decimal(bill.discount)
            result["expected"] = format(amount.quantize(unit, rounding=rounding), "f")
    if invalid or bill.model == "unknown":
        category, reason = "unknown", "平台明细缺失、运行未完成或计数异常"
    elif not platform:
        category, reason = "vendor_only", "该范围未找到平台调用"
    elif not vendor:
        category, reason = "platform_only", "该范围没有厂商账单行"
    elif left != right:
        category, reason = "usage", "归一化后的输入、输出或缓存量不同"
    elif result["expected"] is None:
        category, reason = "unknown", "缺少人民币费率或币种不可比"
    elif result["expected"] != result["actual"]:
        category, reason = "price", "相同用量的折后金额不同"
    else:
        category, reason = "matched", "用量与折后金额相符"
    return dict(result, category=category, reason=reason)


def compare(bill: Bill, platform, rate):
    """先取共同请求号，再对剩余可比全集求和，不能按顺序、时间或金额推测一一对应。"""
    links = {link.call_id: link for link in bill.links}
    if links.keys() - {r["call_id"] for r in platform}:
        raise HTTPException(422, "日志映射包含不属于本账期、应用或模型的调用")
    left = defaultdict(list)
    right = {}
    for row in sorted(bill.rows, key=lambda r: r.line_id):
        left[row.request_id].append(row.model_dump())
    remaining = []
    for row in platform:
        link = links.get(row["call_id"])
        if link:
            right[link.request_id] = dict(row, request_id=link.request_id, reference=link.reference)
        else:
            remaining.append(row)
    items = []
    for key in sorted(left.keys() & right.keys()):
        items.append(_check(bill, left.pop(key), [right.pop(key)], rate, "request"))
    if left or remaining or right:
        # 即使两端都有编号，编号不共用时也只核对剩余总量。
        items.append(_check(bill, [r for group in left.values() for r in group], [*remaining, *right.values()], rate, "aggregate"))
    return items
