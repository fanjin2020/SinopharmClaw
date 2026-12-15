"""保留账号主键和外键，允许同一员工绑定多个独立授权的登录账号。"""

import sqlalchemy as sa
from alembic import op

revision = "0064_employee_multi_account"
down_revision = "0063_intelligent_dispatch"
branch_labels = None
depends_on = None

_TABLE = "employee_accounts"
_FIELDS = ("record_id", "psncode")
_NAMING = {"uq": "uq_%(table_name)s_%(column_0_name)s"}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = inspector.get_indexes(_TABLE)
    constraints = inspector.get_unique_constraints(_TABLE)
    # SQLite 旧库的列唯一约束没有名称。批量迁移时使用临时命名规则，其他数据库采用实际名称。
    with op.batch_alter_table(_TABLE, naming_convention=_NAMING) as batch:
        for constraint in constraints:
            columns = constraint["column_names"]
            if len(columns) == 1 and columns[0] in _FIELDS:
                batch.drop_constraint(constraint["name"] or f"uq_{_TABLE}_{columns[0]}", type_="unique")
        for column in _FIELDS:
            name = f"ix_{_TABLE}_{column}"
            if not any(index["name"] == name for index in indexes):
                batch.create_index(name, [column], unique=False)


def downgrade() -> None:
    # 旧版本不能表示一人多账号。先检查全部记录，避免回退时丢失或合并绑定。
    db = op.get_bind()
    table = sa.table(_TABLE, *(sa.column(field) for field in _FIELDS))
    for column in table.c:
        duplicates = sa.select(column).group_by(column).having(sa.func.count() > 1).limit(1)
        if db.execute(duplicates).first():
            raise RuntimeError("存在同一员工绑定多个账号的记录，需先处理重复绑定才能回退")
    with op.batch_alter_table(_TABLE) as batch:
        for field in _FIELDS:
            batch.drop_index(f"ix_{_TABLE}_{field}")
            batch.create_unique_constraint(f"uq_{_TABLE}_{field}", [field])
