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

    # UUID作为36-char字符串存储，用于交叉后端可移植性。
    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # "admin" QQ"user"——被保留为平庸的弦来
    # 避免 ALTER TABLE 被引入新角色后会感到疼痛。
    system_role: Mapped[str] = mapped_column(String(16), nullable=False, default="user")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    # OAuth 链接(可选). 部分独有的索引执行一个账
    # 户每对提供方， oauth_id,留下 NULL /
    # NULL 行不受限制，这样平通密码账户就可以并存。
    oauth_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    oauth_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 授权生命周期旗帜
    needs_setup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    token_version: Mapped[int] = mapped_column(nullable=False, default=0)

    # 账户生命周期 RFC #4063/出#3462相差3:
    # 每个认证面都拒绝一个操作员-残疾账户(密码登录 JWT
    # 会话决议， PAT, OAuth )——该行保留了它
    # 的凭据，这样的角色重新赋予力可以完全恢复被中止的内容。
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    __table_args__ = (
        # sqlite_where 单是 SQLAlchemy 方
        # 言特有克瓦格语—— 它不适用于postgresql 方言，
        # 所以创建的表格只针对 postgres 语
        # sqlite_where 构建一个 FULL (非部分)独特的指数，
        # 而不是部分指数。 NOT 正确性错误: 实证验证对活的
        # 邮编实例显示，完整的指数已经单独强制实施预期语
        # 义——邮编(如 SQLite )将 NULL
        # 作为绝对对 NULL 的独特指数，因此真实提供
        # 方,id的重复已经被拒绝，并且已经允许 NULL,
        # NULL 行，按照标准 SQL NULL
        # 处理，独立于 WHERE 上位。
        # postgresql_where 被添加有两个较小的，真
        # 实的原因:(1) 它与上面的评论字面上一致(
        # 一个部分索引，两个后端),(2) 部分索引只指
        # 非 NULL 行，因此保持较小，更便宜，作为
        # 平话-账行(常见案例)相接而起。
        Index(
            OAUTH_IDENTITY_INDEX_NAME,
            "oauth_provider",
            "oauth_id",
            unique=True,
            sqlite_where=text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL"),
            postgresql_where=text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL"),
        ),
    )
