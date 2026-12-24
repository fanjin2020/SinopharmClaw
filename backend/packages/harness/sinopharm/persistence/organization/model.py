"""公司和部门在同一张组织节点表中存储。"""

from typing import Literal

from sqlalchemy import Boolean, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base

OrganizationKind = Literal["company", "department"]


class OrganizationUnitRow(Base):
    __tablename__ = "organization_units"
    __table_args__ = (Index("ix_organization_units_kind_code", "kind", "code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[OrganizationKind] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(1000))
    set_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("organization_units.id"), index=True)
    company_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("organization_units.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean)
