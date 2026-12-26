import asyncio
from collections import Counter

import pytest
import sqlalchemy as sa
from alembic import command
from deerflow.persistence import bootstrap
from deerflow.persistence.ops_jobs import jobs
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.applications import ops_jobs, structure_remap
from app.gateway.routers import admin_ops


@pytest.mark.asyncio
async def test_ops_jobs_migration_round_trip(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")
    try:
        cfg = bootstrap._get_alembic_config(engine)

        async def check(revision, present):
            async with engine.connect() as conn:
                assert await conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
                assert await conn.run_sync(lambda sync: sa.inspect(sync).has_table(jobs.name)) is present

        await asyncio.to_thread(bootstrap._upgrade, cfg, "0078_application_governance")
        await check("0078_application_governance", False)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0079_ops_jobs")
        await check("0079_ops_jobs", True)
        await asyncio.to_thread(command.downgrade, cfg, "0078_application_governance")
        await check("0078_application_governance", False)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0079_ops_jobs")
        await check("0079_ops_jobs", True)
        monkeypatch.setattr(ops_jobs.database, "require_session_factory", lambda: async_sessionmaker(engine))
        job, created = await ops_jobs.submit()
        assert created
        with pytest.raises(RuntimeError, match="防止降级丢失数据"):
            await asyncio.to_thread(command.downgrade, cfg, "0078_application_governance")
        await check("0079_ops_jobs", True)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.select(jobs.c.job_id)) == job["job_id"]
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        await check("0083_billing_evidence", True)
        assert await ops_jobs.recent(job["job_id"]) == [job]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_healthy", [False, True])
async def test_ops_health_keeps_partial_results_if_jobs_unavailable(monkeypatch, probe_healthy):
    calls = []

    async def probe():
        return {"backend": "sqlite", "healthy": probe_healthy}

    async def unavailable():
        calls.append(True)
        raise RuntimeError("job store unavailable")

    async def empty():
        return {}

    monkeypatch.setattr(admin_ops, "_check_database_health", probe)
    monkeypatch.setattr(admin_ops, "_check_redis_health", empty)
    monkeypatch.setattr(admin_ops, "_load_alert_config", empty)
    monkeypatch.setattr(admin_ops, "_read_backup_status", dict)
    monkeypatch.setattr(structure_remap, "list_drift_alerts", empty)
    monkeypatch.setattr(ops_jobs, "recent", unavailable)
    health = await admin_ops.ops_health()
    assert health["database"]["healthy"] is probe_healthy
    assert health["async_jobs"] == []
    assert health["async_jobs_status"] == "unavailable"
    assert bool(calls) is probe_healthy


@pytest.mark.asyncio
async def test_single_submission_atomic_claim_and_restart_recovery(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ops.db'}")
    try:
        async with engine.begin() as db:
            from deerflow.persistence.ops_delivery import outbox

            await db.run_sync(jobs.create)
            await db.run_sync(outbox.create)
        sf = async_sessionmaker(engine)
        monkeypatch.setattr(ops_jobs.database, "require_session_factory", lambda: sf)
        clock = [100.0]
        monkeypatch.setattr(ops_jobs, "time", lambda: clock[0])
        initial = await asyncio.gather(*[ops_jobs.submit() for _ in range(5)])
        assert sum(created for _, created in initial) == 1
        job_id = initial[0][0]["job_id"]
        assert {job["job_id"] for job, _ in initial} == {job_id}
        owners = ["worker-a", "worker-b"]
        claims = await asyncio.gather(*(ops_jobs.claim(owner) for owner in owners))
        assert claims.count(job_id) == 1
        old = owners[claims.index(job_id)]
        clock[0] += ops_jobs.LEASE + 1
        assert await ops_jobs.claim("fresh") == job_id
        assert not await ops_jobs.update_owned(job_id, old, status="completed")
        notifications = []

        async def scan():
            return dict(scanned=2, clean=1, drifted=1, errors=0, items=[])

        async def notify(output):
            notifications.append(output)

        await ops_jobs._execute(job_id, "fresh", scan, notify)
        assert len(notifications) == 1
        [saved] = await ops_jobs.recent(job_id)
        assert saved["status"] == "completed" and saved["attempt"] == 2
        assert saved["result"]["scanned"] == 2
        assert (await ops_jobs.submit())[0]["job_id"] != job_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_paged_scan_reuses_references_and_limits_per_host(monkeypatch):
    from app.gateway.applications.contracts import EXTERNAL_DATABASES

    kind = next(iter(EXTERNAL_DATABASES))
    sample = [dict(app_id="app", id=str(i), name=str(i), config={"connection": kind, "host": host}) for i, host in enumerate(["one", "one", "two", "bad host", "three"])]
    pages = iter([sample[:4], sample[4:], []])
    checked_sql = []

    class Result:
        def mappings(self):
            return self

        def all(self):
            return next(pages)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, statement):
            assert isinstance(statement, sa.Select)
            checked_sql.append(str(statement))
            return Result()

    monkeypatch.setattr(structure_remap.database, "require_session_factory", lambda: Session)
    refs = []
    active = Counter()
    peak = 0

    async def references(db, aid):
        refs.append(aid)
        return {"0": ["sample"]}, []

    async def inspect(aid, sid, *, references):
        nonlocal peak
        assert references[0] == {"0": ["sample"]}
        host = sample[int(sid)]["config"]["host"]
        active[host] += 1
        assert active[host] == 1
        peak = max(peak, sum(active.values()))
        await asyncio.sleep(0)
        active[host] -= 1
        return {"status": "clean"}

    monkeypatch.setattr(structure_remap, "_load_studio_references", references)
    monkeypatch.setattr(structure_remap, "drift_check", inspect)
    result = await structure_remap._scan_sources()
    assert result["scanned"] == 5 and result["clean"] == 4 and result["errors"] == 1
    assert peak == 2 and refs == ["app", "app"]
    assert len(checked_sql) == 3 and all(" LIMIT " in s or "\n LIMIT" in s for s in checked_sql)


@pytest.mark.asyncio
async def test_paged_scan_executes_keyset_and_filters_on_sqlite(tmp_path, monkeypatch):
    from deerflow.persistence.applications import app_sources, applications

    from app.gateway.applications.contracts import EXTERNAL_DATABASES

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sources.db'}")
    try:
        config = {"connection": next(iter(EXTERNAL_DATABASES)), "host": "external"}
        async with engine.begin() as conn:
            await conn.run_sync(applications.create)
            await conn.run_sync(app_sources.create)
            for aid in ("a", "b"):
                await conn.execute(applications.insert().values(id=aid, name=aid))
            for sid, aid, enabled, kind, published, cfg in [
                ("1", "b", True, "database", {}, config),
                ("2", "a", True, "database", {}, config),
                ("3", "a", False, "database", {}, config),
                ("4", "a", True, "other", {}, config),
                ("5", "b", True, "database", sa.null(), config),
                ("6", "a", True, "database", {}, {**config, "builtin_hr": True}),
                ("7", "b", True, "database", {}, config),
            ]:
                await conn.execute(app_sources.insert().values(id=sid, app_id=aid, name=sid, enabled=enabled, kind=kind, published=published, config=cfg))
        monkeypatch.setattr(structure_remap.database, "require_session_factory", lambda: async_sessionmaker(engine))
        monkeypatch.setattr(structure_remap, "DRIFT_PAGE_SIZE", 1)

        async def references(db, aid):
            return {}, []

        async def inspect(aid, sid, *, references):
            if sid == "1":
                await asyncio.Event().wait()
            return {"status": "clean"}

        monkeypatch.setattr(structure_remap, "_load_studio_references", references)
        monkeypatch.setattr(structure_remap, "drift_check", inspect)
        monkeypatch.setattr(structure_remap, "DRIFT_SOURCE_TIMEOUT", 0.05)
        result = await structure_remap._scan_sources()
        assert [(i["app_id"], i["source_id"], i["status"]) for i in result["items"]] == [
            ("a", "2", "clean"),
            ("b", "1", "error"),
            ("b", "7", "clean"),
        ]
        assert (result["scanned"], result["clean"], result["errors"]) == (3, 2, 1)
    finally:
        await engine.dispose()
