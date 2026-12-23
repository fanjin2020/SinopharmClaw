"""受审分组的类型声明与接口、数据库两套解释器。"""

import re
from decimal import Decimal
from typing import Annotated, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Token = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Bound = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,15}(?:\.[0-9]{1,8})?$")]


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NumericBucket(Rule):
    label: Name
    lower: Bound | None = None
    upper: Bound | None = None


class EnumBucket(Rule):
    label: Name
    values: list[Token] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_values(self):
        # SQL 文本与 JSON 接口必须使用相同的逐字符匹配规则。
        if any("\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value) for value in self.values):
            raise ValueError("枚举值含无效字符")
        return self


class Bucketing(Rule):
    name: Name
    table: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    field: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    null_label: Name
    default_label: Name

    @property
    def labels(self):
        return (*[b.label for b in self.buckets], self.null_label, self.default_label)

    @model_validator(mode="after")
    def validate_labels(self):
        if len(set(self.labels)) != len(self.labels):
            raise ValueError("分桶标签、空值类别和默认类别必须互不重复")
        if any(any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in label) for label in (self.name, *self.labels)):
            raise ValueError("派生维度名称或标签含无效字符")
        return self


class NumericBucketing(Bucketing):
    kind: Literal["numeric"]
    unit: str = Field(max_length=50)
    buckets: list[NumericBucket] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_intervals(self):
        previous = None
        for i, item in enumerate(self.buckets):
            lower, upper = bounds(item)
            if lower is None and upper is None or lower is not None and upper is not None and lower >= upper:
                raise ValueError("数值区间须至少有一个边界且下限小于上限")
            if i and (previous is None or lower is None or lower < previous):
                raise ValueError("数值区间须按边界升序配置且不得重叠")
            previous = upper
        return self


class EnumBucketing(Bucketing):
    kind: Literal["enum"]
    buckets: list[EnumBucket] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_membership(self):
        values = [value for bucket in self.buckets for value in bucket.values]
        if len(values) > 80 or len(set(values)) != len(values):
            raise ValueError("枚举值至多 80 个且不得重复")
        return self


DerivedDimension = Annotated[NumericBucketing | EnumBucketing, Field(discriminator="kind")]
DIMENSION = TypeAdapter(DerivedDimension)
DIMENSIONS = TypeAdapter(list[DerivedDimension])


def bounds(bucket):
    return tuple(Decimal(v) if v is not None else None for v in (bucket.lower, bucket.upper))


# 只开放具有同语义的适配器。其他驱动需明确提供可复算的一致比较规则。
SUPPORT = {"api": {"numeric", "enum"}, "postgresql": {"numeric", "enum"}, "sqlite": {"numeric", "enum"}}
_INTEGER = re.compile(r"(?:SMALLINT|INTEGER|BIGINT|INT|INT2|INT4|INT8)(?:\(\d+\))?")
_EXACT = re.compile(r"(?:NUMERIC|DECIMAL)(?:\(\d+(?:,\s*\d+)?\))?")
_TEXT = re.compile(r"(?:TEXT|VARCHAR|CHARACTER VARYING)(?:\(\d+\))?")


def adapter(row):
    if row["kind"] == "api":
        return "api"
    return row["config"].get("connection")


def field_check(rule, pub, driver):
    table = pub["tables"].get(rule.table, {})
    field = table.get("fields", {}).get(rule.field, {})
    if not table.get("enabled") or not field.get("enabled"):
        raise ValueError("派生维度的依赖表和字段必须已启用")
    if table.get("company_key") == rule.field or table.get("dept_key") == rule.field:
        raise ValueError("公司及部门编码不能用于派生分桶")
    if rule.kind not in SUPPORT.get(driver, ()):
        raise ValueError("该来源适配器尚未支持此类分桶")
    dtype = field["type"].upper()
    if rule.kind == "numeric":
        exact = dtype == "NUMBER" if driver == "api" else _INTEGER.fullmatch(dtype) or driver == "postgresql" and _EXACT.fullmatch(dtype)
        if not field["numeric"] or not exact:
            raise ValueError("数值分桶需要已审核的精确数值字段")
        if rule.unit != field.get("unit", ""):
            raise ValueError("数值分桶单位必须与依赖字段一致")
        if driver == "sqlite" and any(v is not None and v != v.to_integral_value() for b in rule.buckets for v in bounds(b)):
            raise ValueError("SQLite 数值分桶仅支持整数边界")
    elif field["numeric"] or not _TEXT.fullmatch(dtype):
        raise ValueError("枚举分桶需要已审核的文本字段")
    return field


def validate(pub, rules, driver):
    names = {"公司", "月", "月份", "二级公司", "部门"}
    for table in pub["tables"].values():
        for key, field in table["fields"].items():
            if field["enabled"]:
                names.update((key, field["label"], *re.split(r"[,，、;；\s]+", field["aliases"])))
    for rule in rules:
        if rule.name in names:
            raise ValueError("派生维度名称必须唯一，且不能与物理字段、别名或固定分组重名")
        names.add(rule.name)
        field_check(rule, pub, driver)
    return [rule.model_dump(mode="json") for rule in rules]


def ordinal(rule, value):
    """接口返回分类序号，字典标签统一在抑制后还原。"""
    if value is None:
        return len(rule.buckets)
    if rule.kind == "numeric":
        if type(value) not in (int, Decimal) or not Decimal(value).is_finite():
            raise ValueError("接口分桶字段必须是有限数值")
        for i, item in enumerate(rule.buckets):
            lower, upper = bounds(item)
            if (lower is None or value >= lower) and (upper is None or value < upper):
                return i
    else:
        if not isinstance(value, str):
            raise ValueError("接口分桶字段必须是文本")
        for i, item in enumerate(rule.buckets):
            if value in item.values:
                return i
    return len(rule.buckets) + 1


def sql_expression(rule, column, driver):
    """SQL 仅使用已核验列、固定比较算子和绑定参数。分类序号可稳定分组。"""
    if rule.kind not in SUPPORT.get(driver, ()) or driver == "api":
        raise ValueError("该数据库方言尚未支持此类分桶")
    choices = [(column.is_(None), len(rule.buckets))]
    if rule.kind == "numeric" and driver == "postgresql":
        # PostgreSQL NUMERIC 能存储特殊值。返回无效标记，调用方会拒绝发布结果。
        choices.append((sa.cast(column, sa.String).in_(["NaN", "Infinity", "-Infinity"]), -1))
    for i, item in enumerate(rule.buckets):
        if rule.kind == "numeric":
            lower, upper = bounds(item)
            if driver == "sqlite":
                if any(v is not None and v != v.to_integral_value() for v in (lower, upper)):
                    raise ValueError("SQLite 数值分桶仅支持整数边界")
                lower, upper = (int(v) if v is not None else None for v in (lower, upper))
            valid = sa.and_(*[test for test in (column >= lower if lower is not None else None, column < upper if upper is not None else None) if test is not None])
        else:
            exact = column.collate("C" if driver == "postgresql" else "BINARY")
            valid = exact.in_(item.values)
        choices.append((valid, i))
    return sa.case(*choices, else_=len(rule.buckets) + 1)


def ordered(keys, dimensions):
    rule = next((d[3] for d in dimensions.values() if d and len(d) == 4), None)
    return [label for label in rule.labels if label in keys] if rule else sorted(keys, key=str)
