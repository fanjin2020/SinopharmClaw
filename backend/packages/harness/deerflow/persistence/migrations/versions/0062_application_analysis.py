"""为跨来源指标、审核词条和问答质量评估新增四张表。"""

from alembic import op

from deerflow.persistence.intelligence import TABLES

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
