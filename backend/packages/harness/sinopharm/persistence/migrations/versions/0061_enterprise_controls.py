"""新增治理、授权追溯、智能体版本和成本台账，不改写存量用户及薪酬。"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

# 本修订只引用当时的表结构，后续业务模型变更不影响旧库升级。
metadata = sa.MetaData()


def now():
    return datetime.now(UTC)


def identity():
    return sa.Column("id", sa.String(36), primary_key=True, default=lambda: str(uuid4()))


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, default=now)


audit_events = sa.Table(
    "sc_audit_events",
    metadata,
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
    metadata,
    identity(),
    created(),
    sa.Column("agent_id", sa.String(64), nullable=False, index=True),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("base_version", sa.String(64), nullable=False),
)

policies = sa.Table("sc_policy_versions", metadata, sa.Column("key", sa.String(144), primary_key=True), sa.Column("revision", sa.Integer, nullable=False))

results = sa.Table(
    "sc_result_scopes",
    metadata,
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
    metadata,
    sa.Column("role_id", sa.String(36), primary_key=True),
    sa.Column("source_id", sa.String(36), primary_key=True),
    sa.Column("table_key", sa.String(255), primary_key=True),
    sa.Column("permissions", sa.JSON, nullable=False),
)

prices = sa.Table(
    "sc_model_prices",
    metadata,
    identity(),
    created(),
    sa.Column("model", sa.String(256), nullable=False),
    sa.Column("month", sa.String(7), nullable=False),
    sa.Column("input_rate", sa.Numeric(20, 8), nullable=False),
    sa.Column("output_rate", sa.Numeric(20, 8), nullable=False),
    sa.Column("cache_rate", sa.Numeric(20, 8), nullable=False),
    sa.UniqueConstraint("model", "month", name="uq_sc_price"),
)

statements = sa.Table("sc_billing_statements", metadata, sa.Column("month", sa.String(7), primary_key=True), created(), sa.Column("actor", sa.String(64), nullable=False), sa.Column("summary", sa.JSON, nullable=False))

calls = sa.Table(
    "sc_model_calls",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    created(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("model", sa.String(256), nullable=False),
    sa.Column("input_tokens", sa.BigInteger, nullable=False),
    sa.Column("output_tokens", sa.BigInteger, nullable=False),
    sa.Column("cache_tokens", sa.BigInteger, nullable=False),
)

TABLES = (audit_events, versions, policies, results, fields, prices, statements, calls)

revision = "0061_enterprise_controls"
down_revision = "0060_role_scope"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    name = "organization_user_grants"
    inspector = sa.inspect(db)
    if inspector.has_table(name) and "valid_until" not in {x["name"] for x in inspector.get_columns(name)}:
        op.add_column(name, sa.Column("valid_until", sa.Date(), nullable=True))
    for table in TABLES:
        table.create(db, checkfirst=True)
    # 仅标记可识别的旧业务会话。无法从现有授权推断历史范围，不给旧报告补造权限。
    mark_legacy(db)


def mark_legacy(db):
    names = set(sa.inspect(db).get_table_names())
    if not {"runs", "agents", "application_agents"} <= names:
        return
    meta = sa.MetaData()
    runs, agents, links = (sa.Table(key, meta, autoload_with=db) for key in ("runs", "agents", "application_agents"))
    r, a = runs.c, agents.c
    attached = sa.select(links.c.agent_id)
    packed = sa.func.replace(sa.cast(a.config, sa.Text), " ", "")
    business = sa.or_(a.id.in_(attached), packed.contains('"database_source_ids":["'))
    # 兼容只保存智能体名称的早期版本，已删除的共享智能体引用也不重新放行。
    keys = [r.assistant_id]
    if "evidence_agent_id" in r:
        keys.append(r.evidence_agent_id)
    recognized = sa.or_(*(sa.or_(key.startswith("assigned-agent-"), sa.select(a.id).where(a.user_id == r.user_id, a.name == key, business).exists()) for key in keys))
    stmt = sa.select(r.run_id, r.created_at, r.thread_id, r.user_id, sa.literal(""), sa.literal("legacy"), sa.literal({"legacy": True}, type_=sa.JSON())).where(
        r.user_id.is_not(None), recognized, ~sa.select(results.c.run_id).where(results.c.run_id == r.run_id).exists()
    )
    db.execute(results.insert().from_select(["run_id", "created_at", "thread_id", "user_id", "app_id", "agent", "scope"], stmt))


def downgrade():
    name = "organization_user_grants"
    if sa.inspect(op.get_bind()).has_table(name):
        # 旧版不识别有效期，降级前必须先由管理员处理限时授权。
        if op.get_bind().scalar(sa.text("SELECT count(*) FROM organization_user_grants WHERE valid_until IS NOT NULL")):
            raise RuntimeError("请先处理限时公司授权并备份治理台账，再执行降级")
        op.drop_column(name, "valid_until")
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=True)
