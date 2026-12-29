from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import socket
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.channels.capabilities import supports_proactive_group_notifications, supports_proactive_notifications
from app.channels.notification_groups import is_notification_group
from app.scheduler.notification_text import NOTIFICATION_LOCALES
from sinopharm.persistence.channel_connections.model import ChannelConnectionRow
from sinopharm.persistence.run.model import RunRow
from sinopharm.persistence.scheduled_task_events import ScheduledTaskEventRepository
from sinopharm.persistence.scheduled_task_runs import ActiveScheduledRunConflict, ScheduledTaskAdmissionRejected
from sinopharm.persistence.scheduled_task_runs.finalization import LIFECYCLE_EVENTS, RUN_EVENT_BY_STATUS, lifecycle_anchor, lifecycle_reason
from sinopharm.persistence.scheduled_task_runs.model import ScheduledTaskRunRow
from sinopharm.persistence.scheduled_task_runs.sql import run_number_expression
from sinopharm.persistence.scheduled_tasks.model import LIVE_TASK_STATUSES
from sinopharm.persistence.thread_meta.model import ThreadMetaRow
from sinopharm.persistence.user.im_notifications import ImNotificationPreferencesRepository
from sinopharm.persistence.user.model import UserPreferenceRow
from sinopharm.runtime import ConflictError, RunRecord
from sinopharm.runtime.run_origin import origin_kind_of
from sinopharm.scheduler.host_notes import RUN_ERROR_DELETED_WHILE_QUEUED, RUN_ERROR_INTERRUPTED, RUN_ERROR_LEASE_LOST, RUN_ERROR_PAUSED_WHILE_QUEUED, RUN_ERROR_QUEUE_TIMEOUT, RUN_ERROR_RESTARTED
from sinopharm.scheduler.schedules import next_run_at, should_advance_schedule_cursor
from sinopharm.scheduler.stop_rule import launch_prompt
from sinopharm.trace_context import ensure_trace_context
from sinopharm.utils.thread_id import validate_thread_id

logger = logging.getLogger(__name__)


def _zone_is_placeholder(task: dict[str, Any]) -> bool:
    """Whether the stored "UTC" only means "no zone was needed" (timezone_source not_needed).

    A chat can save an interval task, or a one-time task whose run_at carries
    an offset, without knowing the user's zone; it stores "UTC". Those times
    are shown in the viewer's zone, so a UTC wall-clock time must not appear
    in the run conversation's title.
    """
    if task.get("timezone") != "UTC":
        return False
    if task.get("schedule_type") == "interval":
        return True
    if task.get("schedule_type") == "once":
        run_at = (task.get("schedule_spec") or {}).get("run_at")
        try:
            return isinstance(run_at, str) and datetime.fromisoformat(run_at).tzinfo is not None
        except ValueError:
            return False
    return False


def _as_utc(value: datetime | str | None) -> datetime | None:
    """A stored timestamp (ISO string from the repository, or a datetime) as aware UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(f"{value[:-1]}+00:00" if value.endswith("Z") else value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _as_utc_or_none(value: object) -> datetime | None:
    """A datetime as aware UTC; anything else (or an unusable value) is None."""
    if not isinstance(value, datetime):
        return None
    try:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _int_or_none(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _chat_event_payload(task, occurrence, event: str, *, run_number: int | None) -> dict[str, Any]:
    """Display snapshot of a lifecycle event (survives task deletion and edits).

    ``run_thread_id`` is set only when the occurrence launched a run (a skipped
    occurrence's thread was never created). ``latest_reason_code`` is the
    unmet reason of that run. Never raises for bad stored values.
    """
    title = task.title.strip() if isinstance(task.title, str) else ""
    stop_condition = getattr(task, "stop_condition", None)
    end_at = _as_utc_or_none(getattr(task, "end_at", None))
    run_status = getattr(occurrence, "status", None) if occurrence is not None else None
    launched = occurrence is not None and occurrence.run_id is not None
    # 运行它的智能体 (编辑在运行活动时被拒绝),所以运
    # 行链接打开了该智能体的路线，而不是由来已久的聊天。
    agent = getattr(task, "assistant_id", None)
    return {
        "task_title": title or None,
        "stop_condition": stop_condition if event == "task_stopped" and isinstance(stop_condition, str) and stop_condition.strip() else None,
        "run_thread_id": occurrence.thread_id if launched else None,
        "run_agent_name": agent.strip() if launched and isinstance(agent, str) and agent.strip() else None,
        "run_number": run_number,
        "run_status": run_status,
        "latest_reason_code": occurrence.error if run_status == "unmet" and isinstance(occurrence.error, str) else None,
        "max_runs": _int_or_none(getattr(task, "max_runs", None)),
        "end_at": end_at.isoformat() if end_at is not None else None,
        "schedule_type": task.schedule_type if isinstance(task.schedule_type, str) else None,
    }


def _origin_thread_share_lock(thread_id: str):
    """``SELECT ... FOR SHARE`` on the originating chat's ``threads_meta`` row.

    The share lock makes a concurrent thread delete wait until this
    finalization commits (Postgres; SQLite already serializes writers), so the
    delete's later ``delete_by_thread`` step removes the line written here. A
    delete that committed first leaves no row to lock, and no line is written.
    """
    return select(ThreadMetaRow.thread_id).where(ThreadMetaRow.thread_id == thread_id).with_for_update(read=True)


def _event_time(task, occurrence) -> datetime:
    """When the reported transition happened (for the ``end_at`` / ``max_runs`` reason)."""
    return _as_utc_or_none(getattr(occurrence, "finished_at", None)) or _as_utc_or_none(getattr(task, "updated_at", None)) or datetime.now(UTC)


# 每起事件(或闲作完)一个 IM 消息:过渡产生的这个顺序的第一个
# 事件。 A一次任务 ``task_finished`` 从来不
# 是消息(它运行事件),参见 ``_notice_event``.
_NOTICE_PRIORITY: tuple[str, ...] = ("task_stopped", "task_paused", "task_finished", "run_failed", "run_unmet", "run_completed")
NOTIFICATION_PAYLOAD_VERSION = 2


def _notice_event(task, occurrence, events: tuple[str, ...], *, now: datetime) -> tuple[str, str | None] | None:
    """The single event an IM notice reports, with its lifecycle reason (None for run events)."""
    for event in _NOTICE_PRIORITY:
        if event not in events:
            continue
        if event == "task_finished":
            reason = lifecycle_reason(task, event, now=now, occurrence=occurrence)
            if reason.startswith("once_"):
                continue
            return event, reason
        if event in LIFECYCLE_EVENTS:
            return event, lifecycle_reason(task, event, now=now, occurrence=occurrence)
        return event, None
    return None


def _idle_notice_key(task_id: str, anchor: str) -> str:
    """Outbox ``task_run_id`` of a finish without an occurrence (fits the 64-char column).

    Derived from the lifecycle anchor, so re-running ``complete_if_ended`` for
    the same end dedupes, and page-created tasks (no event row) get one too.
    """
    digest = hashlib.sha256(f"{task_id}\x00{anchor}".encode()).hexdigest()
    return f"idle:{digest[:48]}"


def _notice_payload(task, occurrence, event: str, reason: str | None, *, locale: str | None) -> dict[str, Any]:
    """Payload v2 of an IM notice (rendered by ``app.scheduler.notification_text``).

    No thread or run ids: notices carry no links. ``task_id`` stays for
    diagnostics only. Never raises for bad stored values.
    """
    title = task.title.strip() if isinstance(task.title, str) else ""
    run_status = getattr(occurrence, "status", None) if occurrence is not None else None
    occurrence_error = getattr(occurrence, "error", None) if occurrence is not None else None
    unmet_reason = occurrence_error if run_status == "unmet" and isinstance(occurrence_error, str) else None
    payload: dict[str, Any] = {
        "payload_version": NOTIFICATION_PAYLOAD_VERSION,
        "task_id": task.id,
        "task_title": title or None,
        "locale": locale,
        "reason_code": unmet_reason if event == "run_unmet" else reason,
        "latest_reason_code": unmet_reason,
        "run_status": run_status if isinstance(run_status, str) else None,
    }
    verdict = getattr(occurrence, "goal_verdict", None) if occurrence is not None else None
    if run_status == "success" and getattr(occurrence, "goal_objective", None) is not None and isinstance(verdict, dict) and verdict.get("satisfied") is True:
        # 只有在目标达到时才出现。 True 因为它依赖于一个假设。
        payload["relied_on_assumption"] = verdict.get("relied_on_assumption") is True
    stop_condition = getattr(task, "stop_condition", None)
    if event == "task_stopped" and isinstance(stop_condition, str) and stop_condition.strip():
        payload["stop_condition"] = stop_condition
    if event == "task_finished":
        payload["max_runs"] = _int_or_none(getattr(task, "max_runs", None))
    return payload


# 共享了活动行走快道和原子-受理冲突道， 返回了相同活动发生条件的字节-同义结果。
_ACTIVE_RUN_CONFLICT_ERROR = "task already has an active run"
# 一个手动触发器，任务在读取和受理之间有所变化。 触发器 REST 和聊天试验将这个精确的结果错误映射到 ``task_changed``。
TASK_CHANGED_ERROR = "scheduled task changed before trigger admission"
_RESTART_RECOVERY_ERROR = RUN_ERROR_RESTARTED
_LEASE_RECOVERY_ERROR = RUN_ERROR_LEASE_LOST
_QUEUE_TIMEOUT_ERROR = RUN_ERROR_QUEUE_TIMEOUT


class ScheduledTaskService:
    def __init__(
        self,
        *,
        task_repo,
        task_run_repo,
        launch_run,
        poll_interval_seconds: int,
        lease_seconds: int,
        max_concurrent_runs: int,
        max_concurrent_runs_per_user: int = 0,
        queue_timeout_seconds: int = 3600,
        multi_instance: bool = False,
        run_lease_grace_seconds: int = 10,
        connection_repo=None,
        notification_repo=None,
        own_stop_available: bool | None = None,
        resolve_human_input_request: Callable[[RunRecord], Any] | None = None,
    ) -> None:
        self._task_repo = task_repo
        self._task_run_repo = task_run_repo
        self._launch_run = launch_run
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._max_concurrent_runs = max_concurrent_runs
        # 启动/运行行上的所有人上限(0=关闭 )。 它从未
        # 超过全球上限，因此，默认值(3个全球上限，每个所有人
        # 2个上限)时，一个所有人总是给其他人留下一个空档。
        self._max_concurrent_runs_per_user = min(max_concurrent_runs_per_user, max_concurrent_runs) if max_concurrent_runs_per_user > 0 else 0
        self._queue_timeout_seconds = queue_timeout_seconds
        self._multi_instance = multi_instance
        self._run_lease_grace_seconds = run_lease_grace_seconds
        # 通知发件箱接线( 问题) #4254: 两种重置
        # 必须同时存在 IM 最终确定的观察员将这些结果列
        # 入成果。 事务 (其内容是在该届会议上的约束);接
        # 生员发送。 None 发送不 IM 通知，请留言
        self._connection_repo = connection_repo
        self._notification_repo = notification_repo
        self._resolve_human_input_request = resolve_human_input_request
        # 计划运行是否获得 stop_scheduled_task scheduler.tool_enabled.
        # 决定一出发口语如何使用户停止规则 stop_rule. launch_prompt.
        # None (生产) 在每次发射时读取活配置， 运行
        # 本身用来授予工具的同源。 bul是固定的测试覆盖。
        self._own_stop_available = own_stop_available
        self._lease_owner = f"{socket.gethostname()}:{uuid.uuid4().hex}"
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._skip_next_lease_reconciliation = False
        self._install_finalization_observers()

    async def _can_stop_itself(self) -> bool:
        """Whether the launched run will be given stop_scheduled_task.

        Read per launch from the live config, like ``start_run`` (which decides
        whether the run gets the tool) and ``/api/features``, so a config reload
        never tells a run to call a tool it does not have.
        """
        if self._own_stop_available is not None:
            return self._own_stop_available
        from sinopharm.config.app_config import get_app_config
        from sinopharm.scheduler.runtime import scheduler_tools_enabled

        try:
            return scheduler_tools_enabled(await asyncio.to_thread(get_app_config))
        except Exception:
            logger.warning("Could not read the scheduler tool setting; phrasing the stop rule without the tool", exc_info=True)
            return False

    @property
    def is_running(self) -> bool:
        """Whether this process's poller is running (automatic runs fire here)."""
        return self._task is not None and not self._task.done()

    def _install_finalization_observers(self) -> None:
        # 总是安装: 聊天事件不需要发包箱。 IM 步骤检查通
        # 话时间的发包线， 因此一个脱发的发包会保留聊天事件。
        for repository in (self._task_repo, self._task_run_repo):
            register = getattr(repository, "set_finalization_observer", None)
            if callable(register):
                register(self._on_finalization)

    async def _on_finalization(self, session, task, occurrence, *, events: tuple[str, ...]) -> None:
        """Stage lifecycle obligations in the transaction that finalizes them.

        Called by ``finalize_occurrence`` and ``finish_task_at_end_condition``
        under the parent lock, before their commit, so every row written here
        commits or rolls back with the state change it reports (also during
        crash and lease recovery). ``occurrence`` is None for an idle finish.

        1. A manual trial drops only its ``run_*`` events (the user is watching
           it); lifecycle events are one-time transitions and are kept.
        2. Lifecycle events become rows for the originating chat.
        3. One IM notice per occurrence (only while the outbox is wired).

        Lookups never raise for bad data (see ``_record_chat_events``); only
        database errors propagate, because swallowing them would break the
        same-transaction guarantee.
        """
        if occurrence is not None and occurrence.status in {"failed", "interrupted"} and "report_subscription" in (getattr(task, "schedule_spec", None) or {}):
            # 收尾与崩溃恢复共用已锁定的任务绑定，禁止从运行元数据推断公司或暂停。
            from app.gateway.skill_studio.subscriptions import REPORT_FAILURE, SCOPE_REVOKED, fixed_scope_changed

            binding = task.schedule_spec["report_subscription"]
            occurrence.error = task.last_error = RUN_ERROR_INTERRUPTED if occurrence.status == "interrupted" else REPORT_FAILURE
            if task.status in LIVE_TASK_STATUSES and isinstance(binding, dict) and binding.get("scope_mode") == "fixed" and await fixed_scope_changed(session, task.user_id, binding):
                task.status = "paused"
                occurrence.error = task.last_error = SCOPE_REVOKED
        if occurrence is not None and occurrence.trigger == "manual":
            events = tuple(event for event in events if event not in RUN_EVENT_BY_STATUS.values())
        lifecycle = tuple(event for event in events if event in LIFECYCLE_EVENTS)
        if lifecycle:
            await self._record_chat_events(session, task, occurrence, lifecycle)
        if self._notification_repo is not None and self._connection_repo is not None:
            await self._enqueue_notice(session, task, occurrence, events)

    async def _record_chat_events(self, session, task, occurrence, events: tuple[str, ...]) -> None:
        """Write one display-only event row per lifecycle event for the originating chat.

        Page-created tasks have no originating chat, and a deleted chat gets no
        new rows. Bad stored data falls back (blank title -> None, unreadable
        end time -> ``max_runs`` / ``seq:`` anchor, missing run -> None).
        """
        origin_thread_id = getattr(task, "origin_thread_id", None)
        if not isinstance(origin_thread_id, str) or not origin_thread_id:
            return
        if await session.scalar(_origin_thread_share_lock(origin_thread_id)) is None:
            return
        now = _event_time(task, occurrence)
        anchor = lifecycle_anchor(task, occurrence, now=now)
        after_run_id = await session.scalar(select(RunRow.run_id).where(RunRow.thread_id == origin_thread_id, RunRow.operation_kind == "run").order_by(RunRow.created_at.desc(), RunRow.run_id.desc()).limit(1))
        run_number = None
        if occurrence is not None:
            value = await session.scalar(select(run_number_expression(ScheduledTaskRunRow)).where(ScheduledTaskRunRow.id == occurrence.id))
            run_number = _int_or_none(value)
        for event in events:
            reason = lifecycle_reason(task, event, now=now, occurrence=occurrence)
            await ScheduledTaskEventRepository.record_in_session(
                session,
                user_id=task.user_id,
                task_id=task.id,
                thread_id=origin_thread_id,
                occurrence_id=occurrence.id if occurrence is not None else None,
                anchor=anchor,
                event=event,
                reason_code=reason,
                after_run_id=after_run_id,
                payload=_chat_event_payload(task, occurrence, event, run_number=run_number),
            )

    async def _enqueue_notice(self, session, task, occurrence, events: tuple[str, ...]) -> None:
        """Stage the occurrence's one IM notice for each push-capable binding of the owner.

        Rows are deduplicated on ``(task_run_id, event, provider, target)``,
        so recovery re-finalizing nothing (``finalize_occurrence`` returns
        False) and a replayed idle finish (same anchor) add nothing. Providers
        without proactive push get no row. Plain manual trials reach here
        without run events and send nothing; interrupted runs have no event.
        """
        now = _event_time(task, occurrence)
        selected = _notice_event(task, occurrence, events, now=now)
        if selected is None:
            return
        event, reason = selected
        bindings = [
            binding
            for binding in await session.scalars(select(ChannelConnectionRow).where(ChannelConnectionRow.owner_user_id == task.user_id, ChannelConnectionRow.status == "connected"))
            if binding.provider and binding.external_account_id and supports_proactive_notifications(binding.provider)
        ]
        group_connection_id = getattr(task, "notification_group_connection_id", None)
        if not bindings and not group_connection_id:
            return
        # 只有在有潜在接收者时，才以选择退出方式进行序列化。
        preferences = await ImNotificationPreferencesRepository.get_in_session(session, task.user_id, lock_owner=True)
        bindings = [
            binding
            for binding in bindings
            if preferences.get(binding.provider, False)
            # QQ 组成员OpenIDs不是 C2C 收件人名空间。
            and (binding.provider != "qq" or ((binding.metadata_json or {}).get("chat_type") == "c2c" and (binding.workspace_id or "").endswith(":c2c")))
        ]
        payload = _notice_payload(task, occurrence, event, reason, locale=await self._owner_locale(session, task.user_id))
        task_run_id = occurrence.id if occurrence is not None else _idle_notice_key(task.id, lifecycle_anchor(task, occurrence, now=now))
        recipients = [(binding.provider, binding.external_account_id, payload) for binding in bindings]
        if group_connection_id:
            group_row = await session.scalar(select(ChannelConnectionRow).where(ChannelConnectionRow.id == group_connection_id))
            if group_row is None:
                # 正常断开软调 ChannelConnectionRow
                # (状态="被撤销"),保持了 group_row.
                # 提供者完好无损，如果在之前交付后该行被硬删除，
                # 那么在倒回"费修"后，从出道口历史中取回其提供方。
                from sinopharm.persistence.notification_deliveries.model import NotificationDeliveryRow

                prior_provider = await session.scalar(
                    select(NotificationDeliveryRow.provider)
                    .where(
                        NotificationDeliveryRow.owner_user_id == task.user_id,
                        NotificationDeliveryRow.target == group_connection_id,
                    )
                    .order_by(NotificationDeliveryRow.created_at.desc())
                    .limit(1)
                )
                group_provider: str | None = prior_provider if isinstance(prior_provider, str) and supports_proactive_group_notifications(prior_provider) else "feishu"
            elif group_row.owner_user_id == task.user_id and isinstance(group_row.provider, str) and supports_proactive_group_notifications(group_row.provider):
                group_provider = group_row.provider
            else:
                group_provider = None
            if group_provider and preferences.get(group_provider, False):
                # 保留选定的约束性身份，即使它被移除:后台任务在检查其所有人后记录明确失败的交付。
                recipients.append((group_provider, group_connection_id, {**payload, "target_type": "group"}))
        for provider, target, notice_payload in recipients:
            await self._notification_repo.enqueue_in_session(
                session,
                task_id=task.id,
                task_run_id=task_run_id,
                run_id=occurrence.run_id if occurrence is not None else None,
                event=event,
                provider=provider,
                target=target,
                owner_user_id=task.user_id,
                payload=notice_payload,
            )

    @staticmethod
    async def _owner_locale(session, user_id: str) -> str | None:
        """The owner's UI language preference, or None (= ``channel_connections.notification_locale``).

        A missing, invalid or unreadable stored value falls back instead of
        raising (liveness rule: the observer must not wedge recovery). Database
        errors still propagate.
        """
        try:
            value = await session.scalar(select(UserPreferenceRow.value).where(UserPreferenceRow.user_id == user_id, UserPreferenceRow.key == "locale"))
        except (ValueError, TypeError, KeyError):
            # 无可解码存储 JSON json.JSONDecodeError 是a ValueError.
            return None
        return value if isinstance(value, str) and value in NOTIFICATION_LOCALES else None

    def detach_notification_outbox(self) -> None:
        """Stop enqueueing run notifications (issue #4254).

        The Gateway calls this when the delivery side cannot start, so the outbox
        does not fill with rows nothing will send.
        """
        self._connection_repo = None
        self._notification_repo = None
        self._install_finalization_observers()

    async def run_once(self, *, now: datetime) -> None:
        if self._multi_instance:
            if self._skip_next_lease_reconciliation:
                self._skip_next_lease_reconciliation = False
            else:
                await self._reconcile_active_state(now=now)
        else:
            await self._task_run_repo.recover_expired_launch_claims(
                error=_LEASE_RECOVERY_ERROR,
                now=now,
            )
            try:
                finalized = await self._task_repo.reconcile_terminal_runs(now=now)
                if finalized:
                    logger.info("Finalized %d scheduled occurrence(s) from terminal durable runs", finalized)
            except Exception:
                # 通行证已经隔离了每起事故的失败。剩下的失败 e.g. 候选人查询)绝不能跳过受理或排队排出排队进行这次投票。
                logger.exception("Failed to reconcile terminal scheduled runs")
        await self._expire_waiting_runs(now=now)
        await self._drain_queue(now=now)
        # 接纳和执行能力是分开的。即使所有执行时间都繁
        # 忙，也继续发生适当事件。 claim_queued_run
        # 在数据库锁下适用全球发射预算。
        claimed = await self._task_repo.claim_due_tasks(
            now=now,
            lease_owner=self._lease_owner,
            lease_seconds=self._lease_seconds,
            limit=self._max_concurrent_runs,
        )
        for task in claimed:
            await self.dispatch_task(task, now=now, trigger="scheduled")

    @staticmethod
    def _is_overlap_conflict(exc: Exception) -> bool:
        if isinstance(exc, ConflictError):
            return True
        # ``start_run`` 将运行管理器的入场
        # 冲突转换为此键 HTTP )409. 其他
        # 409s(偶联键不匹配，会话或助手漂移)是永久发射
        # 失败。重试它们会保持出场排队状态直到队列超时。
        #
        # 将导入本地端保留，以避免更改调度器模块的负载时
        # 间导入图。 调度器由网关接线， 其中
        # ``app.gateway.services`` 已经
        # 装入， 因此此搜索得到保证。 不将分类移到这里
        # 总是可以导入的依赖性， 则不能使其具有可选性。
        from app.gateway.services import BusyThreadConflict

        return isinstance(exc, BusyThreadConflict)

    @staticmethod
    def _task_status_for_failure(task: dict[str, Any], *, trigger: str) -> str:
        if trigger == "manual":
            # 失败的手动触发器不能消耗任务预定的未来:一个
            # `once` 任务与 run_at 仍然在前
            # 面，否则会被翻转为"失败",再也没有声称过。
            return task.get("status") or "enabled"
        if task["schedule_type"] == "once":
            return "failed"
        return "enabled"

    @staticmethod
    def _task_status_for_launch(task: dict[str, Any], *, trigger: str, next_at: datetime | None) -> str:
        # 一次写入的任务级别状态 _launch_run 已经产生了一
        # 个活跑。 `once` 任务将“运行”到
        # handle_run_completion 观察真正的终端结果。 如果运行失败
        # 或进程失效， 在启动时宣布“ 完成” 将粘住( 启动调节为
        # cancel_stuck_once_tasks) 手动审判前
        # 运行时间 ``next_at`` 尚未设定 )。 运行时间不是运行
        # 时间: 与失败的测试一样， 它不能消耗任务预定的未来。 保持与
        # projection.once_run_still_scheduled
        # 同步， 当审判结束时， 规则是相同的。 如果它们不同意， 则
        # 一个测试会将任务“ 运行” 隐藏起来， 并且卡通恢复最终会拥有它。
        if task["schedule_type"] == "once" and (trigger != "manual" or next_at is None):
            return "running"
        if trigger == "manual" and task.get("status") == "paused":
            return "paused"
        return "enabled"

    @staticmethod
    def _next_run_at_after_launch(
        task: dict[str, Any],
        *,
        trigger: str,
        now: datetime,
    ) -> datetime | str | None:
        """Keep a recurring task's cadence when a manual trial launches.

        A manual run is an extra trial and must not consume the task's next
        scheduled occurrence. One-time tasks retain their existing boundary
        semantics, so only recurring manual launches keep the stored value.
        """
        if not should_advance_schedule_cursor(task["schedule_type"], trigger=trigger):
            return task.get("next_run_at")
        return next_run_at(
            task["schedule_type"],
            task["schedule_spec"],
            task["timezone"],
            now=now,
        )

    async def dispatch_task(
        self,
        task: dict[str, Any],
        *,
        now: datetime,
        trigger: str,
    ) -> dict[str, Any]:
        end_check = getattr(self._task_repo, "complete_if_ended", None)
        if trigger == "scheduled" and callable(end_check) and await end_check(task["id"], user_id=task.get("user_id"), now=now):
            return {"outcome": "completed", "task_run_id": None, "run_id": None, "thread_id": task.get("thread_id"), "error": None}
        expected_lease_owner = self._lease_owner if trigger == "scheduled" else None
        execution_thread_id = task.get("thread_id")
        if task.get("context_mode") == "fresh_thread_per_run" or execution_thread_id is None:
            execution_thread_id = str(uuid.uuid4())
        try:
            validate_thread_id(execution_thread_id)
        except ValueError as exc:
            # 线条编号合同集中之前，行会一直存在，可能持有当
            # 时有效的ID(凹陷，无限长度),但现在的卡通模
            # 式失败。 通过正常故障记账方式而不是提高:这里
            # 未发现 ValueError 的路由会浮出
            # HTTP )500个手动触发器，在计票人中，中止
            # 索赔批次的其余部分是每个周期，而任
            # 务本身从未标有 last_error
            task_status = self._task_status_for_failure(task, trigger=trigger)
            await self._task_repo.update_after_launch(
                task["id"],
                status=task_status,
                next_run_at=self._next_run_at_after_launch(task, trigger=trigger, now=now),
                last_run_at=now,
                last_run_id=None,
                last_thread_id=execution_thread_id,
                last_error=str(exc),
                increment_run_count=False,
                expected_lease_owner=expected_lease_owner,
            )
            return {
                "outcome": "failed",
                "task_run_id": None,
                "run_id": None,
                "thread_id": execution_thread_id,
                "error": str(exc),
            }
        active = await self._task_run_repo.get_active_run(task["id"])
        if active is not None:
            if trigger == "scheduled":
                await self._release_admission_lease(task, trigger=trigger)
            return self._existing_active_result(active, execution_thread_id, trigger=trigger)

        task_run_id = f"task-run-{uuid.uuid4().hex}"
        try:
            await self._task_run_repo.create(
                run_record_id=task_run_id,
                task_id=task["id"],
                thread_id=execution_thread_id,
                scheduled_for=now,
                trigger=trigger,
                status="queued",
                coordinate_with_task=True,
                expected_task_user_id=task.get("user_id"),
                expected_task_status=task.get("status") if trigger == "manual" else None,
                expected_task_updated_at=task.get("updated_at") if trigger == "manual" else None,
                expected_task_lease_owner=self._lease_owner if trigger == "scheduled" else None,
                release_task_lease_status="enabled" if trigger == "scheduled" else None,
            )
        except ActiveScheduledRunConflict:
            active = await self._task_run_repo.get_active_run(task["id"])
            if trigger == "scheduled":
                await self._release_admission_lease(task, trigger=trigger)
            if active is None:
                return self._active_run_conflict_result(execution_thread_id)
            return self._existing_active_result(active, execution_thread_id, trigger=trigger)
        except ScheduledTaskAdmissionRejected as exc:
            if exc.reason == "ended":
                return {"outcome": "completed", "task_run_id": None, "run_id": None, "thread_id": execution_thread_id, "error": None}
            if exc.reason == "not_found":
                return {
                    "outcome": "not_found",
                    "task_run_id": None,
                    "run_id": None,
                    "thread_id": execution_thread_id,
                    "error": "scheduled task no longer exists",
                }
            return {
                "outcome": "conflict",
                "task_run_id": None,
                "run_id": None,
                "thread_id": execution_thread_id,
                "error": TASK_CHANGED_ERROR,
            }

        # 排行式受理插入了队列行并发布了其母租借地事务。 手动受理证实，这个任务快照仍然在同一母锁下进行。
        queued = {
            "id": task_run_id,
            "task_id": task["id"],
            "thread_id": execution_thread_id,
            "trigger": trigger,
            # 冻结合成行中已承认的发生时间:如果这次发射在
            # 稍后再次试验，或 start_run 's
            # 幂等性键看到不同的请求，下面的出处必须相同。
            "scheduled_for": now,
        }
        return await self._attempt_queued_run(task, queued, now=now)

    async def _release_admission_lease(self, task: dict[str, Any], *, trigger: str) -> None:
        status = "enabled" if trigger == "scheduled" else (task.get("status") or "enabled")
        await self._task_repo.release_dispatch_lease(
            task["id"],
            expected_lease_owner=self._lease_owner if trigger == "scheduled" else None,
            status=status,
        )

    async def _attempt_queued_run(
        self,
        task: dict[str, Any],
        queued: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        """Turn one queued occurrence into a live run under its own trace scope.

        The poller is a non-HTTP entry point, so no ``TraceMiddleware`` has
        bound anything: each occurrence opens its own scope rather than
        sharing one id across a whole poll cycle. A manual trigger arrives
        inside a Gateway request and keeps that request's trace instead, so
        the launched run stays correlated with the call that asked for it.
        """
        with ensure_trace_context():
            return await self._launch_queued_occurrence(task, queued, now=now)

    async def _launch_queued_occurrence(
        self,
        task: dict[str, Any],
        queued: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        task_run_id = queued["id"]
        execution_thread_id = queued["thread_id"]
        trigger = queued["trigger"]
        claimed = await self._task_run_repo.claim_queued_run(
            task_run_id,
            lease_owner=self._lease_owner,
            now=now,
            lease_seconds=self._lease_seconds,
            global_max_concurrent_runs=self._max_concurrent_runs,
            per_user_max_concurrent_runs=self._max_concurrent_runs_per_user,
        )
        if claimed is None:
            return self._queued_result(task_run_id, execution_thread_id)

        # 追踪_launch_run是否产生了一次活
        # 跑。 发射后记账失败必须保留非终端插槽，
        # 所以以后的民意测验不能两度启动相同的事件。
        launched_run_id: str | None = None
        launched_thread_id: str | None = None
        launch_succeeded = False
        is_report = "report_subscription" in (task.get("schedule_spec") or {})
        try:
            # 目标，注释，停止规则和先前运行的引用适用
            # 于每个任务，无论是聊天还是创建的任务页面。
            metadata = {"scheduled_task_id": task["id"], "scheduled_task_run_id": task_run_id, "scheduled_trigger": trigger, "scheduled_context_mode": task.get("context_mode")}
            if task.get("origin_thread_id") is not None:
                metadata["scheduled_tool_created"] = True  # 仅限信息停止规则只在此构
            # 成， 从未存储在提示中。
            prompt = launch_prompt(task["prompt"], task.get("stop_condition"), can_stop=await self._can_stop_itself())
            notes = task.get("standing_notes") or []
            if notes:
                prompt += "\n\n<standing_notes>\n" + "\n".join(f"- {note}" for note in notes) + "\n</standing_notes>"
            if task.get("goal_objective") is not None:
                metadata["scheduled_goal_objective"] = task["goal_objective"]
            previous_lookup = getattr(self._task_run_repo, "previous_occurrence", None)
            if task.get("context_mode") == "fresh_thread_per_run" and task["schedule_type"] != "once" and callable(previous_lookup):
                previous = await previous_lookup(task["id"], before_task_run_id=task_run_id)
                if previous is not None and previous.get("thread_id") != execution_thread_id:
                    metadata["scheduled_previous_thread_id"] = previous["thread_id"]
            origin, title = await self._launch_provenance(task, queued, now=now)
            launch_options = {}
            if is_report:
                # 以本次任务持久化的计划时刻为准，跨月补跑不能改变原账期。
                scheduled_for = _as_utc(queued.get("scheduled_for"))
                if scheduled_for is None:
                    raise ValueError("定时报表缺少计划时刻")
                launch_options["report_subscription"] = {
                    "binding": task["schedule_spec"]["report_subscription"],
                    "scheduled_for": scheduled_for.isoformat(),
                    "timezone": task["timezone"],
                    "notification_scope": "personal_and_group" if task.get("notification_group_connection_id") else "personal",
                }
            result = await self._launch_run(
                thread_id=execution_thread_id,
                assistant_id=task.get("assistant_id"),
                prompt=prompt,
                owner_user_id=task.get("user_id"),
                metadata=metadata,
                origin=origin,
                title=title,
                **launch_options,
            )
            launch_succeeded = True
            launched_run_id = result["run_id"]
            launched_thread_id = result["thread_id"]
            next_at = self._next_run_at_after_launch(task, trigger=trigger, now=now)
            task_status = self._task_status_for_launch(task, trigger=trigger, next_at=next_at)
            await self._record_launched_run(
                task_run_id=task_run_id,
                task_id=task["id"],
                run_id=launched_run_id,
                started_at=now,
            )
            await self._task_repo.update_after_launch(
                task["id"],
                status=task_status,
                next_run_at=next_at,
                last_run_at=now,
                last_run_id=launched_run_id,
                last_thread_id=launched_thread_id,
                last_error=None,
                increment_run_count=True,
                task_run_id=task_run_id,
                # 与上方跑行所写相同的赛跑:快快跑所写的"完成
                # 钩"可能已经完成了一项 `once` 任务。
                protect_terminal=True,
            )
            return {
                "outcome": "launched",
                "task_run_id": task_run_id,
                "run_id": launched_run_id,
                "thread_id": launched_thread_id,
                "error": None,
            }
        except Exception as exc:
            if not launch_succeeded and self._is_overlap_conflict(exc):
                # 重排时也不能把绑定、授权摘要或外部异常详情写入队列。
                error = None if is_report else str(exc)
                await self._task_run_repo.requeue_claimed_run(
                    task_run_id,
                    lease_owner=self._lease_owner,
                    error=error,
                )
                return self._queued_result(task_run_id, execution_thread_id, error=error)

            pause = False
            if is_report:
                from app.gateway.skill_studio.subscriptions import REPORT_FAILURE, FixedScopeRevoked, safe_issue

                # 普通关账或版本异常仅本次失败。暂停只认服务端复核抛出的异常类型。
                pause = isinstance(exc, FixedScopeRevoked)
                error = safe_issue(exc) or REPORT_FAILURE
            else:
                error = str(exc)

            next_at = self._next_run_at_after_launch(task, trigger=trigger, now=now)

            if launch_succeeded:
                # _launch_run成功，所以尽管
                # 发射后记账提高了，运行还是直播。 保
                # 留任务运行行"运行",使其继续持有任务
                # 单个活槽(防止在下发时重复出动),并
                # 坚持 run_id 母任务回收。 /
                # 校正/ 取消。 这些写法是最佳的 :
                # 如果 DB 还在下行保持"排队"——仍然活动，仍然保持插槽——所以我们记录并报告发射的跑道，这样调用方知道跑道正在飞行中。
                task_status = self._task_status_for_launch(task, trigger=trigger, next_at=next_at)
                try:
                    await self._record_launched_run(
                        task_run_id=task_run_id,
                        task_id=task["id"],
                        run_id=launched_run_id,
                        started_at=now,
                    )
                except Exception:
                    logger.exception(
                        "Scheduled task-run %s: post-launch bookkeeping failed; run %s is still live (task %s)",
                        task_run_id,
                        launched_run_id,
                        task["id"],
                        exc_info=not is_report,
                    )
                try:
                    await self._task_repo.update_after_launch(
                        task["id"],
                        status=task_status,
                        next_run_at=next_at,
                        last_run_at=now,
                        last_run_id=launched_run_id,
                        last_thread_id=launched_thread_id,
                        # 记账例外是基础设施层面的瞬态，而不
                        # 是运行层面的失败:运行启动且仍在飞
                        # 行中。清晰 last_error 就
                        # 像成功路径一样，任务列表不会显示运
                        # 行在积极运行中的任务的错误。真实的
                        # 终端结果由 handle_run_completion 来写。
                        # 瞬间本身在上方被记录下来。
                        last_error=None,
                        increment_run_count=True,
                        task_run_id=task_run_id,
                        protect_terminal=True,
                    )
                except Exception:
                    logger.exception(
                        "Scheduled task %s: post-launch update failed; run %s is still live",
                        task["id"],
                        launched_run_id,
                        exc_info=not is_report,
                    )
                return {
                    "outcome": "launched",
                    "task_run_id": task_run_id,
                    "run_id": launched_run_id,
                    "thread_id": launched_thread_id,
                    "error": error,
                }

            # _launch_run 本身失败(或之前的一
            # 步):没有创建活跑，因此可以安全地释放活槽。
            finalized = await self._task_run_repo.fail_launching_run(
                task_run_id,
                task_id=task["id"],
                lease_owner=self._lease_owner,
                error=error,
                pause=pause,
                now=now,
            )
            if not finalized:
                logger.warning(
                    "Scheduled task-run %s lost its launch claim before failure bookkeeping; leaving recovery-owned state unchanged",
                    task_run_id,
                )
                return self._queued_result(task_run_id, execution_thread_id, error=error)
            return {
                "outcome": "failed",
                "task_run_id": task_run_id,
                "run_id": None,
                "thread_id": execution_thread_id,
                "error": error,
            }

    async def _launch_provenance(self, task: dict[str, Any], queued: dict[str, Any], *, now: datetime) -> tuple[dict[str, Any], str | None]:
        """What the run thread shows about this launch, and its title.

        ``origin`` carries the user-language parts (instructions, stop
        condition, notes) so the run thread never has to show the launched
        text, which also holds host-written English. The run number is the
        one the run row shows once the launch is accounted.
        """
        trigger = queued["trigger"]
        # 使用每次触发时的允许时间。 排队排出线
        # 进行人工重试必须复制第一个请求的出处;
        # 倒回重试时钟变化 start_run 's 幂等输入。
        scheduled_for = _as_utc(queued.get("scheduled_for")) or now
        run_number = None
        number_lookup = getattr(self._task_run_repo, "run_number", None)
        if trigger == "scheduled" and callable(number_lookup):
            try:
                run_number = await number_lookup(queued["id"])
            except Exception:
                logger.warning("Scheduled task-run %s: run number lookup failed", queued["id"], exc_info=True)
        origin = {
            "task_id": task["id"],
            "task_run_id": queued["id"],
            "trigger": trigger,
            "run_number": run_number,
            "scheduled_for": scheduled_for.isoformat(),
            "timezone": task["timezone"],
            "schedule_type": task.get("schedule_type"),
            "task_title": task.get("title") or "",
            "instructions": task["prompt"],
            "stop_condition": task.get("stop_condition"),
            "standing_notes": list(task.get("standing_notes") or []),
        }
        title = None
        if task.get("context_mode") == "fresh_thread_per_run":
            title = origin["task_title"][:80]
            if not _zone_is_placeholder(task):
                title = f"{title} · {scheduled_for.astimezone(ZoneInfo(task['timezone'])):%m-%d %H:%M}"
            elif run_number is not None:
                # 读者不会认出哪个区域: 说出跑步的时间，不是 UTC 时间。
                title = f"{title} · #{run_number}"
        return origin, title

    async def _record_launched_run(
        self,
        *,
        task_run_id: str,
        task_id: str,
        run_id: str,
        started_at: datetime,
    ) -> None:
        updated = await self._task_run_repo.update_status(
            task_run_id,
            status="running",
            run_id=run_id,
            started_at=started_at,
            protect_terminal=True,
            expected_lease_owner=self._lease_owner,
        )
        if updated:
            return
        reconciled = await self._task_run_repo.reconcile_launched_run(
            task_run_id,
            task_id=task_id,
            run_id=run_id,
            started_at=started_at,
        )
        if not reconciled:
            logger.error(
                "Scheduled task-run %s launched durable run %s but could not restore its occurrence association",
                task_run_id,
                run_id,
            )

    def _active_run_conflict_result(self, thread_id: str) -> dict[str, Any]:
        """Manual-trigger response when the task already has an active run.

        Nothing was scheduled to happen, so no run-history row is recorded; the
        router maps this to a 409.
        """
        return {
            "outcome": "conflict",
            "task_run_id": None,
            "run_id": None,
            "thread_id": thread_id,
            "error": _ACTIVE_RUN_CONFLICT_ERROR,
        }

    def _existing_active_result(
        self,
        active: dict[str, Any],
        thread_id: str,
        *,
        trigger: str,
    ) -> dict[str, Any]:
        if active["status"] == "queued":
            # 没有发现新的情况。调用方报告等待者。
            return self._queued_result(active["id"], active["thread_id"], existing=True)
        return self._active_run_conflict_result(thread_id)

    @staticmethod
    def _queued_result(
        task_run_id: str,
        thread_id: str,
        *,
        error: str | None = None,
        existing: bool = False,
    ) -> dict[str, Any]:
        return {
            "outcome": "queued",
            "task_run_id": task_run_id,
            "run_id": None,
            "thread_id": thread_id,
            "error": error,
            "existing": existing,
        }

    async def _drain_queue(self, *, now: datetime) -> None:
        queued_rows = await self._task_run_repo.list_queued_runs(
            limit=max(16, self._max_concurrent_runs * 4),
            per_user_max_concurrent_runs=self._max_concurrent_runs_per_user,
        )
        for queued in queued_rows:
            await self._task_repo.release_queued_admission_lease(queued["task_id"])
            task = await self._task_repo.get_internal(queued["task_id"])
            if task is None:
                await self._task_run_repo.update_status(
                    queued["id"],
                    status="interrupted",
                    error=RUN_ERROR_DELETED_WHILE_QUEUED,
                    finished_at=now,
                )
                continue
            # 暂停会抑制自动发生， 但手动触发是一个明确的请求，
            # 并且总是允许运行而不恢复时间表。 稍后的暂停仍然会
            # 取消一个已经排队的手动行， 解析到
            # pause_with_queue_cancellation ()。
            if task.get("status") == "paused" and queued["trigger"] != "manual":
                await self._task_run_repo.update_status(
                    queued["id"],
                    status="interrupted",
                    error=RUN_ERROR_PAUSED_WHILE_QUEUED,
                    finished_at=now,
                )
                continue
            await self._attempt_queued_run(task, queued, now=now)

    async def _expire_waiting_runs(self, *, now: datetime) -> None:
        await self._task_run_repo.expire_queued_runs(
            created_before=now - timedelta(seconds=self._queue_timeout_seconds),
            error=_QUEUE_TIMEOUT_ERROR,
            now=now,
        )

    async def handle_run_completion(self, record: RunRecord) -> None:
        if getattr(record, "terminal_status_persisted", True) is False:
            return
        metadata = record.metadata or {}
        task_id = metadata.get("scheduled_task_id")
        task_run_id = metadata.get("scheduled_task_run_id")
        user_id = record.user_id
        if not isinstance(task_id, str) and not isinstance(task_run_id, str):
            await self._handle_ordinary_run_completion(record)
            return
        if not isinstance(task_id, str) or not isinstance(task_run_id, str) or not user_id:
            return

        terminal_status: Literal["success", "failed", "interrupted", "unmet"] | None
        if record.status.value == "success":
            terminal_status = "success"
            error = None
            verdict = getattr(record, "goal_verdict", None)
            if metadata.get("scheduled_goal_objective") is not None and (not isinstance(verdict, dict) or verdict.get("satisfied") is not True):
                terminal_status = "unmet"
                error = (verdict.get("stand_down_reason") if isinstance(verdict, dict) else None) or "no_verdict"
        elif record.status.value == "interrupted":
            # 与"失败"区分:中断(用户取消，
            # 同线接管)不带出错，不是执行失败。
            terminal_status = "interrupted"
            error = record.error or RUN_ERROR_INTERRUPTED
        elif record.status.value in {"error", "timeout"}:
            terminal_status = "failed"
            error = record.error
        else:
            terminal_status = None
            error = record.error
        if terminal_status is None:
            return

        completion_kwargs = {}
        if metadata.get("scheduled_goal_objective") is not None:
            completion_kwargs["goal_verdict"] = getattr(record, "goal_verdict", None)
        # 结果及其通知(聊天活动， IM 出栏行)
        # 以一事务的形式承诺:最终完成观察者将分期
        # 完成。 完成记录无一记录(另一起运行的发
        # 生，已经通过恢复而完成)则宣布无一记录。
        await self._task_repo.complete_run(
            task_id,
            user_id=user_id,
            task_run_id=task_run_id,
            run_id=record.run_id,
            status=terminal_status,
            error=error,
            finished_at=datetime.now(UTC),
            **completion_kwargs,
        )

    async def _handle_ordinary_run_completion(self, record: RunRecord) -> None:
        if self._notification_repo is None or self._connection_repo is None:
            return
        if getattr(record, "terminal_status_persisted", True) is False:
            return
        user_id = record.user_id
        if not isinstance(user_id, str) or not user_id.strip():
            return
        operation_kind = str(getattr(record, "operation_kind", "run"))
        if operation_kind != "run":
            return
        metadata = record.metadata if isinstance(record.metadata, Mapping) else {}
        if origin_kind_of(metadata) in {"im_channel", "github", "schedule"} or metadata.get("channel_source") or metadata.get("im_channel"):
            return
        abort_event = getattr(record, "abort_event", None)
        if (abort_event is not None and abort_event.is_set()) or record.status.value == "interrupted":
            return

        human_input = getattr(record, "human_input_request", None)
        if human_input is None and self._resolve_human_input_request is not None:
            try:
                resolved = self._resolve_human_input_request(record)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
                human_input = resolved
            except Exception:
                logger.warning("Could not inspect human input request for run %s", record.run_id, exc_info=True)
                human_input = None
        if not isinstance(human_input, Mapping) or human_input.get("kind") not in {None, "human_input_request"}:
            human_input = None

        if record.status.value == "success" and human_input is not None:
            event = "human_input_requested"
            source_kind = "human_input_request"
            request_id = str(human_input.get("request_id") or human_input.get("tool_call_id") or record.run_id).strip() or record.run_id
            source_key = f"{record.thread_id}:{request_id}"[:128]
            question = str(human_input.get("question") or "").strip() or None
        elif record.status.value == "success":
            verdict = getattr(record, "goal_verdict", None)
            if isinstance(verdict, Mapping) and verdict.get("satisfied") is not True:
                return
            event = "run_completed"
            source_kind = "run"
            source_key = record.run_id
            request_id = None
            question = None
        elif record.status.value in {"error", "timeout"}:
            event = "run_failed"
            source_kind = "run"
            source_key = record.run_id
            request_id = None
            question = None
        else:
            return

        session_factory = getattr(self._notification_repo, "session_factory", None)
        if session_factory is None:
            return
        group_connection_id = metadata.get("notification_group_connection_id")
        if not isinstance(group_connection_id, str) or not group_connection_id.strip():
            group_connection_id = None
        else:
            group_connection_id = group_connection_id.strip()

        async with session_factory() as session:
            # 便宜只读预出门: 运行时通知是选择入门(默
            # 认出 False ),因此运行给没有扫描
            # 绑定，查询会话元数据，或者取出写锁的用户。
            unlocked_preferences = await ImNotificationPreferencesRepository.get_in_session(
                session,
                user_id,
                lock_owner=False,
                include_events=True,
            )
            if not unlocked_preferences.get(event, False):
                return
            persisted_run = await session.get(RunRow, record.run_id)
            if persisted_run is not None and persisted_run.status != record.status.value:
                return
            candidate_bindings = [
                (binding.provider, binding.external_account_id)
                for binding in await session.scalars(
                    select(ChannelConnectionRow).where(
                        ChannelConnectionRow.owner_user_id == user_id,
                        ChannelConnectionRow.status == "connected",
                    )
                )
                if binding.provider
                and binding.external_account_id
                and supports_proactive_notifications(binding.provider)
                and (binding.provider != "qq" or ((binding.metadata_json or {}).get("chat_type") == "c2c" and (binding.workspace_id or "").endswith(":c2c")))
            ]
            candidate_group_provider: str | None = None
            if group_connection_id:
                group_row = await session.scalar(select(ChannelConnectionRow).where(ChannelConnectionRow.id == group_connection_id))
                if (
                    group_row is not None
                    and group_row.owner_user_id == user_id
                    and isinstance(group_row.provider, str)
                    and supports_proactive_group_notifications(group_row.provider)
                    and is_notification_group(
                        provider=group_row.provider,
                        status=group_row.status,
                        workspace_id=group_row.workspace_id,
                        metadata=group_row.metadata_json,
                    )
                ):
                    candidate_group_provider = group_row.provider
            if not candidate_bindings and candidate_group_provider is None:
                return

            thread_title = None
            try:
                thread_title = await session.scalar(
                    select(ThreadMetaRow.display_name).where(
                        ThreadMetaRow.thread_id == record.thread_id,
                        ThreadMetaRow.user_id == user_id,
                    )
                )
            except Exception:
                thread_title = None
            if not isinstance(thread_title, str) or not thread_title.strip():
                raw_title = metadata.get("title") or getattr(record, "first_human_message", None)
                thread_title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else None
            else:
                thread_title = thread_title.strip()
            locale = await self._owner_locale(session, user_id)

        run_status = "success" if record.status.value == "success" else "failed"
        payload: dict[str, Any] = {
            "payload_version": NOTIFICATION_PAYLOAD_VERSION,
            "source_kind": source_kind,
            "thread_id": record.thread_id,
            "task_title": thread_title,
            "locale": locale,
            "run_status": run_status,
        }
        if event == "human_input_requested":
            payload["request_id"] = request_id
            if question:
                payload["question"] = question
        elif event == "run_completed":
            verdict = getattr(record, "goal_verdict", None)
            if isinstance(verdict, Mapping) and verdict.get("satisfied") is True:
                payload["relied_on_assumption"] = verdict.get("relied_on_assumption") is True
            last_ai = getattr(record, "last_ai_message", None)
            if isinstance(last_ai, str) and last_ai.strip():
                payload["result_summary"] = last_ai

        async with session_factory() as session, session.begin():
            preferences = await ImNotificationPreferencesRepository.get_in_session(
                session,
                user_id,
                lock_owner=True,
                include_events=True,
            )
            if not preferences.get(event, False):
                return
            recipients = [(provider, target, payload) for provider, target in candidate_bindings if preferences.get(provider, False)]
            if group_connection_id and candidate_group_provider and preferences.get(candidate_group_provider, False):
                recipients.append((candidate_group_provider, group_connection_id, {**payload, "target_type": "group"}))
            for provider, target, notice_payload in recipients:
                await self._notification_repo.enqueue_in_session(
                    session,
                    source_kind=source_kind,
                    source_key=source_key,
                    task_id=None,
                    task_run_id=None,
                    run_id=record.run_id,
                    event=event,
                    provider=provider,
                    target=target,
                    owner_user_id=user_id,
                    payload=notice_payload,
                )

    async def start(self) -> None:
        if self._task is not None:
            return
        restart_error = _RESTART_RECOVERY_ERROR
        if self._multi_instance:
            await self._reconcile_active_state(now=datetime.now(UTC))
            self._skip_next_lease_reconciliation = True
        else:
            # 这场毁灭性的扫荡行动只在网关寿命等待开始( ): 任何请求或民意调查的受理都无法创建此进程拥有的运行。 完整发生 - > 母恢复后返回。 移动到任一通过 run_once
            # ()可以中断现场工作或种族人工受理。
            try:
                stale = await self._task_run_repo.mark_stale_active_runs(error=restart_error)
                if stale:
                    logger.warning("Marked %d stale scheduled task run(s) as interrupted after restart", stale)
            except Exception:
                logger.exception("Failed to sweep stale scheduled task runs at startup")
                raise
            try:
                # 上面跑行只占了一半的故事:一个启动
                # `once` 的任务被"跑"停放，
                # 直到(现在已死)完成的钩子最终敲定。
                stuck = await self._task_repo.cancel_stuck_once_tasks(error=restart_error)
                if stuck:
                    logger.warning("Reconciled %d stuck once task(s) after restart", stuck)
            except Exception:
                logger.exception("Failed to reconcile stuck once tasks at startup")
                raise
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def _reconcile_active_state(self, *, now: datetime) -> None:
        error = _LEASE_RECOVERY_ERROR
        try:
            stale = await self._task_run_repo.reconcile_active_runs(
                error=error,
                now=now,
                lease_grace_seconds=self._run_lease_grace_seconds,
            )
            if stale:
                logger.warning("Marked %d stale scheduled task run(s) as interrupted after lease reconciliation", stale)
        except Exception:
            logger.exception("Failed to reconcile scheduled task runs with leases")
        try:
            stuck = await self._task_repo.reconcile_stuck_once_tasks(
                error=error,
                now=now,
                lease_grace_seconds=self._run_lease_grace_seconds,
            )
            if stuck:
                logger.warning("Reconciled %d stuck once task(s) after lease reconciliation", stuck)
        except Exception:
            logger.exception("Failed to reconcile once tasks with leases")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        await self._task
        self._task = None

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once(now=datetime.now(UTC))
            except Exception:
                # 瞬间 DB 出错 e.g. SQLite "
                # 数据库被锁",在过程后半生不得杀死传粉员任务。
                logger.exception("Scheduled task poll failed; retrying next interval")
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self._poll_interval_seconds,
                )
            except TimeoutError:
                continue
