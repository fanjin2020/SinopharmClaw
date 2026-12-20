"""保存短期调度选择和脱敏行为。回退只删除本次两张表。"""

import sqlalchemy as sa
from alembic import op

revision = "0073_dispatch_learning"
down_revision = "0072_review"
branch_labels = None
depends_on = None
metadata = sa.MetaData()


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


choice_cards = sa.Table(
    "sc_dispatch_choices",
    metadata,
    identity(),
    created(),
    sa.Column("outcome", sa.String(16), nullable=False, server_default=""),
    sa.Column("binding", sa.String(64), nullable=False),
    sa.Column("members", sa.JSON, nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_dispatch_choices_expiry", "expires_at"),
)
behaviors = sa.Table(
    "sc_dispatch_behaviors",
    metadata,
    identity(),
    created(),
    sa.Column("run_id", sa.String(128), nullable=False),
    sa.Column("kind", sa.String(24), nullable=False),
    sa.Column("elapsed", sa.Integer, nullable=False),
    sa.Column("same_scope", sa.Boolean, nullable=False),
    sa.Column("dedup", sa.String(64), nullable=False, unique=True),
    sa.Index("ix_dispatch_behavior_run", "run_id", "created_at"),
    sa.Index("ix_dispatch_behavior_time", "created_at"),
)

TABLES = (choice_cards, behaviors)


def upgrade():
    for table in TABLES:
        table.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(bind=op.get_bind())
