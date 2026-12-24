"""ORM model for personal access tokens (PAT)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base


class PersonalAccessTokenRow(Base):
    __tablename__ = "personal_access_tokens"

    __table_args__ = (Index("ix_personal_access_tokens_token_digest", "token_digest", unique=True),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # SHA - 256 十六进取 ``dfp_…`` 符号的文摘。 原
    # 始符号只存在于创建响应中， 从未持续或记录。 命名的独有索引( 而
    # 不是一列的制约) 保留了与 movement 0017 相同的输出
    # ``create_all``, 因此也降低了已脱落 DB 的级别。
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    # 由 ``app.gateway.authz`` 拥有的路由-许可字符串的子集。
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
