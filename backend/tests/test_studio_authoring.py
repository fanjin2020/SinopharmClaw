"""验证工坊访谈的结构化建议和试跑参数。"""

import pytest
import test_skill_studio as studio

from app.gateway.skill_studio import authoring
from app.gateway.skill_studio.authoring_model import ModelResult
from app.gateway.skill_studio.contracts import Blueprint, Interview

hr_data = studio.hr_data


def test_authoring_accepts_one_object_after_model_reasoning():
    result = authoring.parse_suggestion('<think>核对了候选指标。</think>\n建议如下：\n```json\n{"comparison":"同比"}\n```')
    assert result.comparison == "同比"
    with pytest.raises(ValueError):
        authoring.parse_suggestion('[{"comparison":"同比"}]')
    with pytest.raises(ValueError):
        authoring.parse_suggestion('{"references": []}')


@pytest.mark.parametrize("instruction,group", [("按销量对月销售额做量价分解", ""), ("使用销量对月销售额按公司做量价分解", "公司")])
def test_local_interview_distinguishes_factor_and_group(instruction, group):
    options = [
        {"id": "amount", "name": "月销售额", "version": 1, "groups": ["公司"]},
        {"id": "units", "name": "销量", "version": 1, "groups": ["公司"]},
    ]
    body, _ = authoring.local_suggestion(instruction, {}, None, options, {})
    amount = next(step for step in body.steps if step.asset_id == "amount")
    assert amount.factor_asset == "units"
    assert amount.group == group


@pytest.mark.asyncio
async def test_local_interview_revises_blueprint_and_proposes_trial_comparison(hr_data, monkeypatch):
    monkeypatch.delenv("SC_STUDIO_MODEL_AUTHORING", raising=False)
    uid, app, _, _, _ = await studio.setup(hr_data, monkeypatch)
    short = await authoring.interview(uid, app, Interview(message="月"))
    assert "写明指标名称" in short["message"]
    first = await authoring.interview(uid, app, Interview(message="按公司看月销售，用折线图，做同比"))
    assert first["comparison"] == "同比"
    initial = Blueprint.model_validate(first["proposal"])
    assert initial.steps[0].chart == "trend"
    latest = await authoring.interview(uid, app, Interview(message="改成柱状图并做环比", current=initial))
    assert latest["mode"] == "PATCH"
    assert latest["comparison"] == "环比"
    revised = Blueprint.model_validate(latest["proposal"])
    assert revised.title == initial.title
    assert revised.steps[0].asset_id == initial.steps[0].asset_id
    assert revised.steps[0].group == "公司"
    assert revised.steps[0].chart == "bar"
    as_policy = await authoring.interview(uid, app, Interview(message="按照制度要求查看月销售，按月展示"))
    assert as_policy["proposal"]["steps"][0]["group"] == ""


@pytest.mark.asyncio
async def test_model_interview_honors_current_authorized_assets(hr_data, monkeypatch):
    uid, app, _, _, body = await studio.setup(hr_data, monkeypatch)
    monkeypatch.setenv("SC_STUDIO_MODEL_AUTHORING", "1")

    async def suggest(*_args):
        return ModelResult(suggestion=authoring.DraftSuggestion(steps=[{"asset_id": "unlisted", "version": 1}], comparison="同比"))

    monkeypatch.setattr(authoring, "advise", suggest)
    answer = await authoring.interview(uid, app, Interview(message="请看同比", current=body))
    assert "不可用" in answer["message"]
    assert "proposal" not in answer

    async def steps_only(*_args):
        return ModelResult(suggestion=authoring.DraftSuggestion(steps=body.steps[:1], comparison="同比"))

    monkeypatch.setattr(authoring, "advise", steps_only)
    new_draft = await authoring.interview(uid, app, Interview(message="请看月销售同比"))
    assert new_draft["source"] == "model"
    assert new_draft["proposal"]["title"] == "月销售分析"
    assert new_draft["proposal"]["purpose"] == "分析月销售，比较同比变化。"
