"""同一来源代次内预览改列，并将明确选择的替换写入字典草稿。"""

import asyncio
import logging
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
from sinopharm.persistence.evolution import profiles
from sinopharm.persistence.governance import fields
from sinopharm.persistence.organization.business import business_roles

logger = logging.getLogger(__name__)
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


async def _load_studio_references(db, aid: str):
    """读取本应用的工坊资产与已发布技能，用于漂移影响面血缘分析。"""
    from sinopharm.persistence import studio as studio_tables

    asset_rows = (
        (
            await db.execute(
                sa.select(
                    studio_tables.assets.c.asset_id,
                    studio_tables.assets.c.mapping,
                    studio_tables.assets.c.definition,
                ).where(
                    studio_tables.assets.c.app_id == aid,
                    studio_tables.assets.c.enabled.is_(True),
                )
            )
        )
        .mappings()
        .all()
    )
    by_source = {}
    for item in asset_rows:
        mapping = item["mapping"] or {}
        src = mapping.get("source_id") or mapping.get("source") or ""
        metric_name = mapping.get("metric") or (item["definition"] or {}).get("metric") or ""
        if src and metric_name:
            by_source.setdefault(src, []).append({"asset_id": item["asset_id"], "metric": metric_name})
    if not by_source:
        return {}, []
    skill_rows = (
        (
            await db.execute(
                sa.select(
                    studio_tables.bindings.c.draft_id,
                    studio_tables.versions.c.body,
                )
                .select_from(
                    studio_tables.bindings.join(
                        studio_tables.reviews,
                        studio_tables.bindings.c.review_id == studio_tables.reviews.c.id,
                    ).join(
                        studio_tables.versions,
                        studio_tables.reviews.c.version_id == studio_tables.versions.c.id,
                    )
                )
                .where(
                    studio_tables.bindings.c.app_id == aid,
                    studio_tables.bindings.c.enabled.is_(True),
                    studio_tables.bindings.c.revoked.is_(False),
                )
            )
        )
        .mappings()
        .all()
    )
    skills = []
    for item in skill_rows:
        body = item["body"] or {}
        step_assets = [s.get("asset_id") for s in body.get("steps", []) if isinstance(s, dict) and s.get("asset_id")]
        skills.append({"id": item["draft_id"], "title": body.get("title") or item["draft_id"], "asset_ids": step_assets})
    return by_source, skills


def analyze_drift_impact(published: dict, diff: dict, *, studio_assets=(), studio_skills=()) -> dict:
    """结合已发布指标图谱与工坊资产/技能，计算表/列漂移的精确影响面清单。"""
    missing_tables = set(diff.get("missing_tables") or [])
    missing_cols = {(c["table"], c["column"]) for c in (diff.get("missing_columns") or []) if isinstance(c, dict)}
    if not missing_tables and not missing_cols:
        return {"impacted_metrics": [], "impacted_skills": []}

    pub_tables = (published or {}).get("tables") or {}
    pub_metrics = (published or {}).get("metrics") or []
    impacted_map: dict[str, dict] = {}

    for m in pub_metrics:
        name = m.get("name") or ""
        tname = m.get("table") or ""
        if not name:
            continue
        reasons = []
        if tname and tname in missing_tables:
            reasons.append(f"表缺失: {tname}")
        if tname:
            tmeta = pub_tables.get(tname) or {}
            check_cols = [
                ("度量列", m.get("field")),
                ("时间列", m.get("time_key")),
                ("公司键", tmeta.get("company_key")),
                ("部门键", tmeta.get("dept_key")),
            ]
            for role, col in check_cols:
                if col and (tname, col) in missing_cols:
                    reasons.append(f"{role}缺失: {tname}.{col}")
        if reasons:
            impacted_map[name] = {"name": name, "table": tname, "reasons": reasons}

    # 向下游复合/比率公式指标级联传播影响面
    changed = True
    while changed:
        changed = False
        for m in pub_metrics:
            name = m.get("name") or ""
            formula = m.get("formula") or ""
            if not name or name in impacted_map or not formula:
                continue
            refs = [dep for dep in impacted_map if dep in formula]
            if refs:
                impacted_map[name] = {
                    "name": name,
                    "table": m.get("table") or "",
                    "reasons": [f"依赖受影响指标: {', '.join(refs[:5])}"],
                }
                changed = True

    impacted_metric_names = set(impacted_map)
    impacted_asset_to_metric = {a["asset_id"]: a["metric"] for a in studio_assets if a.get("metric") in impacted_metric_names}
    impacted_skills = []
    for sk in studio_skills:
        hit_metrics = sorted({impacted_asset_to_metric[aid] for aid in sk.get("asset_ids", []) if aid in impacted_asset_to_metric})
        if hit_metrics:
            impacted_skills.append({"id": sk["id"], "title": sk["title"], "metrics": hit_metrics})

    return {
        "impacted_metrics": list(impacted_map.values())[:50],
        "impacted_skills": impacted_skills[:50],
    }


_drift_cache: dict[str, dict] = {}


async def _record_drift_result(aid: str, sid: str, source_name: str, result: dict) -> None:
    import json

    from app.gateway.applications import closing_cache

    key = f"{aid}:{sid}"
    entry = {
        "app_id": aid,
        "source_id": sid,
        "source_name": source_name,
        "status": result.get("status", "clean"),
        "checked_at": result.get("checked_at", ""),
        "missing_tables_count": len(result.get("missing_tables") or []),
        "missing_columns_count": len(result.get("missing_columns") or []),
        "added_columns_count": len(result.get("added_columns") or []),
        "impacted_metrics_count": len(result.get("impacted_metrics") or []),
        "impacted_skills_count": len(result.get("impacted_skills") or []),
    }
    _drift_cache[key] = entry
    client = closing_cache._get_redis()
    if client is not None:
        try:
            await client.hset("sc:drift:alerts", key, json.dumps(entry, ensure_ascii=False))
            await client.expire("sc:drift:alerts", 7 * 86400)
        except Exception as exc:
            logger.debug("Redis drift alert write failed: %s", type(exc).__name__)


async def list_drift_alerts() -> list[dict]:
    import json

    from app.gateway.applications import closing_cache

    merged = dict(_drift_cache)
    client = closing_cache._get_redis()
    if client is not None:
        try:
            raw_map = await client.hgetall("sc:drift:alerts")
            for k, v in raw_map.items():
                key = k.decode() if isinstance(k, bytes) else str(k)
                val = v.decode() if isinstance(v, bytes) else str(v)
                parsed = json.loads(val)
                if key not in merged or parsed.get("checked_at", "") > merged[key].get("checked_at", ""):
                    merged[key] = parsed
        except Exception as exc:
            logger.debug("Redis drift alert read failed: %s", type(exc).__name__)
    return sorted(
        [item for item in merged.values() if item.get("status") == "drifted"],
        key=lambda x: x.get("checked_at", ""),
        reverse=True,
    )


async def drift_check(aid, sid, *, references=None):
    """主动连接外部数据库对比已发布字典，只读巡检结构漂移并计算受影响指标与技能血缘，不修改任何草稿。"""
    from app.gateway.applications import catalog
    from app.gateway.applications.contracts import EXTERNAL_DATABASES

    async with database.require_session_factory()() as db:
        row = await service.source_row(db, aid, sid)
        by_source, studio_skills = references if references is not None else await _load_studio_references(db, aid)
        studio_assets = by_source.get(sid, ())
    cfg = row["config"] or {}
    if not row["enabled"] or row["kind"] != "database" or cfg.get("builtin_hr") or cfg.get("connection") not in EXTERNAL_DATABASES or not row["published"]:
        return {
            "status": "unsupported",
            "checked_at": datetime.now(UTC).isoformat(),
            "missing_tables": [],
            "missing_columns": [],
            "added_columns": [],
            "impacted_metrics": [],
            "impacted_skills": [],
        }
    live = await catalog.discover(row)
    diff = compare_live_schema(row["published"], live)
    impact_info = analyze_drift_impact(row["published"], diff, studio_assets=studio_assets, studio_skills=studio_skills)
    result = {**diff, **impact_info, "checked_at": datetime.now(UTC).isoformat()}
    await _record_drift_result(aid, sid, row.get("name") or sid, result)
    return result


DRIFT_PAGE_SIZE = 40
DRIFT_CONCURRENCY = 4
DRIFT_SOURCE_TIMEOUT = 20
_DRIFT_SCAN_LOCK = asyncio.Lock()


async def scan_all_sources_drift() -> dict:
    """分页加载轻量候选，每批按应用复用引用并限制外部数据库并发。"""
    async with _DRIFT_SCAN_LOCK:
        return await _scan_sources()


async def _scan_sources() -> dict:
    from app.data_targets import normalize_host
    from app.gateway.applications.contracts import EXTERNAL_DATABASES
    from sinopharm.persistence.applications import app_sources as sources_table

    sf = database.require_session_factory()
    cols = sources_table.c
    cursor = None
    summary = dict(scanned=0, drifted=0, clean=0, errors=0, items=[])
    while True:
        query = sa.select(cols.app_id, cols.id, cols.name, cols.config).where(cols.enabled.is_(True), cols.kind == "database", cols.published.is_not(None)).order_by(cols.app_id, cols.id).limit(DRIFT_PAGE_SIZE)
        if cursor is not None:
            aid, sid = cursor
            query = query.where(sa.or_(cols.app_id > aid, sa.and_(cols.app_id == aid, cols.id > sid)))
        async with sf() as db:
            rows = (await db.execute(query)).mappings().all()
            if not rows:
                break
            cursor = (rows[-1]["app_id"], rows[-1]["id"])
            candidates = [row for row in rows if not (row["config"] or {}).get("builtin_hr") and (row["config"] or {}).get("connection") in EXTERNAL_DATABASES]
            refs = {aid: await _load_studio_references(db, aid) for aid in dict.fromkeys(row["app_id"] for row in candidates)}
        capacity = asyncio.Semaphore(DRIFT_CONCURRENCY)
        hosts = {}

        async def inspect(row):
            cfg = row["config"] or {}
            info = dict(app_id=row["app_id"], source_id=row["id"], source_name=row["name"])
            try:
                identity = normalize_host(cfg.get("host") or "")
                host_lock = hosts.setdefault(identity, asyncio.Lock())
                async with host_lock, capacity, asyncio.timeout(DRIFT_SOURCE_TIMEOUT):
                    outcome = await drift_check(row["app_id"], row["id"], references=refs[row["app_id"]])
                return {**info, **outcome}
            except TimeoutError:
                return {**info, "status": "error", "error": "数据源巡检超时"}
            except Exception:
                return {**info, "status": "error", "error": "数据源巡检失败"}

        for outcome in await asyncio.gather(*(inspect(row) for row in candidates)):
            if outcome["status"] == "unsupported":
                continue
            summary["scanned"] += 1
            status = outcome["status"]
            summary["drifted" if status == "drifted" else "clean" if status == "clean" else "errors"] += 1
            summary["items"].append(outcome)
    return {"checked_at": datetime.now(UTC).isoformat(), **summary}
