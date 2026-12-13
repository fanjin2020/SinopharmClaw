"""ORM model for the users table.

Lives in the harness persistence package so it is picked up by
``Base.metadata.create_all()`` alongside ``threads_meta``, ``runs``,
``run_events``, and ``feedback``. Using the shared engine means:

- One SQLite/Postgres database, one connection pool
- One schema initialisation codepath
- Consistent async sessions across auth and persistence reads
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base

# 索引名称的单一真源， 和 app.gateway.auth.repositories.sqlite
# 共享._is_ oauth_identity_
# violation( 它必须匹配 Postgres
# 驱动程序错误 constraint_name 与此字符串的正比对。
# 先前这个名称是单独的硬码字面， 没有测试将两个漂移分开。 迁移文件
# 长期/移徙/版本/故意 NOT 输入 -- -- 移徙是历
# 史冻结 DDL,而不是模型的活景 -- -- 因此
# 0018_oauth_identity_pg_partial.py
# 按惯例保留其自己的文字(与该套中的其他每一份修订一致)。
OAUTH_IDENTITY_INDEX_NAME = "idx_users_oauth_identity"


class UserPreferenceRow(Base):
    """Independent keys allow concurrent clients to patch disjoint preferences."""

    __tablename__ = "user_preferences"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[object] = mapped_column(JSON, nullable=True)


class UserRow(Base):
    __tablename__ = "users"

    # 统一使用 36 位 UUID 字符串，便于在不同数据库间迁移账号。
    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 系统角色用字符串存储。新增角色时无需变更数据库枚举类型。
    system_role: Mapped[str] = mapped_column(String(16), nullable=False, default="user")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    # 仅对已关联的 OAuth 提供方和外部账号标识校验唯一性。使用本地密码的账号可以不填写这两个字段。
    oauth_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    oauth_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 记录账号是否仍需初始化，以及校验现有登录凭证所需的版本号。
    needs_setup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    token_version: Mapped[int] = mapped_column(nullable=False, default=0)

    # 禁用账号后，密码、会话令牌、个人访问令牌和 OAuth 登录都应拒绝访问。保留原有凭据，便于管理员恢复账号。
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    __table_args__ = (
        # SQLite 和 PostgreSQL 各自需要独立的部分索引条件，两个方言的参数不能互相替代。
        # 普通唯一索引也允许多行包含 NULL 的记录，但会把未绑定外部身份的账号一并写入索引。
        # 排除未绑定账号能缩小索引，也避免将来两种数据库的建表语句产生差异。
        # 索引只随实际绑定的外部身份数量增长。
        Index(
            OAUTH_IDENTITY_INDEX_NAME,
            "oauth_provider",
            "oauth_id",
            unique=True,
            sqlite_where=text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL"),
            postgresql_where=text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL"),
        ),
    )
