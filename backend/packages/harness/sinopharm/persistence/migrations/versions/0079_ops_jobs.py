"""Create durable administrative job state."""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.ops_jobs import jobs

revision = "0079_ops_jobs"
down_revision = "0078_application_governance"
branch_labels = None
depends_on = None


def upgrade():
    jobs.create(op.get_bind(), checkfirst=True)


def downgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(jobs.name):
        return
    if bind.execute(sa.select(jobs.c.job_id).limit(1)).first() is not None:
        raise RuntimeError("sc_ops_jobs 含巡检任务记录，防止降级丢失数据")
    jobs.drop(bind)
