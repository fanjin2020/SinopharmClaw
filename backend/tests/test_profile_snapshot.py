import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.applications import learning_jobs as lj
from app.gateway.applications import profile_policy as pp
from sinopharm.persistence.evolution import profiles


@pytest.mark.asyncio
async def test_refresh_profile_snapshot():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as db:
        for tbl in [lj.jobs, lj.batches, profiles]:
            await db.run_sync(tbl.create)
    table = dict(label="表", fields={"period": {"type": "TEXT", "label": "期间"}})
    source = dict(app_id="app", id="src", config={}, kind="database", enabled=True, revision=7, draft={"tables": {"tab": table}})
    base = lj.RequestBody(table="tab", columns=["period"], revision=7, include_profile_hints=True)
    reply = AsyncMock(return_value=json.dumps(dict(fields={"period": {"label": "原始字段", "description": "测试含义"}})))

    async def run(body):
        return await lj.run("app", "src", "auditor", body)

    with (
        patch.object(lj.database, "require_session_factory", return_value=sf),
        patch.object(lj, "source_row", AsyncMock(return_value=source)),
        patch.object(lj, "model_revision", return_value="demo"),
        patch.object(lj.learning, "_invoke", reply),
    ):
        planned = await run(base)
        batch = base.model_copy(update=dict(job=planned["job"], position=0, consent=True))
        first = await run(batch)
        async with sf.begin() as db:
            await db.execute(
                profiles.insert().values(
                    app_id="app",
                    source_id="src",
                    generation=pp.generation_for(source),
                    table_name="tab",
                    column_name="period",
                    schema_stamp=pp.schema_stamp(table["fields"]),
                    algorithm=pp.VERSION,
                    method="full",
                    sample_size=500,
                    summary=dict(source_revision=7, signature={"features": [0, 0.5, 0, 0, 0, 1, 0, 0]}),
                    expires_at=datetime.now(UTC) + timedelta(days=30),
                )
            )
            current = await pp.model_hints(db, source, "tab", table, ["period"])
        refreshed = await run(base)
        assert current and refreshed["job"] != planned["job"]
        assert refreshed["plan"]["previous_job"] == planned["job"]
        assert refreshed["batches"][0]["status"] == "ready"
        assert (await run(base))["job"] == refreshed["job"]
        with pytest.raises(HTTPException):
            await run(batch)
        assert await run(batch.model_copy(update=dict(resume_snapshot=True))) == first
        assert reply.await_count == 1
        new = batch.model_copy(update=dict(job=refreshed["job"]))
        await run(new)
        assert reply.await_args.args[0]["context"]["profile_hints"] == current
        await run(new)
        assert reply.await_count == 2
        async with sf.begin() as db:
            await db.execute(profiles.update().values(expires_at=datetime.now(UTC) - timedelta(days=1)))
        assert (await run(base))["job"] == planned["job"]
        assert reply.await_count == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_snapshot_uses_unchanged_group_only(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as db:
            for t in (lj.jobs, lj.batches):
                await db.run_sync(t.create)
        fields = {k: dict(type="TEXT", label=k) for k in ("amount", "period")}
        table = dict(label="核对", fields=fields)
        source = dict(app_id="app", id="src", kind="database", enabled=True, revision=7, draft={"tables": {"tab": table}})
        base = lj.RequestBody(table="tab", columns=list(fields), revision=7, include_profile_hints=True)
        hints = AsyncMock(return_value={})

        async def reply(payload):
            key = next(iter(payload["columns"]))
            return json.dumps(dict(fields={key: dict(label="测试列", description="测试含义")}))

        model = AsyncMock(side_effect=reply)
        monkeypatch.setattr(lj.database, "require_session_factory", lambda: sf)
        monkeypatch.setattr(lj, "source_row", AsyncMock(return_value=source))
        monkeypatch.setattr(lj, "model_revision", lambda semantic: "demo")
        monkeypatch.setattr(lj.learning, "_invoke", model)
        monkeypatch.setattr(pp, "model_hints", hints)

        async def run(**kw):
            return await lj.run("app", "src", "auditor", base.model_copy(update=kw))

        old = await run()
        assert len(old["batches"]) == 2
        for i in range(2):
            await run(job=old["job"], position=i, consent=True)
        hints.return_value = {"period": "多数值符合年月格式"}
        latest = await run()
        assert "profile_snapshot" not in latest["plan"]
        assert {r["columns"][0]: r["status"] for r in latest["batches"]} == {"amount": "done", "period": "ready"}
        i = next(r["position"] for r in latest["batches"] if r["columns"] == ["period"])
        with pytest.raises(HTTPException):
            await run(job=latest["job"], position=i)
        assert model.await_count == 2
        await run(job=latest["job"], position=i, consent=True)
        assert model.await_count == 3
        assert all(r["status"] == "done" for r in (await run())["batches"])
    finally:
        await engine.dispose()
