"""保存智能调度策略、监督样本、模型版本与会话内调度记录。"""

from alembic import op

from deerflow.persistence.intelligence_router import TABLES

revision = "0063_intelligent_dispatch"
down_revision = "0062_application_analysis"
branch_labels = None
depends_on = None


def upgrade():
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
