"""partial postgres predicate for idx_users_oauth_identity.

Revision ID: 0018_oauth_identity_pg_partial
Revises: 0017_personal_access_tokens
Create Date: 2026-08-29

alembic_version.version_num is VARCHAR(32); revision ids in this chain must
stay at or under that length or stamping/upgrading a database fails outright.

Numbering note: originally generated as 0017 against the then-current main
head (0016), same as 0017_personal_access_tokens (#5041). That one merged
first and kept the slot per this package's own renumber-on-rebase
convention, so this revision moved to 0018 and re-parented onto it.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_oauth_identity_pg_partial"
down_revision: str | Sequence[str] | None = "0017_personal_access_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX_NAME = "idx_users_oauth_identity"
_WHERE = sa.text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL")

# 千分之一的基线 create_index 调用此索引 sqlite_where 但
# 没有 postgresql_where因此，每个部署都通过 `alembic upgrade head`
# (唯一一条路径生产实际运行，按此包本身 AGENTS.md)
# 已经 idx_users_oauth_identity 担任国家 FULL (非
# 部分)关于邮递公司的独有索引，即使在 UserRow. 表格_args_( 缩写)
# 获得 postgresql_where - ORM 元数据只影响新鲜
# create_all 数据库，从未出现过已经编辑过的数据库。在后端的单个索引
# 中，没有正确性错误 NULL 永远不能等于 NULL,因此真实的重复已经
# 被拒绝，而且没有限制 NULL / NULL 行已经共存) -- -- 见
# UserRow..-table_args___自己的评论 -- 但索引
# 保持全表大小，而不是只覆盖与OAuth相链接的行。


def _pg_index_missing_predicate(bind) -> bool:
    """True only if the index exists on Postgres as a full (non-partial)
    index. False if it doesn't exist yet (a fresh create_all-provisioned DB
    already built the partial form from ORM metadata -- nothing to do) or
    already has a predicate (this revision already ran, or a legacy DB was
    stamped past it)."""
    row = bind.execute(sa.text(f"SELECT indpred FROM pg_index WHERE indexrelid = to_regclass('{_INDEX_NAME}')")).first()
    return row is not None and row[0] is None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # SQLite 已经从0001_基线获得 sqlite_where; 没有任何修改可以在那里进行。
    if not _pg_index_missing_predicate(bind):
        return
    op.drop_index(_INDEX_NAME, table_name="users")
    op.create_index(_INDEX_NAME, "users", ["oauth_provider", "oauth_id"], unique=True, postgresql_where=_WHERE)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    row = bind.execute(sa.text(f"SELECT indpred FROM pg_index WHERE indexrelid = to_regclass('{_INDEX_NAME}')")).first()
    if row is None or row[0] is None:
        return  # 并不存在，或者已经是移民前的完整形式 -- 没有可回想的
    op.drop_index(_INDEX_NAME, table_name="users")
    op.create_index(_INDEX_NAME, "users", ["oauth_provider", "oauth_id"], unique=True)
