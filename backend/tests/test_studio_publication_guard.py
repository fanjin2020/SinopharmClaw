"""在提审和上线边界阻止旧文案与新口径混用，已发布版本的执行说明只跟随本次选择。"""

import pytest
from fastapi import HTTPException

from app.gateway.skill_studio import authoring, release
from app.gateway.skill_studio.interview_sync import execution_guidance


def test_publication_and_one_off_comparison_are_independent():
    catalog = {"id": "sales", "version": 1, "name": "月销售", "groups": ["公司"], "unit": "元", "meaning": "月销售汇总", "closed_through": "2026-10"}
    body, _ = authoring.local_suggestion("按公司看月销售，前五名，同比", {}, None, [catalog], {("sales", 1): catalog})
    saved = body.model_dump()
    release._check_publication(saved)
    guidance = execution_guidance(body, "环比")
    assert any("环比" in rule for rule in guidance["rules"])
    assert not any("同比" in rule for rule in guidance["rules"])
    assert body.model_dump() == saved
    for text in ("只看前十名", "比较环比变化"):
        with pytest.raises(HTTPException) as error:
            release._check_publication({**saved, "rules": [*saved["rules"], text]})
        assert error.value.status_code == 422
        assert "呈现规则" in error.value.detail
