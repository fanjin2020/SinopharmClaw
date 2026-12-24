"""记录接收账号对指定智能体的使用授权。"""

from sqlalchemy import Column, ForeignKey, Index, String, Table

from sinopharm.persistence.base import Base

agent_account_grants = Table(
    "agent_account_grants",
    Base.metadata,
    Column("agent_id", String(64), ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Index("ix_agent_account_grants_user_id", "user_id"),
)
