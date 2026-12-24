"""业务岗位权限和登录系统角色分别维护。"""

from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, String, Table, event, false

from sinopharm.persistence.base import Base

business_roles = Table(
    "business_roles",
    Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String(60), nullable=False, unique=True),
    Column("people_access", Boolean, nullable=False, server_default=false()),
    Column("payroll_access", Boolean, nullable=False, server_default=false()),
)
# 一个账号只能对应一名员工。任职和员工编码只用于查询，不能决定账号的权限。
employee_accounts = Table(
    "employee_accounts",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("record_id", Integer, ForeignKey("personnel_records.record_id", ondelete="RESTRICT"), nullable=False),
    Column("psncode", String(64), nullable=False),
    Index("ix_employee_accounts_record_id", "record_id"),
    Index("ix_employee_accounts_psncode", "psncode"),
)
user_business_roles = Table(
    "user_business_roles",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", String(36), ForeignKey("business_roles.id", ondelete="RESTRICT"), primary_key=True),
    Index("ix_user_business_roles_role", "role_id"),
)


@event.listens_for(business_roles, "after_create")
def seed_business_roles(table, connection, **kwargs):
    """兼容全新安装的建表路径和已有环境的迁移路径，只在首次建表初始化。"""
    connection.execute(
        table.insert(), [{"id": code, "name": label, "people_access": code == "hr", "payroll_access": code == "payroll"} for code, label in (("hr", "人事"), ("payroll", "薪资"), ("training", "培训"), ("performance", "绩效"))]
    )
