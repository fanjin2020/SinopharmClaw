"""核对制度归档、历史版本复核和三人签批。"""

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from test_skill_studio import fixtures, setup
from test_skill_studio import hr_data as hr_data

from app.gateway.skill_studio import delivery, release, workflow
from app.gateway.skill_studio.contracts import Apply, Case, Decision, Reference, Trial
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents


@pytest.mark.asyncio
async def test_revocation_migration_preserves_existing_denials(tmp_path):
    import asyncio

    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from sinopharm.persistence import bootstrap

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'retirement.db').as_posix()}")
    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        await asyncio.to_thread(command.downgrade, cfg, "0075_studio_archive")
        async with engine.begin() as db:
            await db.exec_driver_sql(
                "INSERT INTO sc_studio_bindings (id,created_at,app_id,draft_id,agent_id,review_id,epoch,enabled) VALUES "
                "('inactive',CURRENT_TIMESTAMP,'app','draft-a','agent','review-a',2,0),"
                "('running',CURRENT_TIMESTAMP,'app','draft-b','agent','review-b',1,1)"
            )
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        async with engine.connect() as db:
            states = (await db.exec_driver_sql("SELECT id, enabled, revoked FROM sc_studio_bindings ORDER BY id")).all()
            assert states == [("inactive", 0, 1), ("running", 1, 0)]
    finally:
        await engine.dispose()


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

    current = await release.bound(uid, app, agent, key)
    snapshot = dict(review_id=current["review_id"], release_epoch=current["release_epoch"], month="2026-01")
    async with sf.begin() as db:
        await db.execute(app_agents.update().where(app_agents.c.agent_id == agent).values(all_members=True))
    async with sf() as db:
        assert (await release.resolve(db, uid, app, agent, key, history=snapshot))["stamp"] == current["stamp"]
        with pytest.raises(HTTPException):
            await release.resolve(db, uid, app, agent, key)

    retire = Decision(action="disable", epoch=2, reason="按计划退役")
    await release.decide("publisher", app, second_rid, retire, admin=True)
    async with sf() as db:
        assert (await release.resolve(db, uid, app, agent, key, history=snapshot))["stamp"] == current["stamp"]
        assert (await release.resolve(db, uid, app, agent, key, history={"month": snapshot["month"]}))["stamp"] == current["stamp"]
    await release.decide("publisher", app, second_rid, Decision(action="revoke", epoch=3, reason="安全撤销"), admin=True)
    async with sf() as db:
        with pytest.raises(HTTPException) as revoked:
            await release.resolve(db, uid, app, agent, key, history=snapshot)
        assert revoked.value.status_code == 403


@pytest.mark.asyncio
async def test_retired_studio_exports_only_original_authorized_answer(hr_data, monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import reportlab
    from _router_auth_helpers import make_authed_test_app
    from httpx import ASGITransport, AsyncClient
    from langchain_core.messages import HumanMessage

    from app.gateway import services
    from app.gateway.organization import result_scope
    from app.gateway.routers import thread_runs
    from app.gateway.skill_studio import access, assets, execution
    from app.gateway.skill_studio import charts as studio_charts
    from app.gateway.skill_studio.contracts import Asset, Blueprint
    from sinopharm.persistence.agents.base import parse_agent_config
    from sinopharm.persistence.governance import fields
    from sinopharm.runtime import RunStatus
    from sinopharm.runtime.events.store.memory import MemoryRunEventStore
    from sinopharm.runtime.runs.manager import EditReplayVisibility
    from sinopharm.tools.hr_routing import visible_text
    from sinopharm.tools.skill_plan import PlanQuery, render_studio_report

    rasterize = studio_charts.image
    fixture_font = Path(reportlab.__file__).with_name("fonts") / "Vera.ttf"

    def rasterize_with_fixture_font(spec):
        # CI 镜像没有业务中文字体。只为图像绘制提供固定测试字体，正文仍用正常配置。
        with monkeypatch.context() as env:
            env.setenv("SC_REPORT_FONT", str(fixture_font))
            return rasterize(spec)

    monkeypatch.setattr(studio_charts, "image", rasterize_with_fixture_font)
    uid, app, sid, sf, _ = await fixtures.base.prepare_app(hr_data)
    await fixtures.fixtures.grant_resources(sf, app, sid, [uid], ["personnel_records"])
    agent = "export-demo"
    async with sf.begin() as db:
        role, permissions = (await db.execute(sa.select(fields.c.role_id, fields.c.permissions).where(fields.c.source_id == sid))).one()
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions={key: [*value, "export"] for key, value in permissions.items()}))
        db.add(AgentRow(id=agent, user_id=uid, name=agent, config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id=agent, app_id=app, all_members=False))
    await access.grant("admin", app, role, ["author"])
    asset = await assets.register("admin", app, Asset(name="营业额", meaning="确认营业收入", source_id=sid, metric="营业额", allow_export=True))
    body = Blueprint(title="经营简报", purpose="已核验的营业额", steps=[{"asset_id": asset["id"], "version": 1, "group": "公司", "chart": "bar"}], cases=[Case(month="2026-01")])
    key = (await workflow.save(uid, app, body))["id"]
    await workflow.test(uid, app, key, 1, Trial(month="2026-01"))

    async def scan(*args):
        return "policy"

    monkeypatch.setattr(release, "scan", scan)
    ticket = await release.submit(uid, app, key, Apply(revision=1, agent_id=agent, ticket="export-demo"))
    for action in ("approve", "publish"):
        await release.decide("publisher", app, ticket["id"], Decision(action=action, reason="测试核验"), admin=True)

    message = HumanMessage(content=f"/studio-{key} 2026-01")
    user = hr_data[0]["branch"]
    choice = await execution.manual(SimpleNamespace(state=SimpleNamespace(user=user)), message.content, "")
    config = parse_agent_config({"database_capabilities": {"export_formats": ["pdf"]}}, agent)
    config._application_id = app

    async def resolve(**kwargs):
        return config

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    prepared = await execution.prepare(choice, uid, "archive-thread", message)
    await result_scope.freeze("archive-run", "archive-thread", uid, choice.reference, app, config=config, studio=prepared.studio)
    receipt = json.loads(await prepared.query([PlanQuery(action="metric", step_id="s1")], "archive-run"))
    assert receipt["export_allowed"]
    charts = receipt["charts"]
    assert charts and charts[0]["kind"] == "bar"
    text = visible_text(render_studio_report(receipt, ["s1"]))
    await release.decide("publisher", app, ticket["id"], Decision(action="disable", reason="已退役", epoch=1), admin=True)
    await result_scope.authorize_history("archive-thread", uid, run_id="archive-run", export=True, report_text=text, report_format="pdf", report_charts=charts)
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("archive-thread", uid, run_id="archive-run", export=True, report_text=text, report_format="xlsx", report_charts=charts)
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("archive-thread", uid, run_id="archive-run", export=True, report_text=text, report_format="pdf", report_charts=[])

    events = MemoryRunEventStore()
    for message_id, specs in (("original", charts), ("tampered", [])):
        await events.put(
            thread_id="archive-thread",
            run_id="archive-run",
            event_type="llm.ai.response",
            category="message",
            content={"id": message_id, "type": "ai", "content": text, "additional_kwargs": {"studio_evidence": True, "export_allowed": True, "studio_charts": specs}},
            metadata={"caller": "lead_agent"},
        )
    gateway = make_authed_test_app(user_factory=lambda: user)
    gateway.include_router(thread_runs.router)
    gateway.state.run_event_store = events
    manager = gateway.state.run_manager = AsyncMock()
    manager.list_successful_regenerate_sources.return_value = set()
    manager.list_edit_replay_visibility.return_value = EditReplayVisibility()
    manager.get.return_value = SimpleNamespace(thread_id="archive-thread", user_id=uid, assistant_id=choice.reference, status=RunStatus.success)
    async with AsyncClient(transport=ASGITransport(app=gateway), base_url="http://test") as client:
        url = "/api/threads/archive-thread/report"
        params = {"message_id": "original", "format": "pdf"}
        response = await client.get(url, params=params)
        assert response.status_code == 200 and response.content.startswith(b"%PDF-")
        assert b"/Subtype /Image" in response.content
        assert (await client.get(url, params={**params, "message_id": "tampered"})).status_code == 403
        await release.decide("publisher", app, ticket["id"], Decision(action="revoke", reason="安全撤销", epoch=2), admin=True)
        assert (await client.get(url, params=params)).status_code == 403
