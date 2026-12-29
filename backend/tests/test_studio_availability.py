"""在相同公司、同一技能上核验聊天、预览与订阅的已关账期间。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
import test_skill_studio as studio
from fastapi import FastAPI, HTTPException, Request

from app.gateway.applications import analysis, closing
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.routers import skill_studio
from app.gateway.skill_studio import assets, availability, release, slots, workflow
from app.gateway.skill_studio.contracts import Trial
from sinopharm.persistence.studio import permissions

hr_data = studio.hr_data


def source_plan(name, sources, limit=None, scope=("A",)):
    return SimpleNamespace(info={"name": name, "closed_through": limit}, sources=[{"id": sid} for sid in sources], scope=dict(enumerate(scope)))


def closing_data(monkeypatch, months, *, stale=(), pending=()):
    epochs = {key: (1, 2, key not in stale) for key in months}
    confirmed = AsyncMock(side_effect=lambda _db, sid, _codes: months[sid])

    async def watermark(_db, row, codes, start, end):
        assert start == end
        if start in months[row["id"]]:
            return {"complete": True, "status": "已关账"}
        return {"complete": False, "status": "待确认" if start in pending else "完整性未知"}

    monkeypatch.setattr(closing, "studio_epochs", AsyncMock(return_value=epochs))
    monkeypatch.setattr(closing, "studio_confirmed_months", confirmed)
    monkeypatch.setattr(closing, "read_watermark", AsyncMock(side_effect=watermark))
    return confirmed


@pytest.mark.asyncio
async def test_periods_combine_scope_static_caps_dynamic_gaps_and_complete_baselines(monkeypatch):
    people = source_plan("人数", ["hr"], "2026-11")
    costs = source_plan("成本", ["pay", "hr"], "2026-12", scope=("B", "A"))
    confirmed = closing_data(monkeypatch, {"pay": {202612, 202611, 202610, 202510, 202609, 202608, 202607, 202606}})
    # 十二月超出人数截止月，十一月同比缺去年基期。区间环比需相邻的等长区间。
    assert await availability.asset_closures(None, [people, costs]) == ["2026-11"]
    assert await availability.asset_closures(None, [people, costs], comparison="同比") == ["2026-10"]
    assert await availability.asset_closures(None, [people, costs], comparison="环比", length=3) == ["2026-11"]
    confirmed.assert_any_await(None, "pay", frozenset({"A", "B"}))
    closing_data(monkeypatch, {"pay": {202611, 202610, 202609, 202608, 202607, 202605}})
    assert not await availability.asset_closures(None, [people, costs], comparison="环比", length=3)
    # 未配置的联合来源也需要资产静态截止月作为证据。
    costs.info["closed_through"] = None
    assert not await availability.asset_closures(None, [people, costs])


@pytest.mark.asyncio
async def test_same_source_is_checked_per_scope_ytd_has_no_gaps_and_reopening_cancels_suggestion(monkeypatch):
    plans = [source_plan("人数", ["hr"]), source_plan("成本", ["hr"], scope=("B",)), source_plan("工时", ["hr"])]
    first = {202601, 202602, 202604, 202605}
    second = {202601, 202602, 202604}
    confirmed = closing_data(monkeypatch, {"hr": first})
    confirmed.side_effect = lambda _db, _sid, codes: first if codes == {"A"} else second
    assert await availability.asset_closures(None, plans, year_to_date=True) == ["2026-02"]
    assert confirmed.await_count == 2

    async def watermark(_db, _row, codes, start, end):
        # 列出推荐月后、逐月复核时，公司 B 重新开账。
        return {"complete": codes == {"A"}, "status": "已关账" if codes == {"A"} else "重开"}

    monkeypatch.setattr(closing, "read_watermark", AsyncMock(side_effect=watermark))
    answer = await availability.inspect_plans(None, plans, Trial(month="2026-04"))
    assert answer.latest_closed == "2026-02"
    assert answer.state == "pending"
    assert [item.state for item in answer.periods[0].metrics] == ["closed", "pending", "closed"]
    assert closing.read_watermark.await_count == 2


@pytest.mark.asyncio
async def test_unknown_and_pending_are_distinct_and_explicit_month_is_preserved(monkeypatch):
    plans = [
        source_plan("人数", ["hr"], "2026-11"),
        source_plan("成本", ["pay"], "2026-10"),
        source_plan("预算", ["budget"]),
        source_plan("结余", ["balance"]),
        source_plan("费用", ["cost"], "2026-11"),
    ]
    closing_data(monkeypatch, {"budget": {202510}, "cost": {202611}, "balance": {202511}}, stale={"cost"}, pending={202611})
    monkeypatch.setattr(assets, "prepare", AsyncMock(return_value=(plans, "stamp")))
    trial = Trial(month="2026-11", comparison="同比")
    answer = await availability.inspect_trial(None, "uid", "app", [], trial)
    assert answer.state == "unknown" and answer.latest_closed is None
    assert [(item.month, item.baseline) for item in answer.periods] == [("2026-11", False), ("2025-11", True)]
    assert [item.state for item in answer.periods[0].metrics] == ["closed", "pending", "pending", "pending", "unknown"]
    assert [item.state for item in answer.periods[1].metrics] == ["closed", "closed", "unknown", "closed", "unknown"]


@pytest.mark.asyncio
async def test_chat_scopes_latest_comparison_before_resolving_month_and_keeps_explicit_period(hr_data, monkeypatch):
    uid, app, _, sf, body = await studio.setup(hr_data, monkeypatch)
    async with sf() as db:
        plans, _ = await assets.prepare(db, uid, app, body.steps, Trial(month="2026-11"))
    ids = {row["id"] for plan in plans for row in plan.sources}
    confirmed = closing_data(monkeypatch, {sid: {202611, 202610, 202510} for sid in ids})
    monkeypatch.setattr(analysis, "collect_batch", AsyncMock(side_effect=AssertionError("预检不能取数")))
    latest = await slots.preflight(uid, app, body, "公司=61003 月度经营分析 最近结账月 同比")
    assert latest == Trial(month="2026-10", companies=["61003"], comparison="同比")
    assert all(call.args[-1] == frozenset({"61003"}) for call in confirmed.await_args_list)
    requested = await slots.preflight(uid, app, body, "公司=61003 2026年11月 月度经营分析 同比")
    assert requested.month == "2026-11"
    with pytest.raises(HTTPException) as denied:
        await slots.preflight(uid, app, body, "公司=61001 月度经营分析 最近结账月")
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_api_authorizes_each_target_and_returns_only_periods(hr_data, monkeypatch):
    from _review_browser import client_for

    uid, app, _, sf, body = await studio.setup(hr_data, monkeypatch)
    draft = await workflow.save(uid, app, body)
    site = FastAPI()
    site.include_router(skill_studio.router)

    @site.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.user = hr_data[0]["branch"]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    monkeypatch.setattr(analysis, "collect_batch", AsyncMock(side_effect=AssertionError("预检不能取数")))
    url = f"/api/v1/skill-studio/{app}/availability"
    trial = {"month": "2026-11", "companies": ["61003"]}
    editing = {"steps": body.model_dump()["steps"], "trial": trial}
    saved = {"skill_id": draft["id"], "revision": 1, "trial": trial}
    published = {**saved, "agent_id": "selling"}
    async with client_for(site) as client:
        for payload in (editing, saved):
            response = await client.post(url, json=payload)
            assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
            assert response.json()["state"] == "unknown" and response.json()["latest_closed"] is None
        assert (await client.post(url, json={**editing, **published})).status_code == 422
        assert (await client.post(url, json={**editing, "user": "admin"})).status_code == 422
        assert (await client.post(url, json={**saved, "skill_id": "other"})).status_code == 403
        # 移除作者权限，成员只可核验当前绑定的已发布技能。
        async with sf.begin() as db:
            await db.execute(sa.delete(permissions).where(permissions.c.app_id == app))
        for payload in (editing, saved, published):
            assert (await client.post(url, json=payload)).status_code == 403
        bound = AsyncMock(return_value={"body": body.model_dump(), "revision": 1})
        monkeypatch.setattr(release, "resolve", bound)
        result = await client.post(url, json=published)
        assert result.status_code == 200
        assert bound.await_args.args[1:] == (uid, app, "selling", draft["id"])
        assert set(result.json()) == {"periods", "state", "latest_closed"}
        assert [metric["name"] for metric in result.json()["periods"][0]["metrics"]] == ["月销售", "单均收入"]
        assert all(term not in result.text for term in ("asset_id", "source_id", "scope", "groups", "meaning", "61003", "stamp", "version"))
        assert (await client.post(url, json={**published, "revision": 2})).status_code == 409
        assert (await client.post(url, json={**published, "trial": {**trial, "companies": ["61001"]}})).status_code == 403
