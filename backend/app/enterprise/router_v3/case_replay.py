"""离线门禁只按本人已通过的用例和独立审核的目标重放，不参与线上旁路。"""

from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

CONTROLS = {"拒绝": {"denied", "refused"}, "澄清": {"clarify", "ambiguous", "skill_ambiguous"}, "取消": {"cancelled"}}


def matches(case, choice, checks):
    """缺少唯一审核目标时返回未知，避免把同应用内任意选路算为命中。"""
    if choice.invalid_plan or choice.tasks or (choice.app and choice.app != case["app_id"]):
        return False
    if case["expected"] in CONTROLS:
        return choice.state in CONTROLS[case["expected"]] and not (choice.agent or choice.skill or features_present(choice))
    targets = {(r["agent_id"], r["skill"]) for r in checks if r["app_id"] == case["app_id"] and r["question"].strip() == case["question"].strip() and r["agent_id"] and r["skill"]}
    if len(targets) != 1:
        return None
    if choice.state != "skill" or choice.app != case["app_id"] or (choice.agent, choice.skill) not in targets:
        return False
    if choice.plan_json:
        steps = choice.plan_json.get("steps", [])
        return len(steps) == 1 and steps[0].get("target") == "::".join([choice.app, choice.agent, choice.skill])
    return True


def features_present(choice):
    return bool((choice.plan_json or {}).get("steps"))


async def verify(case, choice):
    """只读复核工坊技能，自动调度授权、来源限制和版本复核沿用工坊正式执行器。"""
    if case["expected"] in CONTROLS:
        return True
    if not choice.skill.startswith("studio-"):
        return None
    from app.gateway.skill_studio import execution, release, slots
    from app.gateway.skill_studio.contracts import Blueprint

    uid, app = case["owner"], case["app_id"]
    key = choice.skill.removeprefix("studio-")
    try:
        binding = await release.bound(uid, app, choice.agent, key, automatic=True)
        trial = await slots.preflight(uid, app, Blueprint.model_validate(binding["body"]), case["question"])
        data = await execution.execute(uid, app, choice.agent, key, trial, stamp=binding["stamp"], automatic=True)
        if data.get("mode") != "live" or data["status"] != "complete":
            return False
        if case["expected"] == "可回答":
            return bool(data["cells"])
        if len(data["cells"]) != 1:
            return None
        value = Decimal(data["cells"][0]["value"])
        return bool(value.is_finite() and abs(value - Decimal(case["expected"])) <= Decimal(case["tolerance"]))
    except (HTTPException, TimeoutError, ValueError, InvalidOperation):
        return None
