"""保存系统库登记和已验证的外部人力数据库连接。"""

from sqlalchemy import Boolean, Column, Integer, String, Table, Text

from sinopharm.persistence.base import Base

hr_database_sources = Table(
    "hr_database_sources",
    Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String(100), nullable=False, unique=True),
    Column("host", String(255), nullable=False),
    Column("port", Integer, nullable=False),
    Column("database", String(255), nullable=False),
    Column("schema", String(63), nullable=False),
    Column("organization_view", String(63), nullable=False),
    Column("personnel_view", String(63), nullable=False),
    Column("username", String(255), nullable=False),
    Column("encrypted_password", Text, nullable=False),
    Column("tls", Boolean, nullable=False),
)

hr_system_database_sources = Table(
    "hr_system_database_sources",
    Base.metadata,
    Column("id", String(36), primary_key=True),
)
