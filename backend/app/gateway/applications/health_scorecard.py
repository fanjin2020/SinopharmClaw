"""按应用汇总已保存的治理证据。评分卡不连接外部来源，也不返回账号、人数或业务样本。"""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import batched

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import api_catalog, catalog, execute, experiences, metrics, periods, planner, runtime
from app.gateway.data_sources import database
from sinopharm.persistence.applications import app_sources, applications, database_checks
from sinopharm.persistence.intelligence import cases, enterprise_glossary, joint_rules, observations
from sinopharm.persistence.organization.business import user_business_roles
from sinopharm.persistence.organization.role_scope import role_apps, role_resources
from sinopharm.persistence.user.model import UserRow

# 保持看板查询有界，仅遍历未停用的有效账号，尚未遍历的授权仅显示待核验。
ASSIGNMENT_LIMIT = 250
LOW_SAMPLE = 10
PROBE_MAX_AGE = timedelta(hours=72)
DIAGNOSIS = {
    "success": ("ok",),
    "missing_data": ("empty",),
    "no_access": ("denied",),
    "no_match": ("miss",),
    "system_error": ("read_error", "timeout"),
    "needs_clarification": ("condition", "ambiguous"),
    "drift": ("drift",),
}


def utc(value):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return (stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)) if stamp else None
    except (TypeError, ValueError, AttributeError):
        return None


def rate(numerator, denominator, *, no_data="no_data", status=None):
    return dict(
        numerator=numerator,
        denominator=denominator,
        status=status or (no_data if not denominator else "complete" if numerator == denominator else "action_required"),
    )


async def connection_status(db, aid, sources, now):
    check = database_checks.c
    query = sa.select(check.source_id, check.checked_at, check.ok).join(app_sources, app_sources.c.id == check.source_id).where(app_sources.c.app_id == aid)
    saved = {sid: (utc(at), ok) for sid, at, ok in await db.execute(query)}
    items = []
    for row in sources:
        stamp, ok = saved.get(row["id"], (None, None))
        if row["kind"] not in ("database", "api"):
            state = "unsupported"
        elif not stamp or stamp > now:
            state = "unchecked"
        elif now - stamp > PROBE_MAX_AGE:
            state = "stale"
        else:
            state = "healthy" if ok else "failed"
        items.append(
            dict(source_id=row["id"], source=row["name"], status=state, checked_at=stamp.isoformat() if stamp and stamp <= now else None, last_result="healthy" if ok is True else "failed" if ok is False else None, duration_ms=None)
        )
    counts = Counter(item["status"] for item in items)
    eligible = len(items) - counts["unsupported"]
    return {
        **rate(counts["healthy"], eligible, no_data="unsupported" if items else "no_sources"),
        "covered": counts["healthy"] + counts["failed"],
        "items": items,
        "duration_status": "not_recorded",
        "freshness_hours": PROBE_MAX_AGE // timedelta(hours=1),
    }


async def field_status(db, published):
    all_fields = [(row, table, column, spec, field) for row in published for table, spec in row["published"].get("tables", {}).items() if spec.get("enabled") for column, field in spec["fields"].items() if field.get("enabled")]
    keys = {ref["term_id"] for *_, field in all_fields if (ref := field.get("glossary_ref"))}
    glossary = {}
    for batch in batched(sorted(keys), 400):
        query = sa.select(enterprise_glossary.c.id, enterprise_glossary.c.published).where(enterprise_glossary.c.id.in_(batch))
        glossary.update((key, edition["version"]) for key, edition in await db.execute(query) if edition)
    failures = []
    obligations = Counter()
    met = Counter()
    for row, table, column, spec, field in all_fields:
        # 与本地学习分类一致，显式公司键/部门键优先于物理数值类型。
        label = field.get("label", "")
        is_key = column in {spec.get("company_key"), spec.get("dept_key")} or field.get("unique")
        category = _field_category(column, field, label)
        if is_key:
            category = "唯一键"
        checks = {"definition": bool((field.get("definition") or "").strip())}
        if category == "度量":
            checks["unit"] = bool((field.get("unit") or "").strip())
        if category in {"度量", "维度", "时间"} or column in {spec.get("company_key"), spec.get("dept_key")}:
            ref = field.get("glossary_ref") or {}
            checks["glossary"] = glossary.get(ref.get("term_id")) == ref.get("version") and bool(ref)
        obligations.update(checks.keys())
        met.update(key for key, complete in checks.items() if complete)
        missing = ["glossary_stale" if key == "glossary" and field.get("glossary_ref") else key for key, complete in checks.items() if not complete]
        if missing:
            failures.append(dict(source_id=row["id"], source=row["name"], table=table, field=column, category=category, missing=missing))
    return {
        **rate(len(all_fields) - len(failures), len(all_fields), no_data="no_published_fields"),
        "requirements": {key: rate(met[key], obligations[key], no_data="not_applicable") for key in ("definition", "unit", "glossary")},
        "items": failures[:100],
        "truncated": len(failures) > 100,
    }


def _field_category(column, field, label):
    text = f"{column} {label}"
    if re.search("DATE|TIME", field.get("type", ""), re.I) or re.search(r"年[月度]|月份|日期|期间|\b(year|month|date|period)\b", text, re.I):
        return "时间"
    if field.get("type", "").upper() in {"BOOL", "BOOLEAN"}:
        return "布尔标记"
    if re.search(r"备注|附注|说明正文|(?:^|_)(?:note|notes|comment|remark)\b", text, re.I):
        return "自由文本"
    if re.search(r"编码|标识|序号|编号|状态|(?:^|_)(?:id|code|key|status)\b", text, re.I):
        return "维度"
    return "度量" if field.get("numeric") else "维度"


def _metric_period(graph, name, now):
    leaves = [graph.items[leaf] for leaf in graph.leaves(name)]
    # 选取单月用于检查必须有期间的指标；无期间的通用指标保留其实际可查询形态。
    if all(leaf.time_key for leaf in leaves):
        month = periods.shift(now.year * 100 + now.month, -1)
        return periods.Period(start=month, end=periods.shift(month, 1))
    return periods.Period()


async def _metric_scope(db, uid, row, name, period, scope):
    limited = {company: code for company, code, _ in scope}
    if not limited:
        return False
    try:
        # 先复用真实计划的公司、角色及字段校验，再仅构造范围表达式。没有执行语句。
        graph = metrics.Graph(row["published"]["metrics"])
        payroll = row["config"].get("connection") == "system-hr" and any(graph.items[leaf].table == "payroll_records" for leaf in graph.leaves(name))
        result = await planner.authorized(db, uid, row, [name], period, limited, group="公司" if payroll and len(limited) > 1 else "")
        if isinstance(result, dict):
            return False
        _, plan, _ = result
        if row["config"].get("connection") != "system-hr":
            translated = api_catalog.translate(row, limited)
            if len(set(translated.values())) != len(translated):
                return False
            if row["kind"] == "database":
                for leaf in plan.required:
                    metric = graph.items[leaf]
                    execute.bound_source(row, metric.table, translated, None, route=metric.route)
        return True
    except (PermissionError, ValueError, KeyError, TypeError):
        return False


async def authorization_status(db, aid, published, now, after=""):
    r = role_resources.c
    query = sa.select(r.role_id, r.source_id, r.table_key).join(role_apps, role_apps.c.role_id == r.role_id).where(role_apps.c.app_id == aid)
    tables = {}
    for role, source, table in await db.execute(query):
        tables.setdefault(source, {}).setdefault(table, set()).add(role)
    items, pending = [], {}
    assigned = set(await db.scalars(sa.select(user_business_roles.c.role_id).join(role_apps, role_apps.c.role_id == user_business_roles.c.role_id).where(role_apps.c.app_id == aid).distinct()))
    for row in published:
        sid = row["id"]
        available = tables.get(sid, {})
        definitions = row["published"].get("metrics", [])
        try:
            graph = metrics.Graph(definitions)
        except ValueError:
            graph = None
        for definition in definitions:
            name = definition.get("name", "")
            item = dict(source_id=sid, source=row["name"], metric=name, permitted=False, assigned=False, valid_assignment=False, safe_scope=False, status="invalid_metric")
            items.append(item)
            if graph is None:
                continue
            try:
                period = _metric_period(graph, name, now)
                paths = {linked for leaf in graph.leaves(name) for metric in (graph.items[leaf],) for linked in _path_tables(row, metric)}
            except (ValueError, KeyError, TypeError):
                continue
            item["permitted"] = paths <= available.keys()
            related_roles = set().union(*(available.get(table, set()) for table in paths))
            item["assigned"] = item["permitted"] and bool(assigned & related_roles)
            item["status"] = "no_role_permission"
            if not item["permitted"]:
                continue
            item["status"] = "no_assignment"
            if not item["assigned"]:
                continue
            item["status"] = "no_valid_assignment"
            pending[(sid, name)] = (item, period, related_roles)

    coverage = await _inspect_assignments(db, aid, pending, after) if pending else dict(checked=0, next_cursor=None, total=0)
    if after:
        for item, _, _ in pending.values():
            if not item["safe_scope"] and item["status"] != "stale_catalog":
                item["status"] = "incomplete_review"
    size = len(items)
    return {
        **rate(sum(item["safe_scope"] for item in items), size, no_data="no_published_metrics", status="incomplete_review" if any(item["status"] == "incomplete_review" for item in items) else None),
        "coverage": coverage,
        "role_permission": rate(sum(item["permitted"] for item in items), size, no_data="no_published_metrics"),
        "role_assignment": rate(sum(item["assigned"] for item in items), size, no_data="no_published_metrics"),
        "valid_assignment": rate(sum(item["valid_assignment"] for item in items), size, no_data="no_published_metrics"),
        "items": [item for item in items if not item["safe_scope"]][:100],
        "truncated": sum(not item["safe_scope"] for item in items) > 100,
    }


def _path_tables(row, metric):
    pub = row["published"]
    table = pub["tables"][metric.table]
    field = table["fields"][metric.field]
    if not table.get("enabled") or not field.get("enabled"):
        raise ValueError("指标依赖已停用的字段")
    _, edges = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
    return [metric.table, *(edge["right"] for edge in edges)]


async def _inspect_assignments(db, aid, pending, after=""):
    assignments = user_business_roles.c
    relevant = set().union(*(roles for _, _, roles in pending.values()))
    query = (
        sa.select(assignments.user_id)
        .join(role_apps, role_apps.c.role_id == assignments.role_id)
        .join(UserRow, UserRow.id == assignments.user_id)
        .where(role_apps.c.app_id == aid, UserRow.disabled.is_(False), assignments.role_id.in_(relevant))
        .distinct()
    )
    total = await db.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
    # 按账号游标继续。相同角色仍可能对应不同部门和有效期，绝不跨账号借用授权结果。
    candidates = list(await db.scalars(query.where(assignments.user_id > after).order_by(assignments.user_id).limit(ASSIGNMENT_LIMIT + 1)))
    checked = 0
    for uid in candidates[:ASSIGNMENT_LIMIT]:
        checked += 1
        policy = await runtime._policy(db, uid, aid)
        if not policy:
            continue
        roles, scope, sources = policy
        configured = {row["id"]: row for row in sources}
        for (sid, name), (item, period, related_roles) in pending.items():
            if item["safe_scope"] or not roles.intersection(related_roles):
                continue
            item["valid_assignment"] = True
            if sid not in configured:
                continue
            row = configured[sid]
            if not catalog.fresh_enough(row):
                item["status"] = "stale_catalog"
            elif await _metric_scope(db, uid, row, name, period, scope):
                item["safe_scope"] = True
                item["status"] = "ready"
            elif scope:
                item["status"] = "scope_or_field_blocked"
            elif item["status"] != "scope_or_field_blocked":
                item["status"] = "no_scope"
        if all(item["safe_scope"] for item, _, _ in pending.values()):
            break
    if len(candidates) > ASSIGNMENT_LIMIT:
        for item, _, _ in pending.values():
            if not item["safe_scope"] and item["status"] != "stale_catalog":
                item["status"] = "incomplete_review"
    return dict(checked=checked, total=total, next_cursor=candidates[checked - 1] if checked and len(candidates) > checked and not all(item["safe_scope"] for item, _, _ in pending.values()) else None)


async def quality_status(db, aid, has_published):
    if not has_published:
        query = sa.select(joint_rules.c.id).join(applications, applications.c.id == joint_rules.c.app_id).where(applications.c.id == aid, applications.c.enabled.is_(True), joint_rules.c.published.is_not(None)).limit(1)
        has_published = await db.scalar(query) is not None
    results = list(await db.scalars(sa.select(cases.c.last_result).where(cases.c.app_id == aid)))
    basis = await experiences.case_basis(db, aid) if has_published and any(results) else None
    counts = Counter()
    stamps = []
    # 分母是待用当前发布口径验收的全部用例；旧版本的通过记录不能计入分子。
    for result in results:
        if not result:
            counts["never_run"] += 1
        else:
            if stamp := utc(result.get("at")):
                stamps.append(stamp)
            if not basis or result.get("basis") != basis:
                counts["stale"] += 1
            elif result.get("passed") is True:
                counts["passed"] += 1
            else:
                counts["failed"] += 1
    return {
        **rate(counts["passed"], len(results), no_data="no_cases", status="unpublished" if not has_published else None),
        "counts": {key: counts[key] for key in ("passed", "failed", "stale", "never_run")},
        "pending_retest": counts["stale"] + counts["never_run"],
        "last_test_at": max(stamps).isoformat() if stamps else None,
    }


async def answer_status(db, aid, now):
    since = now - timedelta(days=30)
    e = observations.c
    query = sa.select(e.outcome, sa.func.count(), sa.func.sum(e.duration_ms), sa.func.max(e.created_at)).where(e.app_id == aid, e.created_at >= since, e.created_at <= now).group_by(e.outcome)
    rows = list(await db.execute(query))
    outcomes = {outcome: count for outcome, count, _, _ in rows}
    count = sum(outcomes.values())
    counts = {group: sum(outcomes.get(outcome, 0) for outcome in codes) for group, codes in DIAGNOSIS.items()}
    counts["other"] = count - sum(counts.values())
    last = max((utc(stamp) for _, _, _, stamp in rows if stamp), default=None)
    return {
        **rate(counts["success"], count, no_data="no_requests", status="low_sample" if 0 < count < LOW_SAMPLE else "observed" if count else None),
        "counts": counts,
        "outcomes": {outcome: outcomes[outcome] for outcome in experiences.DIAGNOSTICS if outcome in outcomes},
        "from": since.isoformat(),
        "last_request_at": last.isoformat() if last else None,
        "mean_ms": round(sum(duration for _, _, duration, _ in rows) / count) if count else None,
        "accuracy": dict(numerator=None, denominator=None, status="no_independent_labels"),
        "minimum_interpretation_n": LOW_SAMPLE,
    }


async def summarize(aid, *, now=None, after=""):
    now = now or datetime.now(UTC)
    async with database.require_session_factory()() as db:
        app = (await db.execute(sa.select(applications.c.enabled).where(applications.c.id == aid))).first()
        if app is None:
            raise HTTPException(404, "未找到应用")
        c = app_sources.c
        sources = (await db.execute(sa.select(c.id, c.name, c.kind, c.published, c.config).where(c.app_id == aid, c.enabled.is_(True)).order_by(c.name, c.id))).mappings().all()
        published = [row for row in sources if app.enabled and row["published"] and row["kind"] != "web"]
        return dict(
            collected_at=now.isoformat(),
            enabled=bool(app.enabled),
            connections=await connection_status(db, aid, sources, now),
            fields=await field_status(db, published),
            authorization=await authorization_status(db, aid, published, now, after),
            quality=await quality_status(db, aid, published),
            answers=await answer_status(db, aid, now),
        )
