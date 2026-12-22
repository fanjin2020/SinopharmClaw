"""企业术语只存业务定义，独立于来源、数据和访问权限。"""

import unicodedata
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field, field_validator

from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from deerflow.persistence.intelligence import enterprise_glossary as glossary


class Definition(Strict):
    domain: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=80)
    definition: str = Field(min_length=1, max_length=500)
    unit: str = Field("", max_length=32)
    aliases: str = Field("", max_length=240)

    @field_validator("domain", "name", "definition", "unit", "aliases", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value


class Edit(Definition):
    revision: int = Field(0, ge=0)


def identity_key(value):
    return unicodedata.normalize("NFKC", value).casefold()


async def listing():
    async with database.require_session_factory()() as db:
        result = await db.execute(sa.select(glossary).order_by(glossary.c.domain_key, glossary.c.name_key).limit(301))
        rows = [dict(row) for row in result.mappings()]
    return {"items": rows[:300], "truncated": len(rows) > 300}


async def row_for(db, key):
    row = (await db.execute(sa.select(glossary).where(glossary.c.id == key))).mappings().first()
    if not row:
        raise HTTPException(404, "未找到企业术语")
    return row


async def update(db, key, revision, **values):
    where = (glossary.c.id == key, glossary.c.revision == revision)
    if not (await db.execute(glossary.update().where(*where).values(**values, revision=revision + 1))).rowcount:
        raise HTTPException(409, "术语已更新，请刷新后重试")


async def save(actor, body: Edit, key=None):
    draft = body.model_dump(exclude={"revision"})
    values = {
        "domain_key": identity_key(body.domain),
        "name_key": identity_key(body.name),
        "draft": draft,
    }
    async with database.require_session_factory().begin() as db:
        if key:
            row = await row_for(db, key)
            # 领域与名称组成稳定身份，同一领域的同名约束由数据库保证。
            if (row["domain_key"], row["name_key"]) != (values["domain_key"], values["name_key"]):
                raise ValueError("领域和术语名称属于固定身份，请创建新术语")
            await update(db, key, body.revision, **values)
        else:
            if body.revision:
                raise ValueError("新术语的版本应为零")
            key = str(uuid4())
            await db.execute(glossary.insert().values(id=key, owner_id=actor, history=[], **values))
        await audit(db, "保存企业术语草稿", key, actor_id=actor)
    return {"id": key, "revision": body.revision + 1}


async def change(actor, key, revision, action: Literal["publish", "disable"]):
    async with database.require_session_factory().begin() as db:
        row = await row_for(db, key)
        history = row["history"]
        if action == "publish":
            published = {
                "term": row["draft"],
                "version": revision + 1,
                "published_at": datetime.now(UTC).isoformat(),
                "reviewer_id": actor,
            }
            history = [published, *history[:19]]
        else:
            if not row["published"]:
                raise ValueError("术语已停用")
            published = None
        await update(db, key, revision, published=published, history=history)
        await audit(db, "发布企业术语" if action == "publish" else "停用企业术语", key, actor_id=actor, 版本=revision + 1)
    return {"revision": revision + 1}


async def reference(key, version):
    async with database.require_session_factory()() as db:
        live = (await row_for(db, key))["published"]
        if not live or live["version"] != version:
            raise HTTPException(409, "术语已停用或版本已变化，请刷新后重新选择")
        return live["term"]
