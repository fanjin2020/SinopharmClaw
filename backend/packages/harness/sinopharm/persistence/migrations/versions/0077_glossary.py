"""登记企业术语及人工审核的发布快照。"""

import sqlalchemy as sa
from alembic import op

from sinopharm.persistence.intelligence import enterprise_glossary

revision = "0077_glossary"
down_revision = "0076_studio_revocation"
branch_labels = None
depends_on = None


def upgrade():
    enterprise_glossary.create(op.get_bind(), checkfirst=True)


def downgrade():
    if sa.inspect(op.get_bind()).has_table(enterprise_glossary.name):
        op.drop_table(enterprise_glossary.name)
