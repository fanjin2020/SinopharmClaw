"""独立保存应用的数据库访问决定和每条连接的最近一次验证结果。"""

import sqlalchemy as sa
from alembic import op

revision = "0069_database_access"
down_revision = "0068_department_scope"
branch_labels = None
depends_on = None


def upgrade():
    # 兼容已有模型表却缺少迁移版本的旧库，重放时不覆盖已有审批或验证结果。
    op.create_table(
        "application_database_targets",
        sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("host", sa.String(255), primary_key=True),
        sa.Column("port", sa.Integer, primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("tls_name", sa.String(255)),
        sa.Column("tls_certificate", sa.Text),
        if_not_exists=True,
    )
    op.create_table(
        "application_database_checks",
        sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("checked_at", sa.String(40), nullable=False),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("message", sa.String(255), nullable=False),
        if_not_exists=True,
    )


def downgrade():
    op.drop_table("application_database_checks")
    op.drop_table("application_database_targets")
