"""新增人员信息与任职变动记录表。"""

import sqlalchemy as sa
from alembic import op

revision = "0051_personnel_records"
down_revision = "0050_organization_details"
branch_labels = None
depends_on = None

_TABLE = "personnel_records"
_INDEXES = (
    ("ix_personnel_records_psncode_begindate", ("psncode", "begindate")),
    ("ix_personnel_records_company_unit_id", ("company_unit_id",)),
    ("ix_personnel_records_department_unit_id", ("department_unit_id",)),
)


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("record_id", sa.Integer(), primary_key=True),
            sa.Column("psncode", sa.String(64), nullable=False),
            sa.Column("finorgname", sa.Text()),
            sa.Column("un2name", sa.Text()),
            sa.Column("psnname", sa.Text()),
            sa.Column("begindate", sa.Date(), nullable=False),
            sa.Column("enddate", sa.Date()),
            sa.Column("deptname", sa.Text()),
            sa.Column("postname", sa.Text()),
            sa.Column("ismainjob", sa.Text()),
            sa.Column("effstatus", sa.Text()),
            sa.Column("trnsevent", sa.String(1)),
            sa.Column("reasonname", sa.Text()),
            sa.Column("statename", sa.Text()),
            sa.Column("isjw", sa.SmallInteger()),
            sa.Column("jobname", sa.Text()),
            sa.Column("jobadress", sa.Text()),
            sa.Column("birthdate", sa.Date()),
            sa.Column("sex", sa.Text()),
            sa.Column("political", sa.Text()),
            sa.Column("joinworkdate", sa.Date()),
            sa.Column("nationality", sa.Text()),
            sa.Column("degree", sa.Text()),
            sa.Column("education", sa.Text()),
            sa.Column("school", sa.Text()),
            sa.Column("major", sa.Text()),
            sa.Column("origin", sa.Text()),
            sa.Column("company_unit_id", sa.String(36), sa.ForeignKey("organization_company_details.unit_id", ondelete="RESTRICT"), nullable=False),
            sa.Column("department_unit_id", sa.String(36), sa.ForeignKey("organization_department_details.unit_id", ondelete="RESTRICT"), nullable=False),
        )
    for index, columns in _INDEXES:
        op.create_index(index, _TABLE, columns, if_not_exists=True)


def downgrade() -> None:
    op.drop_table(_TABLE)
