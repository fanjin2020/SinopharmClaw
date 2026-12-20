"""冻结画像和离线校准快照，保留原模型及来源表的旧版读写。"""

import sqlalchemy as sa
from alembic import op

revision = "0072_review"
down_revision = "0071_evolution"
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
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_sc_confirm_expiry", "expires_at"),
    sa.UniqueConstraint("source_stamp", name="uq_sc_confirm_source"),
)

TABLES = (profiles, conformal_states, confirmations)


def upgrade():
    for table in TABLES:
        table.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(bind=op.get_bind())
