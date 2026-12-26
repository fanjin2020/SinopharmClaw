"""月度结算使用合成数据验证分批读取、费用归属和人工核账。"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException

from app.gateway.organization import billing as b
from sinopharm.persistence.organization.administration import usage

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_months_span_multiple_pages(hr_data):
    users, companies, sf = await fixtures.setup(hr_data)
    async with sf.begin() as db:
        await db.run_sync(lambda s: usage.create(s.connection(), checkfirst=True))
        await db.execute(b.prices.insert().values(model="x", month="2025-01", input_rate=10, output_rate=20, cache_rate=1))
        for m, n in enumerate([399, 400, 401, 800, 801], 1):
            month = f"2025-{m:02}"
            ids = [f"{m}-{i}" for i in range(n)]
            await db.execute(
                usage.insert(),
                [
                    dict(
                        run_id=k,
                        user_id=users["admin"],
                        company_id=companies["61003"],
                        created_at=datetime(2025, m, 1, tzinfo=UTC),
                        model_name="x",
                        status="success",
                        total_input_tokens=100,
                        total_output_tokens=20,
                        total_tokens=120,
                        llm_call_count=1,
                    )
                    for k in ids
                ],
            )
            await db.execute(b.calls.insert(), [dict(id=k, model="x", run_id=k, input_tokens=100, output_tokens=20, cache_tokens=25) for k in ids])
            report = await b.statement(db, month)
            assert report["records"] == n and not report["pending"] and Decimal(report["total"]) == Decimal(1175 * n) / 1000000
            assert (await b.close_month(db, month, users["admin"])) == dict(report, closed=True)
            assert (await b.statement(db, month))["closed"]
            with pytest.raises(HTTPException):
                await b.close_month(db, month, users["admin"])


@pytest.mark.asyncio
async def test_unbound_and_interrupted_require_independent_approval(hr_data):
    users, companies, sf = await fixtures.setup(hr_data)
    month = "2025-02"
    actor = users["admin"]
    uid = users["branch"]
    async with sf.begin() as db:
        await db.run_sync(lambda s: usage.create(s.connection(), checkfirst=True))
        await db.execute(b.prices.insert().values(model="x", month=month, input_rate=10, output_rate=20, cache_rate=1))
        base = dict(user_id=uid, created_at=datetime(2025, 2, 1, tzinfo=UTC), model_name="x")
        await db.execute(usage.insert().values(**base, run_id="billed", status="success", llm_call_count=1, total_tokens=100, total_input_tokens=100))
        await db.execute(b.calls.insert().values(id="first", run_id="billed", model="x", input_tokens=100, output_tokens=0, cache_tokens=0))
        await db.execute(usage.insert().values(**base, run_id="empty", status="interrupted"))
        report = await b.statement(db, month)
        assert report["pending"] == 2 and len(report["review_queue"]) == 2
        account = b.Review(month=month, kind="account", subject=uid, company_code="61003", reference="INV-001")
        zero = b.Review(month=month, kind="zero", subject="empty", reference="LOG-002")
        with pytest.raises(HTTPException):
            await b.review(db, zero.model_copy(update={"subject": "billed"}), actor)
        await b.review(db, account, actor)
        assert (await b.statement(db, month))["pending"] == 1
        with pytest.raises(HTTPException):
            await b.review(db, account, actor)
        await b.review(db, zero, actor)
        report = await b.statement(db, month)
        assert not report["pending"] and report["certified_zero"] == 1
        assert Decimal(report["total"]) == Decimal(".001")
        assert report["items"][0]["company_id"] == await db.scalar(sa.select(b.Unit.id).where(b.Unit.kind == "company", b.Unit.code == "61003"))
        await b.review(db, account.model_copy(update={"revision": 1, "reference": "INV-002"}), actor)
        assert not await db.scalar(sa.select(usage.c.company_id).where(usage.c.run_id == "billed"))
        await db.execute(usage.update().where(usage.c.run_id == "empty").values(llm_call_count=1))
        assert (await b.statement(db, month))["pending"] == 1
        await db.execute(usage.update().where(usage.c.run_id == "empty").values(llm_call_count=0))
        await b.close_month(db, month, actor)
        with pytest.raises(HTTPException):
            await b.review(db, account.model_copy(update={"revision": 1}), actor)
