"""区分控制意图和业务样本。历史耗时未知，保留空值。"""

import sqlalchemy as sa
from alembic import op

revision = "0066_dispatch_review"
down_revision = "0065_router_v3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sc_dispatch_samples", sa.Column("intent", sa.String(16), nullable=False, server_default="route"))
    op.add_column("sc_dispatch_samples", sa.Column("origin_event", sa.String(128), nullable=True))
    op.create_index("ix_dispatch_review_event", "sc_dispatch_samples", ["origin_event"], unique=True)
    op.add_column("sc_dispatch_events", sa.Column("elapsed_ms", sa.Float, nullable=True))
    op.add_column("sc_dispatch_events", sa.Column("inherited", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_index("ix_dispatch_review_event", table_name="sc_dispatch_samples")
    # 降级保留问题及修订记录。旧版无法识别新增意图，撤回审核以免把控制语句当成普通样本。
    op.execute(sa.text("UPDATE sc_dispatch_samples SET approved = false WHERE intent <> 'route'"))
    with op.batch_alter_table("sc_dispatch_samples") as batch:
        batch.drop_column("origin_event")
        batch.drop_column("intent")
    with op.batch_alter_table("sc_dispatch_events") as batch:
        batch.drop_column("elapsed_ms")
        batch.drop_column("inherited")
