"""业务纠错和候选门槛均以合成输入验收，不读取模型或业务数据。"""

import pytest
import test_business_apps as fixtures
from fastapi import HTTPException

from app.enterprise.router_v3 import regression_gate, reward_scorer, rollout
from app.enterprise.router_v3.validation import behavioral_signal
from app.gateway.applications import experiences
from app.gateway.dispatching import engine, manager
from sinopharm.persistence.intelligence_router import traces

hr_data = fixtures.hr_data


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "failure"), [("skill", "WRONG_SKILL"), ("metric", ""), ("expression", "")])
async def test_dispatch_corrections_require_owner_and_review(hr_data, reason, failure):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    agents = [engine.Agent("h", "hr", "人力", "", {"people": "人数", "cost": "费用"}, reference="hr-ref")]
    async with sf.begin() as db:
        await manager.change_policy(db, manager.Policy(collect_signals=True), "", 0)
        await db.execute(traces.insert().values(id="event", user_id=uid, thread_id="t", agent_id="h", skill="people", state="skill", version="", score=1, context={"app": "hr"}))
        await reward_scorer.refresh(db, "event", uid, "good")
    answer = {"category": "aggregate", "answer": "不应复制到调度事件"}
    await experiences.observe(uid, "hr", answer, 20, run_id="event")
    key = answer["query_context"]["feedback_id"]
    body = experiences.Feedback(rating="wrong", reason=reason)
    with pytest.raises(HTTPException):
        await experiences.feedback(users["admin"], key, body)
    await experiences.feedback(uid, key, body)
    with pytest.raises(HTTPException):
        await experiences.feedback(uid, key, body)
    review = await experiences.dashboard(uid, "hr")
    assert review["feedback"]["wrong"] == 1 and review["pending"][0]["reason"] == reason
    data = await manager.dashboard(agents)
    event = data["events"][0]
    assert event["signal"] == "conflict" and event["feedback"]["chat"] == "good"
    assert answer["answer"] not in str(data)
    correction = manager.Sample(question="按部门查看费用", agent_id="h", skill="cost")
    with pytest.raises(HTTPException):
        await manager.sample(correction, agents, event_id="event")
    await experiences.decide("hr", key, experiences.Decision(accept=True))
    reviewed = (await manager.dashboard(agents))["events"][0]
    assert reviewed["failure_type"] == failure and reviewed["feedback"]["confirmed"] == bool(failure)
    assert reviewed["feedback"]["reviewed"]
    if failure:
        assert (await manager.sample(correction, agents, event_id="event"))["id"]
    else:
        with pytest.raises(HTTPException):
            await manager.sample(correction, agents, event_id="event")


@pytest.mark.parametrize(("reason", "owner"), [("metric", "metrics"), ("conditions", "metrics"), ("stale", "metrics"), ("expression", "reports"), ("system", "dispatch"), ("skill", "dispatch")])
def test_feedback_needs_explicit_dispatch_review(reason, owner):
    trace = dict(state="skill", l0_retries=0, context={"inherited": True})
    row = dict(outcome="ok", rating="wrong:" + reason, review="pending")
    result = reward_scorer.score(trace, [row], "good")
    detail = result["reward_detail"]
    assert detail["vote"] == "good" and detail["business"] == ["wrong"]
    assert detail["owners"] == [owner] and detail["reasons"] == [reason]
    assert detail["conflict"] and not result["failure_type"]
    assert 0.30 <= result["reward_score"] < 0.90
    accepted = reward_scorer.score(trace, [dict(row, review="accepted")], "good")
    assert accepted["failure_type"] == {"system": "MISS_APP", "skill": "WRONG_SKILL"}.get(reason, "")
    assert (accepted["reward_score"] < 0.30) == (owner == "dispatch")


def test_conflicting_events_do_not_become_positive_examples():
    trace = dict(state="skill", l0_retries=0, context={})
    row = dict(outcome="ok", rating="wrong")
    assert behavioral_signal([("download", 5, True)], "wrong") == "conflict"
    assert behavioral_signal([], "good", ["wrong"]) == "conflict"
    for vote, rating, events in [("", "wrong", [("download", 5, True)]), ("good", "good", [("cancel", 4, True)])]:
        result = reward_scorer.score(trace, [dict(row, rating=rating)], vote, events)
        assert result["reward_detail"]["conflict"] and not result["failure_type"]
        assert result["reward_score"] < 0.90


def comparison(app="hr", **extra):
    item = dict(
        status="complete", candidate="v1", apps=[app], kind="single", ranked=True, rule_hit=False, invalid=False, changed=False, plan={"mode": "single", "steps": [{"step_id": "s1", "target": app + "::a::s", "source_kind": "skill"}]}
    )
    return {**item, **extra}


def test_effective_comparisons_are_version_bound_and_app_specific():
    cfg = manager.Policy(shadow_min_samples=20, shadow_app_minimums={"hr": 10, "fin": 5})

    def check(items):
        return rollout.comparison_stats(items, cfg, candidate="v1", required_apps={"hr", "fin"})

    direct = [comparison(rule_hit=True, ranked=False)] * 20
    report = check(direct)
    assert report["rule_hits"] == 20 and not report["effective"] and not report["ready"]
    assert report["accuracy"] is None and "候选有效样本不足" in report["reasons"]
    assert not check([comparison()] * 20)["ready"]
    sufficient = [comparison()] * 15 + [comparison("fin")] * 5
    assert check(sufficient)["ready"]
    for item in [comparison(candidate="old"), comparison(kind="control"), comparison(plan=None), comparison(ranked=False), comparison(rule_hit=True), comparison(changed=None)]:
        assert not check([*sufficient[:-1], item])["ready"]
    assert not check(sufficient + [comparison(invalid=True)])["ready"]
    assert not check(direct * 10 + [dict(row, changed=True) for row in sufficient])["ready"]
    assert not rollout.comparison_stats(sufficient, manager.Policy(), candidate="v1", required_apps={"fin"})["ready"]


@pytest.mark.asyncio
async def test_no_business_validation_means_no_accuracy():
    cfg = manager.Policy(router_v3=True)
    row = dict(intent="cancel", question="取消查询", app_id="", agent_id="", skill="")
    for checks in [[], [row]]:
        result = await regression_gate.measure(cfg, [], None, checks, [], [], set())
        assert result["golden_acc"] is None
        assert result["totals"]["golden"] == 0
        assert result["totals"]["controls"] == len(checks)
        assert manager.evaluate([dict(r, validation=True) for r in checks], [], None, cfg)["total"] == 0


def test_candidate_evidence_distinguishes_rule_model_and_followup():
    choice = engine.Choice(app="hr", state="skill", skill="staff", agent="a", exact=True)
    evidence = rollout.participation(choice, "v1", "sc_router_bge")
    assert evidence["rule_hit"] and not evidence["ranked"]
    choice.exact = False
    assert not rollout.participation(choice, "v1", "sc_router_bge")["ranked"]
    choice.routing_tier = "bge"
    assert rollout.participation(choice, "v1", "sc_router_bge")["ranked"]
    assert not rollout.participation(choice, "v1", "local_slm_lora")["ranked"]
    choice.operation = "follow"
    assert rollout.participation(choice, "v1", "sc_router_bge")["kind"] == "followup"
