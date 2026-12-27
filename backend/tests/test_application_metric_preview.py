"""受控真数试算仅查询本人的发布指标。"""

from types import SimpleNamespace

import pytest
import test_intelligence_suite as fixtures
from fastapi import HTTPException

from app.gateway.routers.application_metric_preview import Preview, options, trial

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_preview_comparison_and_authorized_range(hr_data, monkeypatch):
    uid, _, app, sid, _, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid)))
    choices = await options(request, app, sid)
    assert [item["name"] for item in choices["metrics"]] == ["有效单量"]
    assert {item["code"] for item in choices["companies"]} == {"61003"}
    result = await trial(request, app, sid, Preview(metric="有效单量", start=202601, end=202601, mode="同比"))
    assert "4单" in result["answer"]
    assert "100%" in result["answer"]
    fixtures.assert_orders_hidden(result["answer"])
    with pytest.raises(HTTPException) as failure:
        await trial(request, app, sid, Preview(metric="有效单量", start=202601, end=202601, company_code="61004"))
    assert failure.value.status_code == 403
    with pytest.raises(HTTPException) as failure:
        await trial(request, app, sid, Preview(metric="有效单量", start=202501, end=202601, mode="财年累计"))
    assert failure.value.status_code == 422


@pytest.mark.asyncio
async def test_rolling_preview_uses_application_calendar_and_approved_watermark(hr_data, monkeypatch):
    from app.gateway.applications import closing, service
    from app.gateway.applications.contracts import Application

    uid, _, app, sid, _, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid)))
    await service.save_app(
        Application(
            name="营销平台",
            revision=1,
            user_ids=[uid],
            fiscal_calendars=[{"start_month": 4, "effective_month": 202404}],
        ),
        app,
    )
    calls = []

    async def approved(db, row, codes, start, end):
        calls.append((codes, start, end))
        return {"status": "已关账", "complete": True, "epoch": "approved-v1", "closed_through": end}

    monkeypatch.setattr(closing, "read_watermark", approved)
    result = await trial(request, app, sid, Preview(metric="有效单量", end=202601, mode="LTM", closed_only=True, monthly=True))
    assert "202502—202601" in result["answer"] and "已关账" in result["answer"] and "财年起始月 4" in result["answer"]
    assert "4单" in result["answer"]
    fixtures.assert_orders_hidden(result["answer"])
    assert calls == [(["61003"], 202502, 202601)] * 2
