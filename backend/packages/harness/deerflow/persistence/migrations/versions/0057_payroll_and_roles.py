"""增加员工账号、业务角色和按任职记录关联的月度薪酬。"""

from alembic import op
from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, String, Table, false

# 冻结 0057 的列、约束和索引。仅声明外键目标，不在本次迁移创建已有业务表。
metadata = MetaData()
Table("users", metadata, Column("id", String(36), primary_key=True))
Table("personnel_records", metadata, Column("record_id", Integer, primary_key=True))
business_roles = Table(
    "business_roles",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String(60), nullable=False, unique=True),
    Column("people_access", Boolean, nullable=False, server_default=false()),
    Column("payroll_access", Boolean, nullable=False, server_default=false()),
)
employee_accounts = Table(
    "employee_accounts",
    metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("record_id", Integer, ForeignKey("personnel_records.record_id", ondelete="RESTRICT"), unique=True, nullable=False),
    Column("psncode", String(64), nullable=False, unique=True),
)
user_business_roles = Table(
    "user_business_roles",
    metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", String(36), ForeignKey("business_roles.id", ondelete="RESTRICT"), primary_key=True),
    Index("ix_user_business_roles_role", "role_id"),
)


EARNINGS = ("basic", "position_pay", "performance", "allowance", "other_income", "bonus")
DEDUCTIONS = ("pension", "medical", "unemployment", "injury", "maternity", "housing", "annuity")
MONEY = (*EARNINGS, "gross", *DEDUCTIONS, "income_tax", "net")

payroll_records = Table(
    "payroll_records",
    metadata,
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


revision = "0057_payroll_and_roles"
down_revision = "0056_hr_lookup_indexes"
branch_labels = None
depends_on = None

_TABLES = (business_roles, employee_accounts, user_business_roles, payroll_records)


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        table.create(bind, checkfirst=True)
    for code, label in (("hr", "人事"), ("payroll", "薪资"), ("training", "培训"), ("performance", "绩效")):
        if not bind.scalar(business_roles.select().where(business_roles.c.id == code)):
            bind.execute(business_roles.insert().values(id=code, name=label, people_access=code == "hr", payroll_access=code == "payroll"))


def downgrade() -> None:
    for table in reversed(_TABLES):
        table.drop(op.get_bind(), checkfirst=True)
