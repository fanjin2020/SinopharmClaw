"""对相同目录、相同题集上的基线和候选做逐项门禁判断。缺失或非有限指标一律失败。"""

import math

from . import case_replay


def check(candidate, baseline):
    keys = ["golden_acc", "dag_f1", "cases_pass_rate", "regression_fix_rate", "recurrence_rate", "auth_leak_count", "invalid_json_count", "p95_ms"]
    for data in (candidate, baseline):
        if any(not isinstance(data.get(k), (float, int)) or not math.isfinite(data[k]) or data[k] < 0 or (k in keys[:5] and data[k] > 1) for k in keys) or data["p95_ms"] <= 0:
            return dict(passed_gate=False, failures=["回归证据不足"])
    tests = {
        "黄金集准确率低于 90%": candidate["golden_acc"] >= 0.90,
        "跨应用计划 F1 低于 90%": candidate["dag_f1"] >= 0.90,
        "黄金集准确率下降": candidate["golden_acc"] >= baseline["golden_acc"],
        "跨应用计划 F1 下降": candidate["dag_f1"] >= baseline["dag_f1"],
        "标准用例回退": candidate["cases_pass_rate"] == 1,
        "错题修复率低于 90%": candidate["regression_fix_rate"] >= 0.90,
        "已修复错题复发率超过 1%": candidate["recurrence_rate"] <= 0.01,
        "存在越权计划": candidate["auth_leak_count"] == 0,
        "存在无效计划": candidate["invalid_json_count"] == 0,
        "P95 增幅超过 10%": candidate["p95_ms"] <= baseline["p95_ms"] * 1.1,
    }
    failures = [name for name, ok in tests.items() if not ok]
    if candidate.get("control_errors"):
        failures.append("否定、澄清或普通问答验证未通过")
    if candidate.get("followup_errors"):
        failures.append("连续追问目标、条件或停止行为未通过")
    return dict(passed_gate=not failures, failures=failures)


def plan_features(plan):
    """经校验的计划内，目标与来源组合唯一。忽略局部编号，保留每条依赖的方向。"""
    steps = (plan or {}).get("steps", [])
    nodes = {s["step_id"]: (s["target"], s.get("source_kind", "skill"), s.get("source_id", "")) for s in steps}
    return {("node", v) for v in nodes.values()} | {("edge", nodes[p], nodes[s["step_id"]]) for s in steps for p in s.get("depends_on", [])}


def features(choice):
    return plan_features(choice.plan_json)


def expected_node(row):
    target = "::".join(row[k] for k in ("app_id", "agent_id", "skill"))
    # 只有已审核的标准答案能指定来源，不能把模型本次预测当作标签。
    verified = (row.get("verified_dag") or {}).get("steps", [])
    source = next((s for s in verified if s["target"] == target), row)
    return (target, source.get("source_kind") or "skill", source.get("source_id") or "")


def bundle(rows):
    """两条不同应用的独立验证题分别按并行和先后两种关系组合，绝不计入独立题数量。"""
    for index, a in enumerate(rows):
        if not a["skill"]:
            continue
        b = next((r for r in rows[index + 1 :] if r["app_id"] != a["app_id"] and r["skill"]), None)
        if b:
            left, right = (expected_node(r) for r in (a, b))
            nodes = {("node", left), ("node", right)}
            yield a["question"] + "，同时" + b["question"], nodes
            yield a["question"] + "，然后" + b["question"], nodes | {("edge", left, right)}


async def measure(cfg, agents, weights, checks, problems, quality, previously_fixed):
    from collections import Counter
    from time import perf_counter

    from .routing import select
    from .schemas import Plan, validate

    delays = []
    controls = control_errors = invalid = leaks = hits = slm_calls = 0
    confusion = Counter()

    followups = followup_errors = 0

    async def trial(q, previous=None):
        nonlocal invalid, leaks, slm_calls
        start = perf_counter()
        result = await select(q, agents, cfg, weights, previous=previous)
        delays.append((perf_counter() - start) * 1000)
        invalid += int(result.invalid_plan)
        slm_calls += int(result.routing_tier == "stage2_slm")
        if result.plan_json:
            try:
                validate(Plan.model_validate(result.plan_json), agents)
            except ValueError:
                leaks += 1
        return result

    from app.gateway.dispatching.manager import CONTROL_STATES

    for row in checks:
        result = await trial(row["question"])
        state = CONTROL_STATES.get(row.get("intent"))
        if state:
            controls += 1
            ok = result.state == state and not result.agent and not result.tasks
            control_errors += int(not ok)
            continue
        expected = (row["agent_id"], row["skill"])
        got = (result.agent, result.skill)
        correct_plan = plan_features(row["verified_dag"]) if row.get("verified_dag") else {("node", expected_node(row))}
        if row["app_id"] == result.app and expected == got and result.state in {"skill", "agent"} and features(result) == correct_plan:
            hits += 1
        else:
            confusion[(*expected, *got)] += 1
        # 另计派生的连续追问。使用标准题目标作为起点，避免首问识别错误掩盖继承或终止错误。
        if cfg.inherit and cfg.history_limit and any(a.follow and a.id == expected[0] and a.app == row["app_id"] for a in agents):
            prior = dict(agent=expected[0], skill=expected[1], app=row["app_id"], period="2026年", depth=0)
            follow = await trial("请按季度", prior)
            stop = await trial("取消查询", follow.context())
            followups += 1
            ok = follow.inherited and (follow.agent, follow.skill) == expected and follow.period == prior["period"] and follow.group == "季度"
            followup_errors += int(not ok or stop.state != "cancelled" or bool(stop.agent or stop.tasks))
    f1 = []
    for q, correct in bundle(checks):
        prediction = features(await trial(q))
        f1.append(2 * len(prediction & correct) / (len(prediction) + len(correct)))
    fixed = set()
    for row in problems:
        choice = await trial(row["prompt_messages"][0]["content"])
        if features(choice) == plan_features(row["chosen_dag"]):
            fixed.add(row["sample_id"])
    passed = routed = unverified = application_passed = 0
    for case, ok in quality:
        decision = await trial(case["question"])
        application_passed += int(ok is True)
        match = case_replay.matches(case, decision, checks)
        routed += int(match is True)
        result = await case_replay.verify(case, decision) if ok and match else match
        unverified += int(result is None or ok is None)
        passed += int(ok is True and result is True)
    count = len({p["sample_id"] for p in problems})
    independent = len(checks) - controls
    return dict(
        slm_calls=slm_calls,
        golden_acc=hits / independent if independent else None,
        dag_f1=sum(f1) / max(1, len(f1)),
        quality_application_passed=application_passed,
        quality_route_passed=routed,
        quality_unverified=unverified,
        quality_verified=passed,
        cases_pass_rate=passed / max(1, len(quality)),
        regression_fix_rate=len(fixed) / max(count, 1),
        recurrence_rate=len(previously_fixed - fixed) / max(len(previously_fixed), 1),
        auth_leak_count=leaks,
        invalid_json_count=invalid,
        p95_ms=sorted(delays)[math.ceil(0.95 * len(delays)) - 1] if delays else 0,
        control_errors=control_errors,
        followup_errors=followup_errors,
        totals=dict(controls=controls, followups=followups, golden=independent, dag=len(f1), quality=len(quality), errors=count, derived=len(f1) + 2 * followups),
        fixed=sorted(fixed),
        confusion=[[*k, n] for k, n in confusion.most_common(20)],
    )
