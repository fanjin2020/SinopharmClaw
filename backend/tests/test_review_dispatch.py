"""调度门禁、旁路证据与版本复用的回归验证。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import test_business_apps as fixtures

from app.enterprise.router_v3 import case_replay, regression_gate, rollout, routing, trainer_pipeline
from app.gateway.applications import connectors
from app.gateway.dispatching import engine, manager, runtime
from sinopharm.persistence.intelligence_router import models

hr_data = fixtures.hr_data


@pytest.mark.asyncio
@pytest.mark.parametrize("expected,state,agent", [("拒绝", "skill", "worker"), ("澄清", "skill", "worker"), ("澄清", "cancelled", ""), ("可回答", "skill", "wrong")])
async def test_quality_does_not_accept_wrong_actions(monkeypatch, expected, state, agent):
    choice = engine.Choice(state=state, agent=agent, app="hr", skill="other" if agent else "")
    monkeypatch.setattr(routing, "select", AsyncMock(return_value=choice))
    case = dict(question="标准题", expected=expected, app_id="hr")
    result = await regression_gate.measure(manager.Policy(), [], None, [], [], [(case, True)], set())
    assert result["quality_application_passed"] == 1 and result["cases_pass_rate"] == 0
    unavailable = await regression_gate.measure(manager.Policy(), [], None, [], [], [(case, None)], set())
    assert unavailable["quality_unverified"] == 1 and unavailable["cases_pass_rate"] == 0
    assert not case_replay.matches(case, choice, [dict(case, agent_id="worker", skill="right")])


@pytest.mark.asyncio
async def test_case_replay_needs_verified_target_and_value(monkeypatch):
    from app.gateway.skill_studio import execution, release, slots
    from app.gateway.skill_studio.contracts import Blueprint

    choice = engine.Choice(state="skill", agent="agent", app="hr", skill="studio-paid")
    case = dict(question="标准题", expected="100", tolerance="0.01", app_id="hr", owner="owner")
    checked = dict(case, agent_id="agent", skill="studio-paid")
    assert case_replay.matches(case, choice, [checked])
    assert case_replay.matches(case, choice, [checked, dict(checked, agent_id="wrong")]) is None
    monkeypatch.setattr(release, "bound", AsyncMock(return_value=dict(stamp="one", body={})))
    monkeypatch.setattr(Blueprint, "model_validate", Mock(return_value={}))
    monkeypatch.setattr(slots, "preflight", AsyncMock(return_value={}))
    for value, expected in (("100.01", True), ("100.02", False)):
        monkeypatch.setattr(execution, "execute", AsyncMock(return_value=dict(mode="live", status="complete", cells=[dict(value=value)])))
        assert await case_replay.verify(case, choice) is expected
    choice.skill = "other"
    assert await case_replay.verify(case, choice) is None


@pytest.mark.asyncio
async def test_repeated_rollback(hr_data, monkeypatch):
    _, _, sf = await fixtures.setup(hr_data)
    cfg = manager.Policy(router_v3=True)
    monkeypatch.setattr(manager, "policy", AsyncMock(return_value=(cfg, "parent", 1)))
    monkeypatch.setattr(manager, "approved_samples", AsyncMock(return_value=[]))
    monkeypatch.setattr(trainer_pipeline, "pairs", AsyncMock(return_value=[]))
    monkeypatch.setattr(manager, "audit", AsyncMock())
    monkeypatch.setattr(manager, "build", Mock(return_value=({}, dict(size=1, targets=[]))))
    seen = set()
    for _ in range(4):
        key = (await manager.train([]))["id"]
        assert key not in seen and (await manager.train([]))["id"] == key
        seen.add(key)
        async with sf.begin() as db:
            await db.execute(models.update().where(models.c.id == key).values(status="rolled_back"))


@pytest.mark.asyncio
async def test_skipped_shadow_neither_passes_nor_counts_as_invalid(hr_data, monkeypatch):
    _, _, sf = await fixtures.setup(hr_data)
    monkeypatch.setattr(runtime, "_comparisons", set(range(8)))
    callback = AsyncMock()
    choice = engine.Choice(user="tester", tracked=True, shadow=callback, shadow_version="trial")
    await runtime.record(choice, "busy")
    callback.assert_not_called()
    async with sf() as db:
        summary = await rollout.stats(db, dict(id="trial", parent_id="", shadow_at=datetime.now(UTC) - timedelta(hours=1)))
        assert summary["skipped"] == 1 and not summary["invalid"] and not summary["ready"]
    cfg = manager.Policy(shadow_app_minimums={"hr": 1})
    plan = {"mode": "single", "steps": [{"step_id": "s1", "target": "hr::a::staff", "source_kind": "skill"}]}
    good = [dict(status="complete", invalid=False, changed=False, plan=plan, candidate="trial", apps=["hr"], kind="single", ranked=True, rule_hit=False)] * 20
    assert not rollout.comparison_stats(good[:1], cfg, candidate="trial")["ready"]
    assert rollout.comparison_stats(good + [dict(status="timeout")], cfg, candidate="trial")["ready"]
    assert not rollout.comparison_stats(good + [dict(status="failed")] * 2, cfg, candidate="trial")["ready"]
    assert not rollout.comparison_stats(good + [dict(status="complete", invalid=True)], cfg, candidate="trial")["ready"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["oracle", "dameng", "mysql", "postgresql", "vastbase"])
async def test_driver_order_and_error_propagation(kind):
    conn = AsyncMock()
    await connectors.apply_readonly_session(conn, kind)
    assert tuple(str(call.args[0]) for call in conn.execute.await_args_list) == connectors.readonly_session_statements(kind)
    conn = AsyncMock()
    conn.execute.side_effect = RuntimeError("首句失败")
    with pytest.raises(RuntimeError):
        await connectors.apply_readonly_session(conn, kind)
    conn.execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skill,text,apps,locked", [("payroll-report", "统计工资", 1, ""), ("payroll-report-v3", "统计工资", 1, ""), ("other", "统计工资", 1, "staff"), ("other", "统计工资", 2, ""), ("other", "你好", 1, ""), ("other", "取消查询", 1, "")]
)
async def test_salary_family_keeps_normal_thresholds(hr_data, monkeypatch, skill, text, apps, locked):
    from types import SimpleNamespace

    await fixtures.setup(hr_data)
    agents = [engine.Agent("staff", "hr", "人力", "", {skill: "技能"}, "hr-bot")]
    if apps > 1:
        agents.append(engine.Agent("finance", "finance", "财务", "", {}, "finance-bot"))
    spy = AsyncMock(return_value=engine.Choice())
    monkeypatch.setattr(routing, "select", spy)
    await runtime.plan(SimpleNamespace(state=SimpleNamespace(user=hr_data[0]["admin"])), text, preview=True, proposal=agents)
    assert spy.await_args.kwargs["locked"] == locked
