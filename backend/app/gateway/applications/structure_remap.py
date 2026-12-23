"""同一来源代次内预览改列，并将明确选择的替换写入字典草稿。"""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Annotated

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field, StringConstraints

from app.gateway.applications import impact, lineage, metrics, profile_policy, service
from app.gateway.applications.contracts import Knowledge, Strict
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from app.gateway.organization.result_scope import digest
from deerflow.persistence.evolution import profiles
from deerflow.persistence.governance import fields
from deerflow.persistence.organization.business import business_roles

DEFINITION = ("label", "aliases", "definition", "unit", "owner", "grain", "calculation")
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=255, strip_whitespace=False)]


class Mapping(Strict):
    table: Identifier
    previous: Identifier
    replacement: Identifier


class Patch(Strict):
    revision: int
    mappings: list[Mapping] = Field(min_length=1, max_length=50)


def table_security(data, name):
    table = data["tables"][name]
    edges = [edge for edge in data.get("relations", []) if edge.get("enabled") and name in (edge["left"], edge["right"])]
    try:
        path = impact.path_signature(data, name)
    except ValueError:
        path = None
    return digest([[table.get(k) for k in ("company_key", "dept_key", "dept_map", "mode")], table.get("composite_keys", []), sorted(table.get("keys", [])), edges, path])


def detect(row, draft):
    """扫描时保留最小可审证据。发布或连接更换会使旧代次证据失效。"""
    earlier = row["draft"] or {}
    previous = row["published"] or earlier
    generation = profile_policy.generation_for(row)
    carried = earlier.get("remap")
    carried = carried["tables"] if carried and carried["generation"] == generation else {}
    result = {}
    for name, table in draft["tables"].items():
        before = previous.get("tables", {}).get(name)
        if not before:
            continue
        now, old = table["fields"], before["fields"]
        security = table_security(draft, name)
        old_security = table_security(previous, name)
        preserved = carried.get(name, {})
        if preserved.get("blocked"):
            result[name] = preserved
            continue
        if old_security != security or preserved and preserved["security"] != security:
            result[name] = {"blocked": True}
            continue
        excluded = lineage.core({**previous, "tables": {name: {**before, "enabled": True}}})
        removed = {k: {attr: f[attr] for attr in (*DEFINITION, "type", "numeric", "minimum") if attr in f} for k, f in old.items() if k not in now and (name, k) not in excluded and not profile_policy.restricted_field(k, f)}
        for k, record in preserved.get("removed", {}).items():
            if k not in now:
                removed[k] = record
        lost = (set(preserved.get("added", [])) - now.keys()) | set(preserved.get("lost", []))
        added = sorted(((now.keys() - old.keys()) | (set(preserved.get("added", [])) & now.keys())) - lost)
        if removed or lost:
            result[name] = dict(removed=removed, added=added, lost=sorted(lost), security=security, role_review=preserved.get("role_review", {}))
    if result:
        draft["remap"] = dict(generation=generation, tables=result)


async def capture_grants(db, sid, draft):
    """只保留撤权前的审核清单。重映射保存时不会写入任何授权表。"""
    records = draft.get("remap", {}).get("tables", {})
    active = {name: entry for name, entry in records.items() if entry.get("removed")}
    if not active:
        return
    query = (
        sa.select(fields.c.table_key, business_roles.c.name, fields.c.permissions)
        .join(business_roles, business_roles.c.id == fields.c.role_id)
        .where(fields.c.source_id == sid, fields.c.table_key.in_(active))
        .order_by(business_roles.c.name, fields.c.role_id)
    )
    for table, role, permissions in await db.execute(query):
        data = active[table]
        for key in permissions.keys() & data["removed"].keys():
            review = data["role_review"].setdefault(key, [])
            detail = dict(role=role, purposes=sorted(permissions[key]))
            if len(review) < 50 and detail not in review:
                review.append(detail)


def current_evidence(row):
    draft = row["draft"] or {}
    record = draft.get("remap", {})
    return record if row["kind"] == "database" and record.get("generation") == profile_policy.generation_for(row) else {}


def eligibility(table, name, key, record, restricted):
    if source := table["fields"].get(key):
        if record["type"] != source.get("type") or record["numeric"] != source.get("numeric"):
            return "字段类型或精度不同"
        if (name, key) in restricted or profile_policy.restricted_field(key, source) or source.get("enabled"):
            return "字段已启用，或涉及敏感、唯一键、组织键及关联"
        if any(source.get(attr) for attr in ("definition", "aliases", "unit", "owner", "grain", "glossary_ref")):
            return "目标字段已有业务定义"
        return None
    return "未发现目标字段"


def options(row, table_name=None):
    item = current_evidence(row)
    draft = row["draft"] or {}
    result, blocked = [], []
    restricted = lineage.core({**draft, "tables": {k: {**v, "enabled": True} for k, v in draft.get("tables", {}).items()}})
    for name, evidence in item.get("tables", {}).items():
        if table_name and name != table_name:
            continue
        if evidence.get("blocked") or evidence["security"] != table_security(draft, name):
            blocked.append(name)
            continue
        table = draft["tables"][name]
        for previous, old in evidence["removed"].items():
            if previous in table["fields"]:
                continue
            for key in evidence["added"]:
                if len(result) >= 300:
                    break
                if key not in table["fields"]:
                    continue
                result.append(dict(table=name, previous=previous, replacement=key, previous_type=old["type"], replacement_type=table["fields"][key]["type"], evidence="scanned", reason=eligibility(table, name, key, old, restricted)))
    return {"revision": row["revision"], "generation": item.get("generation"), "candidates": result, "requires_key_review": sorted(blocked)}


def patch(row, body):
    draft = row["draft"]
    evidence = current_evidence(row)
    selected = {(m.table, m.previous): m.replacement for m in body.mappings}
    targets = {(m.table, m.replacement) for m in body.mappings}
    if len(selected) != len(body.mappings) or len(targets) != len(selected):
        raise ValueError("每个旧列和目标列只能选择一次")
    accepted = {}
    for table in {m.table for m in body.mappings}:
        accepted.update({(o["table"], o["previous"], o["replacement"]): o for o in options(row, table)["candidates"]})
    if any((t, p, k) not in accepted or accepted[t, p, k]["reason"] for (t, p), k in selected.items()):
        raise ValueError("重映射候选已失效或涉及已审核结构，请重新复核字段")
    updated = deepcopy(draft)
    for (table, previous), key in selected.items():
        old = evidence["tables"][table]["removed"][previous]
        field = updated["tables"][table]["fields"][key]
        field.update({attr: old[attr] for attr in DEFINITION if attr in old})
        field["minimum"] = max(old.get("minimum", 1), field.get("minimum", 1))
        # 启用状态、敏感度、术语引用、唯一键、组织映射和关联仍由对应审核独立处理。
        marks = updated.get("workspace", {}).get("decisions", {}).get(table, {})
        marks.pop(key, None)
    touched = []
    for metric in updated.get("metrics", []):
        table = metric.get("table")
        changed = False
        for field, name in [(metric, "field"), (metric, "time_key"), *((f, "field") for f in metric.get("filters", []))]:
            if key := selected.get((table, field.get(name))):
                field[name] = key
                changed = True
        if changed:
            touched.append(metric["name"])
    graph = metrics.Graph(updated.get("metrics", []))
    affected = sorted(name for name in graph.items if set(touched).intersection(graph.leaves(name)))
    validation = None
    try:
        service.reviewed(
            row,
            Knowledge.model_validate(
                {
                    "revision": body.revision,
                    "tables": updated["tables"],
                    "relations": updated["relations"],
                    "metrics": updated.get("metrics", []),
                    "workspace": updated.get("workspace"),
                }
            ),
        )
    except ValueError as exc:
        validation = str(exc)
    return updated, touched, affected, validation


async def listing(aid, sid, revision, table):
    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
        if row["revision"] != revision:
            service.conflict()
        result = options(row, table)
        candidates = {(item["table"], item["replacement"], item["previous"]): item for item in result["candidates"] if not item["reason"]}
        if candidates:
            query = (
                sa.select(profiles.c.table_name, profiles.c.column_name, profiles.c.summary)
                .where(
                    profiles.c.app_id == aid,
                    profiles.c.source_id == sid,
                    profiles.c.generation == result["generation"],
                    profiles.c.expires_at > datetime.now(UTC),
                    profiles.c.algorithm == profile_policy.VERSION,
                    profiles.c.table_name.in_({key[0] for key in candidates}),
                )
                .order_by(profiles.c.created_at.desc())
                .limit(1500)
            )
            latest = set()
            for name, key, summary in await db.execute(query):
                if (name, key) in latest or summary.get("source_revision") != revision:
                    continue
                latest.add((name, key))
                for hint in summary.get("review_candidates", []):
                    if option := candidates.get((name, key, hint["previous"])):
                        option["profile_similarity"] = hint["profile_similarity"]
        return result


async def run(uid, aid, sid, body, *, apply=False, stamp=None):
    async with database.require_session_factory().begin() as db:
        row = await service.source_row(db, aid, sid)
        if row["revision"] != body.revision:
            service.conflict()
        if not current_evidence(row):
            raise HTTPException(422, "请先扫描同一来源代次的结构变更。")
        updated, touched, affected, validation = patch(row, body)
        authorization = await impact.overview(db, row)
        authorization["stamp"] = digest([authorization["stamp"], sorted((m.table, m.previous, m.replacement) for m in body.mappings)])
        historical = current_evidence(row)["tables"]
        review = [{**m.model_dump(), "roles": historical[m.table].get("role_review", {}).get(m.previous, [])} for m in body.mappings]
        response = dict(revision=body.revision, mappings=[m.model_dump() for m in body.mappings], metrics=touched, affected=affected, validation=validation, authorization=authorization, role_review=review)
        if not apply:
            return response
        if authorization["stamp"] != stamp:
            service.conflict()
        updated["saved_at"] = datetime.now(UTC).isoformat()
        await service._update(db, aid, sid, body.revision, draft=updated)
        await audit(db, "保存结构重映射草稿", sid, actor_id=uid, application=aid, mappings=len(body.mappings), metrics=len(affected))
        return {**response, "draft": service.describe(updated, body.revision + 1)}


def compare_live_schema(published, live):
    """纯函数比对已发布字典与实时发现的外库结构，输出缺失表、缺失列与新增列。"""
    pub_tables = (published or {}).get("tables", {})
    live_tables = (live or {}).get("tables", {})
    missing_tables = []
    missing_columns = []
    added_columns = []
    for tname, tspec in sorted(pub_tables.items()):
        if not tspec.get("enabled"):
            continue
        if tname not in live_tables:
            missing_tables.append(tname)
            continue
        live_fields = live_tables[tname].get("fields", {})
        pub_fields = tspec.get("fields", {})
        for col, fspec in sorted(pub_fields.items()):
            if fspec.get("enabled") and col not in live_fields:
                missing_columns.append({"table": tname, "column": col})
        for col in sorted(live_fields):
            if col not in pub_fields:
                added_columns.append({"table": tname, "column": col})
    drifted = bool(missing_tables or missing_columns or added_columns)
    return {
        "status": "drifted" if drifted else "clean",
        "missing_tables": missing_tables,
        "missing_columns": missing_columns[:100],
        "added_columns": added_columns[:100],
    }


async def drift_check(aid, sid):
    """主动连接外部数据库对比已发布字典，只读巡检结构漂移，不修改任何草稿。"""
    from app.gateway.applications import catalog
    from app.gateway.applications.contracts import EXTERNAL_DATABASES

    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
    cfg = row["config"] or {}
    if row["kind"] != "database" or cfg.get("builtin_hr") or cfg.get("connection") not in EXTERNAL_DATABASES or not row["published"]:
        return {"status": "unsupported", "checked_at": datetime.now(UTC).isoformat(), "missing_tables": [], "missing_columns": [], "added_columns": []}
    live = await catalog.discover(row)
    diff = compare_live_schema(row["published"], live)
    return {**diff, "checked_at": datetime.now(UTC).isoformat()}
