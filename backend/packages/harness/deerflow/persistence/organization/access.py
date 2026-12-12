"""关联应用账号和可访问的公司，保存公司下级覆盖范围。"""

from sqlalchemy import Boolean, Column, ForeignKey, Index, String, Table, false

from deerflow.persistence.base import Base

organization_user_grants = Table(
    "organization_user_grants",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("company_unit_id", String(36), ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), primary_key=True),
    Column("include_descendants", Boolean, nullable=False, server_default=false()),
    Index("ix_organization_user_grants_company_unit_id", "company_unit_id"),
)
