"""为跨来源指标、审核词条和问答质量评估新增四张表。"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

# 本修订只引用当时的表结构，后续业务模型变更不影响旧库升级。
metadata = sa.MetaData()
sa.Table("system_applications", metadata, sa.Column("id", sa.String(36), primary_key=True))
sa.Table("application_sources", metadata, sa.Column("id", sa.String(36), primary_key=True))


def now():
    return datetime.now(UTC)


def identity():
    return sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4()))


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, default=now)


def app_key():
    return sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), nullable=False, index=True)


joint_rules = sa.Table(
    "sc_joint_rules",
    metadata,
    identity(),
    app_key(),
    created(),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
    sa.Column("draft", sa.JSON, nullable=False),
    sa.Column("published", sa.JSON(none_as_null=True)),
    sa.UniqueConstraint("app_id", "name", name="uq_joint_name"),
)
observations = sa.Table(
    "sc_query_observations",
    metadata,
    identity(),
    app_key(),
    created(),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("outcome", sa.String(40), nullable=False),
    sa.Column("duration_ms", sa.Integer, nullable=False),
    sa.Column("source_id", sa.String(64), nullable=False, default=""),
    sa.Column("metric", sa.String(255), nullable=False, default=""),
    sa.Column("rating", sa.String(16), nullable=False, default=""),
    sa.Column("suggestion", sa.String(100), nullable=False, default=""),
    sa.Column("review", sa.String(16), nullable=False, default=""),
    sa.Index("ix_sc_observations_feed", "app_id", "created_at"),
)
terms = sa.Table(
    "sc_reviewed_terms",
    metadata,
    identity(),
    app_key(),
    created(),
    sa.Column("alias", sa.String(100), nullable=False),
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), nullable=False),
    sa.Column("metric", sa.String(100), nullable=False),
    sa.Column("signature", sa.String(64), nullable=False),
    sa.UniqueConstraint("app_id", "alias", name="uq_reviewed_alias"),
)
cases = sa.Table(
    "sc_quality_cases",
    metadata,
    identity(),
    app_key(),
    created(),
    sa.Column("owner", sa.String(64), nullable=False),
    sa.Column("question", sa.String(300), nullable=False),
    sa.Column("expected", sa.String(60), nullable=False),
    sa.Column("tolerance", sa.String(40), nullable=False),
    sa.Column("last_result", sa.JSON(none_as_null=True)),
)
TABLES = (joint_rules, observations, terms, cases)

revision = "0062_application_analysis"
down_revision = "0061_enterprise_controls"
branch_labels = None
depends_on = None


def upgrade():
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
