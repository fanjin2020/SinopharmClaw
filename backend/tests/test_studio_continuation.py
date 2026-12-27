"""工坊追问、聊天溢出与限时交接。"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_skill_studio as fixtures
from fastapi import HTTPException

from app.gateway.skill_studio import assets, compute, execution, followup, handoff, release
from app.gateway.skill_studio.contracts import Trial
from sinopharm.persistence.evolution import confirmations
from sinopharm.tools.skill_plan import PlanQuery, render_studio_report

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_followup_card_confirm_and_report_periods(hr_data, monkeypatch):
    uid, app, _, sf, body = await fixtures.setup(hr_data, monkeypatch)
    recent = dict(
        previous=dict(month="2026-01", end_month="2026-03", companies=["A"], comparison="", stamp="v"),
        ctx=dict(app=app, agent="agent", skill="studio-demo"),
        proof="source",
        reference="agent",
        title=body.title,
    )
    monkeypatch.setattr(followup, "recent", AsyncMock(return_value=recent))
    monkeypatch.setattr(release, "resolve", AsyncMock(return_value=dict(stamp="v", body=body.model_dump())))
    prepare = AsyncMock(return_value=([], "scope"))
    monkeypatch.setattr(assets, "prepare", prepare)
    plan = SimpleNamespace(step=body.steps[0], info={"name": "示例", "unit": "元"})
    # 基于固定月份样本独立核对主期间，不用追问解析器构造期望值。
    raw = {(f"2026-0{n}", plan.step.asset_id): [("", "value", "15")] for n in range(1, 5)}
    for text, months, comparison, code in [
        ("只看2026年1月", ["2026-01"], "", "A"),
        ("只看2026年2月", ["2026-02"], "", "A"),
        ("同比", ["2026-01", "2026-02", "2026-03"], "同比", "A"),
        ("公司=B", ["2026-01", "2026-02", "2026-03"], "", "B"),
        ("改为2026年1月至4月", ["2026-01", "2026-02", "2026-03", "2026-04"], "", "A"),
    ]:
        ask = followup.FollowUp(thread="thread", text=text)
        card = await followup.suggest(uid, ask, 3)
        assert card["expires_seconds"] == 120
        assert (card["month"], card["end_month"], card["comparison"], card["companies"]) == (months[0], months[-1] if len(months) > 1 else None, comparison, [code])
        period = card["month"] + ("至" + card["end_month"] if card["end_month"] else "")
        command = f"/studio-confirm {card['proof']} {period}{comparison} 公司={code}"
        choice = await followup.confirm(uid, "thread", "", command, 3)
        trial, stamp = choice.continuation
        assert stamp == "v" and trial == Trial(month=months[0], end_month=card["end_month"], comparison=comparison, companies=[code])
        assert prepare.await_args.args[-1] == trial
        assert [c["period"] for c in compute.build([plan], trial, raw) if c["kind"] == "base"] == months
    ambiguous = await followup.suggest(uid, followup.FollowUp(thread="thread", text="只看1月"), 3)
    assert ambiguous["state"] == "clarify" and ambiguous["kind"] == "period" and not ambiguous["proof"]
    card = await followup.suggest(uid, ask, 3)
    async with sf.begin() as db:
        await db.execute(confirmations.update().where(confirmations.c.id == card["proof"]).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    with pytest.raises(HTTPException):
        await followup.confirm(uid, "thread", "", f"/studio-confirm {card['proof']} 2026-01至2026-04 公司=A", 3)
    prepare.side_effect = HTTPException(403, "组织已撤权")
    with pytest.raises(HTTPException, match="组织已撤权"):
        await followup.suggest(uid, followup.FollowUp(thread="thread", text="公司=B"), 3)


@pytest.mark.asyncio
async def test_chat_handoff_owner_scope_version_expiry_and_replay(hr_data, monkeypatch):
    uid, app, _, sf, body = await fixtures.setup(hr_data, monkeypatch)
    trial = Trial(month="2026-01", end_month="2026-12", comparison="同比", companies=["A", "B", "C"])
    item = dict(revision=3, stamp="v", review_id="review", release_epoch=2, body=body.model_dump())
    resolve = AsyncMock(return_value=item)
    monkeypatch.setattr(release, "resolve", resolve)
    plan = SimpleNamespace(scope={"1": "A", "2": "B", "3": "C"})
    prepare = AsyncMock(return_value=([plan], "scope"))
    monkeypatch.setattr(assets, "prepare", prepare)
    monkeypatch.setattr(execution.result_scope, "authorize_history", AsyncMock())
    cells = [dict(id=f"s1.{n}", label="示例", period="2026-01", group="", state="value", value="10", unit="元") for n in range(1, 82)]
    data = dict(cells=cells[:80], proof="a" * 64, citations=[], status="complete", scope="scope", companies=trial.companies, revision=3, title="示例", export_formats=[])
    read = AsyncMock(return_value=data)
    monkeypatch.setattr(execution, "execute", read)

    def job():
        return execution.StudioRun(uid, app, "agent", "demo", "thread", "v", trial, False, "", [], SimpleNamespace(steps=[SimpleNamespace(step_id="s1")]), "review", 2)

    queries = [PlanQuery(step_id="s1")]
    small = json.loads(await job().query(queries, "run-80"))
    assert len(small["blocks"][0]["data"]["cells"]) == 80 and "overflow" not in small
    data["cells"] = cells
    large = json.loads(await job().query(queries, "run-81"))
    token = large["overflow"]["handoff"]
    assert large == {"overflow": {"handoff": token}}
    assert f"/workspace/capabilities/studio?handoff={token})" in render_studio_report(large, ["s1"])
    read.reset_mock()
    with pytest.raises(HTTPException):
        await handoff.restore("other", token)
    view = await handoff.restore(uid, token)
    assert view["trial"] == trial.model_dump(exclude_none=True)
    assert (view["app"], view["agent"], view["skill"], view["revision"], view["changed"]) == (app, "agent", "demo", 3, False)
    item.update(revision=4, stamp="another", release_epoch=3)
    assert (await handoff.restore(uid, token))["changed"]
    with pytest.raises(HTTPException):
        await handoff.restore(uid, token, execute=True)
    item.update(revision=3, stamp="v", release_epoch=2)
    prepare.return_value = ([plan], "changed")
    with pytest.raises(HTTPException):
        await handoff.restore(uid, token, execute=True)
    prepare.return_value = ([plan], "scope")
    plan.scope = {"replacement": "A", "2": "B", "3": "C"}
    with pytest.raises(HTTPException):
        await handoff.restore(uid, token, execute=True)
    plan.scope = {"1": "A", "2": "B", "3": "C"}
    resolve.side_effect = HTTPException(403, "撤权")
    with pytest.raises(HTTPException):
        await handoff.restore(uid, token, execute=True)
    resolve.side_effect = None
    read.assert_not_awaited()
    assert await handoff.restore(uid, token, execute=True) == data
    assert read.await_args.args == (uid, app, "agent", "demo", trial)
    with pytest.raises(HTTPException):
        await handoff.restore(uid, token, execute=True)
    expired = await handoff.save(job(), data)
    async with sf.begin() as db:
        await db.execute(confirmations.update().where(confirmations.c.id == expired).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    with pytest.raises(HTTPException):
        await handoff.restore(uid, expired)
    all_companies = job()
    all_companies.trial = trial.model_copy(update={"companies": []})
    all_token = await handoff.save(all_companies, data)
    assert (await handoff.restore(uid, all_token))["trial"]["companies"] == ["A", "B", "C"]
    plan.scope["4"] = "D"
    with pytest.raises(HTTPException):
        await handoff.restore(uid, all_token, execute=True)
    read.assert_awaited_once()
