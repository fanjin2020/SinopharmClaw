"""核对新旧库的财历及关账结构，并验证有数据时停止降级。"""

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from sinopharm.persistence import bootstrap
from sinopharm.persistence.applications import applications, fiscal_calendars
from sinopharm.persistence.closing import TABLES

GOVERNANCE_TABLES = (fiscal_calendars, *TABLES)


def shapes(conn):
    inspector = sa.inspect(conn)
    return {table.name: {column["name"] for column in inspector.get_columns(table.name)} for table in GOVERNANCE_TABLES if inspector.has_table(table.name)}


@pytest.mark.asyncio
async def test_application_governance_upgrade_and_rollback(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'application-governance.db').as_posix()}")
    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0077_glossary")
        async with engine.begin() as conn:
            assert await conn.run_sync(shapes) == {}
            await conn.execute(applications.insert().values(id="review-app", name="测试财务"))
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        expected = {table.name: set(table.c.keys()) for table in GOVERNANCE_TABLES}
        async with engine.begin() as conn:
            assert await conn.run_sync(shapes) == expected
            assert await conn.scalar(sa.select(applications.c.name).where(applications.c.id == "review-app")) == "测试财务"
            await conn.execute(fiscal_calendars.insert().values(app_id="review-app", calendars=[]))
        with pytest.raises(RuntimeError, match="防止降级丢失数据"):
            await asyncio.to_thread(command.downgrade, cfg, "0077_glossary")
        async with engine.begin() as conn:
            assert await conn.run_sync(shapes) == expected
            await conn.execute(fiscal_calendars.delete().where(fiscal_calendars.c.app_id == "review-app"))
        await asyncio.to_thread(command.downgrade, cfg, "0077_glossary")
        async with engine.connect() as conn:
            assert await conn.run_sync(shapes) == {}
            assert await conn.scalar(sa.select(applications.c.name).where(applications.c.id == "review-app")) == "测试财务"
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        async with engine.connect() as conn:
            assert await conn.run_sync(shapes) == expected
    finally:
        await engine.dispose()
