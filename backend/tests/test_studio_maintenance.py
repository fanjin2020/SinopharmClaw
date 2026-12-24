"""隔离验证发布标识不随编辑版本漂移，同时保留撤回后的阻断。"""

import pytest
import sqlalchemy as sa
import test_skill_studio as fixtures
from fastapi import HTTPException

from app.gateway.applications import federation, impact, service
from app.gateway.applications.contracts import Knowledge
from app.gateway.skill_studio import assets, execution, release, workflow
from app.gateway.skill_studio.contracts import Apply, Baseline, Case, Decision, Trial
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents
from sinopharm.persistence.studio import assets as registry

hr_data = fixtures.hr_data


@pytest.mark.parametrize("action", ["draft", "scan"])
@pytest.mark.asyncio
async def test_plain_source(hr_data, monkeypatch, action):
    uid, app, _, sf, body = await fixtures.setup(hr_data, monkeypatch)
    async with sf.begin() as db:
        db.add(AgentRow(id="selling", user_id=uid, name="selling", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id="selling", app_id=app, all_members=False))
        ref = await db.scalar(sa.select(registry.c.mapping).where(registry.c.asset_id == body.steps[0].asset_id))
        sid = ref["source_id"]
        before = await service.source_row(db, app, sid)
    body = body.model_copy(update=dict(steps=body.steps[:1], cases=[Case(month="2026-01")], questions=["统计月度经营分析报告"]))
    v = await workflow.save(uid, app, body)
    k = v["id"]
    assert await workflow.save(uid, app, body, k, 1) == v
    trial = Trial(month="2026-01")
    check = await workflow.test(uid, app, k, 1, trial)
    assert check["cells"][0]["value"] == "80"

    async def fake_scanner(*args):
        return "test-only"

    monkeypatch.setattr(release, "scan", fake_scanner)
    ticket = await release.submit(uid, app, k, Apply(revision=1, agent_id="selling", ticket="once", automatic=True))
    for op in ["approve", "publish"]:
        await release.decide("operator", app, ticket["id"], Decision(action=op, epoch=0, reason="隔离演练"), admin=True)

    async def visible():
        async with sf.begin() as db:
            return len(await execution.catalog(db, uid, [app], automatic=True))

    assert await visible() == 1
    assert (await execution.execute(uid, app, "selling", k, trial))["cells"][0]["value"] == "80"
    if action == "draft":
        draft = before["draft"]
        blob = Knowledge(revision=before["revision"], tables=draft["tables"], relations=draft["relations"], metrics=draft["metrics"])
        await service.save_draft(app, sid, blob)
    elif action == "scan":
        await service.learn(app, sid, mode="incremental", revision=before["revision"])
    async with sf.begin() as db:
        after = await service.source_row(db, app, sid)
    same = federation.signature(before["published"]) == federation.signature(after["published"])
    assert same
    assert await visible() == 1
    assert (await execution.execute(uid, app, "selling", k, trial))["cells"][0]["value"] == "80"
    legacy = {**ref, "revision": before["revision"]}
    legacy.pop("contract")
    assert assets.matches_source(legacy, after)
    assert not assets.matches_source(legacy, {**after, "published": {**after["published"], "origin_version": "different"}})
    assert not assets.matches_source(ref, {**after, "config": {**after["config"], "company_map": {"100": "200"}}})
    async with sf.begin() as db:
        summary = await impact.overview(db, after)
        assert summary["bindings"] == 1 and body.title in summary["names"]
        await impact.confirm(db, after, summary["stamp"])
        with pytest.raises(HTTPException) as err:
            await impact.confirm(db, after, "0" * 64)
        assert err.value.status_code == 409
        await release.verify_mapping(db, app, body.model_dump())
        await service._update(db, app, sid, after["revision"], published=None)
    assert await visible() == 0
    with pytest.raises(HTTPException):
        await execution.execute(uid, app, "selling", k, trial)


def test_numbers_and_units():
    spec = Baseline(asset_id="total", group="一组", month="2026-01", unit="元", amount="80", basis="独立核对表")
    sample = dict(cells=[dict(asset_id="total", group="一组", unit="元", state="value", value="80.00")])

    def compare(rows):
        return workflow.reconcile(spec.month, sample, rows, ["total"])

    assert compare([spec])["balanced"]
    assert not compare([])["balanced"]
    for change in [{"unit": "万元"}, {"group": "二组"}, {"month": "2026-02"}]:
        assert not compare([spec.model_copy(update=change)])["balanced"]
    sample["cells"][0]["value"] = "99"
    assert not compare([spec])["balanced"]
    assert not compare([spec.model_copy(update={"tolerance": "18.999999"})])["balanced"]
    assert compare([spec.model_copy(update={"tolerance": "19"})])["balanced"]
    with pytest.raises(HTTPException):
        compare([spec, spec])


def test_confirm_only_exact_intent():
    from app.gateway.skill_studio.followup import change

    assert change("那上个月呢？", "2026-01", ["A"]) == Trial(month="2025-12", companies=["A"])
    assert change("改为公司=B", "2026-01", ["A"]) == Trial(month="2026-01", companies=["B"])
    assert change("公司=61003呢", "2026-01", ["A"]).companies == ["61003"]
    assert change("下月", "2026-12", ["A"]).month == "2027-01"
    assert change("那2026年2月呢", "2026-12", []).month == "2026-02"
    assert change("上个月，按部门分组", "2026-01", ["A"]) is None
    assert change("取消", "2026-01", []) is None


@pytest.mark.asyncio
async def test_required_numbers_before_sharing(hr_data, monkeypatch):
    uid, app, _, sf, body = await fixtures.setup(hr_data, monkeypatch)
    step = body.steps[0]
    async with sf.begin() as db:
        query = registry.c.asset_id == step.asset_id
        original = await db.scalar(sa.select(registry.c.definition).where(query))
        await db.execute(registry.update().where(query).values(definition={**original, "require_balance": True}))
    trial = Trial(month="2026-01")
    body = body.model_copy(update={"steps": [step], "cases": [Case(month=trial.month)]})
    draft = await workflow.save(uid, app, body)
    k = draft["id"]
    first = await workflow.test(uid, app, k, 1, trial)
    assert first["checks"][0]["missing"] == 1 and not first["checks"][0]["passed"]
    cell = first["cells"][0]
    expected = Baseline(asset_id=step.asset_id, month=trial.month, unit=cell["unit"], group=cell["group"], basis="独立核定凭证", amount="80")
    check = await workflow.test(uid, app, k, 1, trial, baselines=[expected])
    assert check["checks"][0]["passed"] and "独立核定凭证" not in str(check["checks"])
    async with sf.begin() as db:
        row = await workflow.owned(db, uid, app, k, 1)
        await workflow.passed(db, row, uid, app)
    original_extract = assets.extract

    async def changed(*args):
        return [(name, state, "99") for name, state, value in await original_extract(*args)]

    monkeypatch.setattr(assets, "extract", changed)
    trial_result = await workflow.test(uid, app, k, 1, trial, baselines=[expected])
    assert not trial_result["checks"][0]["passed"]
    async with sf.begin() as db:
        with pytest.raises(HTTPException):
            await workflow.passed(db, row, uid, app)


def test_impact_matches_removal():
    fields = {"sum": {"enabled": True, "label": "总额"}, "co": {"enabled": True, "label": "公司"}}
    table = {"enabled": True, "fields": fields, "mode": "code", "company_key": "co"}
    published = {"tables": {"cost": table}, "relations": []}
    candidate = {"tables": {"cost": {**table, "fields": {**fields, "sum": {"enabled": False}}}}, "relations": []}
    ops = {"sum": ["aggregate"], "co": ["group"]}
    delta = impact.changes(published, candidate, [("role", "cost", ops)])
    assert delta["withdrawn"] == 1 and delta["changes"]["移除"]["names"] == ["cost.sum"]
    assert impact.retained(published, candidate, "cost", ops) == {"co": ["group"]}
    candidate["tables"]["cost"]["mode"] = "id"
    assert impact.changes(published, candidate, [("role", "cost", ops)])["withdrawn"] == 2
