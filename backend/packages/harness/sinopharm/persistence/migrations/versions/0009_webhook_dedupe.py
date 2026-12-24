"""Cross-pod inbound webhook dedupe table (issue #4120).

Revision ID: 0009_webhook_dedupe
Revises: 0008_thread_operation_kind
Create Date: 2026-07-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_webhook_dedupe"
down_revision: str | Sequence[str] | None = "0008_thread_operation_kind"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("webhook_deliveries"):
        # 幂等: a DB,其全元数据
        # create_all 已经提供表 e.g. 新鲜
        # DB 或遗试种子，一定不能在这里再再生。
        return
    op.create_table(
        "webhook_deliveries",
        sa.Column("channel", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.String(length=512), nullable=False),
        sa.Column("chat_id", sa.String(length=512), nullable=False),
        sa.Column("message_id", sa.String(length=1024), nullable=False),
        sa.Column(
            "first_seen",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # 复合 PK 镜像 ChannelManager._inbound_dedupe_key
        # 准确无误。 单相接的代键被故意
        # 所避免:组件可以包含在Postgres TEXT 一列中属
        # 于非法的字符 e.g. NUL,而相接的键也会有超长的风险。
        sa.PrimaryKeyConstraint(
            "channel",
            "workspace_id",
            "chat_id",
            "message_id",
            name="pk_webhook_deliveries",
        ),
    )
    op.create_index("ix_webhook_deliveries_first_seen", "webhook_deliveries", ["first_seen"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("webhook_deliveries"):
        op.drop_index("ix_webhook_deliveries_first_seen", table_name="webhook_deliveries")
        op.drop_table("webhook_deliveries")
