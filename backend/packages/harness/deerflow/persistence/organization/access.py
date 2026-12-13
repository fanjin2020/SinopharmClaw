"""关联应用账号和可访问的公司，保存公司下级覆盖范围。"""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, Column, Date, ForeignKey, Index, String, Table, false, or_

from deerflow.persistence.base import Base

organization_user_grants = Table(
    "organization_user_grants",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("company_unit_id", String(36), ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), primary_key=True),
    Column("include_descendants", Boolean, nullable=False, server_default=false()),
    Column("valid_until", Date, nullable=True),
    Index("ix_organization_user_grants_company_unit_id", "company_unit_id"),
)


def grant_active():
    """截止日当天仍有效。统一按上海业务日判定，授权留痕不依赖定时删除。"""
    until = organization_user_grants.c.valid_until
    return or_(until.is_(None), until >= datetime.now(ZoneInfo("Asia/Shanghai")).date())
