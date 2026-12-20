"""新增独立员工档案，升级时不从任职记录或账号回填。"""

import sqlalchemy as sa
from alembic import op

revision = "0070_employees"
down_revision = "0069_database_access"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "employees",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("employee_no", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("department_id", sa.String(36), sa.ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("position", sa.String(128)),
        sa.Column("mobile", sa.String(32)),
        sa.Column("email", sa.String(254)),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.UniqueConstraint("employee_no", name="uq_employees_employee_no"),
        if_not_exists=True,
    )
    for field in ("company_id", "department_id", "name"):
        op.create_index(f"ix_employees_{field}", "employees", [field], if_not_exists=True)


def downgrade():
    op.drop_table("employees")
