"""保存智能调度策略、监督样本、模型版本与会话内调度记录。"""

import sqlalchemy as sa
from alembic import op

# 迁移使用发布时的结构，默认值由运行时写入，不引入当前版本的模型。
metadata = sa.MetaData()


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


options = sa.Table(
    "sc_dispatch_policy",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
    sa.Column("settings", sa.JSON, nullable=False),
    sa.Column("schedule_user", sa.String(64), nullable=False, default=""),
    sa.Column("active", sa.String(36), nullable=False, default=""),
)

samples = sa.Table(
    "sc_dispatch_samples",
    metadata,
    identity(),
    created(),
    sa.Column("agent_id", sa.String(64), nullable=False, index=True),
    sa.Column("app_id", sa.String(36), nullable=False),
    sa.Column("skill", sa.String(256), nullable=False, default=""),
    sa.Column("question", sa.String(300), nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
    sa.Column("approved", sa.Boolean, nullable=False, default=False),
    sa.Column("validation", sa.Boolean, nullable=False, default=False),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
)
models = sa.Table(
    "sc_dispatch_models",
    metadata,
    identity(),
    created(),
    sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
    sa.Column("summary", sa.JSON, nullable=False),
    sa.Column("weights", sa.JSON, nullable=False),
)
traces = sa.Table(
    "sc_dispatch_events",
    metadata,
    sa.Column("id", sa.String(128), primary_key=True),
    created(),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("thread_id", sa.String(128), nullable=False),
    sa.Column("agent_id", sa.String(64), nullable=False),
    sa.Column("skill", sa.String(256), nullable=False),
    sa.Column("state", sa.String(32), nullable=False),
    sa.Column("version", sa.String(36), nullable=False),
    sa.Column("score", sa.Float, nullable=False),
    sa.Column("context", sa.JSON, nullable=False),
    sa.Index("ix_dispatch_previous", "user_id", "thread_id", "created_at"),
    sa.Index("ix_dispatch_recent", "created_at"),
)
TABLES = (options, samples, models, traces)

revision = "0063_intelligent_dispatch"
down_revision = "0062_application_analysis"
branch_labels = None
depends_on = None


def upgrade():
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
