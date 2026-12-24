"""保存公司、部门来源字段，并从组织树补齐已有记录。"""

import sqlalchemy as sa
from alembic import op

revision = "0050_organization_details"
down_revision = "0049_organization_units"
branch_labels = None
depends_on = None

_COMPANY_FIELDS = (
    ("id", "INT", None),
    ("company", "VARCHAR2", 255),
    ("spg_org_num", "VARCHAR2", 255),
    ("setid", "VARCHAR2", 255),
    ("descr", "VARCHAR2", 255),
    ("descrshort", "VARCHAR2", 255),
    ("eff_status", "VARCHAR2", 255),
    ("country", "VARCHAR2", 255),
    ("location", "VARCHAR2", 255),
    ("phone", "VARCHAR2", 255),
    ("phone1", "VARCHAR2", 255),
    ("postal", "VARCHAR2", 255),
    ("spg_reg_addr", "VARCHAR2", 255),
    ("spg_legal", "VARCHAR2", 255),
    ("spg_comp_sort", "VARCHAR2", 255),
    ("spg_org_parent", "VARCHAR2", 255),
    ("sp_ifc_field01", "VARCHAR2", 255),
    ("sp_ifc_field02", "VARCHAR2", 255),
    ("sp_ifc_field03", "VARCHAR2", 255),
    ("sp_ifc_field04", "VARCHAR2", 255),
    ("sp_ifc_field05", "VARCHAR2", 255),
    ("sp_ifc_field06", "VARCHAR2", 255),
    ("sp_ifc_field07", "VARCHAR2", 255),
    ("sp_ifc_field08", "VARCHAR2", 255),
    ("sp_ifc_field09", "VARCHAR2", 255),
    ("sp_ifc_field10", "VARCHAR2", 255),
    ("lastupddttm", "TIMESTAMP", None),
    ("action_type", "VARCHAR2", 255),
    ("pubts", "TIMESTAMP", None),
)

_DEPARTMENT_FIELDS = (
    ("id", "INT", None),
    ("deptid", "VARCHAR2", 255),
    ("descr", "VARCHAR2", 1000),
    ("setid", "VARCHAR2", 255),
    ("company", "VARCHAR2", 255),
    ("spg_org_num", "VARCHAR2", 100),
    ("eff_status", "VARCHAR2", 255),
    ("spg_dept_class", "VARCHAR2", 255),
    ("parent_node_name", "VARCHAR2", 255),
    ("descr2", "VARCHAR2", 1000),
    ("descr100", "VARCHAR2", 255),
    ("manager_id", "VARCHAR2", 255),
    ("hps_chrg_ldr_id", "NUMBER", 0),
    ("location", "VARCHAR2", 255),
    ("spg_dept_flag", "VARCHAR2", 255),
    ("sp_ifc_field01", "VARCHAR2", 255),
    ("sp_ifc_field02", "VARCHAR2", 255),
    ("sp_ifc_field03", "VARCHAR2", 255),
    ("sp_ifc_field04", "VARCHAR2", 255),
    ("sp_ifc_field05", "VARCHAR2", 255),
    ("sp_ifc_field06", "VARCHAR2", 255),
    ("sp_ifc_field07", "VARCHAR2", 255),
    ("sp_ifc_field08", "VARCHAR2", 255),
    ("sp_ifc_field09", "VARCHAR2", 255),
    ("sp_ifc_field10", "VARCHAR2", 255),
    ("lastupddttm", "TIMESTAMP", None),
    ("action_type", "VARCHAR2", 1),
    ("pubts", "TIMESTAMP", None),
)


def _column(name: str, source_type: str, length: int | None) -> sa.Column:
    if source_type == "VARCHAR2":
        kind = sa.String(length)
    elif source_type == "INT":
        kind = sa.BigInteger()
    else:
        kind = sa.Text()
    return sa.Column(name, kind, nullable=True)


def upgrade() -> None:
    for name, fields in (
        ("organization_company_details", _COMPANY_FIELDS),
        ("organization_department_details", _DEPARTMENT_FIELDS),
    ):
        if not sa.inspect(op.get_bind()).has_table(name):
            op.create_table(
                name,
                sa.Column("unit_id", sa.String(36), sa.ForeignKey("organization_units.id", ondelete="CASCADE"), primary_key=True),
                *(_column(*field) for field in fields),
            )

    op.create_index("ix_organization_units_company_id", "organization_units", ["company_id"], if_not_exists=True)
    op.execute(
        """
        INSERT INTO organization_company_details (unit_id, spg_org_num, descr, eff_status, spg_org_parent)
        SELECT unit.id, unit.code, unit.name, CASE WHEN unit.active THEN 'A' ELSE 'L' END, parent.code
        FROM organization_units AS unit
        LEFT JOIN organization_units AS parent ON parent.id = unit.parent_id
        WHERE unit.kind = 'company'
          AND NOT EXISTS (SELECT 1 FROM organization_company_details AS detail WHERE detail.unit_id = unit.id)
        """
    )
    op.execute(
        """
        INSERT INTO organization_department_details (unit_id, spg_org_num, deptid, setid, descr, eff_status, parent_node_name)
        SELECT unit.id, company.code, unit.code, unit.set_id, unit.name, CASE WHEN unit.active THEN 'A' ELSE 'L' END,
            CASE WHEN parent.kind = 'department' THEN parent.code ELSE NULL END
        FROM organization_units AS unit
        LEFT JOIN organization_units AS company ON company.id = unit.company_id
        LEFT JOIN organization_units AS parent ON parent.id = unit.parent_id
        WHERE unit.kind = 'department'
          AND NOT EXISTS (SELECT 1 FROM organization_department_details AS detail WHERE detail.unit_id = unit.id)
        """
    )


def downgrade() -> None:
    op.drop_index("ix_organization_units_company_id", table_name="organization_units")
    op.drop_table("organization_department_details")
    op.drop_table("organization_company_details")
