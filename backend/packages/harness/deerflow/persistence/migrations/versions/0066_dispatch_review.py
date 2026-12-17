"""区分控制意图和业务样本。历史耗时未知，保留空值。"""

import sqlalchemy as sa
from alembic import op

revision = "0066_dispatch_review"
down_revision = "0065_router_v3"
branch_labels = None
depends_on = None


def upgrade():
    # 旧库可能缺少版本记录，启动时已按当前模型补建过部分表和列。
    # 逐列判断，避免重复建列，也不能因第一列存在就漏掉后面的字段或索引。
    inspector = sa.inspect(op.get_bind())
    columns = {
        "sc_dispatch_samples": (
            sa.Column("intent", sa.String(16), nullable=False, server_default="route"),
            sa.Column("origin_event", sa.String(128), nullable=True),
        ),
        "sc_dispatch_events": (
            sa.Column("elapsed_ms", sa.Float, nullable=True),
            sa.Column("inherited", sa.Boolean, nullable=False, server_default=sa.false()),
        ),
    }
    for table, additions in columns.items():
        existing = {entry["name"] for entry in inspector.get_columns(table)}
        for column in additions:
            if column.name not in existing:
                op.add_column(table, column)
    if not any(index["name"] == "ix_dispatch_review_event" for index in inspector.get_indexes("sc_dispatch_samples")):
        op.create_index("ix_dispatch_review_event", "sc_dispatch_samples", ["origin_event"], unique=True)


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
