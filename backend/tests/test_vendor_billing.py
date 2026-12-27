"""只用合成副本与独立的整数算式核对厂商差异。"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.organization import vendor_billing as vendor
from sinopharm.persistence.governance import audit_events, billing_reviews, calls, prices, results, statements
from sinopharm.persistence.organization.administration import usage
from sinopharm.persistence.vendor_billing import TABLES, bills, checks

MONTH = "2025-02"


def sample(**fields):
    # UTC 一月末的两次调用均应归入北京时间二月。
    row = dict(line_id="line-1", timestamp="2025-01-31T16:00:00Z", inputs=100, outputs=20, cache=25, amount="0.000940")
    data = dict(
        month=MONTH,
        provider="vendor",
        project="A",
        model="x",
        app_id="hr",
        timezone="UTC",
        currency="CNY",
        discount="0.8",
        cache_included=True,
        decimals=6,
        rounding="half_up",
        reference="MAP-001",
        rows=[row],
    )
    return vendor.Bill.model_validate({**data, **fields})


def test_only_redacted_fields_and_explicit_time_zone():
    for fields in [dict(prompt="private"), dict(inputs=True), dict(amount="-1"), dict(timestamp="2025-01-31T15:59:59Z"), dict(timestamp="2025-02-01T00:00:00"), dict(cache=101)]:
        with pytest.raises(ValidationError):
            sample(rows=[{**sample().rows[0].model_dump(), **fields}])
    with pytest.raises(ValidationError):
        sample(timezone="Asia/Shanghai")
    with pytest.raises(ValidationError):
        sample(rows=sample().rows * 2)
    with pytest.raises(ValidationError):
        sample(discount="1.1")


def test_independent_price_check_and_comparable_groups():
    row = sample().rows[0].model_dump()
    local = dict(call_id="c1", run_id="r1", inputs=100, outputs=20, cache=25)
    rate = dict(input_rate=Decimal(10), cache_rate=Decimal(1), output_rate=Decimal(20))
    # 整数计价后乘八折，再换算到元。
    expected = Decimal(((75 * 10 + 25 + 20 * 20) * 8) // 10) / 1_000_000
    for included in (True, False):
        bill = sample(cache_included=included, rows=[dict(row, inputs=100 if included else 75, request_id="r1")])
        (item,) = vendor.compare(bill, [local], rate)
        assert item["category"] == "matched" and item["method"] == "aggregate"
        assert Decimal(item["expected"]) == expected
    assert vendor.compare(sample(), [], rate)[0]["category"] == "vendor_only"
    assert vendor.compare(sample(rows=[]), [local], rate)[0]["category"] == "platform_only"
    assert vendor.compare(sample(), [dict(local, inputs=99)], rate)[0]["category"] == "usage"
    assert vendor.compare(sample(), [dict(local, cache=101)], rate)[0]["category"] == "unknown"
    assert vendor.compare(sample(), [local], None)[0]["category"] == "unknown"
    assert vendor.compare(sample(currency="USD"), [local], rate)[0]["category"] == "unknown"
    assert vendor.compare(sample(rows=[dict(row, amount="2")]), [local], rate)[0]["category"] == "price"
    # 同样用量、金额相抵，仅凭明确的请求号凭据才能分解为两笔差异。
    rows = [dict(row, line_id=f"line-{i}", request_id=f"req-{i}", amount=amount) for i, amount in enumerate(["0.000930", "0.000950"])]
    platform = [dict(local, call_id=f"c{i}") for i in range(2)]
    assert vendor.compare(sample(rows=rows), platform, rate)[0]["category"] == "matched"
    links = [dict(call_id=f"c{i}", request_id=f"req-{i}", reference=f"LOG-{i}") for i in range(2)]
    items = vendor.compare(sample(rows=rows, links=links), platform, rate)
    assert [i["category"] for i in items] == ["price", "price"]
    assert items[0]["method"] == "request" and items[0]["platform"][0]["call_id"] == "c0"
    unrelated = [dict(link, request_id=f"other-{i}") for i, link in enumerate(links)]
    (summary,) = vendor.compare(sample(rows=rows, links=unrelated), platform, rate)
    assert summary["method"] == "aggregate" and summary["category"] == "matched"
    with pytest.raises(HTTPException):
        vendor.compare(sample(rows=rows, links=links), platform[:1], rate)


def test_round_once_per_group():
    local = dict(call_id="c1", run_id="r1", inputs=1, outputs=0, cache=0)
    rate = dict(input_rate=Decimal(5), cache_rate=Decimal(1), output_rate=Decimal(20))
    row = dict(sample().rows[0].model_dump(), inputs=1, outputs=0, cache=0, amount="0.00001")
    args = dict(discount="1", decimals=5, rows=[row])
    assert vendor.compare(sample(**args), [local], rate)[0]["category"] == "matched"
    assert vendor.compare(sample(**args, rounding="half_even"), [local], rate)[0]["category"] == "price"
    rows = [row, dict(row, line_id="line-2", amount="0")]
    assert vendor.compare(sample(**{**args, "rows": rows}), [local, dict(local, call_id="c2")], rate)[0]["category"] == "matched"


@pytest.mark.asyncio
async def test_preview_freeze_replay_isolation_and_one_time_resolution():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            for table in (usage, results, calls, prices, statements, billing_reviews, audit_events, *TABLES):
                await conn.run_sync(table.create)
        async with async_sessionmaker(engine).begin() as db:
            for app in ["hr", "finance"]:
                await db.execute(
                    usage.insert().values(run_id=app, meter_app=app, created_at=datetime(2025, 1, 31, 16, tzinfo=UTC), status="success", model_name="x", total_input_tokens=100, total_output_tokens=20, total_tokens=120, llm_call_count=1)
                )
                await db.execute(calls.insert().values(id="call-" + app, run_id=app, model="x", input_tokens=100, output_tokens=20, cache_tokens=25))
            bill = sample()
            original = await vendor.preview(db, bill)
            assert original["items"][0]["category"] == "unknown"
            assert not await db.scalar(sa.select(bills.c.id))
            summary = dict(total="42", rates=[dict(model="x", month=MONTH, id="old", input_rate="10", output_rate="20", cache_rate="1")])
            await db.execute(statements.insert().values(month=MONTH, actor="admin", summary=summary))
            await db.execute(prices.insert().values(model="x", month=MONTH, input_rate=100, output_rate=200, cache_rate=10))
            with pytest.raises(HTTPException) as error:
                await vendor.save(db, bill, original["digest"], "admin")
            assert error.value.status_code == 409
            preview = await vendor.preview(db, bill)
            assert preview["items"][0]["category"] == "matched"
            assert preview["terms"]["rate"]["id"] == "old"
            assert (await vendor.save(db, bill, preview["digest"], "admin"))["added"] == 1
            assert (await vendor.save(db, bill, preview["digest"], "admin"))["added"] == 0
            with pytest.raises(HTTPException):
                await vendor.preview(db, sample(project="B"))
            second = sample(project="B", app_id="finance", discount="1")
            preview = await vendor.preview(db, second)
            assert preview["items"][0]["category"] == "price"
            await vendor.save(db, second, preview["digest"], "admin")
            history = await vendor.history(db, MONTH, 1)
            assert history["count"] == 2
            item = next(i for i in history["items"] if i["project"] == "B")
            assert item["vendor"][0]["line_id"] == "line-1"
            assert item["platform"][0]["call_id"] == "call-finance"
            resolution = vendor.Decision(decision="verified", reference="REV-001")
            await vendor.resolve(db, item["id"], resolution, "reviewer")
            with pytest.raises(HTTPException):
                await vendor.resolve(db, item["id"], resolution, "reviewer")
            assert await db.scalar(sa.select(checks.c.reviewer).where(checks.c.id == item["id"])) == "reviewer"
            updated = await vendor.history(db, MONTH, 1)
            reviewed = next(i for i in updated["items"] if i["id"] == item["id"])
            assert reviewed["reference"] == "MAP-001" and reviewed["resolution_reference"] == "REV-001"
            assert (await vendor.preview(db, second))["existing"]
            assert await db.scalar(sa.select(statements.c.summary)) == summary
            assert await db.scalar(sa.select(sa.func.count()).select_from(audit_events)) == 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_every_vendor_route_requires_system_admin_session():
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.gateway.auth_disabled import AUTH_SOURCE_PAT
    from app.gateway.deps import get_user_repository
    from app.gateway.routers import governance

    app = FastAPI()
    app.include_router(governance.router)
    app.dependency_overrides[get_user_repository] = lambda: None

    @app.middleware("http")
    async def inject_identity(request, call_next):
        personal = request.headers.get("test-role") == "personal"
        request.state.user = SimpleNamespace(id="tester", system_role="admin" if personal else "user")
        if personal:
            request.state.auth_source = AUTH_SOURCE_PAT
        return await call_next(request)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for role in ("regional", "personal"):
            client.headers["test-role"] = role
            assert (await client.get("/billing/vendor", params={"month": MONTH})).status_code == 403
            for path in ("preview", "import", "00000000-0000-0000-0000-000000000001/resolve"):
                assert (await client.post("/billing/vendor/" + path, json={})).status_code == 403
