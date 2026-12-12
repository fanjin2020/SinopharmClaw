"""新增应用账号的公司数据范围。"""

import sqlalchemy as sa
from alembic import op

revision = "0052_org_user_grants"
down_revision = "0051_personnel_records"
branch_labels = None
depends_on = None

_TABLE = "organization_user_grants"


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("company_unit_id", sa.String(36), sa.ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), primary_key=True),
            sa.Column("include_descendants", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    op.create_index("ix_organization_user_grants_company_unit_id", _TABLE, ["company_unit_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_TABLE)
