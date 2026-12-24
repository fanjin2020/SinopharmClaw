"""联合分析与学习记录独立存放。自动观测只写分类、耗时和指标标识。"""

import sqlalchemy as sa

from sinopharm.persistence.base import Base
from sinopharm.persistence.governance import created, identity


def app_key():
    return sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), nullable=False, index=True)


joint_rules = sa.Table(
    "sc_joint_rules",
    Base.metadata,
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
    Base.metadata,
    sa.Column("run_id", sa.String(128), nullable=False, server_default="", index=True),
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
    Base.metadata,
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
    Base.metadata,
    identity(),
    app_key(),
    created(),
    sa.Column("owner", sa.String(64), nullable=False),
    sa.Column("question", sa.String(300), nullable=False),
    sa.Column("expected", sa.String(60), nullable=False),
    sa.Column("tolerance", sa.String(40), nullable=False),
    sa.Column("last_result", sa.JSON(none_as_null=True)),
)
enterprise_glossary = sa.Table(
    "sc_enterprise_glossary",
    Base.metadata,
    identity(),
    created(),
    sa.Column("domain_key", sa.String(256), nullable=False),
    sa.Column("name_key", sa.String(256), nullable=False),
    sa.Column("owner_id", sa.String(64), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
    sa.Column("draft", sa.JSON, nullable=False),
    sa.Column("published", sa.JSON(none_as_null=True)),
    sa.Column("history", sa.JSON, nullable=False),
    sa.UniqueConstraint("domain_key", "name_key", name="uq_sc_glossary_domain_name"),
)
TABLES = (joint_rules, observations, terms, cases, enterprise_glossary)
