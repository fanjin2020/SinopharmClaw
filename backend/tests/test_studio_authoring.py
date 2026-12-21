"""验证工坊访谈的结构化建议和试跑参数。"""

import pytest
import test_skill_studio as studio

from app.gateway.skill_studio import authoring
from app.gateway.skill_studio.contracts import Blueprint, Interview

hr_data = studio.hr_data


def test_authoring_accepts_one_object_after_model_reasoning():
    result = authoring.parse_suggestion('<think>核对了候选指标。</think>\n建议如下：\n```json\n{"comparison":"同比"}\n```')
    assert result.comparison == "同比"
    with pytest.raises(ValueError):
        authoring.parse_suggestion('[{"comparison":"同比"}]')
    with pytest.raises(ValueError):
        authoring.parse_suggestion('{"references": []}')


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


@pytest.mark.asyncio
async def test_model_interview_honors_current_authorized_assets(hr_data, monkeypatch):
    uid, app, _, _, body = await studio.setup(hr_data, monkeypatch)
    monkeypatch.setenv("SC_STUDIO_MODEL_AUTHORING", "1")

    async def suggest(*_args):
        return authoring.DraftSuggestion(steps=[{"asset_id": "unlisted", "version": 1}], comparison="同比")

    monkeypatch.setattr(authoring, "_suggest", suggest)
    answer = await authoring.interview(uid, app, Interview(message="请看同比", current=body))
    assert "不可用" in answer["message"]
    assert "proposal" not in answer
