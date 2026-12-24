"""应用成员和智能体分配只决定使用资格，数据范围始终取账号的实时部门权限。"""

import sqlalchemy as sa

from sinopharm.persistence.base import Base
from sinopharm.persistence.closing import TABLES as CLOSING_TABLES
from sinopharm.persistence.organization.access import department_ids
from sinopharm.persistence.studio import TABLES as STUDIO_TABLES
from sinopharm.persistence.user.model import UserRow

applications = sa.Table(
    "system_applications",
    Base.metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("name", sa.String(100), nullable=False, unique=True),
    sa.Column("description", sa.Text, nullable=False, default=""),
    sa.Column("keywords", sa.JSON, nullable=False, default=list),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("revision", sa.Integer, nullable=False, default=1),
)

fiscal_calendars = sa.Table(
    "sc_application_fiscal_calendars",
    Base.metadata,
    sa.Column("app_id", sa.String(36), sa.ForeignKey(applications.c.id, ondelete="CASCADE"), primary_key=True),
    sa.Column("calendars", sa.JSON, nullable=False),
)


def _membership(name, owner, target, key, reference, size):
    return sa.Table(
        name,
        Base.metadata,
        sa.Column(owner, sa.String(64 if owner == "agent_id" else 36), sa.ForeignKey(target, ondelete="CASCADE"), primary_key=True),
        sa.Column(key, sa.String(size), sa.ForeignKey(reference, ondelete="CASCADE"), primary_key=True, index=True),
    )


legacy_agent_companies = _membership("agent_company_grants", "agent_id", "agents.id", "company_unit_id", "organization_company_details.unit_id", 36)
app_users = _membership("application_users", "app_id", "system_applications.id", "user_id", "users.id", 36)
legacy_app_companies = _membership("application_companies", "app_id", "system_applications.id", "company_unit_id", "organization_company_details.unit_id", 36)
# 分配表的目标只能是部门明细。保留原表供升级前后的审计比对，不能由公司关系推算授权。
agent_departments = _membership("agent_department_grants", "agent_id", "agents.id", "department_unit_id", "organization_department_details.unit_id", 36)
app_departments = _membership("application_departments", "app_id", "system_applications.id", "department_unit_id", "organization_department_details.unit_id", 36)
app_agents = sa.Table(
    "application_agents",
    Base.metadata,
    sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("all_members", sa.Boolean, nullable=False, default=False),
)
app_sources = sa.Table(
    "application_sources",
    Base.metadata,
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
database_targets = sa.Table(
    "application_database_targets",
    Base.metadata,
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("host", sa.String(255), primary_key=True),
    sa.Column("port", sa.Integer, primary_key=True),
    sa.Column("enabled", sa.Boolean, nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("tls_name", sa.String(255)),
    sa.Column("tls_certificate", sa.Text),
)
database_checks = sa.Table(
    "application_database_checks",
    Base.metadata,
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("checked_at", sa.String(40), nullable=False),
    sa.Column("ok", sa.Boolean, nullable=False),
    sa.Column("message", sa.String(255), nullable=False),
)
TABLES = (database_targets, database_checks, applications, fiscal_calendars, legacy_agent_companies, legacy_app_companies, agent_departments, app_users, app_departments, app_agents, app_sources, *STUDIO_TABLES, *CLOSING_TABLES)


def member_apps(uid: str, scope=None):
    if scope is None:
        scope = department_ids(uid)
    a = applications.c
    direct = sa.select(app_users.c.app_id).where(app_users.c.user_id == uid)
    indirect = sa.select(app_departments.c.app_id).where(app_departments.c.department_unit_id.in_(scope))
    active = sa.select(UserRow.id).where(UserRow.id == uid, UserRow.disabled.is_(False)).correlate(None).exists()
    return sa.select(a.id).where(active, a.enabled.is_(True), sa.or_(a.id.in_(direct), a.id.in_(indirect)))
