"""增加员工账号、业务角色和按任职记录关联的月度薪酬。"""

from alembic import op

from deerflow.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from deerflow.persistence.organization.payroll import payroll_records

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
