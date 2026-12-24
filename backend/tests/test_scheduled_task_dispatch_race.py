"""Concurrency regression tests for the scheduled-task dispatch TOCTOU.

``ScheduledTaskService.dispatch_task`` guards the "at most one non-terminal
occurrence per task" invariant with a non-atomic active-row lookup followed by
a separate ``create(status="queued")``
insert. Two concurrent dispatches (double-click, client retry, or a manual
trigger racing the poller) can both pass the check and both launch. The fix
makes the database the atomic arbiter via the partial unique index
``uq_scheduled_task_run_active`` (``task_id WHERE status IN
('queued','launching','running')``); the losing insert is translated to the
typed ``ActiveScheduledRunConflict``.

These tests drive the REAL ``ScheduledTaskRunRepository`` + ``ScheduledTaskService``
against a real file-backed ``sqlite+aiosqlite`` DB (so the index is actually
enforced), with a fake ``launch_run`` that only records launches.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from app.scheduler.service import ScheduledTaskService
from sinopharm.config.database_config import DatabaseConfig
from sinopharm.persistence.engine import close_engine, get_session_factory, init_engine_from_config
from sinopharm.persistence.scheduled_task_runs import ActiveScheduledRunConflict, ScheduledTaskRunRepository
from sinopharm.persistence.scheduled_task_runs.model import ScheduledTaskRunRow
from sinopharm.persistence.scheduled_tasks import ScheduledTaskRepository

pytestmark = pytest.mark.asyncio

_ACTIVE_STATUSES = {"queued", "launching", "running"}


class _BarrierRunRepo(ScheduledTaskRunRepository):
    """Real repository that only releases both dispatchers past
    ``get_active_run`` once both have read it, so their ``create()`` calls
    genuinely race for the task's single active slot — a deterministic
    reproduction of the check-then-insert TOCTOU."""

    def __init__(self, session_factory, barrier: asyncio.Barrier | None) -> None:
        super().__init__(session_factory)
        self._barrier = barrier
        self._barrier_reads = 0

    async def get_active_run(self, task_id: str):
        result = await super().get_active_run(task_id)
        self._barrier_reads += 1
        if self._barrier is not None and self._barrier_reads <= 2:
            await self._barrier.wait()
        return result


def _make_service(task_repo, run_repo, launched: list) -> ScheduledTaskService:
    async def fake_launch(**kwargs):
        # 真正的同流合污的弟弟可以互相离开然后记录下来
        await asyncio.sleep(0)
        launched.append(kwargs)
        return {"run_id": f"run-{len(launched)}", "thread_id": kwargs["thread_id"]}

    return ScheduledTaskService(
        task_repo=task_repo,
        task_run_repo=run_repo,
        launch_run=fake_launch,
        poll_interval_seconds=5,
        lease_seconds=120,
        max_concurrent_runs=10,
    )


class _PausingTaskRepo(ScheduledTaskRepository):
    """Real repository that parks the first task-row lock it takes.

    The pause transaction stops after acquiring the row (holding SQLite's
    writer) and before committing, so a dispatch release genuinely runs while
    a pause is in flight — the window in which the release used to read a
    stale ``lease_owner`` and write the task back to ``enabled``.
    """

    def __init__(self, session_factory, *, holding: asyncio.Event, resume: asyncio.Event) -> None:
        super().__init__(session_factory)
        self._holding = holding
        self._resume = resume
        self._parked = False

    async def _lock_task(self, session, task_id):  # type: ignore[override]
        row = await ScheduledTaskRepository._lock_task(session, task_id)
        if not self._parked:
            self._parked = True
            self._holding.set()
            await self._resume.wait()
        return row


async def _seed_task(task_repo: ScheduledTaskRepository, task_id: str, *, next_run_at: datetime | None = None) -> dict:
    # fresh_thread_per_run:每发一次就得到一个 NEW
    # thread_id,所以#4003的每行行车 uq_runs_thread_active
    # 永远不能为同一任务的两次发车开火——这恰恰是每个任务指数收尾的缺口。
    await task_repo.create(
        task_id=task_id,
        user_id="user-1",
        thread_id=None,
        context_mode="fresh_thread_per_run",
        assistant_id="lead_agent",
        title=task_id,
        prompt="do the thing",
        schedule_type="cron",
        schedule_spec={"cron": "*/5 * * * *"},
        timezone="UTC",
        next_run_at=next_run_at,
    )
    task = await task_repo.get(task_id, user_id="user-1")
    assert task is not None
    assert task["overlap_policy"] == "enqueue"
    return task


async def _active_run_count(run_repo: ScheduledTaskRunRepository, task_id: str) -> int:
    rows = await run_repo.list_by_task(task_id, limit=100)
    return sum(1 for row in rows if row["status"] in _ACTIVE_STATUSES)


async def test_two_concurrent_manual_dispatches_launch_exactly_once(tmp_path):
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        task_repo = ScheduledTaskRepository(sf)
        run_repo = _BarrierRunRepo(sf, asyncio.Barrier(2))
        launched: list = []
        service = _make_service(task_repo, run_repo, launched)
        task = await _seed_task(task_repo, "task-race-manual")
        now = datetime.now(UTC)

        results = await asyncio.gather(
            service.dispatch_task(dict(task), now=now, trigger="manual"),
            service.dispatch_task(dict(task), now=now, trigger="manual"),
        )

        outcomes = sorted(result["outcome"] for result in results)
        # 完全有一个赢得了发生位置。失败者要么观察已
        # 排队的行并联入其中，要么看到已经开始执行。
        assert outcomes.count("launched") == 1, outcomes
        assert set(outcomes) <= {"launched", "queued", "conflict"}, outcomes
        assert len(launched) == 1, launched
        assert await _active_run_count(run_repo, "task-race-manual") == 1
        assert len({r["task_run_id"] for r in results if r["task_run_id"] is not None}) == 1
    finally:
        await close_engine()


async def test_scheduled_and_manual_dispatch_launch_exactly_once(tmp_path):
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        task_repo = ScheduledTaskRepository(sf)
        run_repo = _BarrierRunRepo(sf, asyncio.Barrier(2))
        launched: list = []
        service = _make_service(task_repo, run_repo, launched)
        task = await _seed_task(task_repo, "task-race-mixed")
        now = datetime.now(UTC)

        results = await asyncio.gather(
            service.dispatch_task(dict(task), now=now, trigger="scheduled"),
            service.dispatch_task(dict(task), now=now, trigger="manual"),
        )

        outcomes = sorted(result["outcome"] for result in results)
        # 无论哪一个胜出，失败者联合起来，或者看到执行开始。
        assert outcomes.count("launched") == 1, outcomes
        assert set(outcomes) <= {"launched", "queued", "conflict"}, outcomes
        assert len(launched) == 1, launched
        assert await _active_run_count(run_repo, "task-race-mixed") == 1
    finally:
        await close_engine()


async def test_natural_timing_concurrent_dispatch_launches_exactly_once(tmp_path):
    # 无障碍:在复制了bug的同一种自然相接下(
    # 5/5双发射在主上)进行固定。 固定必须控
    # 制第二次发送是被 has_active_runs
    # 快道所接住还是被索引-违反道所接住。
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        task_repo = ScheduledTaskRepository(sf)
        run_repo = ScheduledTaskRunRepository(sf)
        for i in range(5):
            launched: list = []
            service = _make_service(task_repo, run_repo, launched)
            task_id = f"task-natural-{i}"
            task = await _seed_task(task_repo, task_id)
            now = datetime.now(UTC)

            results = await asyncio.gather(
                service.dispatch_task(dict(task), now=now, trigger="manual"),
                service.dispatch_task(dict(task), now=now, trigger="manual"),
            )

            outcomes = sorted(result["outcome"] for result in results)
            assert outcomes.count("launched") == 1, (i, outcomes)
            assert len(launched) == 1, (i, launched)
            assert await _active_run_count(run_repo, task_id) == 1, i
    finally:
        await close_engine()


async def test_partial_unique_index_enforces_one_active_run_per_task(tmp_path):
    # 索引语义+打出冲突的重点寄存器级测试。
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        run_repo = ScheduledTaskRunRepository(sf)
        now = datetime(2026, 7, 2, 1, 0, tzinfo=UTC)

        await run_repo.create(run_record_id="r1", task_id="t1", thread_id="th1", scheduled_for=now, trigger="scheduled", status="queued")

        # 队列已- > 运行是同一行 UPDATE:保
        # 持一个活动槽，没有违反(这是正常的发射过渡).
        await run_repo.update_status("r1", status="running", run_id="run-1", started_at=now)
        assert await run_repo.has_active_runs("t1") is True

        # 同一任务的第二个活性插入是域冲突。
        with pytest.raises(ActiveScheduledRunConflict):
            await run_repo.create(run_record_id="r2", task_id="t1", thread_id="th2", scheduled_for=now, trigger="manual", status="queued")

        # 同一任务的终端状态行位于索引上游之外。
        await run_repo.create(run_record_id="r3", task_id="t1", thread_id="th3", scheduled_for=now, trigger="scheduled", status="skipped")

        # 不同任务活性行是独立的。
        await run_repo.create(run_record_id="r4", task_id="t2", thread_id="th4", scheduled_for=now, trigger="scheduled", status="queued")

        # 完成活动运行可以释放槽。允许新活动行。
        await run_repo.update_status("r1", status="success", run_id="run-1", finished_at=now)
        assert await run_repo.has_active_runs("t1") is False
        await run_repo.create(run_record_id="r5", task_id="t1", thread_id="th5", scheduled_for=now, trigger="scheduled", status="queued")
        assert await run_repo.has_active_runs("t1") is True
    finally:
        await close_engine()


async def test_release_dispatch_lease_does_not_revive_a_paused_task(tmp_path):
    """A pause landing mid-dispatch must survive the scheduler's lease release.

    ``release_dispatch_lease`` writes the status its caller asked for
    (``"enabled"`` for scheduled dispatch) and only guards on the lease owner.
    Reading that owner outside SQLite's writer lock let the release pass its
    guard against a pre-pause snapshot and then overwrite the user's pause.
    """
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        holding, resume = asyncio.Event(), asyncio.Event()
        task_repo = _PausingTaskRepo(sf, holding=holding, resume=resume)
        now = datetime.now(UTC)
        await _seed_task(task_repo, "task-pause-race", next_run_at=now)
        claimed = await task_repo.claim_due_tasks(now=now, lease_owner="scheduler-A", lease_seconds=120, limit=10)
        assert [row["id"] for row in claimed] == ["task-pause-race"]

        pause = asyncio.create_task(task_repo.pause_with_queue_cancellation("task-pause-race", user_id="user-1", error="paused by user", now=now))
        await asyncio.wait_for(holding.wait(), timeout=5)

        release = asyncio.create_task(task_repo.release_dispatch_lease("task-pause-race", expected_lease_owner="scheduler-A", status="enabled"))
        await asyncio.sleep(0.2)  # 暂停时释放在飞行中
        resume.set()

        assert await asyncio.wait_for(pause, timeout=10) == "paused"
        assert await asyncio.wait_for(release, timeout=10) is False

        task = await task_repo.get("task-pause-race", user_id="user-1")
        assert task is not None
        assert task["status"] == "paused", "the user's pause must not be reverted by the lease release"
        assert task["lease_owner"] is None
    finally:
        await close_engine()


class _ParkingRunRepoSession:
    """AsyncSession proxy that parks the first load of a given run row, so a
    second writer can commit inside the reader's WAL snapshot window — the
    deterministic stand-in for a lease-expiry requeue + re-claim racing a late
    status write."""

    def __init__(self, real, state) -> None:
        self._real = real
        self._state = state

    async def __aenter__(self):
        await self._real.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._real.__aexit__(*exc)

    def __getattr__(self, name):
        return getattr(self._real, name)

    async def get(self, *args, **kwargs):
        row = await self._real.get(*args, **kwargs)
        state = self._state
        if state["armed"] and not state["done"] and args and args[0] is ScheduledTaskRunRow and args[1] == state["run_record_id"]:
            state["done"] = True
            state["holding"].set()
            await state["resume"].wait()
        return row


async def test_update_status_lease_guard_does_not_read_a_stale_snapshot(tmp_path):
    """A late ``update_status`` must fence against a re-claim that landed
    after its read.

    ``update_status`` guarded ``expected_lease_owner`` on a plain SELECT. On
    SQLite (WAL) that guard read a pre-requeue snapshot: a lease-expiry
    requeue plus a re-claim by another scheduler that committed while the late
    write was in flight passed the stale guard and clobbered the fresh claim.
    The guard now re-reads under the parent's writer lock — the same
    staleness #5777 fixed for the task-level lease release.
    """
    await init_engine_from_config(DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path)))
    try:
        sf = get_session_factory()
        assert sf is not None
        now = datetime.now(UTC)
        task_repo = ScheduledTaskRepository(sf)
        await _seed_task(task_repo, "task-stale-guard", next_run_at=now)

        state = {
            "armed": False,
            "done": False,
            "holding": asyncio.Event(),
            "resume": asyncio.Event(),
            "run_record_id": "run-stale-guard",
        }

        def hooked_factory():
            return _ParkingRunRepoSession(sf(), state)

        run_repo = ScheduledTaskRunRepository(sf)
        parked_repo = ScheduledTaskRunRepository(hooked_factory)
        plain_repo = ScheduledTaskRunRepository(sf)

        created = await run_repo.create(
            run_record_id="run-stale-guard",
            task_id="task-stale-guard",
            thread_id="th-1",
            scheduled_for=now,
            trigger="cron",
            status="queued",
        )
        assert created["status"] == "queued"
        claimed = await run_repo.claim_queued_run("run-stale-guard", lease_owner="scheduler-A", now=now, lease_seconds=120, global_max_concurrent_runs=10)
        assert claimed is not None and claimed["lease_owner"] == "scheduler-A"

        state["armed"] = True
        late = asyncio.create_task(parked_repo.update_status("run-stale-guard", status="failed", error="late completion", expected_lease_owner="scheduler-A"))
        await asyncio.wait_for(state["holding"].wait(), timeout=5)

        # 租赁期满后再加另一块地调度器提出的新要
        # 求，而后期的写作则停在读取和写作之间。
        assert await plain_repo.requeue_claimed_run("run-stale-guard", lease_owner="scheduler-A") is True
        reclaimed = await plain_repo.claim_queued_run("run-stale-guard", lease_owner="scheduler-B", now=now, lease_seconds=120, global_max_concurrent_runs=10)
        assert reclaimed is not None and reclaimed["lease_owner"] == "scheduler-B"
        state["resume"].set()

        assert await asyncio.wait_for(late, timeout=10) is False, "the stale guard must fence the late write"

        row = await plain_repo.get_active_run("task-stale-guard")
        assert row is not None
        assert row["status"] == "launching", "the re-claim must survive the late write"
        assert row["lease_owner"] == "scheduler-B"
    finally:
        await close_engine()
