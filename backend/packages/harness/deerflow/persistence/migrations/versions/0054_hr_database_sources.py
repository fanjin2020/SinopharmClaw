"""登记可绑定到人力智能体的外部数据库连接。"""

import sqlalchemy as sa
from alembic import op

revision = "0054_hr_database_sources"
down_revision = "0053_agent_account_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("hr_database_sources"):
        op.create_table(
            "hr_database_sources",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False, unique=True),
            sa.Column("host", sa.String(255), nullable=False),
            sa.Column("port", sa.Integer(), nullable=False),
            sa.Column("database", sa.String(255), nullable=False),
            sa.Column("schema", sa.String(63), nullable=False),
            sa.Column("organization_view", sa.String(63), nullable=False),
            sa.Column("personnel_view", sa.String(63), nullable=False),
            sa.Column("username", sa.String(255), nullable=False),
            sa.Column("encrypted_password", sa.Text(), nullable=False),
            sa.Column("tls", sa.Boolean(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("hr_database_sources")
