"""区分工坊技能退役与安全撤销。"""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.migrations._helpers import safe_add_column, safe_drop_column

revision = "0076_studio_revocation"
down_revision = "0075_studio_archive"
branch_labels = None
depends_on = None


def upgrade():
    table_name = "sc_studio_bindings"
    if "revoked" not in {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table_name)}:
        safe_add_column(table_name, sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.false()))
        # 存量的停用意味着不可回看，迁移不自动重新开放。
        bindings = sa.table(table_name, sa.column("enabled", sa.Boolean), sa.column("revoked", sa.Boolean))
        op.execute(bindings.update().where(bindings.c.enabled.is_(False)).values(revoked=True))


def downgrade():
    safe_drop_column("sc_studio_bindings", "revoked")
