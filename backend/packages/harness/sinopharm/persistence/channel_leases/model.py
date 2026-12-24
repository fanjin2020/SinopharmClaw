"""ORM model for the per-provider IM transport leader lease (``channel_leases``).

One row per IM provider (``telegram``, ``discord``, ...). The Gateway instance
named by ``owner_id`` holds the provider's platform connection until
``lease_expires_at``; it renews on a heartbeat, and a peer may take the row
over only once the lease has been expired for ``channels.leader_lease
.grace_seconds``. ``epoch`` grows by one on every acquisition, so a renewal or
release that carries an older epoch cannot touch a newer holder's lease.

Both timestamps are epoch seconds read from the **database** clock (see
:mod:`sinopharm.persistence.channel_leases.sql`), never from an instance's own
wall clock: every comparison that decides who may connect runs inside one SQL
statement against one clock, so skew between hosts cannot hand the same
provider to two instances.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import BigInteger, Boolean, Double, PrimaryKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from sinopharm.persistence.base import Base

#:最长提供方密钥(注册名为短。此为叶取出正厅).
CHANNEL_LEASE_PROVIDER_LENGTH = 64
# :最长的业主id. Matches ``runs.owner_worker_id``: 网关使用: RunManager 工作进程id ``hostname:uuid`` 作为租赁业主。
CHANNEL_LEASE_OWNER_LENGTH = 128


class ChannelLeaseRow(Base):
    __tablename__ = "channel_leases"

    provider: Mapped[str] = mapped_column(String(CHANNEL_LEASE_PROVIDER_LENGTH), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(CHANNEL_LEASE_OWNER_LENGTH), nullable=False)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 数据库-时钟时代秒。参见模块docstring.
    lease_expires_at: Mapped[float] = mapped_column(Double, nullable=False)
    # 持有者运输在上次更新时是否运行，因此对等
    # 方的地位终点可以报告"已配置但未运行".
    transport_running: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[float] = mapped_column(Double, nullable=False)

    __table_args__ = (PrimaryKeyConstraint("provider", name="pk_channel_leases"),)


@dataclass(frozen=True)
class ChannelLeaseGrant:
    """A lease this instance now holds: ``epoch`` fences every later renewal and release."""

    provider: str
    epoch: int
    lease_expires_at: float


@dataclass(frozen=True)
class ChannelLeaseState:
    """A provider's lease row as of one read, judged against the database clock of that read."""

    provider: str
    owner_id: str
    epoch: int
    lease_expires_at: float
    transport_running: bool
    live: bool
