from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base


class ScheduledTaskRow(Base):
    __tablename__ = "scheduled_tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    thread_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    origin_thread_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    goal_objective: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 用户的规范化"当.时停止"规则。从不加入 ``prompt``.
    stop_condition: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 可选附加的Feishu组。断开后保留引用。
    notification_group_connection_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    max_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    standing_notes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    context_mode: Mapped[str] = mapped_column(String(32), default="fresh_thread_per_run")
    assistant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str] = mapped_column(String(255))
    prompt: Mapped[str] = mapped_column(Text)
    schedule_type: Mapped[str] = mapped_column(String(16))
    schedule_spec: Mapped[dict] = mapped_column(JSON, default=dict)
    timezone: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="enabled", index=True)
    overlap_policy: Mapped[str] = mapped_column(String(16), default="enqueue")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_thread_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    last_occurrence_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # 以 occurrence_seq QQ 值为例， 从未计算未
    # 实现的曲线( 由目标、 快速、 停止条件和注释编辑所移动)。
    unmet_streak_after_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class ScheduledTaskRunStatus(StrEnum):
    """Canonical status vocabulary for scheduled-task occurrences."""

    QUEUED = "queued"
    LAUNCHING = "launching"
    RUNNING = "running"
    SUCCESS = "success"
    UNMET = "unmet"
    FAILED = "failed"
    SKIPPED = "skipped"
    INTERRUPTED = "interrupted"


# 状态常数 - 由 scheduled_tasks 财务报告和已审计财务
# 报表 scheduled_task_runs 避免循环导入并确保一致性。
# 将这两个模块 sinopharm.persistence.scheduled_tasks.model 导入。
TERMINAL_RUN_STATUSES: frozenset[str] = frozenset(
    {
        ScheduledTaskRunStatus.SUCCESS,
        ScheduledTaskRunStatus.UNMET,
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskRunStatus.SKIPPED,
        ScheduledTaskRunStatus.INTERRUPTED,
    }
)
ACTIVE_RUN_STATUSES: frozenset[str] = frozenset(
    {
        ScheduledTaskRunStatus.QUEUED,
        ScheduledTaskRunStatus.LAUNCHING,
        ScheduledTaskRunStatus.RUNNING,
    }
)

# 父任务生命周期: 活的任务仍然可以运行( 或被恢复); 终端
# 完成。 在此定义， 运行状态旁边， 因此定稿模块可以不导入
# ``scheduled_tasks.sql`` (导入周期)。
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})
LIVE_TASK_STATUSES: frozenset[str] = frozenset({"enabled", "running", "paused"})

# 父任务 ``once`` 任务状态从终端发生状态预测。
# 由完成路径和两个恢复路径共同分
# 享，因此绘图不能在它们之间漂移。
ONCE_TASK_STATUS_BY_RUN_STATUS: dict[str, str] = {
    "success": "completed",
    "failed": "failed",
    "unmet": "failed",
    "interrupted": "cancelled",
    "skipped": "cancelled",
}
