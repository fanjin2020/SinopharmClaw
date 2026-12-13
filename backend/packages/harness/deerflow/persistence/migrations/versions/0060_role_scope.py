"""将数据访问许可收口到应用角色。未能确认归属的旧许可不自动跨应用转授。"""

import sqlalchemy as sa
from alembic import op

from deerflow.persistence.applications import app_sources
from deerflow.persistence.organization.role_scope import role_apps, role_resources

revision = "0060_role_scope"
down_revision = "0059_application_grants"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    role_apps.create(db, checkfirst=True)
    role_resources.create(db, checkfirst=True)
    # 保留已发布的人力表原有的交集权限，不修改历史连接和草稿，便于版本回退。
    roles = set(db.scalars(sa.select(role_apps.c.role_id).where(role_apps.c.app_id == "hr")))
    for row in db.execute(sa.select(app_sources).where(app_sources.c.app_id == "hr")).mappings():
        required = set(row["config"].get("role_ids", [])) or roles
        tables = (row["published"] or {}).get("tables", {}) if row["kind"] == "database" else {"": {"enabled": True, "role_ids": roles}}
        for name, table in tables.items():
            if table["enabled"]:
                for role in roles & required & set(table.get("role_ids", [])):
                    db.execute(role_resources.insert().values(role_id=role, source_id=row["id"], table_key=name))


def downgrade():
    for table in (role_resources, role_apps):
        table.drop(op.get_bind(), checkfirst=True)
