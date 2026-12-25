"""Storage for durable, single-flight administrative jobs."""

import sqlalchemy as sa

from sinopharm.persistence.base import Base

jobs = sa.Table(
    "sc_ops_jobs",
    Base.metadata,
    sa.Column("job_id", sa.String(36), primary_key=True),
    sa.Column("kind", sa.String(32), nullable=False),
    sa.Column("active_slot", sa.String(32), unique=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("submitted_at", sa.Float, nullable=False, index=True),
    sa.Column("started_at", sa.Float),
    sa.Column("finished_at", sa.Float),
    sa.Column("lease_until", sa.Float),
    sa.Column("owner", sa.String(36)),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("result", sa.JSON),
)
