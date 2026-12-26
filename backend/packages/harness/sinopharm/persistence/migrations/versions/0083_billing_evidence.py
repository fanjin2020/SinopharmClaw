"""核账分页、封存后补差及独立模型调用归属。"""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.migrations._helpers import safe_add_column

revision = "0083_billing_evidence"
down_revision = "0082_review_delivery"
branch_labels = None
depends_on = None


def upgrade():
    # 旧库补建元数据时可能已有这些表，升级只补齐缺项。
    safe_add_column("account_token_usage", sa.Column("meter_app", sa.String(36)))
    safe_add_column("account_token_usage", sa.Column("meter_kind", sa.String(40)))
    op.create_table("sc_billing_pages", sa.Column("month", sa.String(7), primary_key=True), sa.Column("page", sa.Integer, primary_key=True), sa.Column("items", sa.JSON, nullable=False), if_not_exists=True)
    op.create_table(
        "sc_billing_adjustments",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("target", sa.String(7), nullable=False),
        sa.Column("delta", sa.String(64), nullable=False),
        sa.Column("reference", sa.String(80), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_sc_billing_adjustments_target", "sc_billing_adjustments", ["target"], if_not_exists=True)


def downgrade():
    conn = op.get_bind()
    for query in ("SELECT 1 FROM sc_billing_pages", "SELECT 1 FROM sc_billing_adjustments", "SELECT 1 FROM account_token_usage WHERE meter_kind IS NOT NULL"):
        if conn.execute(sa.text(query + " LIMIT 1")).first():
            raise RuntimeError("存在分页快照、模型计量或补差记录，请从完整备份回退。")
    op.drop_table("sc_billing_adjustments")
    op.drop_table("sc_billing_pages")
    with op.batch_alter_table("account_token_usage") as batch:
        batch.drop_column("meter_app")
        batch.drop_column("meter_kind")
