"""核对制度归档、历史版本复核和三人签批。"""

import pytest
from fastapi import HTTPException
from test_skill_studio import hr_data as hr_data
from test_skill_studio import setup

from app.gateway.skill_studio import delivery, release, workflow
from app.gateway.skill_studio.contracts import Apply, Case, Decision, Reference, Trial
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import app_agents


@pytest.mark.asyncio
async def test_archive_retains_history_and_withdrawal_blocks_it(hr_data, monkeypatch):
    uid, app, _, sf, body = await setup(hr_data, monkeypatch)
    ref = Reference(dataset="policy", document="current", edition="年度制度", valid_from="2026-01", valid_until="2026-12")
    await delivery.register("admin", app, ref, True)

    async def verified(*args):
        return "policy"

    async def citation(*args):
        return dict(title=ref.edition, page=1, fingerprint=ref.document)

    monkeypatch.setattr(release, "scan", verified)
    monkeypatch.setattr(delivery, "lookup", citation)
    monkeypatch.setenv("SC_STUDIO_SEPARATE_REVIEWER", "1")
    agent = "archive-demo"
    async with sf.begin() as db:
        db.add(AgentRow(id=agent, user_id=uid, name=agent, config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id=agent, app_id=app, all_members=False))
    body = body.model_copy(update={"steps": body.steps[:1], "cases": [Case(month="2026-01")], "references": [ref]})
    draft = await workflow.save(uid, app, body)
    key = draft["id"]

    async def submit(revision):
        await workflow.test(uid, app, key, revision, Trial(month="2026-01"))
        ticket = await release.submit(uid, app, key, Apply(revision=revision, agent_id=agent, ticket=f"review-{revision}"))
        await release.decide("reviewer", app, ticket["id"], Decision(action="approve", reason="审核通过", epoch=revision - 1), admin=True)
        return ticket["id"]

    rid = await submit(1)
    publish = Decision(action="publish", reason="发布通过", epoch=0)
    with pytest.raises(HTTPException) as rejected:
        await release.decide("reviewer", app, rid, publish, admin=True)
    assert rejected.value.status_code == 403
    await release.decide("publisher", app, rid, publish, admin=True)
    first = await release.bound(uid, app, agent, key)
    history = dict(review_id=first["review_id"], release_epoch=first["release_epoch"], month="2026-01", end_month="2026-02")

    updated = body.model_copy(update={"title": "经营分析新版", "references": []})
    await workflow.save(uid, app, updated, key, 1)
    second_rid = await submit(2)
    await release.decide("publisher", app, second_rid, publish.model_copy(update={"epoch": 1}), admin=True)
    assert (await release.bound(uid, app, agent, key))["body"]["title"] == updated.title

    await delivery.register("admin", app, ref, False, archived=True)
    async with sf() as db:
        assert await delivery.directory(db, app) == []
        assert (await delivery.registry(db, app))[0]["status"] == "archived"
        retained = await release.resolve(db, uid, app, agent, key, history=history)
        assert retained["stamp"] == first["stamp"] and retained["body"]["title"] == body.title
        with pytest.raises(HTTPException):
            await release.resolve(db, uid, app, agent, key, history={**history, "month": "2026-02", "end_month": "2027-01"})

    await delivery.register("admin", app, ref, False)
    async with sf() as db:
        assert (await delivery.registry(db, app))[0]["status"] == "revoked"
        assert await delivery.directory(db, app, history=True) == []
        with pytest.raises(HTTPException) as blocked:
            await release.resolve(db, uid, app, agent, key, history=history)
        assert blocked.value.status_code == 409
