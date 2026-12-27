"""厂商账单只读快照和独立处理记录，不参与关账或补差。"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from sinopharm.persistence.base import Base

# 已核实的独占映射才能对比，防止同一批平台调用被多个项目重复认领。
bills = sa.Table(
    "sc_vendor_bills",
    Base.metadata,
    sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4())),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)),
    sa.Column("month", sa.String(7), nullable=False),
    sa.Column("provider", sa.String(64), nullable=False),
    sa.Column("project", sa.String(80), nullable=False),
    sa.Column("app_id", sa.String(36), nullable=False),
    sa.Column("model", sa.String(256), nullable=False),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("terms", sa.JSON, nullable=False),
    sa.UniqueConstraint("month", "provider", "project", "model", name="uq_sc_vendor_scope"),
    sa.UniqueConstraint("month", "app_id", "model", name="uq_sc_vendor_usage"),
)

checks = sa.Table(
    "sc_vendor_checks",
    Base.metadata,
    sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4())),
    sa.Column("bill_id", sa.String(36), sa.ForeignKey("sc_vendor_bills.id"), nullable=False, index=True),
    sa.Column("category", sa.String(24), nullable=False),
    sa.Column("evidence", sa.JSON, nullable=False),
    sa.Column("decision", sa.String(20)),
    sa.Column("reference", sa.String(80)),
    sa.Column("reviewer", sa.String(64)),
    sa.Column("reviewed_at", sa.DateTime(timezone=True)),
)

TABLES = (bills, checks)
