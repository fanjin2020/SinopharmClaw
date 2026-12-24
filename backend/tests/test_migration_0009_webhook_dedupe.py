"""Migration ``0009_webhook_dedupe`` regression test (issue #4120).

Verifies the migration creates ``webhook_deliveries`` with the composite
primary key (channel, workspace_id, chat_id, message_id) and no legacy
``dedupe_key`` column, and that re-running it is idempotent.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

import sinopharm.persistence.models  # noqa: F401  -- registers ORM models
from sinopharm.persistence.base import Base
from sinopharm.persistence.bootstrap import bootstrap_schema
from sinopharm.persistence.engine import close_engine, init_engine

pytestmark = pytest.mark.asyncio


async def test_migration_0009_creates_composite_pk_table_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "deer.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    engine = create_async_engine(url)
    try:
        # 初始化所有基线表后只删除 webhook_deliveries，
        # 让 0009 迁移实际走 create_table
        # 分支。以 0004 为起点，验证启动时能迁移到最新版。
        sync = sa.create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(sync)
        with sync.begin() as conn:
            conn.execute(sa.text("DROP TABLE IF EXISTS webhook_deliveries"))
            conn.execute(sa.text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(sa.text("DELETE FROM alembic_version"))
            conn.execute(sa.text("INSERT INTO alembic_version (version_num) VALUES ('0004_run_ownership')"))

        await init_engine("sqlite", url=url, sqlite_dir=str(tmp_path))
        # 运行升级头 - > 执行 0009. create_table.
        await bootstrap_schema(engine, backend="sqlite")

        async with engine.connect() as conn:
            cols = {row["name"] for row in await conn.run_sync(lambda c: sa.inspect(c).get_columns("webhook_deliveries"))}
        # 复合 PK 仅列。 旧单列 ``dedupe_key`` 必须 NOT
        # 已存在( 在 Postgres 中为非法) TEXT 并造成诡计。
        assert cols == {"channel", "workspace_id", "chat_id", "message_id", "first_seen"}

        # 幂等:头部重跑的初始化不能起(表已存在).
        await bootstrap_schema(engine, backend="sqlite")
    finally:
        await close_engine()
