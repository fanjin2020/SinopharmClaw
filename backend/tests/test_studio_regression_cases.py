"""回归仅采集本人完整授权单月的基础单元。独立基准不可由状态快照代替。"""

import pytest
import sqlalchemy as sa
import test_skill_studio as fixtures
from fastapi import HTTPException
from pydantic import ValidationError

from app.gateway.skill_studio import assets, workflow
from app.gateway.skill_studio.contracts import Baseline, Case, Preview, Trial
from sinopharm.persistence.studio import assets as registry

hr_data = fixtures.hr_data
MONTH = "2026-01"


def cell(asset, group, state):
    return dict(asset_id=asset, version=1, group=group, dimension="公司", state=state, value="0" if state == "value" else None, unit="元", kind="base")


@pytest.mark.parametrize(("state", "expected"), [("value", "available"), ("pending", "pending"), ("unavailable", "empty"), ("undefined", "empty")])
def test_regression_snapshot_preserves_zero_and_reason(state, expected):
    cells = [cell("sales", "甲公司", state), dict(cell("sales", "", "undefined"), kind="share")]
    case = workflow.case_candidate(MONTH, cells)
    assert case.expected == expected
    assert [row.state for row in case.states] == [state]
    assert "甲公司" not in case.model_dump_json()
    assert "value" not in case.states[0].model_dump()
    assert Case(month=MONTH).model_dump() == {"month": MONTH, "expected": "available"}


def test_regression_rejects_swapped_or_missing_groups_and_unbound_mixed():
    cells = [cell("a", "甲", "value"), cell("a", "乙", "pending"), cell("b", "甲", "pending")]
    case = workflow.case_candidate(MONTH, cells)
    assert case.expected == "mixed"
    assert workflow.check_case(case, {"cells": cells[::-1]}, [])["passed"]
    for index in (1, 2):
        changed = [dict(c) for c in cells]
        changed[0]["state"], changed[index]["state"] = "pending", "value"
        result = workflow.check_case(case, {"cells": changed}, [])
        assert result["actual"] == "mixed" and not result["passed"]
    assert not workflow.check_case(case, {"cells": cells[:-1]}, [])["passed"]
    with pytest.raises(ValidationError):
        Case(month=MONTH, expected="mixed")
    with pytest.raises(ValidationError):
        Case(month=MONTH, expected="mixed", states=[*case.states, case.states[0]])
    for invalid in ({"companies": ["A"]}, {"comparison": "环比"}, {"end_month": "2026-02"}, {"mode": "synthetic"}):
        with pytest.raises(ValidationError):
            Preview(month=MONTH, regression=True, **invalid)


def test_group_snapshot_does_not_replace_amount_or_unit_checks():
    cells = [cell("sales", "甲", "value"), cell("sales", "乙", "value")]
    sample = {"cells": cells, "required_balance": ["sales"]}
    case = workflow.case_candidate(MONTH, cells)
    first = Baseline(month=MONTH, asset_id="sales", group="甲", unit="元", amount="0", basis="独立凭证")
    second = first.model_copy(update={"group": "乙"})
    assert workflow.check_case(case, sample, [first, second])["passed"]
    assert not workflow.check_case(case, sample, [first])["passed"]
    for change in ({"amount": "1"}, {"unit": "万元"}):
        result = workflow.check_case(case, sample, [first, second.model_copy(update=change)])
        assert result["states_matched"] and not result["passed"]
    changed = [cells[0], dict(cells[1], group="丙")]
    assert not workflow.check_case(case, {"cells": changed}, [])["passed"]


@pytest.mark.asyncio
async def test_only_complete_real_month_can_seed_regression(hr_data, monkeypatch):
    uid, app, _, _, body = await fixtures.setup(hr_data, monkeypatch)
    step = body.steps[0].model_copy(update={"group": "公司", "ranking": "top", "limit": 1})
    draft = await workflow.save(uid, app, body.model_copy(update={"steps": [step]}))

    async def sample(plan, month):
        return [("甲", "value", "20"), ("乙", "value", "0")]

    monkeypatch.setattr(assets, "extract", sample)
    args = uid, app, draft["id"], 1
    ordinary = await workflow.test(*args, Trial(month=MONTH))
    assert not ordinary.get("case_candidate")
    complete = await workflow.test(*args, Trial(month=MONTH), regression=True)
    assert len(complete["case_candidate"]["states"]) == 2
    assert not complete["export_allowed"]
    assert [c["value"] for c in complete["cells"]] == ["20", "0"]


@pytest.mark.asyncio
async def test_other_asset_baseline_cannot_substitute_for_required_asset(hr_data, monkeypatch):
    uid, app, _, sf, body = await fixtures.setup(hr_data, monkeypatch)
    first, second = body.steps
    async with sf.begin() as db:
        where = registry.c.asset_id == second.asset_id
        original = await db.scalar(sa.select(registry.c.definition).where(where))
        await db.execute(registry.update().where(where).values(definition={**original, "require_balance": True}))

    async def sample(snapshots):
        return {(month, p.info["id"]): [("", "value", "0")] if p.step.asset_id == first.asset_id else [("", "pending", None)] for month, plans in snapshots.items() for p in plans}

    monkeypatch.setattr(assets, "extract_all", sample)
    draft = await workflow.save(uid, app, body)
    trial = Trial(month=MONTH)
    preview = await workflow.test(uid, app, draft["id"], 1, trial)
    case = Case.model_validate(preview["case_candidate"])
    updated = body.model_copy(update={"cases": [case]})
    await workflow.save(uid, app, updated, draft["id"], 1)
    baseline = Baseline(month=MONTH, asset_id=first.asset_id, unit=preview["cells"][0]["unit"], amount="0", basis="独立凭证")
    result = await workflow.test(uid, app, draft["id"], 2, trial, baselines=[baseline])
    assert result["checks"][0]["matched"] == 1
    assert result["unverified_assets"] == [second.asset_id]
    async with sf.begin() as db:
        row = await workflow.owned(db, uid, app, draft["id"], 2)
        with pytest.raises(HTTPException) as err:
            await workflow.passed(db, row, uid, app)
        assert err.value.status_code == 409
