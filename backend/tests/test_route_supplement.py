"""补选必须在原问题的已授权应用内完成，搜索和确认各复核一次。"""

import pytest
import test_local_dispatch_integration as fixtures
from fastapi import HTTPException

from app.gateway.dispatching import choices, engine, runtime

hr_data = fixtures.hr_data
prepare = fixtures.prepare
request = fixtures.request


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unmatched", "ambiguous", "skill_ambiguous", "agent"])
async def test_missing_skill_is_reviewed_then_consumed_once(hr_data, monkeypatch, state):
    _, agents = await prepare(hr_data, monkeypatch)
    agents[0].skills["another"] = "人员结构"

    async def incomplete(*args, **kwargs):
        options = ["h/cost"] if state in {"ambiguous", "skill_ambiguous"} else []
        return engine.Choice(state=state, app="hr", agent="h", routing_tier="bge", options=options)

    monkeypatch.setattr(runtime, "plan", incomplete)
    req = request()
    body = choices.Prompt(text="本月人员情况", thread="t")
    card = await choices.offer(req, body)
    assert len(card["scopes"]) == 1
    if state in {"ambiguous", "skill_ambiguous"}:
        assert [item["skill"] for item in card["items"]] == ["cost"]
    else:
        assert card["items"] == []
    search = body.model_copy(update={"refine": card["scopes"][0]["token"]})
    for actor, prompt in [
        (request("other"), search),
        (req, search.model_copy(update={"thread": "other"})),
        (req, search.model_copy(update={"text": "本月成本情况"})),
        (req, search.model_copy(update={"text": "新问题"})),
        (req, search.model_copy(update={"text": "/studio-other"})),
    ]:
        with pytest.raises(HTTPException, match="候选已过期") as error:
            await choices.offer(actor, prompt)
        assert error.value.status_code == 409
    catalog = await choices.offer(req, search)
    assert catalog["stage"] == "catalog"
    assert {item["skill"] for item in catalog["items"]} == {"cost", "people", "another"}
    assert all(item["period"] and item["actions"] for item in catalog["items"])
    chosen = next(item for item in catalog["items"] if item["skill"] == "people")
    # 搜索结果本身没有执行资格，不能通过直接提交跳过复核。
    with pytest.raises(HTTPException):
        await choices.consume(req, body.text, "t", "", chosen["token"])
    with pytest.raises(HTTPException):
        await choices.offer(req, search)
    review = await choices.offer(req, body.model_copy(update={"refine": chosen["token"]}))
    assert review["stage"] == "confirm" and len(review["items"]) == 1
    token = review["items"][0]["token"]
    result = await choices.consume(req, body.text, "t", "", token)
    assert (result.app, result.agent, result.skill, result.operation) == ("hr", "h", "people", "selection")
    assert result.routing_tier == "supplement"
    with pytest.raises(HTTPException):
        await choices.consume(req, body.text, "t", "", token)


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", ["search", "confirm", "send"])
async def test_supplement_rechecks_live_access_at_each_step(hr_data, monkeypatch, revoke):
    _, agents = await prepare(hr_data, monkeypatch)

    async def empty(*args, **kwargs):
        return engine.Choice(state="ambiguous", routing_tier="bge")

    monkeypatch.setattr(runtime, "plan", empty)
    req = request()
    body = choices.Prompt(text="本月业务情况", thread="t", reference="hr-ref")
    card = await choices.offer(req, body)
    assert not card["items"] and len(card["scopes"]) == 1
    token = card["scopes"][0]["token"]
    if revoke != "search":
        catalog = await choices.offer(req, body.model_copy(update={"refine": token}))
        token = next(x["token"] for x in catalog["items"] if x["skill"] == "people")
    if revoke == "send":
        review = await choices.offer(req, body.model_copy(update={"refine": token}))
        token = review["items"][0]["token"]
    agents[0].skills.pop("people")
    with pytest.raises(HTTPException) as error:
        if revoke == "send":
            await choices.consume(req, body.text, "t", body.reference, token)
        else:
            await choices.offer(req, body.model_copy(update={"refine": token}))
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_unscoped_prompt_requires_explicit_application_and_preserves_controls(hr_data, monkeypatch):
    await prepare(hr_data, monkeypatch)
    route = engine.Choice(state="unmatched")

    async def plan(*args, **kwargs):
        return route

    monkeypatch.setattr(runtime, "plan", plan)
    body = choices.Prompt(text="本月情况", thread="t")
    card = await choices.offer(request(), body)
    assert len(card["scopes"]) == 2 and not card["items"]
    selected = next(item for item in card["scopes"] if item["app"] == "fin")
    result = await choices.offer(request(), body.model_copy(update={"refine": selected["token"]}))
    assert [item["skill"] for item in result["items"]] == ["finance"]
    for route in [engine.Choice(state="general"), engine.Choice(state="ambiguous", invalid_plan=True), engine.Choice(state="clarify", operation="revoked")]:
        assert await choices.offer(request(), body) is None


def test_offline_acceptance_counts_only_reviewed_evidence_by_application():
    from scripts.benchmark.route_supplement import summarize

    one = ["a", "assistant", "same"]
    other = ["b", "assistant", "same"]
    rows = [
        dict(target=one, candidates=[one], catalog=None, automatic=None, confirmed=None),
        dict(target=one, candidates=[other], catalog=[one], automatic=None, confirmed=one),
        dict(target=one, candidates=[], catalog=[], automatic=None, confirmed=None),
        dict(target=other, candidates=[], catalog=None, automatic=one, confirmed=None),
    ]
    result = summarize(rows)
    assert result["a"]["findable_rate"] == pytest.approx(2 / 3)
    assert result["a"]["wrong_automatic"] == 0
    assert result["a"]["supplement_success_rate"] == 0.5
    assert result["b"]["wrong_automatic"] == 1
    assert result["b"]["supplement_success_rate"] is None
    assert result["b"]["findable_rate"] is None
