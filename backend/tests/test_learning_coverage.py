"""独立数据库复核字段补学、工作簿版本与复扫并发。"""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.applications import learning_jobs as jobs
from app.gateway.applications import service
from app.gateway.applications.dictionary_exchange import export_dictionary, preview_dictionary
from sinopharm.persistence.governance import fields as role_fields
from sinopharm.persistence.organization.business import business_roles


@pytest_asyncio.fixture
async def workspace(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(engine, expire_on_commit=False)
    fields = {f"c{i:03}": dict(type="TEXT", label=f"列{i}", enabled=True, numeric=False, unique=False, aliases="") for i in range(201)}
    table = dict(label="业务", fields=fields, keys={}, composite_keys=[], mode="code", company_key="c200", enabled=True)
    draft = dict(tables={"tab": table}, relations=[], workspace={"table": "tab", "decisions": {"tab": {"c200": "manual"}}}, scanned_at=(datetime.now(UTC) - timedelta(hours=25)).isoformat())
    try:
        async with engine.begin() as db:
            for t in (service.app_sources, jobs.jobs, jobs.batches, business_roles, role_fields):
                await db.run_sync(t.create)
            await db.execute(service.app_sources.insert().values(id="s", app_id="a", name="业务库", kind="database", config={"connection": "system-hr"}, draft=draft))
        monkeypatch.setattr(service.database, "require_session_factory", lambda: sf)
        monkeypatch.setattr(jobs, "model_revision", lambda semantic: "test")
        monkeypatch.setattr(jobs.profile_policy, "model_hints", AsyncMock(return_value={"c001": "粗粒度提示"}))
        yield sf, draft
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_missing_only_with_original_context_and_overnight_rescan(workspace, monkeypatch):
    sf, draft = workspace
    workbook = export_dictionary("a", "s", 1, draft["tables"])
    columns = [f"c{i:03}" for i in range(200)]
    base = jobs.RequestBody(table="tab", columns=columns, revision=1, cores=["c200"], include_profile_hints=True)
    calls = []

    async def invoke(payload):
        calls.append(payload)
        keys = list(payload["columns"])
        return json.dumps({"fields": {key: "建议" for key in (keys[:1] if len(calls) == 1 else keys)}})

    async def run(**changes):
        return await jobs.run("a", "s", "admin", base.model_copy(update=changes))

    monkeypatch.setattr(jobs.learning, "_invoke", invoke)
    initial = await run()
    job = initial["job"]
    assert len(initial["batches"]) == 9
    for i in range(3):
        await run(job=job, position=i, consent=True)
    fresh = deepcopy(draft)
    fresh["scanned_at"] = datetime.now(UTC).isoformat()
    monkeypatch.setattr(service.catalog, "discover", AsyncMock(return_value=fresh))
    await service.learn("a", "s", automatic=True)
    async with sf() as db:
        current = await service.source_row(db, "a", "s")
    assert current["revision"] == 1 and current["draft"]["scanned_at"] == fresh["scanned_at"]
    assert current["draft"]["_write_version"] == 1
    async with sf.begin() as db:
        with pytest.raises(HTTPException) as stale:
            await service._update(db, "a", "s", 1, scan_write=0, verification_only=True, draft=draft)
        assert stale.value.status_code == 409
        assert (await service.source_row(db, "a", "s"))["draft"]["scanned_at"] == fresh["scanned_at"]
    assert preview_dictionary(workbook, "a", "s", current["revision"], current["draft"]["tables"]) == []
    assert (await run())["job"] == job
    for i in range(9):
        await run(job=job, position=i, consent=True)
    assert len(calls) == 9
    restored = await run()
    async with sf() as db:
        summary = (await jobs.latest(db, current, "admin"))["tab"]
        assert not await jobs.latest(db, current, "other")
    assert summary["completed"] == 9 and summary["suggested"] == 177 and summary["missing"] == 23 and summary["failed"] == 0
    assert sum(len(b["result"]["fields"]) for b in restored["batches"]) == 177
    first = restored["batches"][0]
    fill = dict(job=job, position=0, fill_columns=columns[1:24], fill_token=first["fill_token"], resume_snapshot=True)
    with pytest.raises(HTTPException):
        await run(**fill)
    with pytest.raises(HTTPException):
        await run(**{**fill, "fill_columns": ["c000"]}, consent=True)
    jobs.profile_policy.model_hints.return_value = {"c001": "已刷新"}
    merged = await run(**fill, consent=True)
    assert set(merged["fields"]) == set(columns[:24])
    assert list(calls[-1]["columns"]) == columns[1:24] and calls[-1]["context"] == calls[0]["context"]
    with pytest.raises(HTTPException):
        await run(**fill, consent=True)
    assert len(calls) == 10
    async with sf() as db:
        current = await service.source_row(db, "a", "s")
        assert current["published"] is None
        assert current["draft"]["tables"]["tab"]["fields"]["c200"]["label"] == "列200"
        assert (await jobs.latest(db, current, "admin"))["tab"]["suggested"] == 200


@pytest.mark.asyncio
async def test_scan_rename_and_concurrent_edit_remain_conflicts(workspace, monkeypatch):
    sf, draft = workspace
    workbook = export_dictionary("a", "s", 1, draft["tables"])
    changed = deepcopy(draft)
    fields = changed["tables"]["tab"]["fields"]
    fields["replacement"] = fields.pop("c002")
    changed["scanned_at"] = datetime.now(UTC).isoformat()
    # 改名触发授权复核，使用真实的角色与字段授权联表路径。
    async with sf.begin() as db:
        await db.execute(business_roles.insert().values(id="role", name="复扫测试岗"))
        await db.execute(role_fields.insert().values(role_id="role", source_id="s", table_key="tab", permissions={"c002": ["aggregate"]}))
    monkeypatch.setattr(service.catalog, "discover", AsyncMock(return_value=changed))
    await service.learn("a", "s", automatic=True)
    async with sf.begin() as db:
        row = await service.source_row(db, "a", "s")
        assert row["revision"] == 2
        assert row["draft"]["remap"]["tables"]["tab"]["role_review"] == {"c002": [{"role": "复扫测试岗", "purposes": ["aggregate"]}]}
        with pytest.raises(ValueError, match="tab.c002"):
            preview_dictionary(workbook, "a", "s", 2, row["draft"]["tables"])
        saved = deepcopy(row["draft"])
        saved["tables"]["tab"]["fields"]["c001"]["label"] = "人工核实"
        await service._update(db, "a", "s", 2, draft=saved)
    async with sf.begin() as db:
        with pytest.raises(HTTPException) as exc:
            await service._update(db, "a", "s", 2, draft=changed)
        assert exc.value.status_code == 409
        assert (await service.source_row(db, "a", "s"))["draft"]["tables"]["tab"]["fields"]["c001"]["label"] == "人工核实"
    with pytest.raises(HTTPException) as conflict:
        await service.save_draft("a", "s", service.Knowledge(revision=2, tables=changed["tables"], relations=[]))
    assert "tab.c001" in conflict.value.detail and conflict.value.status_code == 409


@pytest.mark.asyncio
async def test_failed_fill_preserves_returned_fields_and_requires_fresh_consent(workspace, monkeypatch):
    sf, _ = workspace
    invoke = AsyncMock(side_effect=[json.dumps({"fields": {"c000": "第一项"}}), TimeoutError(), json.dumps({"fields": {"c001": "第二项"}})])
    monkeypatch.setattr(jobs.learning, "_invoke", invoke)
    base = jobs.RequestBody(table="tab", columns=["c000", "c001"], revision=1)

    async def run(**changes):
        return await jobs.run("a", "s", "admin", base.model_copy(update=changes))

    page = dict(job=(await run())["job"], position=0, consent=True)
    first = await run(**page)
    fill = dict(**page, fill_columns=["c001"], fill_token=first["fill_token"])
    with pytest.raises(ValueError):
        await run(**fill)
    async with sf() as db:
        row = await service.source_row(db, "a", "s")
        summary = (await jobs.latest(db, row, "admin"))["tab"]
        assert summary["failed"] == 1 and summary["suggested"] == 1 and not summary["missing"]
    partial = (await run())["batches"][0]
    assert partial["result"]["fields"] == first["fields"]
    assert partial["fill_token"] != first["fill_token"]
    fill["fill_token"] = partial["fill_token"]
    with pytest.raises(HTTPException):
        await run(**fill)
    assert invoke.await_count == 2
    recovered = await run(**fill, retry=True)
    assert set(recovered["fields"]) == {"c000", "c001"}
    assert list(invoke.await_args.args[0]["columns"]) == ["c001"]
