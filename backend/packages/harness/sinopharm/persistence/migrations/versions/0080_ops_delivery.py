"""Persist encrypted webhook settings and notification attempts."""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.ops_delivery import outbox, settings

revision = "0080_ops_delivery"
down_revision = "0079_ops_jobs"
branch_labels = None
depends_on = None


def upgrade():
    for table in (settings, outbox):
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    bind = op.get_bind()
    tables = [t for t in (outbox, settings) if sa.inspect(bind).has_table(t.name)]
    for table in tables:
        if bind.execute(sa.select(sa.literal(1)).select_from(table).limit(1)).first():
            raise RuntimeError("运维配置或消息尚未归档，防止降级丢失数据")
    for table in tables:
        table.drop(bind)
