"""工单对照只使用可见绑定与当次送审快照。"""

import pytest
import sqlalchemy as sa
import test_skill_studio as studio

from app.gateway.skill_studio import release, review_summary, workflow
from app.gateway.skill_studio.contracts import Apply, Baseline, Case, Decision, Trial
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents
from sinopharm.persistence.studio import bindings, events, reviews, versions

hr_data = studio.hr_data


def test_only_known_months_and_assets_enter_regression_summary():
    body = dict(cases=[dict(month="2026-01")], steps=[dict(asset_id="sales")])
    check = dict(month="2026-01", passed=False, matched_assets=["other"], compared=True, matched=0, missing=1, actual="value", basis=["私有台账摘要"], group="分组原文")
    assert review_summary._checks([check], body) == [dict(month="2026-01", passed=False, matched=0, missing=1)]
    assert review_summary._checks([dict(check, month="2026-02")], body) is None
    assert review_summary._checks([dict(check, passed="false")], body) is None


async def submitted(hr_data, monkeypatch):
    uid, app, _, sf, body = await studio.setup(hr_data, monkeypatch)

    async def verified(*args):
        return "test-only"

    monkeypatch.setattr(release, "scan", verified)
    async with sf.begin() as db:
        db.add(AgentRow(id="selling", user_id=uid, name="selling", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id="selling", app_id=app, all_members=False))
    trial = Trial(month="2026-01")
    body = body.model_copy(update={"steps": body.steps[:1], "cases": [Case(month=trial.month)]})
    key = (await workflow.save(uid, app, body))["id"]
    sample = await workflow.test(uid, app, key, 1, trial)
    first = await release.submit(uid, app, key, Apply(revision=1, agent_id="selling", ticket="secret-once"))
    for action in ("approve", "publish"):
        await release.decide("operator", app, first["id"], Decision(action=action, reason="核验通过"), admin=True)
    # V2 未送审。对照必须使用绑定的 V1，不能读取紧邻的私有修订。
    await workflow.save(uid, app, body.model_copy(update={"title": "未送审的私有修订"}), key, 1)
    change = body.model_copy(update={"title": "销售简报", "cases": [Case.model_validate(sample["case_candidate"])]})
    await workflow.save(uid, app, change, key, 2)
    aid = change.steps[0].asset_id
    independent = Baseline(month=trial.month, asset_id=aid, unit=sample["cells"][0]["unit"], amount="80", basis="独立台账")
    await workflow.test(uid, app, key, 3, trial, baselines=[independent])
    candidate = await release.submit(uid, app, key, Apply(revision=3, agent_id="selling", ticket="secret-again", automatic=True))
    # 申请后又试跑，不应覆盖申请时的数值核验结果。
    await workflow.test(uid, app, key, 3, trial)
    return sf, uid, app, aid, candidate["id"]


@pytest.mark.asyncio
async def test_filtered_page_uses_the_visible_binding_and_original_evidence(hr_data, monkeypatch):
    sf, uid, app, aid, rid = await submitted(hr_data, monkeypatch)
    async with sf() as db:
        meta = {}
        (row,) = await release.queue(db, uid, app, {"author"}, state="pending", search=rid, meta=meta)
        assert meta == {"count": 1}
        assert row["revision"] == 3 and row["automatic"] and row["own"]
        assert row["baseline"]["revision"] == 1 and row["baseline"]["live"] and not row["baseline"]["automatic"]
        assert row["baseline"]["asset_names"] == ["月销售"]
        assert row["baseline"]["asset_details"] == row["asset_details"] == [dict(definition="当期确认营业额", unit="元", require_balance=False)]
        assert row["compared"] == 1
        assert row["checks"] == [dict(month="2026-01", passed=True, compared=1, missing=0, matched=1, states_matched=True, matched_assets=[aid])]
        assert "affected_subscriptions" not in row
        for text in ("未送审的私有修订", "group_key", "basis", "独立台账", "secret-again", "evidence", "source_id", "person_key"):
            assert text not in str(row)
        assert not await release.queue(db, "someone", app, {"author"}, meta=meta)
        assert meta == {"count": 0}
        assert not await release.queue(db, uid, app, set(), meta=meta)


@pytest.mark.asyncio
async def test_independent_reviewer_legacy_evidence_and_other_binding(hr_data, monkeypatch):
    sf, uid, app, _, rid = await submitted(hr_data, monkeypatch)
    async with sf.begin() as db:
        # 审核人可核准申请口径，但没有取得作者的业务数据或字段映射。
        (visible,) = await release.queue(db, "operator", app, {"review"}, state="pending")
        assert not visible["own"] and visible["baseline"]["revision"] == 1
        assert visible["checks"][0]["passed"] and visible["body"]["title"] == "销售简报"
        for text in ("group_key", "basis", "proof", "source_id", "secret-again", "未送审的私有修订"):
            assert text not in str(visible)
        submit = sa.and_(events.c.target == rid, events.c.operation == "submit")
        event = await db.scalar(sa.select(events.c.details).where(submit))
        await db.execute(events.update().where(submit).values(details={**event, "evidence": "different"}))
        (mismatch,) = await release.queue(db, "operator", app, {"publish"}, state="pending")
        assert "checks" not in mismatch
        await db.execute(events.update().where(submit).values(details={"compared": 4}))
        await db.execute(bindings.update().where(bindings.c.app_id == app).values(enabled=False, revoked=True))
        (withdrawn,) = await release.queue(db, "operator", app, {"review"}, state="pending")
        assert withdrawn["revoked"] and "baseline" not in withdrawn
        await db.execute(bindings.update().where(bindings.c.app_id == app).values(revoked=False))
        (retired,) = await release.queue(db, uid, app, {"author"}, state="pending")
        assert not retired["baseline"]["live"] and retired["compared"] == 4 and "checks" not in retired
        await db.execute(reviews.update().where(reviews.c.status == "published").values(agent_id="another-agent"))
        (mismatch,) = await release.queue(db, uid, app, {"author"}, state="pending")
        assert "baseline" not in mismatch
        await db.execute(bindings.delete().where(bindings.c.app_id == app))
        await db.execute(events.update().where(submit).values(details={}))
        (fresh,) = await release.queue(db, uid, app, {"author"}, state="pending")
        assert fresh["baseline"] is None and fresh.get("compared") is None
        await db.execute(reviews.update().where(reviews.c.id == rid).values(author="other-author"))
        assert not await release.queue(db, "other-author", app, {"author"}, state="pending")
        await db.execute(reviews.update().where(reviews.c.id == rid).values(author=uid))
        await db.execute(versions.update().where(versions.c.revision == 3).values(body={"secret": "旧格式原文"}))
        (hidden,) = await release.queue(db, "operator", app, {"review"}, state="pending")
        assert hidden["content_restricted"] and "旧格式原文" not in str(hidden) and "checks" not in hidden
        await db.execute(versions.update().where(versions.c.revision == 3).values(app_id="other-app"))
        assert not await release.queue(db, uid, app, {"author"}, state="pending")
