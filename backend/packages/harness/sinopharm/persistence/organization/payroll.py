"""薪酬明细金额以分保存，关联到实际任职记录，避免人员变动后错连组织。"""

from random import Random

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, Index, Integer, String, Table

from sinopharm.persistence.base import Base

EARNINGS = ("basic", "position_pay", "performance", "allowance", "other_income", "bonus")
DEDUCTIONS = ("pension", "medical", "unemployment", "injury", "maternity", "housing", "annuity")
MONEY = (*EARNINGS, "gross", *DEDUCTIONS, "income_tax", "net")

payroll_records = Table(
    "payroll_records",
    Base.metadata,
    Column("record_id", Integer, ForeignKey("personnel_records.record_id", ondelete="RESTRICT"), primary_key=True),
    Column("pay_month", Integer, primary_key=True),
    Column("pay_kind", String(8), primary_key=True),
    *(Column(name, BigInteger, nullable=False) for name in MONEY),
    CheckConstraint("pay_month BETWEEN 190001 AND 299912 AND pay_month % 100 BETWEEN 1 AND 12", name="pay_month_valid"),
    CheckConstraint("(pay_kind='regular' AND bonus=0) OR (pay_kind='bonus' AND pay_month % 100=12 AND gross=bonus AND " + " + ".join(DEDUCTIONS) + "=0)", name="pay_kind_valid"),
    CheckConstraint(" AND ".join(name + ">=0" for name in MONEY), name="pay_nonnegative"),
    CheckConstraint("gross=" + "+".join(EARNINGS), name="pay_gross_valid"),
    CheckConstraint("net=gross-income_tax-" + "-".join(DEDUCTIONS), name="pay_net_valid"),
    Index("ix_payroll_period_kind_record", "pay_month", "pay_kind", "record_id"),
    Index("ix_payroll_kind_period", "pay_kind", "pay_month"),
)


def simulate_salary(record_id: int, job: str):
    """按记录独立生成可复算的 2026 模拟数据。系数仅用于演示，不作为计税规则。"""
    rng = Random(20261212 * 100000000 + record_id)
    level = {"专员": 1, "主管": 2, "经理": 3}.get(job, 1)
    base = rng.randint(3900, 6900) * 100 + (level - 1) * 130000
    post = rng.randint(900, 2900) * level * 100
    fixed = base + post
    # 个人缴费分列保留五险二金，工伤、生育的模拟个人缴费设为零。
    insurance = tuple((fixed * bps + 5000) // 10000 for bps in (800, 200, 50, 0, 0, 900, 200))
    allowance = rng.randrange(200, 910, 10) * 100
    for month in range(1, 13):
        variable = fixed * rng.randint(9, 32) // 100
        other = rng.randint(0, 60000) if rng.random() < 0.35 else 0
        gross = fixed + variable + allowance + other
        taxable = max(0, gross - sum(insurance) - 500000)
        tax = (min(taxable, 300000) * 3 + max(0, taxable - 300000) * 10 + 50) // 100
        yield (record_id, 202600 + month, "regular", base, post, variable, allowance, other, 0, gross, *insurance, tax, gross - sum(insurance) - tax)
    bonus = fixed * rng.randint(60, 220) // 100
    tax = (bonus * 5 + 50) // 100
    yield (record_id, 202612, "bonus", 0, 0, 0, 0, 0, bonus, bonus, *([0] * 7), tax, bonus - tax)
