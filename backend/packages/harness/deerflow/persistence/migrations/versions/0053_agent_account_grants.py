"""为自定义智能体新增按账号使用授权。"""

import sqlalchemy as sa
from alembic import op

revision = "0053_agent_account_grants"
down_revision = "0052_org_user_grants"
branch_labels = None
depends_on = None

_TABLE = "agent_account_grants"


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        )
    op.create_index("ix_agent_account_grants_user_id", _TABLE, ["user_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_TABLE)
