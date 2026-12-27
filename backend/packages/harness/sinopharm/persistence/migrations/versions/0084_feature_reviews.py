"""增加独立的单项申请、授权事件、账单核对表和工坊短时交接参数。"""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.migrations._helpers import safe_add_column, safe_drop_column

revision = "0084_feature_reviews"
down_revision = "0083_billing_evidence"
branch_labels = None
depends_on = None


def upgrade():
    # 保留旧确认记录，无交接参数的记录默认使用原确认流程。
    safe_add_column("sc_studio_confirmations", sa.Column("payload", sa.JSON, nullable=True))
    op.create_table(
        "sc_access_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("app_id", sa.String(36), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("token_version", sa.Integer, nullable=False),
        sa.Column("plan", sa.JSON),
        sa.Column("outcome", sa.String(64)),
        if_not_exists=True,
    )
    op.create_index("ix_sc_request_user", "sc_access_requests", ["user_id", "status", "created_at"], if_not_exists=True)
    op.create_index("ix_sc_request_status", "sc_access_requests", ["status", "created_at"], if_not_exists=True)
    op.create_table(
        "sc_audit_readers",
        sa.Column("user_id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "sc_access_timeline",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(512), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("account", sa.String(512), nullable=False),
        sa.Column("department_id", sa.String(36)),
        sa.Column("department", sa.String(1000)),
        sa.Column("app_id", sa.String(36)),
        sa.Column("application", sa.String(100)),
        sa.Column("approval", sa.String(36)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("field", sa.Text, nullable=False),
        sa.Column("before", sa.Text, nullable=False),
        sa.Column("after", sa.Text, nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_sc_timeline_date", "sc_access_timeline", ["created_at", "id"], if_not_exists=True)
    op.create_index("ix_sc_timeline_user", "sc_access_timeline", ["user_id", "created_at"], if_not_exists=True)
    op.create_index("ix_sc_timeline_unit", "sc_access_timeline", ["department_id", "created_at"], if_not_exists=True)
    op.create_index("ix_sc_timeline_app", "sc_access_timeline", ["app_id", "created_at"], if_not_exists=True)
    op.create_index("ix_sc_timeline_approval", "sc_access_timeline", ["approval"], if_not_exists=True)
    op.create_table(
        "sc_vendor_bills",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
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
        if_not_exists=True,
    )
    op.create_table(
        "sc_vendor_checks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("bill_id", sa.String(36), sa.ForeignKey("sc_vendor_bills.id"), nullable=False),
        sa.Column("category", sa.String(24), nullable=False),
        sa.Column("evidence", sa.JSON, nullable=False),
        sa.Column("decision", sa.String(20)),
        sa.Column("reference", sa.String(80)),
        sa.Column("reviewer", sa.String(64)),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        if_not_exists=True,
    )
    op.create_index("ix_sc_vendor_checks_bill_id", "sc_vendor_checks", ["bill_id"], if_not_exists=True)


def downgrade():
    # 所有检查先于删表执行，拒绝把已有审批证据、费用或未消费的交接请求一并删除。
    connection = op.get_bind()
    tables = ("sc_vendor_checks", "sc_vendor_bills", "sc_access_timeline", "sc_audit_readers", "sc_access_requests")
    for name in tables:
        table = sa.table(name)
        if connection.execute(sa.select(sa.literal(1)).select_from(table).limit(1)).first():
            raise RuntimeError("存在审批或账单核对数据，请从完整备份回退。")
    if connection.execute(sa.text("SELECT 1 FROM sc_studio_confirmations WHERE payload IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("存在工坊交接凭据，请从完整备份回退。")
    for name in tables:
        op.drop_table(name)
    safe_drop_column("sc_studio_confirmations", "payload")
