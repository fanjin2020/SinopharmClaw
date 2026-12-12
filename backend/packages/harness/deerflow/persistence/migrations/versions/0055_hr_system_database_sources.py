"""持久化系统人力数据库登记，保留旧智能体的现有绑定。"""

import sqlalchemy as sa
from alembic import op

revision = "0055_hr_system_database_sources"
down_revision = "0054_hr_database_sources"
branch_labels = None
depends_on = None

TABLE = "hr_system_database_sources"
SOURCE_ID = "system-hr"


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if not inspector.has_table(TABLE):
        op.create_table(TABLE, sa.Column("id", sa.String(36), primary_key=True))
    sources = sa.table(TABLE, sa.column("id", sa.String(36)))
    if connection.scalar(sa.select(sources.c.id).where(sources.c.id == SOURCE_ID)):
        return
    agents = sa.table("agents", sa.column("config", sa.JSON()))
    configs = connection.scalars(sa.select(agents.c.config))
    if any(isinstance(config, dict) and SOURCE_ID in (config.get("database_source_ids") or []) for config in configs):
        connection.execute(sa.insert(sources).values(id=SOURCE_ID))


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
