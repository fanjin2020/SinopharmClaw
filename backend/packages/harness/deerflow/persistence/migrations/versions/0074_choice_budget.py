"""候选卡增加账号配额。保存标识摘要，过期后清除。"""

import sqlalchemy as sa
from alembic import op

revision = "0074_choice_budget"
down_revision = "0073_dispatch_learning"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    # 旧库引导可能已按新模型补表，再执行历史迁移。每个 DDL 检查实际结构后执行。
    inspector = sa.inspect(bind)
    if "actor_key" not in {c["name"] for c in inspector.get_columns("sc_dispatch_choices")}:
        op.add_column("sc_dispatch_choices", sa.Column("actor_key", sa.String(64), nullable=True))
    if "ix_dispatch_choices_actor" not in {i["name"] for i in inspector.get_indexes("sc_dispatch_choices")}:
        op.create_index("ix_dispatch_choices_actor", "sc_dispatch_choices", ["actor_key", "expires_at"])
    quota = sa.Table(
        "sc_dispatch_choice_limits",
        sa.MetaData(),
        sa.Column("actor_key", sa.String(64), primary_key=True),
        sa.Column("window_start", sa.BigInteger, nullable=False),
        sa.Column("requests", sa.Integer, nullable=False),
    )
    quota.create(bind, checkfirst=True)
    sa.Index("ix_dispatch_choice_limits_window", quota.c.window_start).create(bind, checkfirst=True)


def downgrade():
    op.drop_table("sc_dispatch_choice_limits")
    op.drop_index("ix_dispatch_choices_actor", table_name="sc_dispatch_choices")
    with op.batch_alter_table("sc_dispatch_choices") as batch:
        batch.drop_column("actor_key")
