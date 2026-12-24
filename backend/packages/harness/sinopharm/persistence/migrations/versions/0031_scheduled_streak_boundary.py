"""Add the unmet-streak boundary and the stop condition to scheduled tasks.

Revision ID: 0031_scheduled_streak_boundary
Revises: 0030_notification_claim_tokens
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

revision: str = "0031_scheduled_streak_boundary"
down_revision: str | Sequence[str] | None = "0030_notification_claim_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from sinopharm.persistence.migrations._helpers import safe_add_column

    # 发生于此序列或以下的情况， 绝不算向自动暂停
    # 的曲线。 NULL 表示没有边界( 每行)。
    safe_add_column("scheduled_tasks", sa.Column("unmet_streak_after_seq", sa.BigInteger(), nullable=True))
    # 用户的"当.时停止"的规范化规则。 NULL 表示无。
    safe_add_column("scheduled_tasks", sa.Column("stop_condition", sa.Text(), nullable=True))


def downgrade() -> None:
    from sinopharm.persistence.migrations._helpers import safe_drop_column

    safe_drop_column("scheduled_tasks", "stop_condition")
    safe_drop_column("scheduled_tasks", "unmet_streak_after_seq")
