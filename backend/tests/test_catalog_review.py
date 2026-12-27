"""联合指标依赖、日检告警与人工重试的离线回归。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
import test_intelligence_suite as fixtures
from fastapi import HTTPException

from app.gateway.applications import catalog, catalog_review, federation, ops_delivery, runtime, service
from app.gateway.applications.contracts import Knowledge
from app.gateway.routers import admin_ops
from sinopharm.persistence.applications import app_sources, app_users
from sinopharm.persistence.ops_delivery import outbox

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_joint_dependency_publish_and_revoke(hr_data, monkeypatch):
    uid, home, aid, sid, sf, rule, records = await fixtures.prepare(hr_data, monkeypatch)
    records[0]["orders"] = 5
    saved = await federation.save(home, rule)
    await federation.publish(home, saved["id"], saved["revision"])

    async def ask():
        return await runtime.dispatch(uid, home, "202601按公司统计每单营业额", "data")

    # 基准来自可见公司 80 元、5 单，另一个公司的 9000 单不能计入。
    assert "16元" in (await ask())["answer"]
    async with sf() as db:
        original = await service.source_row(db, aid, sid)
    legacy = {"rule": rule.model_dump(), "snapshots": {sid: federation.signature(original["published"])}}
    assert federation.source_matches(legacy, original)
    draft = original["draft"]
    extra = dict(name="差旅费", table="rows", field="orders", time_key="period", unit="元")
    await service.publish(aid, sid, Knowledge(revision=original["revision"], tables=draft["tables"], relations=draft["relations"], metrics=[*draft["metrics"], extra]))
    async with sf() as db:
        revised = await service.source_row(db, aid, sid)
    assert not federation.source_matches(legacy, revised)
    assert not (await federation.listing(home))["rules"][0]["stale"]
    assert "16元" in (await ask())["answer"]
    async with sf.begin() as db:
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(config={**revised["config"], "company_map": {"61003": "A2"}}))
    assert (await federation.listing(home))["rules"][0]["stale"]
    assert "暂停" in (await ask())["answer"]
    async with sf.begin() as db:
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(config=revised["config"]))
        await db.execute(app_users.delete().where(app_users.c.app_id == aid, app_users.c.user_id == uid))
    assert "deny" in await ask()


def test_dependency_stamp_covers_formula_scope_disclosure_and_multiple_inputs():
    fields = {name: {"enabled": True} for name in ("org", "orders", "amount", "unused")}
    table = dict(enabled=True, company_key="org", fields=fields)
    metrics = [dict(name="单量", table="rows", field="orders"), dict(name="收入", table="rows", field="amount"), dict(name="折算单量", formula="[单量]*2")]
    row = dict(id="s", app_id="a", kind="api", enabled=True, config={}, published=dict(tables={"rows": table}, relations=[], metrics=metrics))
    names = ["折算单量", "收入"]
    stamp = federation.dependency_stamp(row, names)
    fields["unused"]["sensitive"] = True
    assert federation.dependency_stamp(row, names[::-1]) == stamp
    for field in ("org", "orders", "amount"):
        altered = deepcopy(row)
        altered["published"]["tables"]["rows"]["fields"][field]["minimum"] = 5
        assert federation.dependency_stamp(altered, names) != stamp
    metrics[0]["unit"] = "单"
    assert federation.dependency_stamp(row, names) != stamp


@pytest.mark.asyncio
async def test_review_alert_once_expiry_and_recovery(hr_data, monkeypatch):
    _, _, aid, sid, sf, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    async with sf() as db:
        row = await service.source_row(db, aid, sid)
    start = datetime.fromisoformat(row["published"]["scanned_at"])
    clock = start + timedelta(hours=24)
    monkeypatch.setattr(catalog_review, "now", lambda: clock)
    monkeypatch.setenv("SC_CATALOG_ALERT_FAILURES", "2")

    async def card():
        return next(s["review"] for app in await service.listing() for s in app["sources"] if s["id"] == sid)

    with monkeypatch.context() as ctx:
        failed = AsyncMock(side_effect=TimeoutError("secret.example SELECT 9000"))
        ctx.setattr(service, "learn", failed)
        await service.refresh_catalogs()
        await service.refresh_catalogs()
        assert (await card())["failures"] == 1
        async with sf() as db:
            assert not await db.scalar(sa.select(outbox.c.job_id))
        clock += timedelta(hours=24)
        await service.refresh_catalogs()
        info = await card()
        assert info["failures"] == 2 and info["remaining_seconds"] == 86400 and info["category"] == "超时"
        clock += timedelta(hours=25)
        await service.refresh_catalogs()
        assert (await card())["remaining_seconds"] == 0
    expired = {**row["published"], "scanned_at": (datetime.now(UTC) - timedelta(hours=73)).isoformat()}
    assert not catalog.fresh_enough({**row, "published": expired})
    async with sf() as db:
        payload = (await db.execute(sa.select(outbox.c.payload))).scalar_one()
        assert set(payload) == {"review"}
        assert set(payload["review"]) == {"reference", "category", "failures", "remaining_seconds"}
        assert "secret" not in str(payload) and "SELECT" not in str(payload) and "订单接口" not in str(payload)
    send = AsyncMock(return_value={"sent": True})
    monkeypatch.setattr(admin_ops, "send_ops_alert", send)
    await ops_delivery.deliver_one(admin_ops.notify_drift)
    await ops_delivery.deliver_one(admin_ops.notify_drift)
    assert send.await_count == 1 and "超时" in str(send.await_args)
    clock = datetime.now(UTC)
    await service.review_source(aid, sid, revision=row["revision"])
    info = await card()
    assert info["failures"] == 0 and not info["alerting"] and info["recovered_at"] == clock.isoformat()


@pytest.mark.asyncio
async def test_review_lease_conflict_and_unsent_recovery(hr_data, monkeypatch):
    _, _, aid, sid, sf, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    async with sf() as db:
        row = await service.source_row(db, aid, sid)
    monkeypatch.setenv("SC_CATALOG_ALERT_FAILURES", "1")
    lease = await catalog_review.claim(row, automatic=False)
    with pytest.raises(HTTPException) as conflict:
        await catalog_review.claim(row, automatic=False)
    assert conflict.value.status_code == 409
    await catalog_review.complete(row, lease, failure=HTTPException(409))
    async with sf() as db:
        assert not await db.scalar(sa.select(outbox.c.job_id))
    with monkeypatch.context() as ctx:
        ctx.setattr(service, "learn", AsyncMock(side_effect=ConnectionError("secret.example SELECT 9000")))
        with pytest.raises(HTTPException) as error:
            await service.review_source(aid, sid, revision=row["revision"])
        assert "连接异常" in error.value.detail and "secret" not in error.value.detail
    await service.review_source(aid, sid, revision=row["revision"])
    notify = AsyncMock()
    await ops_delivery.deliver_one(notify)
    notify.assert_not_awaited()
    async with sf() as db:
        assert await db.scalar(sa.select(outbox.c.status)) == "resolved"
