"""First-terminal scheduler outcomes, under the parent then occurrence lock."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sinopharm.persistence.scheduled_task_runs.model import ScheduledTaskRunRow
from sinopharm.persistence.scheduled_task_runs.projection import account_launch, can_project, once_run_still_scheduled
from sinopharm.scheduler.schedules import next_run_at, should_advance_schedule_cursor
from sinopharm.utils.time import coerce_iso

if TYPE_CHECKING:
    from sinopharm.persistence.scheduled_tasks.model import ScheduledTaskRow

FinalizationObserver = Callable[..., Awaitable[None]]

# 生命周期词汇， 被钉入 ``lifecycle_events``, ``lifecycle_reasons`` 财务报告和已审计财务报
# 表 ``notification_events`` 合同/合同中scheduled_goal_notes_contract.json.
# ``task_paused`` 是自动暂停。 智能体自己的站点是
# ``task_stopped`` ``task_finished`` 是一次任务的结果或达到的
# ``max_runs`` / ``end_at``.
RUN_EVENT_BY_STATUS: dict[str, str] = {"success": "run_completed", "failed": "run_failed", "unmet": "run_unmet"}
LIFECYCLE_EVENTS: tuple[str, ...] = ("task_stopped", "task_paused", "task_finished")
LIFECYCLE_REASONS: dict[str, tuple[str, ...]] = {
    "task_stopped": ("agent_stop",),
    "task_paused": ("consecutive_unmet",),
    "task_finished": ("max_runs", "end_at", "once_done", "once_failed"),
}
NOTIFICATION_EVENTS: tuple[str, ...] = (*RUN_EVENT_BY_STATUS.values(), "task_paused", "task_stopped", "task_finished")
# 一次任务 ``task_finished`` 只报告它自己的运行结果。
_ONCE_OUTCOME_STATUSES = frozenset(RUN_EVENT_BY_STATUS)

# 主机写任务 ``last_error`` 值，任务页翻译。 3.
# 合同/ scheduled_goal_notes_contract.json 为前端贴上。
AGENT_STOP_LAST_ERROR_PREFIX = "stopped by the agent in run "
AUTO_PAUSE_LAST_ERROR = "paused after 3 unmet scheduled goal runs"


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# 目标检查失败: 主机无法判断运行， 因此既不算为错失， 也不重排未实现
# 的行程。 ``check_failure_codes`` 合同/合同中
# scheduled_goal_notes_contract.json.
CHECK_FAILURE_CODES = ("evaluator_failed", "no_durable_end_of_turn", "thread_changed_after_evaluation", "thread_changed_before_continuation")
_WAIT_CODES = ("external_wait", "blocked:external_wait")
_STREAK_NEUTRAL_CODES = _WAIT_CODES + CHECK_FAILURE_CODES


def is_host_pause_marker(last_error: str | None) -> bool:
    """True when ``last_error`` records a host pause (agent stop or auto-pause)."""
    if not isinstance(last_error, str):
        return False
    if last_error == AUTO_PAUSE_LAST_ERROR:
        return True
    suffix = last_error[len(AGENT_STOP_LAST_ERROR_PREFIX) :] if last_error.startswith(AGENT_STOP_LAST_ERROR_PREFIX) else ""
    return bool(suffix) and not suffix[0].isspace()


async def automatic_runs_used(session: AsyncSession, task_id: str) -> int:
    """Count launched automatic runs, the unit of the ``max_runs`` safety cap."""
    count = await session.scalar(select(func.count()).select_from(ScheduledTaskRunRow).where(ScheduledTaskRunRow.task_id == task_id, ScheduledTaskRunRow.trigger == "scheduled", ScheduledTaskRunRow.launch_accounted.is_(True)))
    return int(count or 0)


async def end_condition_reached(session: AsyncSession, task: ScheduledTaskRow, *, now: datetime) -> bool:
    if task.end_at is not None and utc(task.end_at) <= utc(now):
        return True
    if task.max_runs is not None:
        return await automatic_runs_used(session, task.id) >= task.max_runs
    return False


async def _unmet_streak(session: AsyncSession, task: ScheduledTaskRow, occurrence: ScheduledTaskRunRow) -> bool:
    verdict = occurrence.goal_verdict or {}
    if occurrence.trigger != "scheduled" or occurrence.status != "unmet" or occurrence.error in _STREAK_NEUTRAL_CODES or verdict.get("blocker") == "external_wait":
        return False
    # 运行以先前的入球判断， 快速， 停止条件或注释设
    # 置从不计数( 这些编辑的边界移动， 而不是恢复)。
    boundary = task.unmet_streak_after_seq
    if boundary is not None and (occurrence.occurrence_seq is None or occurrence.occurrence_seq <= boundary):
        return False
    query = select(ScheduledTaskRunRow).where(
        ScheduledTaskRunRow.task_id == occurrence.task_id,
        ScheduledTaskRunRow.trigger == "scheduled",
        ScheduledTaskRunRow.status.in_(("success", "unmet")),
        or_(
            ScheduledTaskRunRow.status == "success",
            and_(
                func.coalesce(ScheduledTaskRunRow.error, "").not_in(_STREAK_NEUTRAL_CODES),
                func.coalesce(ScheduledTaskRunRow.goal_verdict["blocker"].as_string(), "") != "external_wait",
            ),
        ),
    )
    if occurrence.occurrence_seq is not None:
        query = query.where(ScheduledTaskRunRow.occurrence_seq <= occurrence.occurrence_seq).order_by(ScheduledTaskRunRow.occurrence_seq.desc())
        if boundary is not None:
            query = query.where(ScheduledTaskRunRow.occurrence_seq > boundary)
    else:
        query = query.where(ScheduledTaskRunRow.occurrence_seq.is_(None)).order_by(ScheduledTaskRunRow.created_at.desc(), ScheduledTaskRunRow.id.desc())
    latest = list((await session.execute(query.limit(3))).scalars())
    return len(latest) == 3 and all(row.status == "unmet" for row in latest)


async def finalize_occurrence(
    session: AsyncSession,
    task: ScheduledTaskRow | None,
    occurrence: ScheduledTaskRunRow,
    *,
    status: str,
    error: str | None,
    finished_at: datetime,
    run_id: str | None,
    goal_verdict: dict[str, Any] | None = None,
    observer: FinalizationObserver | None = None,
) -> bool:
    """Terminalize once; receipts may still be repaired by the launch helpers."""
    from sinopharm.persistence.scheduled_tasks.model import LIVE_TASK_STATUSES, ONCE_TASK_STATUS_BY_RUN_STATUS, TERMINAL_RUN_STATUSES

    if occurrence.status in TERMINAL_RUN_STATUSES:
        return False
    if status not in TERMINAL_RUN_STATUSES:
        raise ValueError(f"unsupported terminal occurrence status: {status!r}")
    # 在完成评估结果前复制和验证 JSON,
    # 不要让可变的内存证据重写已经记录的发生。
    verdict = json.loads(json.dumps(goal_verdict)) if goal_verdict is not None else None
    if status == "success" and occurrence.goal_objective is not None and (verdict is None or verdict.get("satisfied") is not True):
        status = "unmet"
        error = (verdict or {}).get("stand_down_reason") or "no_verdict"
    occurrence.status = status
    occurrence.run_id = run_id
    occurrence.goal_verdict = verdict
    occurrence.error = error
    occurrence.finished_at = finished_at
    occurrence.lease_owner = None
    occurrence.lease_expires_at = None
    if task is None:
        return True
    # 火力下的生命周期事件只在真正的过渡时发生，所以读取投影前的
    # 状况 ``running`` 回转 ``enabled``.
    previous_status = task.status
    if run_id is not None:
        account_launch(task, occurrence, run_id)
    if not can_project(task, occurrence):
        return True
    if run_id is not None and task.last_run_id != run_id:
        launched_at = utc(occurrence.started_at or occurrence.scheduled_for)
        task.last_run_at = launched_at
        task.last_run_id = run_id
        task.last_thread_id = occurrence.thread_id
        # 手动重复运行是额外的尝试。 保留任务的现有
        # cadence; 只有预定运行和一次任务边界逻辑推进它。
        if should_advance_schedule_cursor(task.schedule_type, trigger=occurrence.trigger):
            task.next_run_at = next_run_at(task.schedule_type, task.schedule_spec, task.timezone, now=launched_at)
        task.lease_owner = None
        task.lease_expires_at = None
        if task.schedule_type != "once" and task.status == "running":
            task.status = "enabled"
    # 有关任务的审判主持人暂停会保留暂停的理由("Paused by 智能体
    # " /"Aut-production"); 审判本身的结果会留在跑行上。
    if not (occurrence.trigger == "manual" and task.status == "paused" and is_host_pause_marker(task.last_error)):
        task.last_error = error
    events: tuple[str, ...] = (RUN_EVENT_BY_STATUS[status],) if status in RUN_EVENT_BY_STATUS else ()
    # 一旦任务的结果仍然有意义:一旦任务失败，就无法实现。
    # 限制和智能体停止适用于经常性的时间表生命周期。
    if task.schedule_type == "once":
        # 提前进行审判，任务就如以前一样。
        if not once_run_still_scheduled(task, occurrence):
            task.status = ONCE_TASK_STATUS_BY_RUN_STATUS[status]
            # 取消或跳过 ``cancelled`` 保持安静，就像被中断的跑道一样。
            if status in _ONCE_OUTCOME_STATUSES:
                events += ("task_finished",)
    elif await end_condition_reached(session, task, now=finished_at):
        task.status = "completed"
        task.next_run_at = None
        if previous_status in LIVE_TASK_STATUSES:
            events += ("task_finished",)
    elif occurrence.stop_requested_run_id is not None and occurrence.stop_requested_run_id == run_id:
        # 停止时无论跑队本身的结果 PR1 语义上如何适用。通知中包
        # 含 ``run_status``,所以它从未声称完事完事。
        task.status = "paused"
        task.last_error = f"{AGENT_STOP_LAST_ERROR_PREFIX}{run_id}"
        if previous_status != "paused":
            events += ("task_stopped",)
    elif occurrence.goal_objective is not None and await _unmet_streak(session, task, occurrence):
        was_paused = task.status == "paused"
        task.status = "paused"
        task.last_error = AUTO_PAUSE_LAST_ERROR
        if not was_paused:
            events += ("task_paused",)
    task.updated_at = finished_at
    if observer is not None:
        await observer(session, task, occurrence, events=events)
    return True


async def finish_task_at_end_condition(
    session: AsyncSession,
    task: ScheduledTaskRow,
    *,
    occurrence: ScheduledTaskRunRow | None,
    now: datetime,
    observer: FinalizationObserver | None,
) -> None:
    """Complete a task whose ``max_runs`` or ``end_at`` is reached, outside a run.

    The single place, besides ``finalize_occurrence``, that marks a task
    finished: admission rejected as ended (``occurrence`` None), the claim-time
    skip of a queued row, and ``complete_if_ended``. The caller holds the parent
    lock and commits right after, so ``task_finished`` commits with the status
    change. It is emitted only on a live -> finished transition: a path that
    already went through ``finalize_occurrence`` (which emits for the same
    transition) adds nothing here. ``occurrence`` None means an idle finish.
    """
    from sinopharm.persistence.scheduled_tasks.model import LIVE_TASK_STATUSES

    previous_status = task.status
    task.status = "completed"
    task.next_run_at = None
    task.lease_owner = None
    task.lease_expires_at = None
    task.updated_at = now
    if previous_status in LIVE_TASK_STATUSES and observer is not None:
        await observer(session, task, occurrence, events=("task_finished",))


def _end_at_utc(task: ScheduledTaskRow) -> datetime | None:
    """The task's end time as aware UTC, or None when unset or unreadable."""
    value = getattr(task, "end_at", None)
    if not isinstance(value, datetime):
        return None
    try:
        return utc(value)
    except (ValueError, TypeError, OverflowError):
        return None


def lifecycle_reason(task: ScheduledTaskRow, event: str, *, now: datetime, occurrence: ScheduledTaskRunRow | None = None) -> str:
    """Reason code of a lifecycle event (contract ``lifecycle_reasons``).

    A once task's ``task_finished`` reports its run (``once_done`` /
    ``once_failed``) when it comes from that run's outcome. A finish without
    such a run (an end time that passed before the once run) is ``end_at`` or
    ``max_runs`` like a recurring task. An unreadable ``end_at`` reads as
    ``max_runs``.
    """
    if event == "task_stopped":
        return "agent_stop"
    if event == "task_paused":
        return "consecutive_unmet"
    if task.schedule_type == "once" and occurrence is not None and occurrence.status in _ONCE_OUTCOME_STATUSES:
        return "once_done" if task.status == "completed" else "once_failed"
    end_at = _end_at_utc(task)
    try:
        reached = end_at is not None and end_at <= utc(now)
    except (ValueError, TypeError, AttributeError):
        reached = False
    return "end_at" if reached else "max_runs"


def lifecycle_anchor(task: ScheduledTaskRow, occurrence: ScheduledTaskRunRow | None, *, now: datetime) -> str:
    """Dedupe anchor of a lifecycle event: one event per transition, replay-safe.

    An occurrence anchors on its id. An idle finish anchors on its reason: the
    end time (``end:<iso>``) when that end time had passed at ``now`` (reason
    ``end_at``), else the occurrence sequence high-water mark (``seq:<n>``,
    reason ``max_runs``). Re-running ``complete_if_ended`` cannot add a row,
    and an idle ``max_runs`` finish does not take the anchor of a later finish
    at the task's (then still future) end time. A resume with a new end time
    followed by a second finish gets a new anchor.
    """
    if occurrence is not None:
        return occurrence.id
    end_at = _end_at_utc(task)
    if end_at is not None and lifecycle_reason(task, "task_finished", now=now) == "end_at":
        return f"end:{coerce_iso(end_at)}"
    return f"seq:{task.last_occurrence_seq}"
