"""新增产品组织架构表。"""

import sqlalchemy as sa
from alembic import op

revision = "0049_organization_units"
down_revision = "0048_extension_execution_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("organization_units"):
        op.create_table(
            "organization_units",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("code", sa.String(255), nullable=False),
            sa.Column("name", sa.String(1000), nullable=False),
            sa.Column("set_id", sa.String(255), nullable=True),
            sa.Column("parent_id", sa.String(36), sa.ForeignKey("organization_units.id"), nullable=True),
            sa.Column("company_id", sa.String(36), sa.ForeignKey("organization_units.id"), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False),
        )
    op.create_index("ix_organization_units_parent_id", "organization_units", ["parent_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_organization_units_parent_id", table_name="organization_units")
    op.drop_table("organization_units")
