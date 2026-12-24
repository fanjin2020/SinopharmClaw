"""区分制度归档与撤销，旧的停用记录继续按撤销处理。"""

import sqlalchemy as sa

from sinopharm.persistence.migrations._helpers import safe_add_column, safe_drop_column

revision = "0075_studio_archive"
down_revision = "0074_choice_budget"
branch_labels = None
depends_on = None


def upgrade():
    safe_add_column("sc_studio_documents", sa.Column("archived", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade():
    safe_drop_column("sc_studio_documents", "archived")
