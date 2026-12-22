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
    assert "9000" not in result["answer"]
    with pytest.raises(HTTPException) as failure:
        await trial(request, app, sid, Preview(metric="有效单量", start=202601, end=202601, company_code="61004"))
    assert failure.value.status_code == 403
    with pytest.raises(HTTPException) as failure:
        await trial(request, app, sid, Preview(metric="有效单量", start=202501, end=202601, mode="财年累计"))
    assert failure.value.status_code == 422
