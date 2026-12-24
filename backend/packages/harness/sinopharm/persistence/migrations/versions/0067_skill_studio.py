"""业务技能工坊初始表。单独冻结表定义，避免后续模型改动改变历史迁移。"""

import sqlalchemy as sa
from alembic import op

revision = "0067_skill_studio"
down_revision = "0066_dispatch_review"
branch_labels = None
depends_on = None
metadata = sa.MetaData()


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def text(key, size=36):
    return sa.Column(key, sa.String(size), nullable=False)


def number(key):
    return sa.Column(key, sa.Integer, nullable=False)


def record(key):
    return sa.Column(key, sa.JSON, nullable=False)


def table(name, *columns):
    return sa.Table("sc_studio_" + name, metadata, identity(), created(), text("app_id"), *columns)


permissions = table("roles", text("role_id"), record("actions"), sa.UniqueConstraint("app_id", "role_id"))
assets = table(
    "assets",
    text("asset_id"),
    number("version"),
    record("definition"),
    record("mapping"),
    text("signature", 64),
    text("author"),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.UniqueConstraint("app_id", "asset_id", "version"),
)
drafts = table("drafts", text("author"), number("revision"), sa.Index("ix_studio_author", "app_id", "author"))
versions = table("versions", text("draft_id"), number("revision"), text("digest", 64), record("body"), sa.UniqueConstraint("draft_id", "revision"))
trials = table("trials", text("version_id"), text("author"), text("scope", 64), text("mode", 16), text("proof", 64), record("checks"), sa.Index("ix_studio_trials", "version_id", "author"))
reviews = table(
    "reviews",
    text("draft_id"),
    text("version_id"),
    text("agent_id", 64),
    text("author"),
    text("audience", 64),
    text("status", 16),
    text("reviewer"),
    text("reason", 500),
    sa.Column("automatic", sa.Boolean, nullable=False),
    text("policy", 64),
    text("ticket", 64),
    sa.UniqueConstraint("author", "ticket"),
)
bindings = table("bindings", text("draft_id"), text("agent_id", 64), text("review_id"), number("epoch"), sa.Column("enabled", sa.Boolean, nullable=False), sa.UniqueConstraint("draft_id", "agent_id"))
events = table("events", text("actor"), text("operation", 24), text("target", 64), text("outcome", 24), record("details"), sa.Index("ix_studio_events", "app_id", "created_at"))

documents = table("documents", text("signature", 64), record("reference"), sa.Column("enabled", sa.Boolean, nullable=False), sa.UniqueConstraint("app_id", "signature"))
TABLES = (documents, permissions, assets, drafts, versions, trials, reviews, bindings, events)


def upgrade():
    # 无版本号旧库可能已经按当前模型建过工坊表。保留现有数据，补齐缺失表和显式索引。
    bind = op.get_bind()
    metadata.create_all(bind, checkfirst=True)
    for table in metadata.sorted_tables:
        for index in table.indexes:
            index.create(bind, checkfirst=True)


def downgrade():
    metadata.drop_all(op.get_bind(), checkfirst=False)
