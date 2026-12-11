from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base


class ScheduledTaskRunRow(Base):
    __tablename__ = "scheduled_task_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    # NULL 识别了没有母任务的遗留历史或直接插入。
    occurrence_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 新的事件开始 False; NULL 保留了未知的遗留会计。
    launch_accounted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    goal_objective: Mapped[str | None] = mapped_column(Text, nullable=True)
    goal_verdict: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    stop_requested_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))

    __table_args__ = (
        Index("uq_scheduled_task_run_occurrence_seq", "task_id", "occurrence_seq", unique=True),
        # 每项任务最多一次非定点(排队/发射/运行),排
        # 队事件是故意持久的。 ``launching``
        # 租赁额很短的索赔要求，使用过很多次网关实例
        # 不能启动同一行。 ``runs`` 表格的号码
        # ``uq_runs_thread_active``
        # PR #4003); 该一键上 ``thread_id``,不涵盖默
        # 认上下文 ``fresh_thread_per_run`` (每一次
        # 发件都得到一个新的会话),这就是为什么预定任务运行行需要自己的后卫。
        #
        # 必须在 ORM ``__table_args__`` (并不仅仅是迁移)
        # 中居住，因为空- DB 靴子夹道会跑出 ``create_all`` +
        # ``stamp head`` )并永远不会执行同样定义了这个指数的迁移。
        Index(
            "uq_scheduled_task_run_active",
            "task_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'launching', 'running')"),
            postgresql_where=text("status IN ('queued', 'launching', 'running')"),
        ),
    )
