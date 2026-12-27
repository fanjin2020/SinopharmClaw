"""智能学习任务、审批后语义版本和依赖快照。记录与业务数据隔离。"""

import sqlalchemy as sa

from sinopharm.persistence.base import Base
from sinopharm.persistence.governance import created, identity, now


def text(name, width=36):
    return sa.Column(name, sa.String(width), nullable=False)


def data(name):
    return sa.Column(name, sa.JSON, nullable=False)


def create(name, *cols):
    return sa.Table("sc_" + name, Base.metadata, identity(), created(), text("app_id"), *cols)


jobs = create(
    "learning_jobs",
    text("source_id"),
    text("actor", 128),
    text("table_name", 255),
    text("fingerprint", 64),
    text("status", 20),
    sa.Column("revision", sa.Integer, nullable=False),
    data("plan"),
    sa.Column("updated_at", sa.DateTime(timezone=True), default=now, onupdate=now, nullable=False),
    sa.Index("ix_sc_jobs_source", "app_id", "source_id", "actor", "fingerprint"),
)
batches = create(
    "learning_batches",
    sa.Column("job_id", sa.String(36), sa.ForeignKey("sc_learning_jobs.id", ondelete="CASCADE"), nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    text("status", 20),
    text("lease", 36),
    sa.Column("started", sa.DateTime(timezone=True)),
    data("columns"),
    data("result"),
    sa.UniqueConstraint("job_id", "position", name="uq_sc_job_batch"),
)
edges = create(
    "lineage_edges", text("source_id"), text("stamp", 64), text("upstream", 600), text("downstream", 600), text("kind", 32), sa.Index("ix_sc_lineage_up", "source_id", "upstream"), sa.Index("ix_sc_lineage_down", "source_id", "downstream")
)
concepts = create(
    "canonical_concepts",
    text("source_id"),
    text("target", 255),
    text("stamp", 64),
    text("status", 20),
    sa.Column("revision", sa.Integer, nullable=False),
    data("definition"),
    sa.UniqueConstraint("source_id", "target", "revision", name="uq_sc_concept_version"),
)
queue = create("active_learning_queue", text("fingerprint", 64), text("reason", 48), text("status", 16), text("reviewer", 128), data("summary"), sa.UniqueConstraint("app_id", "fingerprint", name="uq_sc_review_fingerprint"))
profiles = create(
    "column_profiles",
    text("source_id"),
    text("generation", 64),
    text("table_name", 255),
    text("column_name", 255),
    text("schema_stamp", 64),
    text("algorithm", 32),
    text("method", 32),
    sa.Column("sample_size", sa.BigInteger),
    data("summary"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_sc_profiles_lookup", "app_id", "source_id", "generation", "table_name", "created_at"),
    sa.Index("ix_sc_profiles_expiry", "expires_at"),
)
conformal_states = create(
    "router_conformal_states",
    text("model_id", 64),
    text("catalog_stamp", 64),
    text("scorer", 48),
    text("split_stamp", 64),
    sa.Column("alpha", sa.Float, nullable=False),
    sa.Column("n", sa.Integer, nullable=False),
    sa.Column("k", sa.Integer, nullable=False),
    sa.Column("cutoff", sa.Float),
    text("status", 16),
    sa.Index("ix_sc_calibration_scope", "app_id", "model_id", "catalog_stamp", "created_at"),
)
confirmations = create(
    "studio_confirmations",
    text("source_stamp", 64),
    text("trial_stamp", 64),
    sa.Column("payload", sa.JSON, nullable=True),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_sc_confirm_expiry", "expires_at"),
    sa.UniqueConstraint("source_stamp", name="uq_sc_confirm_source"),
)

TABLES = (jobs, batches, edges, concepts, queue, profiles, conformal_states, confirmations)
