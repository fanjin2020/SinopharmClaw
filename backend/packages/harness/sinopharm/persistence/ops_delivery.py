"""Encrypted notification configuration and transactional drift outbox."""

import sqlalchemy as sa

from sinopharm.persistence.base import Base

settings = sa.Table(
    "sc_ops_alert_settings",
    Base.metadata,
    sa.Column("name", sa.String(32), primary_key=True),
    sa.Column("revision", sa.String(32), nullable=False),
    sa.Column("ciphertext", sa.Text, nullable=False),
    sa.Column("last_attempt_at", sa.String(48)),
    sa.Column("last_sent_at", sa.String(48)),
    sa.Column("last_status", sa.String(160)),
)
outbox = sa.Table(
    "sc_ops_outbox",
    Base.metadata,
    sa.Column("job_id", sa.String(36), primary_key=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("due", sa.Float, nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("owner", sa.String(32)),
    sa.Column("reason", sa.String(80)),
    sa.Index("ix_sc_ops_outbox_due", "status", "due"),
)
