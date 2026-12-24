"""登记版本化财历、已审核关账探针及其观测。"""

import sqlalchemy as sa
from alembic import op

revision = "0078_application_governance"
down_revision = "0077_glossary"
branch_labels = None
depends_on = None

TABLES = (
    "sc_application_fiscal_calendars",
    "application_closing_configs",
    "application_closing_periods",
)


def upgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if TABLES[0] not in existing:
        op.create_table(
            TABLES[0],
            sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("calendars", sa.JSON, nullable=False),
        )
    if TABLES[1] not in existing:
        op.create_table(
            TABLES[1],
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
    if TABLES[2] not in existing:
        op.create_table(
            TABLES[2],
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


def downgrade():
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    for name in TABLES:
        if name in existing and bind.execute(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)).first():
            raise RuntimeError("已有财历或关账记录，请先备份并人工处理，防止降级丢失数据")
    for name in reversed(TABLES):
        if name in existing:
            op.drop_table(name)
