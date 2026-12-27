"""企业治理记录。与业务写操作共用事务，禁止在审计中保存密钥、提示词和个人档案。"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from sinopharm.persistence.access_reviews import TABLES as ACCESS_TABLES
from sinopharm.persistence.base import Base
from sinopharm.persistence.vendor_billing import TABLES as VENDOR_TABLES


def now():
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """SQLite 无时区的持久化时间按 UTC 解释，其他时间保留其所代表的时刻。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def identity():
    return sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4()))


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, default=now)


audit_events = sa.Table(
    "sc_audit_events",
    Base.metadata,
    identity(),
    created(),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("target", sa.String(128), nullable=False),
    sa.Column("changes", sa.JSON, nullable=False),
    sa.Index("ix_sc_audit_time", "created_at", "id"),
    sa.Index("ix_sc_audit_target", "target", "created_at"),
)

versions = sa.Table(
    "sc_agent_versions",
    Base.metadata,
    identity(),
    created(),
    sa.Column("agent_id", sa.String(64), nullable=False, index=True),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("base_version", sa.String(64), nullable=False),
)

policies = sa.Table("sc_policy_versions", Base.metadata, sa.Column("key", sa.String(144), primary_key=True), sa.Column("revision", sa.Integer, nullable=False))

results = sa.Table(
    "sc_result_scopes",
    Base.metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    created(),
    sa.Column("thread_id", sa.String(255), nullable=False, index=True),
    sa.Column("user_id", sa.String(64), nullable=False, index=True),
    sa.Column("app_id", sa.String(36), nullable=False),
    sa.Column("agent", sa.String(255), nullable=False),
    sa.Column("scope", sa.JSON, nullable=False),
)

# 每个角色仅继承授权当时确认的列及用途。新发布的列不扩展原许可。
fields = sa.Table(
    "sc_role_fields",
    Base.metadata,
    sa.Column("role_id", sa.String(36), primary_key=True),
    sa.Column("source_id", sa.String(36), primary_key=True),
    sa.Column("table_key", sa.String(255), primary_key=True),
    sa.Column("permissions", sa.JSON, nullable=False),
)

prices = sa.Table(
    "sc_model_prices",
    Base.metadata,
    identity(),
    created(),
    sa.Column("model", sa.String(256), nullable=False),
    sa.Column("month", sa.String(7), nullable=False),
    sa.Column("input_rate", sa.Numeric(20, 8), nullable=False),
    sa.Column("output_rate", sa.Numeric(20, 8), nullable=False),
    sa.Column("cache_rate", sa.Numeric(20, 8), nullable=False),
    sa.UniqueConstraint("model", "month", name="uq_sc_price"),
)

statements = sa.Table("sc_billing_statements", Base.metadata, sa.Column("month", sa.String(7), primary_key=True), created(), sa.Column("actor", sa.String(64), nullable=False), sa.Column("summary", sa.JSON, nullable=False))

calls = sa.Table(
    "sc_model_calls",
    Base.metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    created(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("model", sa.String(256), nullable=False),
    sa.Column("input_tokens", sa.BigInteger, nullable=False),
    sa.Column("output_tokens", sa.BigInteger, nullable=False),
    sa.Column("cache_tokens", sa.BigInteger, nullable=False),
)

# 核账与访问权限独立。费用分摊不回写历史运行和账号的组织授权。
billing_reviews = sa.Table(
    "sc_billing_reviews",
    Base.metadata,
    sa.Column("month", sa.String(7), primary_key=True),
    sa.Column("kind", sa.String(16), primary_key=True),
    sa.Column("subject", sa.String(64), primary_key=True),
    sa.Column("company_id", sa.String(36)),
    sa.Column("company_name", sa.String(1000)),
    sa.Column("reference", sa.String(80), nullable=False),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
)

# 关账后只读分页快照；后续差额经过复核后计入另一未封存账期。
billing_pages = sa.Table("sc_billing_pages", Base.metadata, sa.Column("month", sa.String(7), primary_key=True), sa.Column("page", sa.Integer, primary_key=True), sa.Column("items", sa.JSON, nullable=False))
adjustments = sa.Table(
    "sc_billing_adjustments",
    Base.metadata,
    sa.Column("month", sa.String(7), primary_key=True),
    sa.Column("revision", sa.Integer, primary_key=True),
    sa.Column("target", sa.String(7), nullable=False, index=True),
    sa.Column("delta", sa.String(64), nullable=False),
    sa.Column("reference", sa.String(80), nullable=False),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("details", sa.JSON, nullable=False),
    created(),
)

TABLES = (billing_pages, adjustments, audit_events, versions, policies, results, fields, prices, statements, calls, billing_reviews, *ACCESS_TABLES, *VENDOR_TABLES)


async def store_calls(rows):
    from sinopharm.persistence.engine import get_session_factory

    factory = get_session_factory()
    if not factory:
        return
    async with factory.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            from sqlalchemy.dialects.postgresql import insert
        await db.execute(insert(calls).on_conflict_do_nothing(index_elements=["id"]), rows)
