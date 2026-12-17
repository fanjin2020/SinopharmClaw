"""部门树独立授权。旧公司分配留档，避免升级时暗中扩大用户权限。"""

import sqlalchemy as sa
from alembic import op

revision = "0068_department_scope"
down_revision = "0067_skill_studio"
branch_labels = None
depends_on = None

TARGETS = (
    ("account_department_grants", "user_id", "users.id", 36),
    ("application_departments", "app_id", "system_applications.id", 36),
    ("agent_department_grants", "agent_id", "agents.id", 64),
)


def upgrade():
    for name, key, target, size in TARGETS:
        account = key == "user_id"
        options = (
            [
                sa.Column("include_descendants", sa.Boolean, nullable=False, server_default=sa.false()),
                sa.Column("valid_until", sa.Date),
            ]
            if account
            else []
        )
        op.create_table(
            name,
            sa.Column(key, sa.String(size), sa.ForeignKey(target, ondelete="CASCADE"), primary_key=True),
            sa.Column("department_unit_id", sa.String(36), sa.ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT" if account else "CASCADE"), primary_key=True),
            *options,
        )
        op.create_index(f"ix_{name}_department_unit_id", name, ["department_unit_id"])
    # 历史用量没有可靠的部门快照，保留为空，不能按今天的任职推算。
    op.add_column("account_token_usage", sa.Column("department_id", sa.String(36)))
    op.create_index("ix_account_token_usage_department_id", "account_token_usage", ["department_id"])


def downgrade():
    op.drop_index("ix_account_token_usage_department_id", table_name="account_token_usage")
    op.drop_column("account_token_usage", "department_id")
    for name, *_ in reversed(TARGETS):
        op.drop_table(name)
