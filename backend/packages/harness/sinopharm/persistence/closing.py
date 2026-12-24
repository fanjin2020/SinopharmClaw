"""权威关账探针的审批、观测版本和待确认事项。"""

import sqlalchemy as sa

from sinopharm.persistence.base import Base

closing_configs = sa.Table(
    "application_closing_configs",
    Base.metadata,
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("source_revision", sa.Integer, nullable=False),
    sa.Column("app_revision", sa.Integer, nullable=False),
    sa.Column("contract", sa.JSON, nullable=False),
    sa.Column("reviewer", sa.String(36), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("epoch", sa.Integer, nullable=False),
    sa.Column("started_at", sa.String(40)),
    sa.Column("observed_at", sa.String(40)),
    sa.Column("health", sa.String(24), nullable=False),
)

closing_periods = sa.Table(
    "application_closing_periods",
    Base.metadata,
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_closing_configs.source_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("company", sa.String(100), primary_key=True),
    sa.Column("ledger", sa.String(100), primary_key=True),
    sa.Column("month", sa.Integer, primary_key=True),
    sa.Column("event_status", sa.String(16), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("batch", sa.String(100), nullable=False),
    sa.Column("changed_at", sa.String(40), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("available", sa.Boolean, nullable=False),
    sa.Column("confirmed_by", sa.String(36)),
)

TABLES = (closing_configs, closing_periods)
