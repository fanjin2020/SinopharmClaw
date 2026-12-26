"""受信任的内置来源适配。业务口径随版本发布，外库使用各自审核的字典和单位。"""

import json
from pathlib import Path

from sinopharm.persistence.organization.payroll import MONEY

# 只有部署包中的版本可以定义系统表语义，用户提交的提示词及来源行都不能改写。
SOURCE = json.loads(Path(__file__).with_name("system_dictionary_v1.json").read_text(encoding="utf-8"))
VERSION = SOURCE["version"]
LABELS = SOURCE["labels"]
PRIMARY = SOURCE["primary"]
HISTORY = SOURCE["history"]
PROTECTED = SOURCE["amounts"]
if VERSION != 1 or "payroll_records" not in PROTECTED:
    raise RuntimeError("内置来源字典缺失或版本不符")
ALLOWED_AGGREGATES = ("合计", "平均值", "记录数", "非空数")


def amount_policy(table, system):
    return PROTECTED.get(table) if system else None


def category_filter(policy, condition):
    return condition.field == policy["category"] and condition.op == "=" and condition.value in policy["choices"]


def require_amount(policy, metric, path):
    # 这些限制独立于技能，禁止使用个人极值或小组差分推算受保护的明细。
    if not path or tuple(policy["edge"]) != path:
        raise ValueError("工资单需经 record_id 关联人员任职记录")
    if metric.field not in MONEY or metric.time_key != policy["month"] or metric.time_mode not in ("自动", "年月"):
        raise ValueError("薪酬指标需选择金额及工资月份")
    if metric.operation not in ALLOWED_AGGREGATES:
        raise ValueError("薪酬指标不允许通过金额最值或去重数披露工资")
    if any(not category_filter(policy, c) for c in metric.filters):
        raise ValueError("薪酬仅允许按常规工资或年终奖筛选")
    if metric.units and metric.operation in ("合计", "平均值") and metric.units.storage != policy["storage"]:
        raise ValueError("系统薪酬的存储单位为分")
