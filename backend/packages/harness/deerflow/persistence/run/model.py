"""ORM model for run metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base


class RunRow(Base):
    __tablename__ = "runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    assistant_id: Mapped[str | None] = mapped_column(String(128))
    user_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # "待决""跑""成功""出局""出局""中断".
    operation_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="run", server_default=text("'run'"))
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    idempotency_request_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    model_name: Mapped[str | None] = mapped_column(String(128))
    multitask_strategy: Mapped[str] = mapped_column(String(20), default="reject")
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    kwargs_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    stop_reason: Mapped[str | None] = mapped_column(String(50))
    # 最终评价结果，在解剖学上写有终极运行状态。
    goal_verdict: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 方便字段(用于不查询的列表页 RunEventStore )
    message_count: Mapped[int] = mapped_column(default=0)
    first_human_message: Mapped[str | None] = mapped_column(Text)
    last_ai_message: Mapped[str | None] = mapped_column(Text)

    # 托肯用法(由 RunJournal 所累积，在运行完成时写出)
    total_input_tokens: Mapped[int] = mapped_column(default=0)
    total_output_tokens: Mapped[int] = mapped_column(default=0)
    total_tokens: Mapped[int] = mapped_column(default=0)
    llm_call_count: Mapped[int] = mapped_column(default=0)
    lead_agent_tokens: Mapped[int] = mapped_column(default=0)
    subagent_tokens: Mapped[int] = mapped_column(default=0)
    middleware_tokens: Mapped[int] = mapped_column(default=0)
    token_usage_by_model: Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'"))

    # 后续行动协会
    follow_up_to_run_id: Mapped[str | None] = mapped_column(String(64))

    # 多工人经营所有权
    owner_worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 一家非拥有工人的工人记录这里的取消。
    # 业主在续租时消费它。 第一个动作获胜。
    cancel_action: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
    change_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    evidence_origin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evidence_agent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    evidence_seal_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    evidence_seal_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    evidence_revision: Mapped[str | None] = mapped_column(String(64), nullable=True, default=lambda: uuid4().hex)
    evidence_upper_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    evidence_event_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    evidence_retention_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    # 服务器自有源类型运行( I)``deerflow_origin``: 时间
    # 表， im_channel, github, extension,
    # mcp_notification). NULL 指交互或遗产运行。遗产行从不回填。
    origin_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        Index("ix_runs_thread_status", "thread_id", "status"),
        Index("ix_runs_lease", "lease_expires_at"),
        Index("uq_runs_idempotency_key", "idempotency_key", unique=True),
        Index("ix_runs_change_seq", "change_seq", "run_id"),
        Index("ix_runs_user_change_seq", "user_id", "change_seq", "run_id"),
        # 每行更改时钟:未读检查求取会话最新更改。
        Index("ix_runs_thread_change_seq", "thread_id", "change_seq"),
        # 跨进程原子性保证: 最多一个待处理/运行运行 / 会话。 必须生活在
        # ORM ``__table_args__`` (不仅仅是迁移),
        # 因为空- DB 靴子路径运行 ``create_all`` +
        # ``stamp head`` ), 并且永远不执行同样定义这个指数的迁移。
        Index(
            "uq_runs_thread_active",
            "thread_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'running')"),
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )


class RunChangeClockRow(Base):
    """Singleton counter allocating backend-owned changed-run positions."""

    __tablename__ = "run_change_clock"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))


class CompletedRunSnapshotRow(Base):
    """Small durable boundaries only; never a copy of event contents."""

    __tablename__ = "completed_run_snapshots"

    snapshot_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scope_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    retention_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)

    __table_args__ = (UniqueConstraint("run_id", "scope_digest", "evidence_revision", "retention_revision", name="uq_completed_run_snapshot_revision"),)
