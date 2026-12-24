"""独立员工名册。工号按文本保存，保留前导零，任职历史和开户绑定仍使用原表。"""

import sqlalchemy as sa
from sqlalchemy.orm import aliased

from sinopharm.persistence.base import Base
from sinopharm.persistence.organization.model import OrganizationUnitRow

employees = sa.Table(
    "employees",
    Base.metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("employee_no", sa.String(64), nullable=False),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("company_id", sa.String(36), sa.ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), nullable=False),
    sa.Column("department_id", sa.String(36), sa.ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT"), nullable=False),
    sa.Column("position", sa.String(128)),
    sa.Column("mobile", sa.String(32)),
    sa.Column("email", sa.String(254)),
    sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
    sa.UniqueConstraint("employee_no", name="uq_employees_employee_no"),
    sa.Index("ix_employees_company_id", "company_id"),
    sa.Index("ix_employees_department_id", "department_id"),
    sa.Index("ix_employees_name", "name"),
)


def department_options():
    """页面只需要部门树和所属法人，避免读取账号、角色及任职记录。"""
    department = OrganizationUnitRow
    company = aliased(OrganizationUnitRow)
    return (
        sa.select(
            department.id,
            department.kind,
            department.code,
            department.name,
            department.parent_id,
            department.set_id,
            department.active,
            department.company_id,
            company.name.label("company_name"),
            company.code.label("company_code"),
            company.active.label("company_active"),
        )
        .join(company, department.company_id == company.id)
        .where(department.kind == "department", company.kind == "company")
        .order_by(department.code, department.name, department.id)
    )


def employee_query(query: str = "", *, company_id: str | None = None, department_id: str | None = None):
    # 名称随组织变更实时显示。跨公司挂接时，所属法人取自部门本身，不沿父级推断。
    company, department = aliased(OrganizationUnitRow), aliased(OrganizationUnitRow)
    col = employees.c
    stmt = (
        sa.select(
            employees,
            company.name.label("company_name"),
            company.code.label("company_code"),
            department.name.label("department_name"),
            department.code.label("department_code"),
        )
        .select_from(employees)
        .join(company, company.id == col.company_id)
        .join(department, department.id == col.department_id)
    )
    if company_id:
        stmt = stmt.where(col.company_id == company_id)
    if department_id:
        stmt = stmt.where(col.department_id == department_id)
    if query:
        fields = (col.employee_no, col.name, col.position, company.name, department.name)
        stmt = stmt.where(sa.or_(*(field.icontains(query, autoescape=True) for field in fields)))
    return stmt
