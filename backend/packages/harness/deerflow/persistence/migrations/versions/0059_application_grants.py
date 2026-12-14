"""增加应用、来源、字段知识及公司授权，原有智能体名单不动。"""

import sqlalchemy as sa
from alembic import op

# 本修订只引用当时的表结构，后续业务模型变更不影响旧库升级。
metadata = sa.MetaData()
# 旧表仅声明外键和数据迁移需要的列，不重新创建。
agents = sa.Table("agents", metadata, sa.Column("id", sa.String(64), primary_key=True), sa.Column("user_id", sa.String(36)), sa.Column("config", sa.JSON))
users = sa.Table("users", metadata, sa.Column("id", sa.String(36), primary_key=True))
sa.Table("organization_company_details", metadata, sa.Column("unit_id", sa.String(36), primary_key=True))
agent_account_grants = sa.table("agent_account_grants", sa.column("user_id"), sa.column("agent_id"))
hr_database_sources = sa.table("hr_database_sources", sa.column("id"), sa.column("name"))
hr_system_database_sources = sa.table("hr_system_database_sources", sa.column("id"))

applications = sa.Table(
    "system_applications",
    metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("name", sa.String(100), nullable=False, unique=True),
    sa.Column("description", sa.Text, nullable=False, default=""),
    sa.Column("keywords", sa.JSON, nullable=False, default=list),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
)


def _membership(name, owner, target, key, reference, size):
    return sa.Table(
        name,
        metadata,
        sa.Column(owner, sa.String(64 if owner == "agent_id" else 36), sa.ForeignKey(target, ondelete="CASCADE"), primary_key=True),
        sa.Column(key, sa.String(size), sa.ForeignKey(reference, ondelete="CASCADE"), primary_key=True, index=True),
    )


agent_companies = _membership("agent_company_grants", "agent_id", "agents.id", "company_unit_id", "organization_company_details.unit_id", 36)
app_users = _membership("application_users", "app_id", "system_applications.id", "user_id", "users.id", 36)
app_companies = _membership("application_companies", "app_id", "system_applications.id", "company_unit_id", "organization_company_details.unit_id", 36)
app_agents = sa.Table(
    "application_agents",
    metadata,
    sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("all_members", sa.Boolean, nullable=False, default=False),
)
app_sources = sa.Table(
    "application_sources",
    metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("config", sa.JSON, nullable=False),
    sa.Column("secret", sa.Text),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("draft", sa.JSON),
    sa.Column("published", sa.JSON),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
    sa.UniqueConstraint("app_id", "name", name="uq_app_source_name"),
)
TABLES = (applications, agent_companies, app_users, app_companies, app_agents, app_sources)

revision = "0059_application_grants"
down_revision = "0058_usage_and_policy"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    for table in TABLES:
        table.create(db, checkfirst=True)
    if db.scalar(sa.select(applications.c.id).limit(1)):
        return
    # 只把已绑定旧库的智能体及已有接收者移入人力应用。禁止自动向全员发布。
    db.execute(applications.insert().values(id="hr", name="人力资源系统", keywords=["人力", "员工", "薪资", "人事", "薪酬", "部门", "人员"], description="组织、人员和授权薪酬统计"))
    present = set(sa.inspect(db).get_table_names())
    if not {"agents", "users", "agent_account_grants", "hr_database_sources", "hr_system_database_sources"}.issubset(present):
        return
    sources = dict(db.execute(sa.select(hr_database_sources.c.id, hr_database_sources.c.name)).all())
    if db.scalar(sa.select(hr_system_database_sources.c.id).where(hr_system_database_sources.c.id == "system-hr")):
        sources["system-hr"] = "系统人力库"
    for key, name in sources.items():
        db.execute(app_sources.insert().values(id=key, app_id="hr", name=name if key == "system-hr" else "外部 · " + name[:94], kind="database", config={"connection": key, "role_ids": [], "keywords": [], "builtin_hr": True}))
    for aid, owner, config in db.execute(sa.select(agents.c.id, agents.c.user_id, agents.c.config)).all():
        if not (config or {}).get("database_source_ids"):
            continue
        db.execute(app_agents.insert().values(agent_id=aid, app_id="hr", all_members=False))
        accounts = sa.select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == aid)
        allowed = sa.select(sa.literal("hr"), users.c.id).where(sa.or_(users.c.id == owner, users.c.id.in_(accounts)), users.c.id.not_in(sa.select(app_users.c.user_id)))
        db.execute(app_users.insert().from_select(["app_id", "user_id"], allowed))


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
