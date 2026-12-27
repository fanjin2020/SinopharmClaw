"""验证试算、诊断和调度校准的边界。全部问题和数值均为虚拟数据。"""

from decimal import Decimal
from types import SimpleNamespace

import pytest


def test_conformal_has_no_automatic_release():
    from app.enterprise.router_v3.validation import conformal, prediction_set, summarize

    assert conformal([], 0.05)["available"] is False
    limited = conformal([0.9] * 18, 0.05)
    assert limited["k"] == 19 and not limited["available"]
    assert prediction_set({"a": 0.1, "b": 0.2}, limited) == ["a", "b"]
    rule = conformal([0.8] * 19, 0.05)
    assert rule["available"] and prediction_set({"a": 0.8, "b": 0.8, "c": 0.5}, rule) == ["a", "b"]
    metrics = summarize([("a", ["a", "b"])] * 90 + [("a", ["b"])] * 5 + [("a", ["a"])] * 5)
    assert metrics["coverage"] == 0.95 and metrics["singleton_error"] == 0.5
    assert summarize([])["coverage"] is None
    with pytest.raises(ValueError):
        conformal([float("nan")], 0.05)


def test_experimental_feedback_conflicts():
    from app.enterprise.router_v3.validation import behavioral_signal, gate_review

    assert behavioral_signal([]) == "silent"
    assert behavioral_signal([("download", 600, True)]) == "review_positive"
    assert behavioral_signal([("reask", 40, False)]) == "changed"
    assert behavioral_signal([("download", 30, True), ("reask", 40, True)]) == "conflict"
    assert behavioral_signal([("download", 30, True)], explicit="wrong") == "conflict"
    assert gate_review(10)["candidate_only"] and not gate_review(9)["candidate_only"]
    assert not gate_review(500)["external_transfer"]


def test_ood_and_qualification():
    from app.enterprise.router_v3.validation import qualification

    assert qualification(50, 0)["upper"] > 0.01
    assert qualification(298, 0)["upper"] > 0.01
    assert qualification(299, 0)["upper"] < 0.01
    assert qualification(0, 0)["upper"] is None
    assert 0.01 < qualification(299, 1)["upper"] < 0.02


def test_deviation_and_contribution():
    from app.gateway.skill_studio.diagnostics import anomaly, contributions

    xs = [Decimal(k) for k in (10, 11, 12, 13, 100)]
    result = anomaly(xs)
    assert result["scores"][-1] == Decimal("59.356") and result["mad"] == 1
    assert anomaly(xs[:4]) is None and anomaly([Decimal(2)] * 5) is None
    assert contributions({"a": Decimal(120), "b": Decimal(-100)}) == {"a": Decimal(600), "b": Decimal(-500)}
    assert contributions({"a": Decimal(20), "b": Decimal(-20)}) is None


def test_strict_comparison_and_summary():
    from app.gateway.skill_studio.parallel import coverage

    info = [dict(org=[("1", "A")], nodes=["d1"]), dict(org=[("1", "A")], nodes=["d2"])]
    assert coverage(info, [])["same_scope"] is False
    info[1]["nodes"] = ["d1"]
    value = coverage(info, [{"values": [dict(state="value"), dict(state="pending")]}])
    assert value["same_scope"] and value["comparable"] == 0 and value["departments"] == 1


def test_evidence_links_and_group_totals():
    from app.gateway.applications.periods import Period
    from app.gateway.skill_studio.compute import additive, build
    from app.gateway.skill_studio.contracts import Step, Trial

    step = Step(asset_id="a", version=1, group="公司", diagnostics=True)
    plan = SimpleNamespace(
        step=step,
        info=dict(unit="元", name="费用", minimum_people=1),
        joint=False,
        row={"config": {}, "published": {"metrics": [dict(name="费用", field="w", table="t", unit="元")], "tables": {"t": {"fields": {"w": {}}}}}},
        plan=SimpleNamespace(names=["费用"], required=["费用"], period=Period(), dimensions={"费用": None}),
        scope={k: k for k in "abcde"},
    )
    raw = {("2026-02", "a"): [(k, "value", str(x)) for k, x in zip("abcde", [10, 11, 12, 13, 100], strict=True)], ("2026-01", "a"): [(k, "value", "10") for k in "abcde"]}
    trial = Trial(month="2026-02", comparison="环比")
    cells = build([plan], trial, raw)
    derived = [x for x in cells if x["kind"] == "attribution"]
    assert len(derived) == 5 and all(x["evidence"] for x in derived)
    assert len([x for x in cells if x["kind"] == "anomaly" and x["value"] == "59.356"]) == 1
    raw["2026-01", "a"].pop()
    assert not any(x["kind"] == "attribution" for x in build([plan], trial, raw))
    plan.row["published"]["tables"]["t"]["fields"]["w"]["minimum"] = 5
    assert not additive(plan)


def test_head_projection_determinism():
    import numpy as np

    from app.enterprise.router_v3 import projection

    rows = [(str(i), "ab"[i % 2], np.eye(1, 512, i % 2)[0].tolist()) for i in range(20)]
    model = projection.train(rows, epochs=2)
    assert model is not None and projection.train(rows[:3]) is None
    assert np.isfinite(model["projection"]).all()
    assert np.array_equal(model["projection"], projection.train(rows, epochs=2)["projection"])
    assert max(projection.predict(model, rows[1][0], rows[1][2]), key=projection.predict(model, "1", rows[1][2]).get) == "b"


def test_wrong_sequence_not_a_negative(monkeypatch):
    from app.enterprise.router_v3 import trainer_pipeline as trainer

    monkeypatch.setattr(trainer, "held_out", lambda q: False)

    def dag(*keys):
        return {"steps": [{"target": "app::a::" + x} for x in keys]}

    row = dict(prompt_messages=[dict(content="样例")], chosen_dag=dag("k1", "k2"), rejected_dag=dag("k2", "k1"))
    assert not trainer.confusion([row])
    assert trainer.confusion([dict(row, chosen_dag=dag("k1"), rejected_dag=dag("k2"))]) == {"a/k1": ["a/k2"]}


def test_blind_labels_and_behavioral_validation():
    from app.enterprise.router_v3.validation import audit

    rows = [dict(family="a", split="blind", ms=3, should_clarify=True, clarified=True, events=[["download", 10, True]]), dict(family="b", split="blind", ms=6, should_clarify=False, clarified=True, unknown=True, executed=False)]
    assert audit(rows)["clarification"]["precision"] == 0.5 and audit(rows)["p95_ms"] == 6
    with pytest.raises(ValueError):
        audit(rows + rows)


@pytest.mark.asyncio
async def test_shadow_observes_only_visible_candidates(monkeypatch):
    from app.enterprise.router_v3 import experimental
    from app.gateway.dispatching.engine import Agent, Choice

    a = Agent("a", "app", "青岚", "", {"k": "成本分析"})
    b = Agent("b", "other", "远帆", "", {"p": "成本分析"})
    monkeypatch.setenv("SC_ROUTER_EXPERIMENT_SHADOW", "1")
    monkeypatch.setattr(experimental.embedder, "encode", lambda *a, **kw: [])
    choice = Choice(agent="a", app="app", skill="k", state="skill")
    result = await experimental.shadow_summary([a, b], "成本分析", choice, "a", {})
    assert result["same"] and set(result) == {"policy", "same", "unknown", "ms"}
    assert await experimental.shadow_summary([b], "成本分析", choice, "a", {}) is None


def test_projected_rank_and_control_protection():
    from app.enterprise.router_v3 import experimental

    f = [1.0, 0.3, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    rank = experimental.fit([(f, 1), ([0] * 8, 0)] * 12)
    assert all(w >= 0 for w in rank[1:])
    assert experimental.score([0] * 6 + [1, 0], rank) == 0
    assert experimental.score(f, rank) >= experimental.score([0.8] + f[1:], rank)


def test_holdout_only_changes_validation(monkeypatch):
    from app.enterprise.router_v3 import experimental
    from app.gateway.dispatching.engine import Agent

    a = Agent("a", "app", "订单", "", {"s": "订单", "p": "人力"})
    monkeypatch.setattr(experimental.embedder, "encode", lambda text, **kw: [1.0] + [0.0] * 511)
    monkeypatch.setattr(experimental.embedder, "_description", lambda *args: [1.0] + [0.0] * 511)
    data = [dict(approved=True, validation=i >= 220, question="比较" + chr(0x5500 + i), agent_id="a", skill="s" if i % 2 else "p") for i in range(230)]
    summary = experimental.evaluate([a], data)
    assert summary["conformal"]["n"] == summary["sizes"][2] >= 19
    assert summary["sets"]["total"] == summary["sizes"][3] == 10
    assert summary["offline_only"]


def test_acceptance_report_different_denominators():
    from app.enterprise.router_v3.validation import report

    data = [dict(family=str(i), split="blind", rename=True, suggested=i < 18, correct=i < 17, baseline_hit=i < 12, candidate_hit=i < 14, baseline_missing=False, candidate_missing=i == 1) for i in range(20)]
    result = report(data)
    assert result["rename"]["recall"] == 0.85
    assert result["rename"]["error_rate"] == 1 / 18
    assert result["top1"]["delta_pp"] == 10
    assert result["dependency"]["relative_reduction"] is None
    assert result["limits"]["stale_grant"] is None and not result["promotable"]


@pytest.mark.parametrize("i", range(50))
def test_ambiguous_questions_preserve_filters(i):
    from fastapi import HTTPException

    from app.gateway.skill_studio.slots import parameters

    units = [SimpleNamespace(code="Q1", name="青岚公司"), SimpleNamespace(code="Q2", name="青岚公司")]
    term = ["仅限研发骨干", "不含奖金", "青岚公司", "排除青岚", "内部转岗", "只看新员工", "不含实习生", "按未发布维度", "合并境外团队", "排除临时工"][i % 10]
    q = ["请查询", "帮我看看", "我想看", "请问", "给我"][i // 10]
    with pytest.raises(HTTPException) as raised:
        parameters(f"{q} 2026-{i % 12 + 1:02d} 人工成本 {term}", ["人工成本"], organizations=units)
    assert raised.value.status_code == 422


@pytest.mark.parametrize("i", range(50))
def test_clear_questions_do_not_require_extra_conditions(i):
    from app.gateway.skill_studio.slots import parameters

    units = [SimpleNamespace(code="Q1", name="青岚公司"), SimpleNamespace(code="Q2", name="远山公司")]
    q = ["请查询", "帮我看看", "我想看", "请问", "给我"][i // 10]
    item = parameters(f"{q} 2026-{i % 12 + 1:02d} 人工成本 公司=Q1", ["人工成本"], organizations=units)
    assert item.companies == ["Q1"] and item.month == f"2026-{i % 12 + 1:02d}"


def test_candidate_choices_are_visible_and_non_destructive():
    from fastapi import HTTPException

    from app.gateway.skill_studio.followup import change
    from app.gateway.skill_studio.slots import Clarification, parameters

    units = [SimpleNamespace(code=f"Q{i}", name="青岚公司") for i in range(6)]
    with pytest.raises(Clarification) as first:
        parameters("2026-01 青岚公司 只看骨干", [], organizations=units)
    card = first.value.card
    assert card["term"] == "青岚公司" and card["choices"] == ["Q0", "Q1", "Q2"]
    assert card["kind"] == "organization" and card["more"]
    with pytest.raises(HTTPException, match="未确认的人群"):
        parameters("2026-01 公司=Q0 只看骨干", [], organizations=units)
    with pytest.raises(Clarification) as follow_up:
        change("只看青岚公司", "2026-01", [], organizations=units)
    assert follow_up.value.card == card
    assert change("只看 公司=Q1", "2026-01", [], organizations=units).companies == ["Q1"]


def test_month_clarification_preserves_comparison_and_known_scope():
    from app.gateway.skill_studio.slots import Clarification, parameters

    units = [SimpleNamespace(code="A100", name="青岚公司")]
    with pytest.raises(Clarification) as need_month:
        parameters("青岚公司人工成本同比", ["人工成本"], organizations=units, closed="2026-06")
    assert need_month.value.card == {"kind": "period", "last_closed": "2026-06"}
    trial = parameters("青岚公司人工成本同比 最近结账月", ["人工成本"], organizations=units, closed="2026-06")
    assert (trial.month, trial.comparison, trial.companies) == ("2026-06", "同比", ["A100"])


@pytest.mark.asyncio
async def test_confirmation_token_bound_to_expiry_and_current_scope(monkeypatch):
    from app.gateway.skill_studio.contracts import Trial
    from app.gateway.skill_studio.followup import trial_stamp

    active = Trial(month="2026-03", companies=["A", "B"])
    assert trial_stamp(active, "v1") != trial_stamp(active, "v2")
    assert trial_stamp(active, "v1") != trial_stamp(active.model_copy(update={"companies": ["A"]}), "v1")


def test_templates_and_source_threads_do_not_leak_into_evaluation():
    from app.enterprise.router_v3.experimental import partitions

    def item(text, thread="", skill="b", blind=False):
        return dict(agent_id="a", skill=skill, question=text, _thread=thread, approved=True, validation=blind)

    groups, skipped = partitions(
        [
            item("查工资1", "one"),
            item("查工资2", "two", blind=True),
            item("查人数", "one"),
            item("查岗位", "two"),
            item("查预算1"),
            item("查预算2"),
            item("查费用1"),
            item("查费用2", skill="c"),
        ],
        {"a/b", "a/c"},
    )
    assert groups[3] == [("查工资2", "a/b")]
    assert sum(map(len, groups)) == 2
    assert skipped == {"held_out": 3, "duplicate": 1, "conflicting": 2}


def test_offline_preview_and_frozen_projections(monkeypatch):
    from app.enterprise.router_v3 import experimental
    from app.gateway.dispatching.engine import Agent

    a = Agent("a", "app", "费用", "", {"x": "报销", "y": "补助"})
    monkeypatch.setenv("SC_ROUTER_EXPERIMENT_GATED", "1")
    monkeypatch.setattr(experimental.embedder, "encode", lambda text, **kw: [1.0, 0.0] + [0.0] * 510 if "报销" in text else [0.0, 1.0] + [0.0] * 510)
    monkeypatch.setattr(experimental.embedder, "_description", lambda root, text: experimental.embedder.encode(text))
    data = [dict(approved=True, validation=i >= 220, question=("报销" if i % 2 else "补助") + chr(0x5510 + i), agent_id="a", skill="x" if i % 2 else "y") for i in range(230)]
    x = experimental.evaluate([a], data, "报销")
    assert x["ablation"]["n"] == x["ablation"]["raw"] == 10
    assert set(x["preview"]["members"]) <= {"a/x", "a/y"} and x["offline_only"]
    y = experimental.evaluate([a], list(reversed(data)), "补助")
    assert x["model_stamp"] == y["model_stamp"] and x["sizes"] == y["sizes"]
    assert experimental.frozen_digest(None, [0.2], {}) != experimental.frozen_digest(None, [0.1], {})


def test_bound_feedback_event_deduplication_and_condition_changes():
    from app.enterprise.router_v3.validation import report

    row = dict(family="one", split="blind", session="T", run="r", scope="month1", target="a")
    event = dict(event="e", run="r", scope="month1", target="a", action="reask", seconds=60)
    assert report([dict(row, events=[event, event])])["feedback"] == {"review_negative": 1}
    assert report([dict(row, events=[dict(event, scope="month2")])])["feedback"] == {"changed": 1}
    for invalid in [[dict(row, events=[dict(event, run="other")])], [dict(row, events=[event, dict(event, seconds=59)])], [row, dict(family="two", split="train", session="T")], [dict(row, approved="0")]]:
        with pytest.raises(ValueError):
            report(invalid)


def test_candidate_gate_isolated_from_planner_and_old_pairs():
    from app.enterprise.router_v3.validation import report

    rows = [dict(family=str(i), split="train", approved=True, pair=str(i), valid_target=True, mistake="target", sandbox_verified=True) for i in range(510)]
    assert report(rows)["review"]["candidate_only"] and not report(rows)["review"]["planner_review"]
    assert not report([dict(r, used=True) for r in rows])["review"]["candidate_only"]
    assert report([dict(r, mistake="planning") for r in rows])["review"]["planner_review"]


@pytest.mark.asyncio
async def test_training_review_ignores_used_or_unreviewed(monkeypatch):
    from app.enterprise.router_v3 import trainer_pipeline as trainer

    monkeypatch.setattr(trainer, "held_out", lambda text: False)

    def pair(key):
        return dict(
            sample_id=key, review="approved", used_in_model_id="", failure_type="WRONG_SKILL", prompt_messages=[dict(content="样例")], chosen_dag=dict(steps=[dict(target="app::a::s")]), rejected_dag=dict(steps=[dict(target="app::a::c")])
        )

    async def candidates(*args):
        return [pair("1"), pair("1"), dict(pair("2"), used_in_model_id="older"), dict(pair("3"), review="pending"), dict(pair("4"), failure_type="BAD_DAG")]

    monkeypatch.setattr(trainer, "pairs", candidates)
    res = await trainer.review_training(None, [])
    assert res["target_pairs"] == res["planning_pairs"] == 1 and not res["auto_promote"]


@pytest.mark.asyncio
async def test_diagnostic_sql_uses_authorized_samples_and_saves_offline_state(monkeypatch):
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.gateway.dispatching import diagnostics
    from app.gateway.dispatching.engine import Agent
    from sinopharm.persistence.evolution import conformal_states
    from sinopharm.persistence.intelligence_router import dpo_pairs, samples, traces

    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as db:
            for table in (samples, traces, dpo_pairs, conformal_states):
                await db.run_sync(table.create)
        sf = async_sessionmaker(engine)
        monkeypatch.setattr(diagnostics.database, "require_session_factory", lambda: sf)
        monkeypatch.setattr(diagnostics.experimental.embedder, "encode", lambda *args, **kw: [1.0] + [0.0] * 511)
        monkeypatch.setattr(diagnostics.experimental.embedder, "_description", lambda *args: [1.0] + [0.0] * 511)
        async with sf.begin() as db:
            await db.execute(traces.insert().values(id="r", user_id="actor", thread_id="thread", agent_id="a", skill="s", state="skill", score=1, version="", context={}))
            for i in range(3):
                await db.execute(samples.insert().values(agent_id="a", app_id="test", skill="s" if i < 2 else "hidden", approved=True, question="实验" + chr(0x5181 + i), fingerprint=str(i), origin_event="r" if i == 0 else None))
        res = await diagnostics.experiment([Agent("a", "test", "示例", "", {"s": "样本"})], probe="查看")
        assert sum(res["sizes"]) == 2 and not res["preview"]
        async with sf() as db:
            record = (await db.execute(sa.select(conformal_states))).mappings().one()
            assert record["status"] == "insufficient" and record["app_id"] == "test" and record["cutoff"] is None
            assert "thread" not in str(record) and "actor" not in str(record)
    finally:
        await engine.dispose()
