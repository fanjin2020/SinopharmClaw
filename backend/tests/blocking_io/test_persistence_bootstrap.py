"""Regression: ``bootstrap_schema`` offloads migration-tree parsing and
``alembic.command.stamp`` / ``alembic.command.upgrade`` via ``asyncio.to_thread``.

The alembic commands are synchronous: they open their own engine and execute
DDL. Calling them directly on the FastAPI lifespan event loop would block --
exactly the failure mode of the issue chain that motivated the hybrid
bootstrap (sync IO on the loop = silent stalls / timeouts).

Anchor strategy
---------------

We can't run a real ``init_engine(backend="sqlite", ...)`` under the strict
Blockbuster gate without tripping on ``create_async_engine``'s own
``os.path.abspath`` (which is a pre-existing concern, not the bootstrap's).
The companion ``test_persistence_engine_sqlite.py`` covers the ``init_engine``
makedirs offload by mocking ``create_async_engine`` away entirely. That same
mocking approach would defeat the point here, because the alembic stamp /
upgrade calls in ``bootstrap_schema`` need a *real* on-disk SQLite DB to
exercise.

So this test installs a spy on ``asyncio.to_thread`` and confirms that the
two alembic entry points -- ``_stamp`` and ``_upgrade`` from
``bootstrap_schema`` -- are dispatched through it, not invoked inline. If a
future refactor inlines either call, the spy records zero invocations for
that function and the assertion fails.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

import sinopharm.persistence.models  # noqa: F401
from sinopharm.persistence import bootstrap as bootstrap_mod

pytestmark = pytest.mark.asyncio


@pytest.mark.allow_blocking_io
async def test_bootstrap_offloads_alembic_stamp_and_upgrade(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stamp + upgrade must go through ``asyncio.to_thread``.

    Marked ``allow_blocking_io`` so the strict Blockbuster gate does not flag
    incidental blocking IO in test-fixture setup (engine creation paths,
    SQLite path resolution). The point of this test is the
    ``asyncio.to_thread`` wrapping invariant, which the spy below checks
    deterministically.
    """
    seen: list[str] = []

    original_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        seen.append(getattr(func, "__name__", repr(func)))
        return await original_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(bootstrap_mod.asyncio, "to_thread", spy_to_thread)

    # 用真 SQLite DB,所以阿含比
    # 克实际上运行元数据解析，盖章，并升级。
    db_path = tmp_path / "spy.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        # 空分行 - > create_all +印花头。 ``_stamp`` 必须卸载。
        await bootstrap_mod.bootstrap_schema(engine, backend="sqlite")
        assert "_get_revision_metadata" in seen, f"migration metadata parsing not offloaded; saw: {seen}"
        assert "_stamp" in seen, f"_stamp not offloaded; saw: {seen}"

        # 重跑 - > 版本分支 - > 升级头(头部为无-op). ``_upgrade`` 必须是卸载。
        seen.clear()
        await bootstrap_mod.bootstrap_schema(engine, backend="sqlite")
        assert "_get_revision_metadata" in seen, f"migration metadata parsing not offloaded; saw: {seen}"
        assert "_upgrade" in seen, f"_upgrade not offloaded; saw: {seen}"
    finally:
        await engine.dispose()
