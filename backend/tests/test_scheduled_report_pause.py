"""报表启动时的权限变更要原子暂停，调度通道只留安全提示。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException

from app.gateway.skill_studio import subscriptions
from app.scheduler.service import ScheduledTaskService
from sinopharm.config.database_config import DatabaseConfig
from sinopharm.persistence.engine import close_engine, get_session_factory, init_engine_from_config
from sinopharm.persistence.run.model import RunRow
from sinopharm.persistence.scheduled_task_runs import ScheduledTaskRunRepository
from sinopharm.persistence.scheduled_tasks import ScheduledTaskRepository
from sinopharm.runtime import ConflictError, RunStatus

SECRET = "private-company-001"


@pytest_asyncio.fixture
async def scheduler(tmp_path):
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        factory = get_session_factory()
        tasks, runs = ScheduledTaskRepository(factory), ScheduledTaskRunRepository(factory)
        launch = AsyncMock()
        service = ScheduledTaskService(task_repo=tasks, task_run_repo=runs, launch_run=launch, poll_interval_seconds=5, lease_seconds=120, max_concurrent_runs=2, own_stop_available=False)
        now = datetime.now(UTC)
        binding = dict(application_id="app", skill_id="skill", agent_id="agent", period_mode="last_month", revision=2, comparison="环比", scope_mode="fixed", companies=[SECRET], scope_fingerprint="a" * 64)
        await tasks.create(
            task_id="t1",
            user_id="owner",
            thread_id=None,
            context_mode="fresh_thread_per_run",
            assistant_id="fin",
            title="月报",
            prompt="生成月报",
            schedule_type="cron",
            schedule_spec={"cron": "0 9 5 * *", "report_subscription": binding},
            timezone="UTC",
            next_run_at=now,
        )
        yield tasks, runs, service, launch, now
    finally:
        await close_engine()


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
async def test_revocation_pauses_at_launch_and_blocks_future_claims(scheduler, trigger):
    tasks, runs, service, launch, now = scheduler
    launch.side_effect = subscriptions.FixedScopeRevoked()
    if trigger == "scheduled":
        [task] = await tasks.claim_due_tasks(now=now, lease_owner=service._lease_owner, lease_seconds=120, limit=1)
    else:
        task = await tasks.get("t1", user_id="owner")
    result = await service.dispatch_task(task, now=now, trigger=trigger)
    current = await tasks.get("t1", user_id="owner")
    [row] = await runs.list_by_task("t1")
    assert (result["outcome"], row["status"], current["status"], current["run_count"]) == ("failed", "failed", "paused", 0)
    assert current["last_error"] == row["error"] == result["error"] == "固定公司范围授权已变更，订阅已暂停，请重新确认范围。"
    assert await tasks.claim_due_tasks(now=now + timedelta(days=65), lease_owner="other", lease_seconds=120, limit=1) == []
    assert not await runs.get_active_run("t1")
    assert SECRET not in repr({key: value for key, value in launch.await_args.kwargs.items() if key != "report_subscription"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "outcome"),
    [(ValueError(SECRET), "failed"), (HTTPException(409, f"固定公司 {SECRET} 尚未关账"), "failed"), (ConflictError(SECRET), "queued")],
)
async def test_report_launch_never_repeats_internal_error_or_pauses_on_unrelated_failures(scheduler, caplog, exc, outcome):
    tasks, runs, service, launch, now = scheduler
    launch.side_effect = exc
    task = await tasks.get("t1", user_id="owner")
    result = await service.dispatch_task(task, now=now, trigger="manual")
    current = await tasks.get("t1", user_id="owner")
    [row] = await runs.list_by_task("t1")
    assert current["status"] == "enabled"
    assert result["outcome"] == row["status"] == outcome
    assert SECRET not in repr((current["last_error"], row["error"], result, caplog.text))


@pytest.mark.asyncio
async def test_closed_month_issue_is_preserved_without_pausing(scheduler):
    tasks, runs, service, launch, now = scheduler
    message = "指定月份 2026-12 尚未共同关账，未替换月份。"
    launch.side_effect = HTTPException(409, message)
    task = await tasks.get("t1", user_id="owner")
    result = await service.dispatch_task(task, now=now, trigger="manual")
    [row] = await runs.list_by_task("t1")
    assert result["error"] == row["error"] == message
    assert (await tasks.get("t1", user_id="owner"))["status"] == "enabled"


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", [True, False])
@pytest.mark.parametrize("revoked", [True, False])
async def test_failed_report_rechecks_scope_in_completion_transaction(scheduler, monkeypatch, recovery, revoked):
    tasks, runs, service, launch, now = scheduler
    task = await tasks.get("t1", user_id="owner")
    launch.return_value = {"thread_id": "thread1", "run_id": "run1"}
    await service.dispatch_task(task, now=now, trigger="manual")
    metadata = launch.await_args.kwargs["metadata"]
    verify = AsyncMock(return_value=revoked)
    monkeypatch.setattr(subscriptions, "fixed_scope_changed", verify)
    if recovery:
        async with get_session_factory()() as db:
            db.add(RunRow(run_id="run1", user_id="owner", thread_id="thread1", status="error", metadata_json=metadata, error=SECRET))
            await db.commit()
        assert await tasks.reconcile_terminal_runs(now=now) == 1
    else:
        await service.handle_run_completion(SimpleNamespace(run_id="run1", user_id="owner", status=RunStatus.error, metadata=metadata, error=SECRET))
    verify.assert_awaited_once()
    assert verify.await_args.args[1:] == ("owner", task["schedule_spec"]["report_subscription"])
    current = await tasks.get("t1", user_id="owner")
    [row] = await runs.list_by_task("t1")
    assert current["status"] == ("paused" if revoked else "enabled")
    assert row["error"] == current["last_error"] == (subscriptions.SCOPE_REVOKED if revoked else subscriptions.REPORT_FAILURE)
    assert row["status"] == "failed"
