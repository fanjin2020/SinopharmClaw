"""企业术语只存业务定义，独立于来源、数据和访问权限。"""

import asyncio
import re
import unicodedata
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field, field_validator

from app.gateway.applications.contracts import GlossaryRef, GlossaryRules, Metric, Strict
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from sinopharm.persistence.intelligence import enterprise_glossary as glossary


class Definition(Strict):
    domain: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=80)
    definition: str = Field(min_length=1, max_length=500)
    unit: str = Field("", max_length=32)
    aliases: str = Field("", max_length=240)
    rules: GlossaryRules | None = None
    field_type: Literal["", "数值", "文本", "日期", "布尔"] = ""
    allow_model_description: bool = Field(False, strict=True)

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
        rows = [{**row, "history": row["history"][:20]} for row in result.mappings()]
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
            # 旧版仍可被业务字典引用，停用或发布新版均保留旧版记录。
            history = [published, *history]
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


RULE_NAMES = {
    "population": "人群范围",
    "grain": "统计粒度",
    "aggregation": "聚合方式",
    "dedup_key_type": "去重键类型",
    "time_additivity": "时间轴可加性",
    "dimension": "量纲",
    "code_system": "主数据编码体系",
    "calendar": "日历",
    "cardinality": "映射基数",
    "leading_zero": "前导零",
    "validity": "有效期",
    "usage_scope": "适用范围",
}


def compare(assigned, expected):
    """仅比较明确登记的结构化规则。"""
    from .metric_units import kind

    output = []
    label = {**RULE_NAMES, "unit": "单位", "field_type": "字段类型"}
    for key, wanted in sorted(expected.items()):
        actual = assigned.get(key)
        if not wanted or (actual and identity_key(actual) == identity_key(wanted)):
            continue
        actual_unit = kind(identity_key(actual or "")) if key == "unit" else None
        wanted_unit = kind(identity_key(wanted)) if key == "unit" else None
        unresolved_unit = key == "unit" and (actual_unit is None or wanted_unit is None)
        display = actual_unit is not None and actual_unit == wanted_unit
        code = "unit_display" if display else "unverified" if not actual or unresolved_unit else "conflict"
        output.append(dict(code=code, rule=key, actual=actual or "", expected=wanted, label=label[key]))
    return output


def entries(data):
    for table, item in data.get("tables", {}).items():
        for column, value in item["fields"].items():
            if value.get("glossary_ref"):
                yield ("field", table, column), value
    for obj in data.get("metrics", []):
        if obj.get("glossary_ref"):
            yield ("metric", "", obj["name"]), obj


def keep_metric_refs(previous, requested):
    """兼容未发送术语字段的旧客户端。明确提交 null 时移除引用或规则。"""
    if requested is None:
        return previous
    prior = {item["name"]: item for item in previous}
    result = []
    for item in requested:
        missing = {key: value for key, value in prior.get(item.name, {}).items() if key in {"glossary_ref", "glossary_rules"} and key not in item.model_fields_set}
        result.append(Metric.model_validate({**item.model_dump(), **missing}) if missing else item)
    return result


def effective_rules(location, record):
    extra = dict(record.get("glossary_rules") or {})
    value = record.get("operation") if location[0] == "metric" and not record.get("formula") else record.get("calculation")
    if value and value != "自动":
        extra["aggregation"] = value
    policy = (record.get("aggregation") or {}).get("time")
    if policy == "可加":
        extra["time_additivity"] = "可加"
    if location[0] == "field":
        extra["field_type"] = field_type(record)
    return {**extra, "unit": record.get("unit", "")}


def term_rules(term, location):
    result = {key: value for key, value in (term.get("rules") or {}).items() if value}
    if term.get("unit"):
        result["unit"] = term["unit"]
    if term.get("field_type") and location[0] == "field":
        result["field_type"] = term["field_type"]
    return result


async def check(db, data, previous=None, *, write=False, publishing=False, released=None):
    """新引用必须仍在发布，既有发布口径保留原版本。"""
    targets = list(entries(data))
    if not targets:
        return []
    existing = {k: v["glossary_ref"] for k, v in entries(previous or {})}
    live = {k: v["glossary_ref"] for k, v in entries(released or {})}
    keys = sorted({v["glossary_ref"]["term_id"] for _, v in targets})
    rows = {}
    for index in range(0, len(keys), 400):
        query = sa.select(glossary).where(glossary.c.id.in_(keys[index : index + 400])).order_by(glossary.c.id)
        if write:
            query = query.with_for_update()
        rows.update((row["id"], row) for row in (await db.execute(query)).mappings())
    warnings = []
    for loc, record in targets:
        ref = record["glossary_ref"]
        row = rows.get(ref["term_id"])
        published = row["published"] if row else None
        current = bool(published and published["version"] == ref["version"])
        if write and not current and existing.get(loc) != ref:
            raise HTTPException(409, "新引用的术语必须使用当前已发布版本")
        active = loc[0] == "metric" or (data["tables"][loc[1]].get("enabled") and record.get("enabled"))
        if publishing and active and not current and live.get(loc) != ref:
            raise HTTPException(409, "草稿引用的术语版本已更新或停用，请先复核")
        edition = published if current else next((v for v in (row["history"] if row else []) if v["version"] == ref["version"]), None)
        local = []
        if not current:
            local.append(dict(code="stale", label="术语已停用或存在新版，请复核原引用", current_version=published["version"] if published else None))
        if edition:
            term = edition["term"]
            local.extend(compare(effective_rules(loc, record), term_rules(term, loc)))
            actual_name = record.get("label") if loc[0] == "field" else record.get("name")
            aliases = re.split(r"[,，、;；]", term.get("aliases") or "")
            approved_names = {identity_key(term["name"]), *(identity_key(alias.strip()) for alias in aliases if alias.strip())}
            if actual_name and identity_key(actual_name) not in approved_names:
                local.append(dict(code="wording_review", rule="name", label="业务名称与术语及已登记别名不同，请核对"))
        if publishing and active and any(item["code"] == "conflict" for item in local):
            raise HTTPException(422, {"message": "术语结构化口径存在冲突，请复核后再发布", "target": loc, "warnings": local})
        warnings.extend(dict(kind=loc[0], table=loc[1], name=loc[2], reference=ref, **item) for item in local)
    return warnings


def field_type(record):
    dtype = record.get("type", "").upper()
    if record.get("numeric"):
        return "数值"
    if "DATE" in dtype or "TIME" in dtype:
        return "日期"
    if "BOOL" in dtype:
        return "布尔"
    if any(part in dtype for part in ("CHAR", "TEXT", "STRING", "CLOB")):
        return "文本"
    return ""


def words(value):
    return {identity_key(k) for k in re.split(r"[,，、;；\s]+", value or "") if len(k) >= 2}


class Suggestion(Strict):
    revision: int
    table: str = Field(min_length=1, max_length=255)
    column: str = Field(min_length=1, max_length=255)
    domain: str = Field("", max_length=60)
    include_profile_hints: bool = False


class Explain(Suggestion):
    candidate: GlossaryRef


ALIGNMENT_RULES = ("code_system", "cardinality", "leading_zero", "grain", "validity", "calendar", "usage_scope")


async def align(uid, aid, sid, body: Suggestion):
    from app.gateway.data_sources.access import business_access
    from sinopharm.persistence.applications import member_apps

    from . import catalog, runtime, service

    async def visible(db, app_id):
        policy = await runtime._policy(db, uid, app_id)
        if not policy:
            return
        roles, scope, rows = policy
        if not roles or not scope:
            return
        for row in sorted(rows, key=lambda r: r["id"]):
            pub = row["published"]
            if not pub or not catalog.fresh_enough(row) or not runtime._visible(row, roles):
                continue
            for table_name, table in sorted(pub["tables"].items()):
                if not table.get("enabled") or table_name not in row["permissions"]:
                    continue
                try:
                    anchor, chain = catalog.scope_path(pub["tables"], pub["relations"], table_name)
                except ValueError:
                    continue
                if not {anchor, *(e["left"] for e in chain), *(e["right"] for e in chain)} <= row["permissions"]:
                    continue
                if row["config"].get("connection") == "system-hr":
                    if table_name == "payroll_records":
                        if row.get("_partial_companies") or not await business_access(db, uid, payroll=True):
                            continue
                    elif not await business_access(db, uid):
                        continue
                elif all(company in row.get("_partial_companies", ()) for company, _, _ in scope) and not pub["tables"][anchor].get("dept_key"):
                    continue
                for column, field in sorted(table["fields"].items()):
                    uses = row["columns"].get((table_name, column), ())
                    if field.get("enabled") and not field.get("sensitive") and set(uses).intersection(("aggregate", "group")):
                        yield row, table_name, column, field

    async with database.require_session_factory()() as db:
        selected = None
        async for row, table, column, field in visible(db, aid):
            if (row["id"], table, column) == (sid, body.table, body.column):
                selected = (row, field)
                break
        if selected is None:
            raise HTTPException(404, "未找到当前账号可见的已发布字段")
        row, field = selected
        if row["revision"] != body.revision:
            service.conflict()
        location = ("field", body.table, body.column)
        primary = effective_rules(location, field)
        label = identity_key(field.get("label") or body.column)
        ref = field.get("glossary_ref") or {}
        options = []
        apps = member_apps(uid)
        app_id_column = apps.selected_columns[0]
        sources = (await db.scalars(apps.where(app_id_column != aid).order_by(app_id_column).limit(101))).all()
        for app_id in sources[:100]:
            async for other, table, column, value in visible(db, app_id):
                other_ref = value.get("glossary_ref") or {}
                shared = bool(ref and ref.get("term_id") == other_ref.get("term_id"))
                same_label = label == identity_key(value.get("label") or column)
                if not shared and not same_label:
                    continue
                secondary = effective_rules(("field", table, column), value)
                warnings = compare(secondary, {k: v for k, v in primary.items() if v})
                warnings.extend(dict(code="unverified", rule=k, label=RULE_NAMES[k]) for k in ALIGNMENT_RULES if not primary.get(k))
                if shared and ref.get("version") != other_ref.get("version"):
                    warnings.append(dict(code="edition_mismatch", label="术语版本不同"))
                options.append(
                    (
                        0 if shared else 1,
                        app_id,
                        other["id"],
                        table,
                        column,
                        dict(
                            app_id=app_id,
                            source_id=other["id"],
                            source_name=other["name"],
                            table=table,
                            column=column,
                            label=value.get("label") or column,
                            reference=other_ref or None,
                            source_revision=other["revision"],
                            evidence="共享术语" if shared else "业务名称相同",
                            warnings=warnings,
                        ),
                    )
                )
        options.sort(key=lambda item: item[:5])
        candidates = [item[-1] for item in options[:20]]
        related = [item["reference"] for item in candidates if item["reference"]]
        if ref:
            related.append(ref)
        versions = {}
        if related:
            keys = sorted({item["term_id"] for item in related})
            versions = dict((await db.execute(sa.select(glossary.c.id, glossary.c.published).where(glossary.c.id.in_(keys)))).tuples().all())
        for item in candidates:
            for candidate_ref in filter(None, (ref, item["reference"])):
                live = versions.get(candidate_ref["term_id"])
                if not live or live["version"] != candidate_ref["version"]:
                    item["warnings"].append(dict(code="stale", label="引用术语存在新版或已停用"))
                    break
        return dict(candidates=candidates, truncated=len(sources) > 100 or len(options) > 20)


async def cold_start(aid, sid, body: Suggestion):
    from . import learning, profile_policy, service

    async with database.require_session_factory()() as db:
        source = await service.source_row(db, aid, sid)
        table = (source["draft"] or {}).get("tables", {}).get(body.table, {})
        record = table.get("fields", {}).get(body.column)
        if source["revision"] != body.revision or not source["enabled"] or not record:
            service.conflict()
        title = record.get("label", "")
        protected = {table.get("company_key"), table.get("dept_key"), *(table.get("keys") or {})}
        protected.update(key for group in table.get("composite_keys", []) for key in group)
        if body.column in protected or record.get("unique") or profile_policy.restricted_field(body.column, record) or learning.SENSITIVE.search(body.column + " " + title):
            return {"status": "restricted", "candidates": [], "profile_hints": []}
        query = sa.select(glossary.c.id, glossary.c.published).where(glossary.c.published.is_not(None))
        if body.domain:
            query = query.where(glossary.c.domain_key == identity_key(body.domain))
        rows = (await db.execute(query.order_by(glossary.c.domain_key, glossary.c.name_key).limit(1001))).mappings().all()
        dtype = field_type(record)
        names = words(title) | words(record.get("aliases")) | words(body.column)
        # 本地比较名称和别名，结果不携带业务行、样本或其他应用定义。
        matches = []
        for row in rows[:1000]:
            edition = row["published"]
            term = edition["term"]
            if dtype and term.get("field_type") and dtype != term["field_type"]:
                continue
            term_name = identity_key(term["name"])
            matched = names.intersection(words(term["aliases"]) | {term_name})
            if matched:
                matches.append(
                    (2 if term_name in matched else 1, dict(term_id=row["id"], version=edition["version"], domain=term["domain"], name=term["name"], evidence=sorted(matched), model_allowed=term.get("allow_model_description") is True))
                )
        matches.sort(key=lambda item: (-item[0], item[1]["domain"], item[1]["name"], item[1]["term_id"]))
        hints = await profile_policy.model_hints(db, source, body.table, table, [body.column]) if body.include_profile_hints and source["kind"] == "database" else {}
        return dict(status="ambiguous" if len(matches) > 1 else "review" if matches else "no_match", candidates=[item for _, item in matches[:5]], profile_hints=hints.get(body.column, []), truncated=len(rows) > 1000)


async def explain(aid, sid, body: Explain):
    from langchain_core.messages import HumanMessage, SystemMessage

    from sinopharm.models.factory import create_chat_model
    from sinopharm.utils.llm_text import strip_think_blocks

    from . import learning, service

    candidates = await cold_start(aid, sid, body)
    verified = next((item for item in candidates["candidates"] if (item["term_id"], item["version"]) == (body.candidate.term_id, body.candidate.version)), None)
    if not verified or not verified["model_allowed"]:
        raise HTTPException(409, "请选择仍有效且已审核许可外发释义的候选术语")
    term = await reference(body.candidate.term_id, body.candidate.version)
    if term.get("allow_model_description") is not True:
        raise HTTPException(409, "术语未获准外发释义")
    # 仅发送明确选择的公开释义和已允许的粗粒度画像分类。字段名、身份和规则均留在本地。
    description = term["definition"]
    if candidates["profile_hints"]:
        description += "\n分类提示：" + "；".join(candidates["profile_hints"])
    try:
        async with asyncio.timeout(55):
            model = await asyncio.to_thread(create_chat_model, thinking_enabled=False, attach_tracing=False, model_overrides={"timeout": 48, "max_retries": 0, "max_tokens": 200})
            response = await model.ainvoke(
                [
                    SystemMessage(content="根据审核的术语释义建议一句中文字段解释。只输出纯文本。无法确认时说明待审核。不得推断唯一键、授权、聚合或关联。"),
                    HumanMessage(content=description),
                ]
            )
        text = response.text if isinstance(response.text, str) else response.text()
        explanation = strip_think_blocks(text).strip()[:500]
    except Exception as exc:
        raise ValueError(learning._model_error(exc)) from None
    async with database.require_session_factory()() as db:
        if (await service.source_row(db, aid, sid))["revision"] != body.revision:
            service.conflict()
    await reference(body.candidate.term_id, body.candidate.version)
    return {"explanation": explanation}
