"""调度模型与业务数据分库表管理。诊断仅保留路由结果，样本由管理员显式填写。"""

import sqlalchemy as sa

from deerflow.persistence.base import Base
from deerflow.persistence.governance import created, identity

options = sa.Table(
    "sc_dispatch_policy",
    Base.metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
    sa.Column("settings", sa.JSON, nullable=False),
    sa.Column("schedule_user", sa.String(64), nullable=False, default=""),
    sa.Column("active", sa.String(36), nullable=False, default=""),
)

samples = sa.Table(
    "sc_dispatch_samples",
    Base.metadata,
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
    Base.metadata,
    identity(),
    created(),
    sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
    sa.Column("summary", sa.JSON, nullable=False),
    sa.Column("weights", sa.JSON, nullable=False),
)
traces = sa.Table(
    "sc_dispatch_events",
    Base.metadata,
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
