"""按账号展开有效部门授权。原公司授权表仅供历史核对，不参与权限计算。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy import Boolean, Column, Date, ForeignKey, Index, String, Table, false, or_

from sinopharm.persistence.base import Base
from sinopharm.persistence.organization.model import OrganizationUnitRow

legacy_company_grants = Table(
    "organization_user_grants",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("company_unit_id", String(36), ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), primary_key=True),
    Column("include_descendants", Boolean, nullable=False, server_default=false()),
    Column("valid_until", Date, nullable=True),
    Index("ix_organization_user_grants_company_unit_id", "company_unit_id"),
)


organization_user_grants = Table(
    "account_department_grants",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("department_unit_id", String(36), ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT"), primary_key=True, index=True),
    Column("include_descendants", Boolean, nullable=False, server_default=false()),
    Column("valid_until", Date, nullable=True),
)


def grant_active():
    """截止日当天仍有效。统一按上海业务日判定，授权留痕不依赖定时删除。"""
    until = organization_user_grants.c.valid_until
    return or_(until.is_(None), until >= datetime.now(ZoneInfo("Asia/Shanghai")).date())


def active_department(node):
    """只采纳有效部门及其有效所属法人。法人上下级不能决定组织隶属。"""
    company = OrganizationUnitRow.__table__.alias()
    return sa.and_(
        node.c.kind == "department",
        node.c.active.is_(True),
        sa.select(company.c.id).where(company.c.id == node.c.company_id, company.c.kind == "company", company.c.active.is_(True)).exists(),
    )


def expand_departments(roots):
    """沿部门上级展开，保留授权主体、是否下钻和有效期。UNION 对重叠路径和异常环去重。"""
    tree = roots.cte(recursive=True)
    child = OrganizationUnitRow.__table__.alias()
    descendants = sa.select(child.c.id, tree.c.user_id, tree.c.include_descendants, tree.c.valid_until).join(tree, child.c.parent_id == tree.c.id).where(tree.c.include_descendants.is_(True), active_department(child))
    return tree.union(descendants)


def department_scope(uid=None, *, users=None):
    node = OrganizationUnitRow.__table__
    grant = organization_user_grants.c
    roots = sa.select(node.c.id, grant.user_id, grant.include_descendants, grant.valid_until).join(organization_user_grants, grant.department_unit_id == node.c.id).where(grant_active(), active_department(node))
    if uid is not None:
        roots = roots.where(grant.user_id == uid)
    if users is not None:
        roots = roots.where(grant.user_id.in_(users))
    return expand_departments(roots)


def department_ids(uid):
    return sa.select(department_scope(uid).c.id).distinct()
