"""新增治理、授权追溯、智能体版本和成本台账，不改写存量用户及薪酬。"""

import sqlalchemy as sa
from alembic import op

from deerflow.persistence.governance import TABLES, results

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
