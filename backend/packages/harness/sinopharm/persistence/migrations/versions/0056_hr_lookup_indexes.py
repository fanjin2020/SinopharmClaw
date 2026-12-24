"""补充组织编码和人员变动日期索引。"""

from alembic import op

revision = "0056_hr_lookup_indexes"
down_revision = "0055_hr_system_database_sources"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_organization_units_kind_code", "organization_units", ("kind", "code")),
    ("ix_personnel_records_movement_date", "personnel_records", ("ismainjob", "trnsevent", "begindate")),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns, if_not_exists=True)


def downgrade() -> None:
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table, if_exists=True)
