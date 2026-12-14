"""将数据访问许可收口到应用角色。未能确认归属的旧许可不自动跨应用转授。"""

import sqlalchemy as sa
from alembic import op

# 本修订只引用当时的表结构，后续业务模型变更不影响旧库升级。
metadata = sa.MetaData()
sa.Table("system_applications", metadata, sa.Column("id", sa.String(36), primary_key=True))
sa.Table("business_roles", metadata, sa.Column("id", sa.String(36), primary_key=True))
app_sources = sa.Table("application_sources", metadata, sa.Column("id", sa.String(36), primary_key=True), sa.Column("app_id", sa.String(36)), sa.Column("config", sa.JSON), sa.Column("published", sa.JSON), sa.Column("kind", sa.String(16)))

role_apps = sa.Table(
    "business_role_apps",
    metadata,
    sa.Column("role_id", sa.String(36), sa.ForeignKey("business_roles.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="RESTRICT"), nullable=False, index=True),
)
role_resources = sa.Table(
    "business_role_resources",
    metadata,
    sa.Column("role_id", sa.String(36), sa.ForeignKey("business_role_apps.role_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), primary_key=True, index=True),
    sa.Column("table_key", sa.String(255), primary_key=True, default=""),
)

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
