"""复审中的跨期补价、逐笔计量、范围和计划回归。仅使用本地合成数据。"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException

from app.enterprise.router_v3 import regression_gate, rollout
from app.gateway.applications import learning_jobs
from app.gateway.dispatching import engine, learning
from app.gateway.organization import billing as b
from app.gateway.organization import model_meter
from app.gateway.routers import governance
from app.gateway.skill_studio import compute, contracts
from sinopharm.persistence.channel_webhook_inbox import ChannelWebhookInbox, consumers, inbox

hr_data = fixtures.hr_data


async def fixture(data):
    users, companies, sf = await fixtures.setup(data)
    async with sf.begin() as db:
        for t in [b.usage, consumers, inbox]:
            await db.run_sync(lambda sess, t=t: t.create(sess.connection(), checkfirst=True))
        await db.execute(b.prices.insert().values(model="demo", month="2025-01", input_rate=10, output_rate=20, cache_rate=1))
    return users["admin"], companies["61003"], sf


def run(uid, month, company=None, model="demo", count=1):
    return dict(run_id=uid, user_id=uid, company_id=company, account=uid, model_name=model, created_at=datetime(2025, month, 5, tzinfo=UTC), status="success", total_input_tokens=100 * count, total_tokens=100 * count, llm_call_count=count)


def detail(uid, model="demo", cache=0):
    return dict(id=uid, run_id=uid, model=model, input_tokens=100, output_tokens=0, cache_tokens=cache)


@pytest.mark.asyncio
async def test_individual_anomaly_and_correction_after_closing(hr_data):
    actor, company, sf = await fixture(hr_data)
    async with sf.begin() as db:
        await db.execute(b.usage.insert(), [run("odd", 2, company, count=2), run("late", 3, company), run("missing", 1, company, "new")])
        await db.execute(b.calls.insert(), [detail("odd", cache=150), dict(detail("odd"), id="extra"), detail("late"), detail("missing", "new")])
        invalid = await b.statement(db, "2025-02")
        assert invalid["pending"] == 1 and not Decimal(invalid["total"])
        await b.close_month(db, "2025-03", actor)
        await db.execute(b.calls.insert().values(**dict(detail("late"), id="newer")))
        await db.execute(b.usage.update().where(b.usage.c.run_id == "late").values(llm_call_count=2, total_input_tokens=200, total_tokens=200))
        current = await b.statement(db, "2025-03")
        assert Decimal(current["total"]) == Decimal("0.001") and Decimal(current["difference"]["delta"]) == Decimal("0.001")
        correction = b.Adjustment(kind="adjustment", month="2025-03", target="2025-04", revision=0, reference="TEST-1", delta="0.001")
        await b.adjust(db, correction, actor)
        with pytest.raises(HTTPException):
            await b.adjust(db, correction, actor)
        assert Decimal((await b.statement(db, "2025-04"))["total"]) == Decimal(".001")
        assert not Decimal((await b.statement(db, "2025-03"))["difference"]["delta"])
    repo = SimpleNamespace(session_factory=sf, _serialize_account_role_mutation=AsyncMock())
    rate = b.Tariff(month="2025-01", model="new", input_rate=10, output_rate=20, cache_rate=1)
    await governance.set_price(rate, repo)
    async with sf.begin() as db:
        assert (await b.statement(db, "2025-01"))["pending"] == 0
        price = await db.scalar(sa.select(b.prices.c.id).filter_by(model="new"))
    revision = rate.model_copy(update={"replaces": price, "reference": "REF-3", "input_rate": 11})
    await governance.set_price(revision, repo)
    with pytest.raises(HTTPException):
        await governance.set_price(revision, repo)
    with pytest.raises(HTTPException):
        await governance.set_price(rate.model_copy(update={"month": "2025-03"}), repo)


@pytest.mark.asyncio
async def test_paged_month_and_delivery_visibility(hr_data):
    actor, company, sf = await fixture(hr_data)
    ids = [f"u{i:03d}" for i in range(201)]
    async with sf.begin() as db:
        await db.execute(b.usage.insert(), [run(i, 1) for i in ids])
        await db.execute(b.calls.insert(), [detail(i) for i in ids])
        await db.execute(b.billing_reviews.insert(), [dict(month="2025-01", kind="account", subject=i, company_id=company, company_name="样例", reference="TEST", actor=actor, reviewed_at=b.now(), revision=1) for i in ids])
        third = await b.statement(db, "2025-01", page=3, review_page=3, state="assigned")
        assert third["review_count"] == third["item_count"] == 201 and third["review_queue"][0]["subject"] == "u200"
        assert (await b.statement(db, "2025-01", search="u200"))["review_count"] == 1
        assert Decimal(third["total"]) == Decimal(".201")
        await b.close_month(db, "2025-01", actor)
        assert (await b.statement(db, "2025-01", page=3))["items"] == third["items"]
        await db.execute(inbox.insert(), [dict(delivery_id=f"d{i:02d}", event="sample", payload={}, received_at=i + 1, available_at=1, isolated_at=1 if i < 50 else None) for i in range(51)])
    box = ChannelWebhookInbox(sf)
    assert (await box.overview())["items"][0]["delivery_id"] == "d50"
    assert (await box.overview(state="pending"))["matched"] == 1
    assert (await box.overview(state="isolated", search="d49"))["matched"] == 1


@pytest.mark.asyncio
async def test_standalone_meter(hr_data, monkeypatch):
    actor, _, sf = await fixture(hr_data)
    monkeypatch.setattr(model_meter.database, "require_session_factory", lambda: sf)
    fake = SimpleNamespace(model_name="demo", ainvoke=AsyncMock(return_value=SimpleNamespace(usage_metadata={"input_tokens": 7, "output_tokens": 2, "total_tokens": 9})))
    for purpose in ("字段建议", "分批学习", "技能编写"):
        with model_meter.attribution(actor, "example", purpose):
            await model_meter.invoke(fake, [])
    fake.ainvoke.return_value = SimpleNamespace(usage_metadata={})
    with model_meter.attribution(actor, "example", "字段建议"):
        await model_meter.invoke(fake, [])
    async with sf() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(b.calls)) == 3
        rows = (await db.execute(sa.select(b.usage).where(b.usage.c.meter_app == "example"))).mappings().all()
        assert len(rows) == 4 and sum(x["total_tokens"] for x in rows) == 27
        assert sum(x["status"] == "unverified" for x in rows) == 1


def test_scope_labels_gate_and_calendar():
    from dataclasses import replace

    a = engine.Agent(id="A", app="hr", name="测试", description="", skills={})
    assert learning.snapshot([], [], [a]) != learning.snapshot([], [], [replace(a, follow=False)])

    def features(*sources):
        return regression_gate.plan_features(dict(steps=[dict(step_id=f"s{i}", target="hr::A::s", source_kind="database", source_id=s) for i, s in enumerate(sources, 1)]))

    assert features("a") != features("b") and features("a") != features("a", "b")
    assert features("a", "b") == features("b", "a")
    v = dict(golden_acc=0, dag_f1=0, cases_pass_rate=1, regression_fix_rate=1, recurrence_rate=0, auth_leak_count=0, invalid_json_count=0, p95_ms=1)
    assert not regression_gate.check(v, v)["passed_gate"]
    assert not rollout.comparison_stats([dict(status="complete", invalid=False, changed=True)] * 20, SimpleNamespace(shadow_min_samples=20, shadow_min_coverage=0.95))["ready"]
    keys = ["candidate_id", "updated_at", "update_time", "pay_month"]
    assert dict(learning_jobs.cluster({"fields": {k: {} for k in keys}}, keys))["期间"] == ["pay_month"]
    _, base = compute.windows(contracts.Trial(month="2026-04", end_month="2026-06", comparison="环比"))
    assert list(base.values()) == ["2026-01", "2026-02", "2026-03"]
