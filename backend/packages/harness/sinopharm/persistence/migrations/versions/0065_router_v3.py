"""保留旧代调度记录与在线模型，新增反馈、偏好审核和影子对比。"""

import sqlalchemy as sa
from alembic import op

# 迁移使用发布时的结构，默认值由运行时写入，不引入当前版本的模型。
metadata = sa.MetaData()


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


revision = "0065_router_v3"
down_revision = "0064_employee_multi_account"
branch_labels = None
depends_on = None


# 锚点和偏好对只关联人工审核过的训练样本。样本撤回或改版后按版本失效。
anchors = sa.Table(
    "sc_dispatch_anchors",
    metadata,
    identity(),
    created(),
    sa.Column("sample_id", sa.String(36), nullable=False),
    sa.Column("sample_revision", sa.Integer, nullable=False),
    sa.Column("sanitized_query", sa.String(300), nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
    sa.Column("app_ids", sa.JSON, nullable=False),
    sa.Column("verified_dag", sa.JSON, nullable=False),
    sa.Column("hard_negatives", sa.JSON, nullable=False, default=list),
    sa.Column("embedding_json", sa.JSON, nullable=False),
    sa.Column("source_signatures", sa.JSON, nullable=False),
    sa.Column("reward_score", sa.Float, nullable=False),
    sa.Column("hit_count", sa.Integer, nullable=False, default=0),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("source_run_id", sa.String(128), nullable=False, index=True),
)
dpo_pairs = sa.Table(
    "sc_dispatch_dpo_pairs",
    metadata,
    identity(),
    created(),
    sa.Column("sample_id", sa.String(36), nullable=False),
    sa.Column("sample_revision", sa.Integer, nullable=False),
    sa.Column("source_run_id", sa.String(128), nullable=False, unique=True),
    sa.Column("failure_type", sa.String(32), nullable=False, index=True),
    sa.Column("prompt_messages", sa.JSON, nullable=False),
    sa.Column("chosen_dag", sa.JSON, nullable=False),
    sa.Column("rejected_dag", sa.JSON, nullable=False),
    sa.Column("chosen_reward", sa.Float, nullable=False),
    sa.Column("rejected_reward", sa.Float, nullable=False),
    sa.Column("sandbox_verified", sa.Boolean, nullable=False, default=False),
    sa.Column("approved", sa.Boolean, nullable=False, default=False),
    sa.Column("review", sa.String(16), nullable=False, default="pending"),
    sa.Column("used_in_model_id", sa.String(36), nullable=False, default=""),
)
eval_runs = sa.Table(
    "sc_dispatch_eval_runs",
    metadata,
    identity(),
    created(),
    sa.Column("model_id", sa.String(36), nullable=False, index=True),
    sa.Column("baseline_model_id", sa.String(36), nullable=False),
    sa.Column("golden_acc", sa.Float, nullable=False),
    sa.Column("dag_f1", sa.Float, nullable=False),
    sa.Column("cases_pass_rate", sa.Float, nullable=False),
    sa.Column("regression_fix_rate", sa.Float, nullable=False),
    sa.Column("auth_leak_count", sa.Integer, nullable=False),
    sa.Column("p95_latency_ms", sa.Float, nullable=False),
    sa.Column("passed_gate", sa.Boolean, nullable=False),
    sa.Column("report_json", sa.JSON, nullable=False),
)

_TABLES = (anchors, dpo_pairs, eval_runs)
_COLUMNS = {
    "sc_dispatch_events": (
        sa.Column("plan_json", sa.JSON(none_as_null=True)),
        sa.Column("routing_tier", sa.String(16), nullable=False, server_default="stage1"),
        sa.Column("l0_retries", sa.Integer, nullable=False, server_default="0"),
        sa.Column("reward_score", sa.Float),
        sa.Column("reward_detail", sa.JSON(none_as_null=True)),
        sa.Column("failure_type", sa.String(32), nullable=False, server_default=""),
        sa.Column("shadow_version", sa.String(36), nullable=False, server_default=""),
        sa.Column("shadow_plan_json", sa.JSON(none_as_null=True)),
    ),
    "sc_dispatch_models": (
        sa.Column("engine_type", sa.String(24), nullable=False, server_default="sc_router_2"),
        sa.Column("base_model", sa.String(128), nullable=False, server_default=""),
        sa.Column("artifact_uri", sa.String(512), nullable=False, server_default=""),
        sa.Column("parent_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="candidate"),
        sa.Column("shadow_at", sa.DateTime(timezone=True)),
    ),
    "sc_query_observations": (sa.Column("run_id", sa.String(128), nullable=False, server_default=""),),
}
_OBS = "sc_query_observations"
_INDEX = "ix_sc_query_observations_run_id"


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table, cols in _COLUMNS.items():
        present = {c["name"] for c in inspector.get_columns(table)}
        for col in cols:
            if col.name not in present:
                op.add_column(table, col)
    if not any(i["name"] == _INDEX for i in inspector.get_indexes(_OBS)):
        op.create_index(_INDEX, _OBS, ["run_id"])
    for table in _TABLES:
        table.create(bind, checkfirst=True)
    op.execute("UPDATE sc_dispatch_models SET status='active' WHERE id IN (SELECT active FROM sc_dispatch_policy)")


def downgrade():
    for table in reversed(_TABLES):
        table.drop(op.get_bind(), checkfirst=True)
    op.drop_index(_INDEX, table_name=_OBS)
    for table, cols in _COLUMNS.items():
        with op.batch_alter_table(table) as batch:
            for col in cols:
                batch.drop_column(col.name)
