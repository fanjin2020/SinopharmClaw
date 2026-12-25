"""公司、部门的来源属性表，与组织树节点一对一关联。"""

from sqlalchemy import BigInteger, Column, ForeignKey, String, Table, Text

from sinopharm.persistence.base import Base
from sinopharm.persistence.organization import model as _org_model  # noqa: F401
from sinopharm.persistence.organization.fields import COMPANY_FIELDS, DEPARTMENT_FIELDS, SourceField


def _column(field: SourceField) -> Column:
    if field.source_type == "VARCHAR2":
        return Column(field.name, String(field.length), nullable=True)
    if field.source_type == "INT":
        return Column(field.name, BigInteger(), nullable=True)
    # SQLite 用 ISO 文本保存来源时间，用十进制文本保留 NUMBER 标识的精度。
    return Column(field.name, Text(), nullable=True)


def _source_table(name: str, fields: tuple[SourceField, ...]) -> Table:
    return Table(
        name,
        Base.metadata,
        Column("unit_id", String(36), ForeignKey("organization_units.id", ondelete="CASCADE"), primary_key=True),
        *(_column(field) for field in fields),
    )


company_details = _source_table("organization_company_details", COMPANY_FIELDS)
department_details = _source_table("organization_department_details", DEPARTMENT_FIELDS)
DETAIL_TABLES = {"company": company_details, "department": department_details}
