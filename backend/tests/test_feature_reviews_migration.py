"""新旧库在确认交接、授权审计、外部账单三处结构一致，已有记录不得因降级丢失。"""

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from sinopharm.persistence import bootstrap
from sinopharm.persistence.access_reviews import TABLES as ACCESS_TABLES
from sinopharm.persistence.evolution import confirmations
from sinopharm.persistence.vendor_billing import TABLES as BILLING_TABLES

BEFORE = "0083_billing_evidence"
AFTER = "0084_feature_reviews"


def check_tables(connection):
    inspector = sa.inspect(connection)
    for table in (*ACCESS_TABLES, *BILLING_TABLES, confirmations):
        columns = {c["name"]: c for c in inspector.get_columns(table.name)}
        assert set(columns) == set(table.c.keys())
        for column in table.columns:
            actual = columns[column.name]
            assert actual["nullable"] == column.nullable
            assert str(actual["type"]) == str(column.type.compile(dialect=connection.dialect))
        assert {i["name"] for i in inspector.get_indexes(table.name)} == {i.name for i in table.indexes}
        assert {tuple(k["column_names"]) for k in inspector.get_unique_constraints(table.name)} == {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, sa.UniqueConstraint)}


@pytest.mark.asyncio
async def test_reviews_migrate_round_trip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reviews.db'}")
    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, BEFORE)
        async with engine.begin() as db:
            await db.execute(sa.text("INSERT INTO sc_studio_confirmations (id,created_at,app_id,source_stamp,trial_stamp,expires_at) VALUES ('old',CURRENT_TIMESTAMP,'app','source','trial',CURRENT_TIMESTAMP)"))
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        async with engine.connect() as db:
            assert await db.scalar(sa.text("SELECT version_num FROM alembic_version")) == AFTER
            await db.run_sync(check_tables)
            assert (await db.execute(sa.select(confirmations.c.payload))).one() == (None,)
        await asyncio.to_thread(command.downgrade, cfg, BEFORE)
        async with engine.connect() as db:
            assert await db.scalar(sa.text("SELECT id FROM sc_studio_confirmations")) == "old"
            assert not await db.run_sync(lambda conn: sa.inspect(conn).has_table("sc_access_requests"))
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        async with engine.begin() as db:
            await db.run_sync(check_tables)
            await db.execute(sa.text("INSERT INTO sc_audit_readers (user_id, created_at) VALUES ('reader',CURRENT_TIMESTAMP)"))
        with pytest.raises(RuntimeError, match="完整备份"):
            await asyncio.to_thread(command.downgrade, cfg, BEFORE)
        async with engine.connect() as db:
            assert await db.scalar(sa.text("SELECT user_id FROM sc_audit_readers")) == "reader"
    finally:
        await engine.dispose()
