"""增加应用、来源、字段知识及公司授权，原有智能体名单不动。"""

import sqlalchemy as sa
from alembic import op

from deerflow.persistence.agents.access_model import agent_account_grants
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import TABLES, app_agents, app_sources, app_users, applications
from deerflow.persistence.organization.database_sources import hr_database_sources, hr_system_database_sources
from deerflow.persistence.user.model import UserRow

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
    for aid, owner, config in db.execute(sa.select(AgentRow.id, AgentRow.user_id, AgentRow.config)).all():
        if not (config or {}).get("database_source_ids"):
            continue
        db.execute(app_agents.insert().values(agent_id=aid, app_id="hr", all_members=False))
        accounts = sa.select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == aid)
        allowed = sa.select(sa.literal("hr"), UserRow.id).where(sa.or_(UserRow.id == owner, UserRow.id.in_(accounts)), UserRow.id.not_in(sa.select(app_users.c.user_id)))
        db.execute(app_users.insert().from_select(["app_id", "user_id"], allowed))


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
