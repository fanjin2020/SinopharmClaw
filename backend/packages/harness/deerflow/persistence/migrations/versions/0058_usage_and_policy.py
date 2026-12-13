"""记录每次运行的用量快照和全局运行策略，迁移前的身份及 IP 未知。"""

import sqlalchemy as sa
from alembic import op

from deerflow.persistence.organization.administration import COUNTERS, system_policy, usage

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
    query = sa.select(*(runs.c[key] for key in columns), sa.true()).where(~sa.exists(sa.select(usage.c.run_id).where(usage.c.run_id == runs.c.run_id)))
    if "operation_kind" in runs.c:
        query = query.where(runs.c.operation_kind == "run")
    db.execute(sa.insert(usage).from_select([*columns, "historical"], query))


def downgrade():
    for table in (usage, system_policy):
        table.drop(op.get_bind(), checkfirst=True)
