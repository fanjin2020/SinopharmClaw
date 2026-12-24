"""ORM model for the shared failed-login counter (``login_throttle``).

One row per client IP that failed at least one local login. Replicas sharing
the application database read and write the same row, so a lockout is
enforced wherever the load balancer sends the next attempt. Rows are swept
by :class:`~sinopharm.persistence.login_throttle.sql.SqlLoginThrottleStore`
once a lock has served its sentence or a never-locked counter went stale.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, Double, Index, Integer, PrimaryKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base

#:最长行键。 IPv6能符合45个字符。一个可信任的代理可以转发一
# 个:更长 ``X-Real-IP``,而存储会将其缩短到这个长度。
LOGIN_THROTTLE_IP_LENGTH = 255


class LoginThrottleRow(Base):
    __tablename__ = "login_throttle"

    ip: Mapped[str] = mapped_column(String(LOGIN_THROTTLE_IP_LENGTH), nullable=False)
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Epoch秒锁开始。 NULL 而 IP 仅仅是在计数。
    locked_at: Mapped[float | None] = mapped_column(Double, nullable=True)
    # 锁定时的刑期(在活动时遵循直播政策).
    lock_duration_seconds: Mapped[float | None] = mapped_column(Double, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC))

    __table_args__ = (
        PrimaryKeyConstraint("ip", name="pk_login_throttle"),
        # 服务于扫荡的"Stale-counter"上游 ``locked_at IS NULL AND updated_at <= cutoff``.
        Index("ix_login_throttle_updated_at", "updated_at"),
    )
