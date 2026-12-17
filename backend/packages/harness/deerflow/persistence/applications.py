"""应用成员和智能体分配只决定使用资格，数据范围始终取账号的实时公司权限。"""

import sqlalchemy as sa

from deerflow.persistence.base import Base
from deerflow.persistence.organization.access import grant_active, organization_user_grants
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.studio import TABLES as STUDIO_TABLES
from deerflow.persistence.user.model import UserRow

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


def _membership(name, owner, target, key, reference, size):
    return sa.Table(
        name,
        Base.metadata,
        sa.Column(owner, sa.String(64 if owner == "agent_id" else 36), sa.ForeignKey(target, ondelete="CASCADE"), primary_key=True),
        sa.Column(key, sa.String(size), sa.ForeignKey(reference, ondelete="CASCADE"), primary_key=True, index=True),
    )


agent_companies = _membership("agent_company_grants", "agent_id", "agents.id", "company_unit_id", "organization_company_details.unit_id", 36)
app_users = _membership("application_users", "app_id", "system_applications.id", "user_id", "users.id", 36)
app_companies = _membership("application_companies", "app_id", "system_applications.id", "company_unit_id", "organization_company_details.unit_id", 36)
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
TABLES = (applications, agent_companies, app_users, app_companies, app_agents, app_sources, *STUDIO_TABLES)


def company_ids(uid: str):
    """仅展开授权包含的在用子公司，递归去重以容忍组织数据中的环。"""
    u = OrganizationUnitRow.__table__
    g = organization_user_grants.c
    root = sa.select(u.c.id, g.include_descendants).join(organization_user_grants, g.company_unit_id == u.c.id).where(grant_active(), g.user_id == uid, u.c.kind == "company", u.c.active.is_(True))
    tree = root.cte(recursive=True)
    child = u.alias()
    tree = tree.union(sa.select(child.c.id, tree.c.include_descendants).join(tree, child.c.parent_id == tree.c.id).where(tree.c.include_descendants.is_(True), child.c.kind == "company", child.c.active.is_(True)))
    return sa.select(tree.c.id)


def member_apps(uid: str, scope=None):
    if scope is None:
        scope = company_ids(uid)
    a = applications.c
    direct = sa.select(app_users.c.app_id).where(app_users.c.user_id == uid)
    indirect = sa.select(app_companies.c.app_id).where(app_companies.c.company_unit_id.in_(scope))
    active = sa.select(UserRow.id).where(UserRow.id == uid, UserRow.disabled.is_(False)).correlate(None).exists()
    return sa.select(a.id).where(active, a.enabled.is_(True), sa.or_(a.id.in_(direct), a.id.in_(indirect)))
