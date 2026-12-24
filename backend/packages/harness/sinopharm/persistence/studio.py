"""业务技能目录与发布账本。不可变内容独立保存，启停只修改绑定指针。"""

import sqlalchemy as sa

from sinopharm.persistence.base import Base
from sinopharm.persistence.governance import created, identity


def text(key, size=36):
    return sa.Column(key, sa.String(size), nullable=False)


def number(key):
    return sa.Column(key, sa.Integer, nullable=False)


def record(key):
    return sa.Column(key, sa.JSON, nullable=False)


def table(name, *columns):
    return sa.Table("sc_studio_" + name, Base.metadata, identity(), created(), text("app_id"), *columns)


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
bindings = table(
    "bindings",
    text("draft_id"),
    text("agent_id", 64),
    text("review_id"),
    number("epoch"),
    sa.Column("enabled", sa.Boolean, nullable=False),
    sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.UniqueConstraint("draft_id", "agent_id"),
)
events = table("events", text("actor"), text("operation", 24), text("target", 64), text("outcome", 24), record("details"), sa.Index("ix_studio_events", "app_id", "created_at"))

documents = table(
    "documents",
    text("signature", 64),
    record("reference"),
    sa.Column("enabled", sa.Boolean, nullable=False),
    sa.Column("archived", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.UniqueConstraint("app_id", "signature"),
)
TABLES = (documents, permissions, assets, drafts, versions, trials, reviews, bindings, events)
