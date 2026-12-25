"""人员信息及任职记录，通过组织标识关联公司和部门。"""

from sqlalchemy import Column, Date, ForeignKey, Index, Integer, SmallInteger, String, Table, Text

from sinopharm.persistence.base import Base
from sinopharm.persistence.organization import details as _details  # noqa: F401

personnel_records = Table(
    "personnel_records",
    Base.metadata,
    Column("record_id", Integer, primary_key=True),
    Column("psncode", String(64), nullable=False),
    Column("finorgname", Text),
    Column("un2name", Text),
    Column("psnname", Text),
    Column("begindate", Date, nullable=False),
    Column("enddate", Date),
    Column("deptname", Text),
    Column("postname", Text),
    Column("ismainjob", Text),
    Column("effstatus", Text),
    Column("trnsevent", String(1)),
    Column("reasonname", Text),
    Column("statename", Text),
    Column("isjw", SmallInteger),
    Column("jobname", Text),
    Column("jobadress", Text),
    Column("birthdate", Date),
    Column("sex", Text),
    Column("political", Text),
    Column("joinworkdate", Date),
    Column("nationality", Text),
    Column("degree", Text),
    Column("education", Text),
    Column("school", Text),
    Column("major", Text),
    Column("origin", Text),
    Column("company_unit_id", String(36), ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), nullable=False),
    Column("department_unit_id", String(36), ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT"), nullable=False),
    Index("ix_personnel_records_psncode_begindate", "psncode", "begindate"),
    Index("ix_personnel_records_company_unit_id", "company_unit_id"),
    Index("ix_personnel_records_department_unit_id", "department_unit_id"),
    # 入离职汇总按主职、事件类型和日期范围检索。
    Index("ix_personnel_records_movement_date", "ismainjob", "trnsevent", "begindate"),
)
