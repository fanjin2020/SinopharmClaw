"""月度费用复核、回调隔离与消费进程心跳。"""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.migrations._helpers import safe_add_column

revision = "0082_review_delivery"
down_revision = "0081_channel_webhook_inbox"
branch_labels = None
depends_on = None


def upgrade():
    # 旧库补建元数据时可能已有这些表，升级只补齐缺项。
    op.create_table(
        "sc_billing_reviews",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("subject", sa.String(64), primary_key=True),
        sa.Column("company_id", sa.String(36)),
        sa.Column("company_name", sa.String(1000)),
        sa.Column("reference", sa.String(80), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "sc_channel_consumers",
        sa.Column("provider", sa.String(32), primary_key=True),
        sa.Column("last_seen", sa.BigInteger, nullable=False),
        if_not_exists=True,
    )
    for column in (
        sa.Column("received_at", sa.BigInteger),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("first_failure_at", sa.BigInteger),
        sa.Column("error_kind", sa.String(24)),
        sa.Column("isolated_at", sa.BigInteger),
    ):
        safe_add_column("channel_webhook_inbox", column)
    # 历史事件没有接收时间，以已有调度时刻作为等待时长的近似起点。
    op.execute("UPDATE channel_webhook_inbox SET received_at=available_at WHERE completed_at IS NULL AND received_at IS NULL")


def downgrade():
    conn = op.get_bind()
    if conn.execute(sa.text("SELECT 1 FROM sc_billing_reviews LIMIT 1")).first() or conn.execute(sa.text("SELECT 1 FROM channel_webhook_inbox WHERE completed_at IS NULL LIMIT 1")).first():
        raise RuntimeError("仍有核账凭据或未完成的回调，禁止丢失记录的降级。")
    with op.batch_alter_table("channel_webhook_inbox") as batch:
        for name in ("isolated_at", "error_kind", "first_failure_at", "attempts", "received_at"):
            batch.drop_column(name)
    op.drop_table("sc_channel_consumers")
    op.drop_table("sc_billing_reviews")
