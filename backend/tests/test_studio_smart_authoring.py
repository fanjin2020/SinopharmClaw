"""验证业务技能工坊智能访谈：模糊匹配、候选推荐、动态预检月与自动生成问法规则。"""

import pytest

from app.gateway.skill_studio import authoring
from app.gateway.skill_studio.contracts import Step


def test_fuzzy_matching_auto_selects_clear_winner_and_generates_rules_questions():
    options = [
        {"id": "a1", "version": 1, "name": "人工成本总额", "meaning": "企业月度人力薪酬与福利总支出", "unit": "万元", "groups": ["公司"]},
        {"id": "a2", "version": 1, "name": "营业收入", "meaning": "主营业务销售收入金额", "unit": "万元", "groups": ["公司"]},
    ]
    allowed = {(a["id"], a["version"]): a for a in options}
    # 用户写“人力薪酬支出”而非精确全名“人工成本总额”
    body, comparison = authoring.local_suggestion("按公司看人力薪酬支出，用柱状图展示，做同比", {}, None, options, allowed)
    assert body.steps[0].asset_id == "a1"
    assert body.steps[0].group == "公司"
    assert body.steps[0].chart == "bar"
    assert comparison == "同比"
    assert len(body.rules) >= 2
    assert any("人工成本总额" in q for q in body.questions)


def test_default_preview_month_prefers_closed_through():
    steps = [
        Step(asset_id="a1", version=1, group="", chart="table"),
        Step(asset_id="a2", version=1, group="", chart="table"),
    ]
    allowed = {
        ("a1", 1): {"closed_through": "2026-11"},
        ("a2", 1): {"closed_through": "2026-10"},
    }
    assert authoring._default_preview_month(steps, allowed) == "2026-10"
