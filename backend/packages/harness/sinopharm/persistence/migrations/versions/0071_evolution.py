"""智能学习任务、审批后语义版本和依赖快照。记录与业务数据隔离。"""

import sqlalchemy as sa
from alembic import op

revision = "0071_evolution"
down_revision = "0070_employees"
branch_labels = None
depends_on = None
metadata = sa.MetaData()


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def text(name, width=36):
    return sa.Column(name, sa.String(width), nullable=False)


def data(name):
    return sa.Column(name, sa.JSON, nullable=False)


def create(name, *cols):
    return sa.Table("sc_" + name, metadata, identity(), created(), text("app_id"), *cols)


jobs = create(
    "learning_jobs",
    text("source_id"),
    text("actor", 128),
    text("table_name", 255),
    text("fingerprint", 64),
    text("status", 20),
    sa.Column("revision", sa.Integer, nullable=False),
    data("plan"),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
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
TABLES = (jobs, batches, edges, concepts, queue)


def upgrade():
    for table in TABLES:
        table.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(bind=op.get_bind())
