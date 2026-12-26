"""为分角色网关持久化已经验证的 Webhook。"""

import sqlalchemy as sa
from alembic import op

revision = "0081_channel_webhook_inbox"
down_revision = "0080_ops_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 旧库补建元数据时可能已创建收件箱，保留已有的待投递事件。
    op.create_table(
        "channel_webhook_inbox",
        sa.Column("delivery_id", sa.String(128), primary_key=True),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON),
        sa.Column("available_at", sa.BigInteger, nullable=False),
        sa.Column("claim_token", sa.String(32)),
        sa.Column("completed_at", sa.BigInteger),
        if_not_exists=True,
    )
    op.create_index("ix_channel_webhook_inbox_ready", "channel_webhook_inbox", ["completed_at", "available_at", "delivery_id"], if_not_exists=True)


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM channel_webhook_inbox WHERE completed_at IS NULL LIMIT 1")).first():
        raise RuntimeError("回调收件箱还有待处理记录，降级前请先完成分发")
    op.drop_index("ix_channel_webhook_inbox_ready", table_name="channel_webhook_inbox")
    op.drop_table("channel_webhook_inbox")
