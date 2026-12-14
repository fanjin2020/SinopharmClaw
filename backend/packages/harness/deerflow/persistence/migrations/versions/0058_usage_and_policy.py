"""记录每次运行的用量快照和全局运行策略，迁移前的身份及 IP 未知。"""

import sqlalchemy as sa
from alembic import op

# 本修订只引用当时的表结构，后续业务模型变更不影响旧库升级。
metadata = sa.MetaData()
system_policy = sa.Table(
    "system_runtime_policy",
    metadata,
    sa.Column("key", sa.String(40), primary_key=True),
    sa.Column("value", sa.Integer, nullable=False),
)
usage = sa.Table(
    "account_token_usage",
    metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(64)),
    sa.Column("account", sa.String(320)),
    sa.Column("employee_name", sa.String(255)),
    sa.Column("employee_code", sa.String(255)),
    sa.Column("company_id", sa.String(36)),
    sa.Column("company_name", sa.String(1000)),
    sa.Column("company_code", sa.String(255)),
    sa.Column("login_ip", sa.String(45)),
    sa.Column("login_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("model_name", sa.String(256)),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("historical", sa.Boolean, nullable=False, default=False),
    sa.Column("total_input_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("total_output_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("total_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("llm_call_count", sa.Integer, nullable=False, default=0),
    sa.Column("token_usage_by_model", sa.JSON, nullable=False, default=dict),
    sa.Index("ix_usage_company_time", "company_id", "created_at"),
    sa.Index("ix_usage_account_time", "user_id", "created_at"),
    sa.Index("ix_usage_time", "created_at", "run_id"),
)
COUNTERS = ("status", "total_input_tokens", "total_output_tokens", "total_tokens", "llm_call_count", "token_usage_by_model")

revision = "0058_usage_and_policy"
down_revision = "0057_payroll_and_roles"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    system_policy.create(db, checkfirst=True)
    usage.create(db, checkfirst=True)
    if not sa.inspect(db).has_table("runs"):
        return
    runs = sa.Table("runs", sa.MetaData(), autoload_with=db)
    columns = ["run_id", "user_id", "created_at", "model_name", *COUNTERS]
    if not set(columns).issubset(runs.c.keys()):
        return
    # 旧运行没有员工、公司与登录地址快照，不能假定其当时属于当前公司。
    values = [runs.c[key] for key in columns]
    # 部分旧 PostgreSQL 实例将分模型用量存为 TEXT。仅在回填时显式转换，不改动历史运行表。
    # SQLite 的 JSON 使用文本存储，直接 CAST AS JSON 会破坏对象内容。
    if db.dialect.name == "postgresql":
        index = columns.index("token_usage_by_model")
        values[index] = sa.cast(values[index], sa.JSON())
    query = sa.select(*values, sa.true()).where(~sa.exists(sa.select(usage.c.run_id).where(usage.c.run_id == runs.c.run_id)))
    if "operation_kind" in runs.c:
        query = query.where(runs.c.operation_kind == "run")
    db.execute(sa.insert(usage).from_select([*columns, "historical"], query))


def downgrade():
    for table in (usage, system_policy):
        table.drop(op.get_bind(), checkfirst=True)
