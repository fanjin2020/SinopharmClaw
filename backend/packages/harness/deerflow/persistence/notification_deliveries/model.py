"""ORM model for the scheduled-task notification delivery outbox (issue #4254).

A row records one pending IM notification for a scheduled-task outcome. The
scheduler's finalization observer stages it in the transaction that records
the outcome; a separate delivery worker claims due rows and sends them.
Execution status (``scheduled_task_runs``) and delivery status (this table)
are deliberately independent: a failed delivery never changes the run outcome,
and a replayed finalization (recovery, a re-fired completion) cannot duplicate
a notification because ``(task_run_id, event, provider, target)`` is unique.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base


def _utc_now() -> datetime:
    return datetime.now(UTC)


class NotificationDeliveryRow(Base):
    __tablename__ = "notification_deliveries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled_task")
    source_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    task_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    target: Mapped[str] = mapped_column(String(128), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # 等待 - > 发送 - > 发送 QQQ 失败。 返回
    # 行失败， 并有备份 ``available_at``。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    # 当前的发送请求有独特的栅栏标志。 完
    # 成书必须显示它们要求行时收到的标志。
    claim_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 增加在频道下行/交通停车 ``count_attempt=False``
    # 上，所以永久不见的频道最终会到达
    # 一个终端状态 ``failed`` 而不再永远地重试。
    parked_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)

    # 以平时(摘要文本，运行状态，出错)写出 Bunded
    # resultsshapt; 送货员从不重读智能体状态。
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "source_kind",
            "source_key",
            "event",
            "provider",
            "target",
            name="uq_notification_delivery_source_event_target",
        ),
        Index("ix_notification_deliveries_due", "status", "available_at"),
    )

    def __init__(self, **kwargs):
        if kwargs.get("source_kind") is None:
            kwargs["source_kind"] = "scheduled_task" if kwargs.get("task_run_id") or kwargs.get("task_id") else "run"
        if kwargs.get("source_key") is None:
            source_key = kwargs.get("task_run_id") or kwargs.get("run_id") or kwargs.get("id")
            if source_key is not None:
                kwargs["source_key"] = str(source_key)
        super().__init__(**kwargs)
