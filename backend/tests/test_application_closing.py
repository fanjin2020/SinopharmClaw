"""离线回归权威关账证据、负责人复核和缓存水位。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.applications import closing
from app.gateway.applications import closing_contract as spec
from app.gateway.data_sources import database
from sinopharm.persistence.applications import app_sources, applications
from sinopharm.persistence.closing import TABLES, closing_configs
from sinopharm.persistence.governance import audit_events
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.studio import assets
from sinopharm.persistence.user.model import UserRow


@pytest_asyncio.fixture
async def context(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'closing.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "require_session_factory", lambda: sessions)
    uid, other, aid, sid = map(str, (uuid4(), uuid4(), uuid4(), uuid4()))
    source = dict(
        id=sid,
        app_id=aid,
        name="状态来源",
        kind="api",
        config={
            "url": "https://status.example.test/original",
            "method": "GET",
            "company_map": {"A": "North", "B": "South"},
        },
        revision=1,
        enabled=True,
    )
    try:
        async with engine.begin() as conn:
            for table in (UserRow.__table__, applications, app_sources, assets, joint_rules, audit_events, *TABLES):
                await conn.run_sync(table.create)
        async with sessions.begin() as db:
            await db.execute(
                UserRow.__table__.insert(),
                [
                    {"id": uid, "email": "owner@example.test", "system_role": "admin"},
                    {"id": other, "email": "other@example.test", "system_role": "admin"},
                ],
            )
            await db.execute(applications.insert().values(id=aid, name="应用"))
            await db.execute(app_sources.insert().values(**source))
        yield sessions, uid, other, source
    finally:
        await engine.dispose()


def approval(uid, **kwargs):
    return spec.Approval(
        source_revision=1,
        expected_revision=kwargs.pop("expected_revision", 0),
        reviewer=uid,
        contract=spec.Contract(
            api_path="/close/state",
            from_month=202601,
            fields=spec.Fields(company="branch", ledger="ledger", month="month", status="status", batch="batch", changed_at="event"),
            states={"C": "closed", "O": "open", "A": "arrived", "X": "corrected", "W": "withdrawn"},
            ledgers={"A": ["a1", "a2"], "B": ["b1"]},
            **kwargs,
        ),
    )


@pytest.mark.asyncio
async def test_partial_close_correction_rollback_and_timeout(context, monkeypatch):
    sessions, uid, other, source = context
    aid, sid = source["app_id"], source["id"]
    now = datetime.now(UTC)
    initial = spec.utcstamp(now - timedelta(days=3))
    corrective = spec.utcstamp(now - timedelta(days=2))
    reclosed = spec.utcstamp(now - timedelta(days=1))
    records = {
        ("A", "a1", 202601): ("closed", "original", initial),
        ("A", "a2", 202601): ("closed", "original", initial),
        ("B", "b1", 202601): ("arrived", "initial", initial),
    }
    timed_out = False
    calls = []

    async def fetch(row, config):
        calls.append((row["id"], config.api_path))
        if timed_out:
            raise TimeoutError
        return records

    monkeypatch.setattr(spec, "fetch", fetch)
    await closing.approve(aid, sid, other, approval(uid))
    await closing.probe(aid, sid)
    assert not calls

    async def probe():
        async with sessions.begin() as db:
            await db.execute(closing_configs.update().where(closing_configs.c.source_id == sid).values(started_at=initial))
        return await closing.probe(aid, sid, uid=other, expected_revision=1, source_revision=1)

    async def watermark(companies, end=202601, **kwargs):
        async with sessions() as db:
            return await closing.read_watermark(db, source, companies, 202601, end, **kwargs)

    def confirm_body(row, **kwargs):
        return spec.Confirmation(
            source_revision=1,
            config_revision=1,
            company=row["company"],
            ledger=row["ledger"],
            month=row["month"],
            expected_revision=row["revision"],
            **kwargs,
        )

    first = await probe()
    with pytest.raises(HTTPException) as wait:
        await closing.probe(aid, sid, uid=other, expected_revision=1, source_revision=1)
    assert wait.value.status_code == 429
    for row in first["items"]:
        if row["company"] == "A":
            with pytest.raises(HTTPException) as denied:
                await closing.confirm(aid, sid, other, confirm_body(row))
            assert denied.value.status_code == 403
            await closing.confirm(aid, sid, uid, confirm_body(row))
    closed = await watermark(["A"])
    assert closed["complete"] and closed["closed_through"] == 202601
    async with sessions() as db:
        original_stamp = await closing.studio_epochs(db, {sid})
        assert await closing.studio_closed(db, [source], ["A"], 202601)
        assert not await closing.studio_closed(db, [source], ["A", "B"], 202601)
    assert (await watermark(["A"], end=202602, end_exclusive=True))["epoch"] == closed["epoch"]
    assert (await watermark(["A"], end=202602))["status"] == "完整性未知"
    assert (await watermark(["A", "B"]))["status"] == "已到数"
    assert (await watermark(["A", "unknown"]))["complete"] is False

    records["A", "a1", 202601] = ("corrected", "chargeback", corrective)
    correction = await probe()
    assert correction["items"][0]["state"] == "重开"
    assert (await watermark(["A"]))["status"] == "重开"
    async with sessions() as db:
        assert not await closing.studio_closed(db, [source], ["A"], 202601)
        assert await closing.studio_epochs(db, {sid}) != original_stamp
    with pytest.raises(HTTPException) as stale:
        await closing.confirm(aid, sid, uid, confirm_body(first["items"][0]))
    assert stale.value.status_code == 409

    records["A", "a1", 202601] = ("closed", "second", reclosed)
    second = await probe()
    assert second["items"][0]["state"] == "待确认"
    await closing.confirm(aid, sid, uid, confirm_body(second["items"][0]))
    new = await watermark(["A"])
    assert new["complete"] and new["epoch"] != closed["epoch"]

    records["A", "a1", 202601] = ("open", "rollback", corrective)
    assert (await probe())["items"][0]["state"] == "重开"
    assert (await watermark(["A"]))["complete"] is False
    # 旧批次重新出现不能恢复倒退后的旧确认。
    records["A", "a1", 202601] = ("closed", "second", reclosed)
    assert (await probe())["items"][0]["state"] == "重开"

    timed_out = True
    assert (await probe())["health"] == "timeout"
    assert (await watermark(["A"]))["status"] == "完整性未知"
    async with sessions() as db:
        actions = set(await db.scalars(sa.select(audit_events.c.action)))
        assert {"审批关账状态来源", "运行关账状态探针", "关账观测代次变更", "负责人确认关账"} <= actions


@pytest.mark.asyncio
async def test_approval_withdrawal_and_revoked_owner_are_fail_closed(context, monkeypatch):
    sessions, uid, other, source = context
    aid, sid = source["app_id"], source["id"]
    changed = spec.utcstamp(datetime.now(UTC) - timedelta(days=1))

    async def fetch(row, config):
        return {("A", "a1", 202601): ("closed", "batch", changed), ("A", "a2", 202601): ("withdrawn", "batch", changed)}

    monkeypatch.setattr(spec, "fetch", fetch)
    await closing.approve(aid, sid, other, approval(uid, scheduled=True))
    await closing.probe(aid, sid)
    assert (await closing.review(aid, sid, uid))["items"][1]["state"] == "重开"
    async with sessions.begin() as db:
        await db.execute(UserRow.__table__.update().where(UserRow.id == uid).values(disabled=True))
    assert not (await closing.review(aid, sid, uid))["fresh"]
    disabled = await closing.approve(aid, sid, other, approval(uid, expected_revision=1, enabled=False))
    assert not disabled["current"] and not disabled["items"]
    with pytest.raises(HTTPException) as stale:
        await closing.approve(aid, sid, other, approval(other))
    assert stale.value.status_code == 409


def test_only_declared_status_fields_supply_closing_evidence():
    cfg = approval(str(uuid4())).contract
    fields = cfg.fields.model_dump()
    record = {
        "branch": "North",
        "ledger": "a1",
        "month": 202601,
        "status": "A",
        "batch": "arrived",
        "event": "2026-01-31T18:00:00+08:00",
        "rows": 10**6,
        "max_month": 202612,
    }
    out = spec.normalize_snapshot([record], fields, {"North": "A"}, cfg)
    assert out["A", "a1", 202601][0] == "arrived"
    with pytest.raises(ValueError, match="重复"):
        spec.normalize_snapshot([record, record], fields, {"North": "A"}, cfg)
    with pytest.raises(ValueError, match="缺少状态字段"):
        spec.normalize_snapshot([{k: v for k, v in record.items() if k != "status"}], fields, {"North": "A"}, cfg)


@pytest.mark.asyncio
async def test_sql_probe_projects_only_declared_view_columns(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'status-view.db'}")
    cfg = approval(str(uuid4())).contract.model_copy(update={"api_path": None, "view": "Closing Status"})
    source = {
        "id": "fixture",
        "kind": "database",
        "config": {
            "connection": "postgresql",
            "tables": ["Closing Status", "source_table"],
            "company_map": {"A": "North", "B": "South"},
        },
    }

    @asynccontextmanager
    async def connection(_):
        async with engine.connect() as conn:
            yield conn, None

    monkeypatch.setattr(spec.catalog, "connection", connection)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE source_table (branch TEXT, ledger TEXT, month INTEGER, status TEXT, batch TEXT, event TEXT, amount INTEGER)"))
            await conn.execute(sa.text('CREATE VIEW "Closing Status" AS SELECT * FROM source_table'))
            insert = sa.text("INSERT INTO source_table VALUES (:branch, :ledger, :month, 'C', 'batch', '2026-01-31T18:00:00+08:00', 9000)")
            await conn.execute(
                insert,
                [
                    {"branch": "North", "ledger": "a1", "month": 202601},
                    {"branch": "North", "ledger": "a3", "month": 202601},
                    {"branch": "North", "ledger": "a2", "month": 202512},
                    {"branch": "Outside", "ledger": "a1", "month": 202601},
                ],
            )
        assert await spec.fetch(source, cfg) == {("A", "a1", 202601): ("closed", "batch", "2026-01-31T10:00:00.000000+00:00")}
        with pytest.raises(ValueError, match="仅允许已批准的状态视图"):
            await spec.fetch(source, cfg.model_copy(update={"view": "source_table"}))
    finally:
        await engine.dispose()
