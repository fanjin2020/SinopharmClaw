"""验证 Webhook 收件箱在旧库升级和回滚时的结构。"""

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

from sinopharm.persistence import bootstrap
from sinopharm.persistence.base import Base
from sinopharm.persistence.channel_webhook_inbox import inbox


@pytest.mark.asyncio
async def test_webhook_inbox_migration_matches_runtime_schema(tmp_path):
    old_revision = "0080_ops_delivery"
    new_revision = "0081_channel_webhook_inbox"
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")
    config = bootstrap._get_alembic_config(engine)

    def include_inbox(obj, name, kind, reflected, compare_to):
        return name == inbox.name if kind == "table" else getattr(getattr(obj, "table", None), "name", None) == inbox.name

    def inspect_schema(connection):
        inspector = sa.inspect(connection)
        context = MigrationContext.configure(
            connection,
            opts={"include_object": include_inbox, "compare_type": True},
        )
        key = inspector.get_pk_constraint(inbox.name)
        indexes = {index["name"] for index in inspector.get_indexes(inbox.name)}
        return key["constrained_columns"], indexes, compare_metadata(context, Base.metadata)

    try:
        script = ScriptDirectory.from_config(config)
        assert len(script.get_heads()) == 1
        assert script.get_revision(new_revision).down_revision == old_revision
        await asyncio.to_thread(command.upgrade, config, old_revision)
        await asyncio.to_thread(command.upgrade, config, new_revision)
        assert script.get_revision("0082_review_delivery").down_revision == new_revision
        await asyncio.to_thread(command.upgrade, config, "0082_review_delivery")
        assert script.get_revision("0083_billing_evidence").down_revision == "0082_review_delivery"
        await asyncio.to_thread(command.upgrade, config, "head")
        async with engine.connect() as connection:
            assert await connection.run_sync(inspect_schema) == (
                ["delivery_id"],
                {"ix_channel_webhook_inbox_ready"},
                [],
            )
        async with engine.begin() as connection:
            await connection.execute(inbox.insert().values(delivery_id="pending", event="issues", payload={"action": "opened"}, available_at=0))
        with pytest.raises(RuntimeError):
            await asyncio.to_thread(command.downgrade, config, old_revision)
        async with engine.begin() as connection:
            assert await connection.scalar(sa.select(sa.func.count()).select_from(inbox)) == 1
            await connection.execute(inbox.update().values(payload=sa.null(), completed_at=1))
        await asyncio.to_thread(command.downgrade, config, old_revision)
        async with engine.connect() as connection:
            assert not await connection.run_sync(lambda sync: sa.inspect(sync).has_table(inbox.name))
    finally:
        await engine.dispose()
