"""按账号开放的单项申请和事件发生时的权限变更快照。"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from sinopharm.persistence.base import Base


def _identity():
    return sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4()))


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC))


access_requests = sa.Table(
    "sc_access_requests",
    Base.metadata,
    _identity(),
    _created(),
    sa.Column("user_id", sa.String(36), nullable=False),
    sa.Column("app_id", sa.String(36), nullable=False),
    sa.Column("agent_id", sa.String(64), nullable=False),
    sa.Column("label", sa.String(80), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("token_version", sa.Integer, nullable=False),
    sa.Column("plan", sa.JSON),
    sa.Column("outcome", sa.String(64)),
    sa.Index("ix_sc_request_user", "user_id", "status", "created_at"),
    sa.Index("ix_sc_request_status", "status", "created_at"),
)

audit_readers = sa.Table(
    "sc_audit_readers",
    Base.metadata,
    sa.Column("user_id", sa.String(36), primary_key=True),
    _created(),
)

# 保留当时的账号和组织名称，不根据当前员工归属重算历史，也不级联清除离职账号的事件。
access_timeline = sa.Table(
    "sc_access_timeline",
    Base.metadata,
    _identity(),
    _created(),
    sa.Column("actor", sa.String(512), nullable=False),
    sa.Column("user_id", sa.String(36), nullable=False),
    sa.Column("account", sa.String(512), nullable=False),
    sa.Column("department_id", sa.String(36)),
    sa.Column("department", sa.String(1000)),
    sa.Column("app_id", sa.String(36)),
    sa.Column("application", sa.String(100)),
    sa.Column("approval", sa.String(36)),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("field", sa.Text, nullable=False),
    sa.Column("before", sa.Text, nullable=False),
    sa.Column("after", sa.Text, nullable=False),
    sa.Index("ix_sc_timeline_date", "created_at", "id"),
    sa.Index("ix_sc_timeline_user", "user_id", "created_at"),
    sa.Index("ix_sc_timeline_unit", "department_id", "created_at"),
    sa.Index("ix_sc_timeline_app", "app_id", "created_at"),
    sa.Index("ix_sc_timeline_approval", "approval"),
)

TABLES = (access_requests, audit_readers, access_timeline)
