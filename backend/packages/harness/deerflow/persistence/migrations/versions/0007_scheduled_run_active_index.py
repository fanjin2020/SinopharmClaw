"""scheduled task run active uniqueness.

Revision ID: 0007_scheduled_run_active_index
Revises: 0006_agents
Create Date: 2026-07-11
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger(__name__)

revision: str = "0007_scheduled_run_active_index"
down_revision: str | Sequence[str] | None = "0006_agents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dedupe_active_scheduled_runs_per_task() -> None:
    """Supersede duplicate active rows so the partial unique index can be built.

    ``uq_scheduled_task_run_active`` enforces at most one queued/running row per
    ``task_id``. A DB that already has two+ active rows for the same task (the
    exact TOCTOU this PR closes: two concurrent ``dispatch_task`` calls both
    passed ``has_active_runs`` and both inserted a "queued" row) would fail
    ``CREATE UNIQUE INDEX`` and abort the alembic upgrade, blocking gateway
    startup.

    Keep the newest active row per ``task_id`` (by ``created_at`` DESC, ``id``
    DESC as a deterministic tiebreaker) and mark the rest ``interrupted`` with
    an explanatory ``error`` and a ``finished_at`` — the same orphan semantics
    ``ScheduledTaskRunRepository.mark_stale_active_runs`` uses for runs whose
    process is gone.
    """
    bind = op.get_bind()
    superseded_message = "interrupted during migration 0007_scheduled_run_active_index: superseded by a newer active run for the same scheduled task (partial unique index uq_scheduled_task_run_active)"
    find_dupe_rows = sa.text(
        """
        SELECT id, task_id
        FROM scheduled_task_runs AS r1
        WHERE r1.status IN ('queued', 'running')
          AND EXISTS (
            SELECT 1 FROM scheduled_task_runs AS r2
            WHERE r2.task_id = r1.task_id
              AND r2.status IN ('queued', 'running')
              AND r2.id <> r1.id
              AND (
                r2.created_at > r1.created_at
                OR (r2.created_at = r1.created_at AND r2.id > r1.id)
              )
          )
        """
    )
    rows = list(bind.execute(find_dupe_rows).fetchall())
    if not rows:
        return
    for run_id, task_id in rows:
        logger.warning(
            "migration 0007_scheduled_run_active_index: superseding duplicate active scheduled run %s on task %s",
            run_id,
            task_id,
        )
    update_stmt = sa.text(
        """
        UPDATE scheduled_task_runs
        SET status = 'interrupted',
            error = :error_message,
            finished_at = :finished_at
        WHERE status IN ('queued', 'running')
          AND EXISTS (
            SELECT 1 FROM scheduled_task_runs AS r2
            WHERE r2.task_id = scheduled_task_runs.task_id
              AND r2.status IN ('queued', 'running')
              AND r2.id <> scheduled_task_runs.id
              AND (
                r2.created_at > scheduled_task_runs.created_at
                OR (r2.created_at = scheduled_task_runs.created_at AND r2.id > scheduled_task_runs.id)
              )
          )
        """
    ).bindparams(
        sa.bindparam("error_message"),
        # 被打出所以SQLAlchemy应用了方言' DateTime
        # 绑定处理器 SQLite 字符串格式/Postgres
        # timestamptz),而不是将原始日期时间交给 DBAPI
        # Python 3.12 抛出sqlite3的默认日期时间适配器。
        sa.bindparam("finished_at", type_=sa.DateTime(timezone=True)),
    )
    bind.execute(
        update_stmt,
        {"error_message": superseded_message, "finished_at": datetime.now(UTC)},
    )


def upgrade() -> None:
    # 幂等指数创建: 遗留/空靴子路径运行 create_all
    # (在升级头部前从 ORM _table_args__)
    # 创建索引，所以当索引已经存在时，迁移决不能失败。
    # exists.
    insp = sa.inspect(op.get_bind())
    existing = {ix["name"] for ix in insp.get_indexes("scheduled_task_runs")}
    if "uq_scheduled_task_run_active" not in existing:
        # 取代了活性行的复制，所以部分 UNIQUE 指数可
        # 以建立在已经违反不变量的DB上。 No-op上干净
        # 的DB(常见路径- create_all 已经创建了
        # 索引，因此这个分支只运行在索引之前的遗留 DB上。
        _dedupe_active_scheduled_runs_per_task()
        with op.batch_alter_table("scheduled_task_runs", schema=None) as batch_op:
            batch_op.create_index(
                "uq_scheduled_task_run_active",
                ["task_id"],
                unique=True,
                sqlite_where=sa.text("status IN ('queued', 'running')"),
                postgresql_where=sa.text("status IN ('queued', 'running')"),
            )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = {ix["name"] for ix in insp.get_indexes("scheduled_task_runs")}
    if "uq_scheduled_task_run_active" in existing:
        with op.batch_alter_table("scheduled_task_runs", schema=None) as batch_op:
            batch_op.drop_index("uq_scheduled_task_run_active")
