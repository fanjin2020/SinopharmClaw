"""固定订阅只允许在本人当次授权的同一组公司和部门中读取。"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
import test_semantic_analysis as fixtures
from fastapi import HTTPException
from pydantic import ValidationError

from app.gateway import scheduled_task_validation as schedule
from app.gateway.skill_studio import subscriptions as sub
from app.gateway.skill_studio.contracts import Asset, Blueprint, Case
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

hr_data = fixtures.hr_data
SPEC = dict(application_id="app", agent_id="report", skill_id="sales", period_mode="last_month", comparison="环比", revision=2)
FIXED = {**SPEC, "scope_mode": "fixed", "companies": ["61003"]}
WHEN = datetime(2026, 2, 5, 9, tzinfo=UTC)
ARGS = dict(thread_store=None, scheduler_config=SimpleNamespace(min_once_delay_seconds=60), assistant_resolver=AsyncMock(return_value="report"), now=WHEN)


def task(binding):
    return dict(
        id="task",
        assistant_id="report",
        schedule_type="cron",
        schedule_spec={"cron": "0 9 5 * *", "report_subscription": binding},
        timezone="UTC",
        context_mode="fresh_thread_per_run",
        thread_id=None,
        title="报表",
        prompt="核对本次报表",
        status="enabled",
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"scope_mode": None},
        {"scope_mode": "fixed"},
        {"scope_mode": "fixed", "companies": []},
        {"scope_mode": "fixed", "companies": ["A", " A "]},
        {"scope_mode": "fixed", "companies": [""]},
        {"scope_mode": "fixed", "companies": ["*"]},
        {"scope_mode": "fixed", "companies": [str(i) for i in range(1501)]},
        {"scope_mode": "dynamic", "companies": ["A"]},
        {"companies": []},
        {"companies": ["A"]},
        {"scope_mode": "fixed", "companies": ["A"], "scope_fingerprint": "0" * 64},
    ],
)
def test_reject_ambiguous_or_forged_scope(invalid):
    with pytest.raises(ValidationError):
        sub.ReportSubscription.model_validate({**SPEC, **invalid})


def test_every_period_policy_retains_scope_and_legacy_stays_dynamic():
    assert sub.ReportSubscription.model_validate(SPEC).model_dump() == SPEC
    for mode in ("last_month", "latest_closed", "last_6_months"):
        for binding in (SPEC, {**SPEC, "scope_mode": "dynamic"}, FIXED):
            spec = sub.ReportSubscription.model_validate({**binding, "period_mode": mode})
            selected = sub.period(spec, WHEN, "UTC", ["2026-01"])
            assert selected.companies == binding.get("companies", [])
            assert selected.comparison == "环比"


def test_resume_clears_only_the_previous_fixed_scope_pause_message():
    saved = {**task(FIXED), "status": "paused", "last_error": sub.SCOPE_REVOKED}
    assert schedule.prepare_resume_updates(saved, {}, used=0, now=WHEN)["last_error"] is None
    assert "last_error" not in schedule.prepare_resume_updates({**saved, "last_error": sub.REPORT_FAILURE}, {}, used=0, now=WHEN)


@pytest.mark.asyncio
async def test_new_subscription_rejects_missing_scope_before_resolving_authority(monkeypatch):
    publish = AsyncMock()
    monkeypatch.setattr(sub, "published", publish)
    with pytest.raises(HTTPException) as refusal:
        await schedule.validate_scheduled_task_create(SimpleNamespace(**task(SPEC)), user_id="member", **ARGS)
    assert refusal.value.detail["code"] == "invalid_schedule"
    publish.assert_not_called()


@pytest.mark.asyncio
async def test_fixed_selection_checks_real_planner_closing_and_live_data_after_grant_changes(hr_data, monkeypatch):
    # 真实 SQLite 目录、组织树和指标编译。只替换已审版本解析和来源关账记录。
    uid, aid, sid, sessions, _ = await fixtures.prepare_app(hr_data)
    await fixtures.fixtures.grant_resources(sessions, aid, sid, [uid], ["personnel_records"])
    asset = await sub.assets.register("admin", aid, Asset(name="月销售", meaning="当期确认营业额", source_id=sid, metric="营业额", closed_through="2026-01"))
    body = Blueprint(title="销售月报", purpose="按月核对销售", steps=[dict(asset_id=asset["id"], version=1)], cases=[Case(month="2026-01")])
    async with sessions.begin() as db:
        db.add(AgentRow(id="report", user_id=uid, name="report", config={}))
    item = dict(body=body.model_dump(), stamp="current", revision=2, review_id="r1", release_epoch=1, export_formats=[])
    release = AsyncMock(return_value=item)
    monkeypatch.setattr(sub.release, "bound", release)
    binding = {**FIXED, "application_id": aid}

    async def create(spec):
        result = await schedule.validate_scheduled_task_create(SimpleNamespace(**task(spec)), user_id=uid, **ARGS)
        return result["schedule_spec"]["report_subscription"]

    with pytest.raises(HTTPException) as denied:
        await create({**binding, "companies": ["61003", "61004"]})
    assert denied.value.status_code == 422 and "61004" not in str(denied.value)
    stored = await create(binding)
    assert stored["companies"] == ["61003"] and stored["scope_fingerprint"]
    dynamic = await create({**SPEC, "application_id": aid, "scope_mode": "dynamic"})

    # 新授权乙公司不应改变已确认的甲公司报表。乙的数据为 7000，甲为 80。
    async with sessions.begin() as db:
        await db.execute(grants.insert().values(user_id=uid, department_unit_id=hr_data[1]["61004"]))
    closed = AsyncMock(return_value=True)
    monkeypatch.setattr(sub.closing, "studio_closed", closed)
    runtime = dict(binding=stored, timezone="UTC", scheduled_for=WHEN.isoformat(), notification_scope="personal")
    run = await sub.prepare(runtime, uid, "thread", "report")
    assert run.trial.companies == ["61003"]
    assert [(c.args[-1], list(c.args[-2])) for c in closed.await_args_list] == [(202601, ["61003"]), (202512, ["61003"])]
    assert run.scheduled_report["company_count"] == 1
    assert "61003" not in repr(run.studio) and stored["scope_fingerprint"] not in repr(run.studio)
    data = await sub.execution.execute(uid, aid, "report", "sales", run.trial, automatic=True, stamp="current")
    assert data["companies"] == ["61003"] and data["cells"][0]["value"] == "80"
    for raw in (dynamic, {**SPEC, "application_id": aid}):
        expanded = await sub.prepare({**runtime, "binding": raw}, uid, "thread", "report")
        assert not expanded.trial.companies
        dynamic_data = await sub.execution.execute(uid, aid, "report", "sales", expanded.trial, automatic=True, stamp="current")
        assert dynamic_data["companies"] == ["61003", "61004"]
    assert all(call.kwargs["automatic"] for call in release.await_args_list)
    async with sessions() as db:
        assert not await sub.fixed_scope_changed(db, uid, stored)
    # 已启动的任务在工具真正取数前还要复核。受信快照不包含公司和任务摘要。
    from sinopharm.tools.skill_plan import PlanQuery

    monkeypatch.setattr(sub.execution.result_scope, "authorize_history", AsyncMock())
    query = AsyncMock()
    async with sessions.begin() as db:
        await db.execute(grants.delete().where(grants.c.user_id == uid, grants.c.department_unit_id == hr_data[1]["61003"]))
        assert await sub.fixed_scope_changed(db, uid, stored)
    with monkeypatch.context() as patch:
        patch.setattr(sub.execution, "execute", query)
        assert "error" in await run.query([PlanQuery(action="metric", step_id="s1")], "r1")
        query.assert_not_called()
    with pytest.raises(sub.FixedScopeRevoked) as paused:
        await sub.prepare(runtime, uid, "thread", "report")
    assert "61003" not in str(paused.value)
    with pytest.raises(HTTPException):
        await schedule.recheck_report(task(stored), uid)
    # 即使队列中只有失去授权的公司，也不能转成当前剩下的全部公司。
    with pytest.raises(HTTPException):
        await sub.execution.execute(uid, aid, "report", "sales", run.trial, automatic=True, stamp="current")
    # 重新授权同一编码的新法人也不能重用原确认。
    async with sessions.begin() as db:
        old = await db.scalar(sa.select(Unit.company_id).where(Unit.id == hr_data[1]["61003"]))
        await db.execute(sa.update(Unit).where(Unit.id == old).values(code="old"))
        await db.execute(sa.update(Unit).where(Unit.kind == "company", Unit.code == "61004").values(code="61003"))
    with pytest.raises(sub.FixedScopeRevoked):
        await sub.prepare(runtime, uid, "thread", "report")


@pytest.mark.asyncio
async def test_same_company_with_different_authorized_departments_requires_reconfirmation(hr_data):
    uid = str(hr_data[0]["branch"].id)
    sessions = hr_data[2]
    async with sessions.begin() as db:
        original = hr_data[1]["61003"]
        company = await db.scalar(sa.select(Unit.company_id).where(Unit.id == original))
        await db.execute(sa.insert(Unit).values(id="new-dept", kind="department", name="新增部门", company_id=company, code="R2", parent_id=original, active=True))
        stamp = await sub._scope_fingerprint(db, uid, "app", FIXED["companies"])
        saved = {**FIXED, "scope_fingerprint": stamp}
        assert not await sub.fixed_scope_changed(db, uid, saved)
        await db.execute(grants.update().where(grants.c.user_id == uid).values(include_descendants=True))
        assert await sub.fixed_scope_changed(db, uid, saved)


@pytest.mark.asyncio
async def test_after_admission_runtime_contains_only_scheduler_identity(monkeypatch):
    from app.gateway import services
    from app.gateway.organization import runtime_policy
    from sinopharm.persistence import engine

    identity = dict(task_id="t", occurrence_id="o", user_id="owner")
    subject = SimpleNamespace(
        request=SimpleNamespace(),
        body=SimpleNamespace(),
        owner_user_id="owner",
        config={},
        scheduled_task_runtime={**identity, "report_subscription": {"binding": FIXED}},
        skill_plan=SimpleNamespace(bindings=[("report", "app")]),
        scope_assistant_id="report",
        thread_id="thread",
        dispatch_choice=None,
        agent_config=SimpleNamespace(_application_id="app"),
        run_ctx=services.RunContext(checkpointer=None),
    )
    monkeypatch.setattr(services, "resolve_trusted_internal_owner_for_attribution", AsyncMock(return_value=SimpleNamespace(id="owner")))
    monkeypatch.setattr(services, "inject_authenticated_user_context", MagicMock())
    monkeypatch.setattr(services, "_prepare_hr_database_reader", MagicMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(engine, "get_session_factory", MagicMock(return_value=object()))
    monkeypatch.setattr(runtime_policy, "effective_preferences", AsyncMock(return_value=None))
    monkeypatch.setattr(sub.execution.result_scope, "authorize_history", AsyncMock())
    await services._RunAdmission._bind_identity(subject)
    assert subject.scheduled_task_runtime == subject.run_ctx.scheduled_task_runtime == identity
    assert subject.run_ctx.hr_database_reader.skill_plan is subject.skill_plan


@pytest.mark.asyncio
async def test_scheduler_projection_and_patch_do_not_expose_or_replace_private_binding():
    from app.gateway.routers.scheduled_tasks import _task_response, _with_run_state
    from app.gateway.scheduled_task_access import _task_view

    raw = {**FIXED, "scope_fingerprint": "e" * 64}
    saved = {**task(raw), "last_error": "exception with 61003", "lease_owner": "private-lease"}
    repo = SimpleNamespace(automatic_runs_used_for=AsyncMock(return_value={}), active_run_status_for=AsyncMock(return_value={}), get_active_run_status=AsyncMock(return_value=None))
    listed = await _with_run_state(repo, [saved])
    response = await _task_response(repo, saved)
    chat = _task_view(saved, used=0, active_run_status=None)
    for view in (*listed, response, chat):
        assert "61003" not in repr(view) and "scope_fingerprint" not in repr(view) and "private-lease" not in repr(view)
    public = response["schedule_spec"]["report_subscription"]
    assert public == {**SPEC, "scope_mode": "fixed", "company_count": 1}
    assert saved["schedule_spec"]["report_subscription"] == raw
    updated = await schedule.validate_scheduled_task_update(saved, {"schedule_spec": response["schedule_spec"]}, user_id="member", used=0, **ARGS)
    assert updated["schedule_spec"]["report_subscription"] == raw
    for replacement in ({**public, "company_count": 2}, {**SPEC, "scope_mode": "dynamic"}, {**FIXED, "companies": ["61004"]}):
        with pytest.raises(HTTPException):
            await schedule.validate_scheduled_task_update(saved, {"schedule_spec": task(replacement)["schedule_spec"]}, user_id="member", used=0, **ARGS)


@pytest.mark.asyncio
async def test_history_never_echoes_private_scope_or_untrusted_error(monkeypatch):
    factory = MagicMock()
    db = factory.return_value.__aenter__.return_value
    monkeypatch.setattr(sub, "session", lambda: factory)
    db.execute = AsyncMock(side_effect=[[("r", {"studio": {"report": {**FIXED, "scope_fingerprint": "secret", "token": "secret"}}})], []])
    rows = [{"id": "a", "run_id": "r", "summary": "secret", "error": "secret", "lease_owner": "secret"}, {"id": "b", "error": str(sub.FixedScopeRevoked())}]
    await sub.history(rows, "member", "task")
    assert "secret" not in repr(rows) and "61003" not in repr(rows)
    assert rows[1]["report_receipt"]["issue"] == sub.FixedScopeRevoked().detail
    assert sub.public_error(sub.host_notes.RUN_ERROR_QUEUE_TIMEOUT) == sub.host_notes.RUN_ERROR_QUEUE_TIMEOUT


@pytest.mark.asyncio
async def test_mismatched_company_result_cannot_get_receipt():
    run = SimpleNamespace(trial=sub.Trial(month="2026-01", companies=["61003"]), scheduled_report={"revision": 2, "scope_mode": "fixed", "company_count": 1})
    with pytest.raises(HTTPException):
        await sub.verified(run, dict(revision=2, companies=["61004"], status="complete", cells=[dict(period="2026-01", state="value")]))


@pytest.mark.asyncio
async def test_malformed_stored_scope_never_falls_back_to_dynamic_or_exposes_input():
    raw = {**FIXED, "companies": ["private-company", "private-company"]}
    with pytest.raises(sub.FixedScopeRevoked) as revoked:
        await sub.prepare({"binding": raw}, "member", "thread", "report")
    assert "private-company" not in str(revoked.value)


@pytest.mark.asyncio
async def test_latest_closed_compares_baseline_for_fixed_companies_only(monkeypatch):
    binding = {**FIXED, "period_mode": "latest_closed", "scope_fingerprint": "f" * 64}
    spec = sub._StoredSubscription.model_validate(binding)
    body = Blueprint(title="月报", purpose="核对收入", steps=[dict(asset_id="sales", version=1)], cases=[Case(month="2026-01")])
    item = dict(body=body.model_dump(), revision=2, stamp="stable")
    monkeypatch.setattr(sub, "session", MagicMock())
    monkeypatch.setattr(sub, "check_binding", AsyncMock(return_value=(spec, item)))
    plan = SimpleNamespace(info={}, sources=[dict(id="s")], scope={"company1": "61003"})
    compiler = AsyncMock(return_value=([plan], "scope"))
    monkeypatch.setattr(sub.assets, "prepare", compiler)
    monkeypatch.setattr(sub.closing, "studio_epochs", AsyncMock(return_value={"s": (1, 1, True)}))
    evidence = AsyncMock(return_value={202601, 202603, 202604, 202606})
    monkeypatch.setattr(sub.closing, "studio_confirmed_months", evidence)
    monkeypatch.setattr(sub.closing, "studio_closed", AsyncMock(return_value=True))
    run = AsyncMock(return_value=SimpleNamespace())
    monkeypatch.setattr(sub.execution, "prepare", run)
    runtime = dict(binding=binding, timezone="UTC", scheduled_for=WHEN.isoformat(), notification_scope="personal")
    await sub.prepare(runtime, "member", "thread", "report")
    assert all(call.args[-1].companies == ["61003"] for call in compiler.await_args_list)
    assert evidence.await_args.args[-1] == frozenset({"61003"})
    assert run.await_args.args[0].continuation[0] == sub.Trial(month="2026-04", companies=["61003"], comparison="环比")
