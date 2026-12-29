"""追问只有在整句条件都能兑现时才允许签发一次性确认号。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_skill_studio as fixtures
from fastapi import HTTPException

from app.gateway.skill_studio import access, assets, followup, release
from app.gateway.skill_studio.contracts import Trial
from app.gateway.skill_studio.slots import Clarification

hr_data = fixtures.hr_data
UNITS = [SimpleNamespace(name="甲公司", code="A"), SimpleNamespace(name="乙公司", code="B")]
PREVIOUS = dict(month="2026-01", end_month="2026-03", comparison="环比", companies=["A", "B"])


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("只看甲公司，改到2025年十一月至2026年1月，同比", Trial(month="2025-11", end_month="2026-01", companies=["A"], comparison="同比")),
        ("环比，2026年第二季度，只看乙公司", Trial(month="2026-04", end_month="2026-06", companies=["B"], comparison="环比")),
        ("改为上个月，只看 公司=B，取消比较", Trial(month="2025-12", companies=["B"])),
        ("只看甲公司和乙公司，同比", Trial(month="2026-01", end_month="2026-03", companies=["A", "B"], comparison="同比")),
        ("乙公司，改为2026-01同比", Trial(month="2026-01", companies=["B"], comparison="同比")),
        ("只看甲公司，与去年同期对比", Trial(month="2026-01", end_month="2026-03", companies=["A"], comparison="同比")),
        ("公司=A 公司=B 2026-02至2026-04环比", Trial(month="2026-02", end_month="2026-04", companies=["A", "B"], comparison="环比")),
    ],
)
def test_compound_conditions_are_independent_of_order(question, expected):
    assert followup.change(question, **PREVIOUS, organizations=UNITS) == expected


def test_ambiguous_name_is_never_reduced_to_a_partial_scope():
    with pytest.raises(Clarification) as pending:
        followup.change("改为上月，只看乙公司，同比", **PREVIOUS, organizations=[*UNITS, SimpleNamespace(name="乙公司", code="B2")])
    assert pending.value.card["choices"] == ["B", "B2"]


def test_adding_companies_is_not_treated_as_replacing_the_existing_list():
    with pytest.raises(Clarification):
        followup.change("上月，增加公司=B", month="2026-02", companies=["A"])


@pytest.mark.asyncio
async def test_year_reference_requires_a_choice_and_full_sentence_recheck(hr_data, monkeypatch):
    uid, app, _, _, body = await fixtures.setup(hr_data, monkeypatch)
    recent = dict(previous=dict(**PREVIOUS, stamp="v"), ctx=dict(app=app, agent="agent", skill="studio-demo"), proof="source", reference="agent", title=body.title)
    monkeypatch.setattr(followup, "recent", AsyncMock(return_value=recent))
    monkeypatch.setattr(release, "resolve", AsyncMock(return_value=dict(stamp="v", body=body.model_dump())))
    monkeypatch.setattr(access, "policy", AsyncMock(return_value=([], UNITS)))
    prepare = AsyncMock(return_value=([], "scope"))
    monkeypatch.setattr(assets, "prepare", prepare)

    async def suggest(text, adjusted=None):
        return await followup.suggest(uid, followup.FollowUp(thread="thread", text=text, adjusted=adjusted), 3)

    sentence = "只看甲公司，改到去年同期"
    pending = await suggest(sentence)
    assert pending["state"] == "clarify" and pending["kind"] == "year_reference" and not pending["proof"]
    assert pending["previous_end_month"] == "2026-03"
    assert len(pending["alternatives"]) == 2
    for unresolved in ("只看甲公司，排除骨干，同比", "上个月，按部门分组", "同比，环比", "上月，2026-02", "只看甲公司和未知公司", "只看甲公司，改到去年同期，限研发人员"):
        card = await suggest(unresolved, adjusted=Trial(month="2026-02"))
        assert card["state"] == "clarify" and not card["proof"]
    assert await suggest("解释一下同比的含义") is None
    assert (await suggest("2026 年 2 月，只看甲公司，限研发人员"))["unresolved"] == "限研发人员"
    prepare.assert_not_awaited()

    assert (await suggest("甲公司同比"))["companies"] == ["A"]

    for option, period, comparison in zip(pending["alternatives"], ["2025-01至2025-03", "2026-01至2026-03"], ["环比", "同比"], strict=True):
        revised = sentence.replace(pending["term"], option["replacement"])
        unresolved = await suggest(revised + "，限研发人员")
        assert unresolved["state"] == "clarify" and not unresolved["proof"]
        card = await suggest(revised)
        assert card["state"] == "confirm" and card["companies"] == ["A"]
        # 空计划没有关账证据，统计期间和基期都不能默认显示已关账。
        availability = card["availability"]
        assert availability["state"] == "unknown" and availability["latest_closed"] is None
        assert [p["baseline"] for p in availability["periods"]] == [False] * 3 + [True] * 3
        assert (card["month"], card["end_month"], card["comparison"]) == (*period.split("至"), comparison)
        command = f"/studio-confirm {card['proof']} {period}{comparison} 公司=A"
        with pytest.raises(HTTPException):
            await followup.confirm(uid, "thread", "", command.replace("公司=A", "公司=B"), 3)
        choice = await followup.confirm(uid, "thread", "", command, 3)
        assert choice.continuation[0] == Trial(month=period[:7], end_month=period[-7:], comparison=comparison, companies=["A"])
