"""访谈与执行共用呈现口径。仅同步能逐字认出的生成文案，手写冲突留给作者处理。"""

import re

from .contracts import Blueprint
from .interview_ranking import ranking_mentions

_LABELS = {"title": "标题", "purpose": "目的", "rules": "呈现规则", "questions": "示例问题"}
_PERIOD_RULE = "明确列示统计期间、数据单位、口径版本与结账状态。"
_CHART_NAMES = {"柱状图": "bar", "饼图": "pie", "折线图": "trend", "趋势图": "trend", "双轴图": "dual", "堆叠图": "stacked", "正负图": "diverging", "表格": "table"}
_CHART_RULE = re.compile(r"(?:必须使用|必须用|只能用|一律使用|只用|采用|使用)\s*(" + "|".join(_CHART_NAMES) + ")")


def _comparison_rule(comparison):
    return f"重点说明{comparison}增减额与变化幅度，缺数月份不补零。"


def _saved_comparison(data):
    # 比较是试跑参数。持续编辑时从生成文案恢复上次的长期口径，避免试跑覆盖它。
    for comparison in ("同比", "环比"):
        if _comparison_rule(comparison) in data.get("rules", []):
            return comparison
    for q in data.get("questions", []):
        if match := re.fullmatch(r"看看.+的(同比|环比|月度)变化", q):
            return "" if match[1] == "月度" else match[1]
    return None


def _generated(steps, allowed, comparison):
    names = [allowed[(s.asset_id, s.version)]["name"] for s in steps]
    primary = names[0]
    rules = [_PERIOD_RULE]
    if comparison:
        rules.append(_comparison_rule(comparison))
    descriptions = []
    for step, name in zip(steps, names, strict=True):
        description = ("按" + step.group if step.group else "") + "分析" + name
        if step.ranking:
            rank = f"{'前' if step.ranking == 'top' else '后'}{step.limit}名"
            rule = f"按{step.group}突出展示{rank}变化。"
            if rule not in rules:
                rules.append(rule)
            description += "的" + rank
        descriptions.append(description)
    purpose = "、".join(descriptions)
    if len(purpose) > 580:
        purpose = "分析" + "、".join(names)
    questions = [f"查一下上月{primary}", f"看看{primary}的{comparison or '月度'}变化"]
    if steps[0].group:
        questions.append(f"按{steps[0].group}对比{primary}")
    return dict(
        title=primary[:78] + "分析",
        purpose=purpose + (f"，比较{comparison}变化。" if comparison else "。"),
        rules=[text for text in rules if len(text) <= 80],
        questions=[text for text in questions if len(text) <= 80],
    )


def synchronize(current, steps, allowed, comparison, *, manual_fields=()):
    old = current.model_dump() if current else {}
    previous = _saved_comparison(old)
    before = _generated(current.steps, allowed, previous) if current and current.steps else {}
    after = _generated(steps, allowed, previous if comparison is None else comparison)
    result = {**old, "steps": steps}
    for key, generated in after.items():
        value = old.get(key)
        if key in manual_fields and (value or key in ("rules", "questions")):
            continue
        if not value or value == before.get(key):
            result[key] = generated
        elif key in ("rules", "questions") and before:
            # 混合列表逐条保留非模板内容，不能靠字符串替换改动作者写的阈值和条件。
            prior = before[key]
            if any(text in prior for text in value):
                custom = [text for text in value if text not in prior]
                limit = 10 if key == "rules" else 8
                if len(custom) + len(generated) > limit:
                    raise ValueError("自动同步后将超出文案数量限制，请先整理规则或示例问题。")
                result[key] = [*generated, *custom]
    return Blueprint.model_validate(result)


def text_conflicts(body: Blueprint, comparison=None) -> dict[str, str]:
    """校验确定的冲突，未指定长期比较时允许保留多种手写问法。"""
    ranks = {(s.ranking, s.limit) for s in body.steps if s.ranking}
    charts = {s.chart for s in body.steps}
    if comparison is None:
        comparison = _saved_comparison(body.model_dump())
    found = {}
    for field, label in _LABELS.items():
        lines = getattr(body, field)
        for text in [lines] if isinstance(lines, str) else lines:
            positive = re.sub(r"(?:关闭|取消|不要|去掉|不做|不需要|不再|不)\s*(?:同比|环比|使用|采用)", "", text)
            if set(ranking_mentions(text)) - ranks:
                found[field] = f"{label}中的排名与当前步骤不一致，请核对后手动修改。"
            elif comparison is not None and set(re.findall("同比|环比", positive)) - {comparison}:
                found[field] = f"{label}中的比较方式与当前口径不一致，请核对后手动修改。"
            elif any(_CHART_NAMES[name] not in charts for name in _CHART_RULE.findall(positive)):
                found[field] = f"{label}中的图表与当前步骤不一致，请核对后手动修改。"
    return found


def publication_conflicts(body: Blueprint) -> list[str]:
    return list(text_conflicts(body).values())


def execution_guidance(body: Blueprint, comparison: str) -> dict:
    """试跑和调度始终按本次确认的比较执行，不改动草稿或已经发布的版本。"""
    purpose = re.sub(r"，比较(?:同比|环比)变化。$", f"，比较{comparison}变化。" if comparison else "。", body.purpose)
    generated = {_comparison_rule(c) for c in ("同比", "环比")}
    rules = [text for text in body.rules if text not in generated]
    if comparison:
        rules.append(_comparison_rule(comparison))
    # 保留手写规则里其他约束，不把带阈值的同比要求直接改成环比。
    rules.append(f"本次仅按{comparison}展示变化，其他比较要求不适用。" if comparison else "本次不做期间对比，不执行与比较有关的展示要求。")
    return {"title": body.title, "purpose": purpose, "rules": rules}
