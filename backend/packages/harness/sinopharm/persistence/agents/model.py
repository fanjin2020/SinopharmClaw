"""ORM model for custom agent definitions.

One row per ``(user_id, name)`` custom agent. ``config`` holds the full
:class:`~sinopharm.config.agents_config.AgentConfig` document *minus* ``name``
(which is the natural key, carried by the ``name`` column). Storing the config
as a single JSON document — rather than a column per field — is deliberate: the
codebase already declares, via ``preserve_non_managed_fields``, that any field
added to ``AgentConfig`` in the future must round-trip through writers that do
not know it. A document column honours that invariant with zero schema churn
(a new ``AgentConfig`` field needs no migration here); the only queries are by
``(user_id, name)`` and list-by-user, which are exactly the indexed columns.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base


class AgentRow(Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_agents_user_name"),)

    # 代理主键(uuid4 hex). 自然键为 user_id,
    # 取名),由上方 UNIQUE 的制约所强制。如果在未来的修
    # 订中将一个智能体重新命名，则由代理 PK 维持行名的稳定。
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    # 存储的小写，匹配了上盘布局 Paths.user_agent_dir 小写。
    name: Mapped[str] = mapped_column(String(128))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    soul: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
