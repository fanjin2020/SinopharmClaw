"""把 Skill 明确选择的已发布指标转为结构化、可复核的查询结果。"""

import asyncio
from uuid import uuid4

import sqlalchemy as sa

from app.gateway.applications import analysis, catalog, derived_dimensions, metric_units, metrics, periods, planner, runtime
from app.gateway.data_sources import database
from app.gateway.data_sources.access import dataset_name
from app.gateway.operations import window
from sinopharm.persistence.applications import app_sources
from sinopharm.tools.hr_database import MetricRequest


def source_options(policy, source=None):
    if not policy or not policy[1]:
        raise PermissionError("当前账号没有应用或部门数据权限")
    roles, _, rows = policy
    return [r for r in rows if r["kind"] in {"database", "api"} and r["published"] and r["permissions"] and runtime._visible(r, roles) and catalog.fresh_enough(r) and (not source or source in (r["id"], r["name"]))]


async def describe(uid, aid, source=None):
    """仅列出当前账号有权执行的指标口径，不读取业务记录。"""
    async with database.require_session_factory()() as db:
        policy = await runtime._policy(db, uid, aid)
        options = source_options(policy, source)
        scope = {k: code for k, code, _ in policy[1]}
        answer = []
        catalog_checks = {}  # 仅本次目录请求，同一账号、同一公司范围，不用于正式读取。
        for row in options:
            items = row["published"].get("metrics", [])
            if not items:
                continue
            try:
                graph = metrics.Graph(items)
            except (PermissionError, ValueError, KeyError):
                continue
            available = []
            for m in items:
                name = m["name"]
                # 这里只验证资格，月份是固定的元数据探针，不表示来源有该月数据。
                candidates = ((periods.Period(), ""), (periods.Period(202601, 202602), ""), (periods.Period(202601, 202602), "公司"))
                allowed = []
                for period, group in candidates:
                    try:
                        checked = await planner.authorized(db, uid, row, (name,), period, scope, group=group, graph=graph, catalog_checks=catalog_checks)
                    except (PermissionError, ValueError, KeyError):
                        continue
                    if isinstance(checked, tuple):
                        allowed.append({"requires_period": bool(period.start), "group": group})
                if allowed:
                    definition = {k: m.get(k, "") for k in ("name", "aliases", "unit", "definition", "time_mode")}
                    definition.update(aggregation=m.get("aggregation"), units=m.get("units"))
                    available.append(dict(definition, scope_options=allowed))
            if available:
                answer.append({"id": row["id"], "name": row["name"], "metrics": available})
    return {"sources": answer, "metadata_only": True}


async def select_plan(db, uid, aid, query, forced_source=None, *, comparison="", check_completeness=True):
    policy = await runtime._policy(db, uid, aid)
    if forced_source and query.source and query.source != forced_source:
        raise PermissionError("计划已绑定其他来源")
    matches = [r for r in source_options(policy, forced_source or query.source) if set(query.metrics) <= {m["name"] for m in r["published"].get("metrics", [])}]
    if len(matches) != 1 or not query.metrics:
        raise ValueError("请选择唯一已授权来源和已发布的指标名称")
    scope = {k: c for k, c, _ in policy[1] if not query.company_code or c == query.company_code}
    if query.company_code and len(scope) != 1:
        raise PermissionError("公司编码不唯一或无查询权限")
    row = matches[0]
    if query.period_mode:
        period = await planner.cumulative(db, row, query.period_mode, query.period_end, comparison=comparison, closed_only=query.closed_only)
    else:
        period = periods.Period(query.period_start or 0, periods.shift(query.period_end, 1) if query.period_end else 0, comparison, closed_only=query.closed_only)
    if period.start and period.length > 60:
        raise ValueError("每次查询至多覆盖 60 个月")
    choice = await planner.authorized(db, uid, row, tuple(query.metrics), period, scope, group=query.group, monthly=query.monthly, check_completeness=check_completeness)
    if not isinstance(choice, tuple):
        raise PermissionError("当前条件未获授权")
    return choice


def _label(value):
    """限制证据标识的长度和换行，保留用户已审的名称及单位。"""
    return " ".join(str(value or "").split())[:200]


def signature(row):
    return row["id"], row["revision"], row["published"], row["columns"], row["permissions"], row["_department_ids"]


async def read(uid, aid, query: MetricRequest, *, source_id=None, record=None, comparison="", preview=False):
    """查询前后对照同一版本、授权范围及计划，成功后才交给调用本工具的 Skill。"""
    from app.gateway.applications import closing_cache

    sf = database.require_session_factory()
    async with asyncio.timeout(15) as deadline:
        async with sf() as db:
            row, plan, scope = await select_plan(db, uid, aid, query, source_id, comparison=comparison)
            version = signature(row)
            token = await closing_cache.token(db, uid, row, plan, scope)
        async with closing_cache.singleflight(token):
            data = await closing_cache.get(token)
            hit = data is not None
            if not hit:
                async with sf() as db:
                    secret = await db.scalar(sa.select(app_sources.c.secret).where(app_sources.c.id == row["id"], app_sources.c.app_id == aid))
                with window.query(deadline):
                    data = await analysis.collect(dict(row, secret=secret), plan, scope)
            async with sf.begin() as db:
                current, actual, allowed = await select_plan(db, uid, aid, query, source_id, comparison=comparison)
                if signature(current) != version or actual != plan or allowed != scope:
                    raise PermissionError("查询期间授权或指标版本已变化")
                if token is not None and token != await closing_cache.token(db, uid, current, actual, allowed):
                    raise PermissionError("查询期间结账状态或连接版本已变化")
                if record:
                    await record(db, row["id"])
            if not hit:
                await closing_cache.put(
                    token,
                    data,
                    allow_grouped=closing_cache._allow_grouped_or_monthly(current),
                )
    if preview:
        return {"answer": analysis.render(row, plan, scope, data)}
    graph = metrics.Graph(row["published"]["metrics"])
    values = []
    for period in analysis.windows(plan):
        for name, groups in data[(period.start, period.end)].items():
            for label in derived_dimensions.ordered(groups, plan.dimensions):
                value = groups[label]
                if value is not None:
                    m = graph.items[name]
                    shown, unit = metric_units.display(m, value)
                    item = dict(metric=_label(name), unit=_label(unit), period=period.label, group=_label(label), value=format(shown, "f") if m.units else str(shown))
                    if m.units:
                        item.update(calculation_value=format(value, "f"), calculation_unit=_label(m.unit))
                    values.append(item)
    if len(values) > 240:
        raise ValueError("指标结果过多，请缩小期间或组织范围")
    if not values:
        return {"error": "授权范围内没有可披露的指标结果"}
    # 证据行只标识数据。业务解释和报告结构由 Skill 生成。
    batch = uuid4().hex[:12]
    lines = []
    for i, item in enumerate(values, 1):
        item["id"] = f"v-{batch}-{i}"
        lines.append(" ".join(filter(None, (f"[{item['id']}]", item["period"], item["metric"], item["group"], item["value"] + item["unit"]))))
    payload = dict(source={"id": row["id"], "name": row["name"]}, values=values, chart=query.chart, evidence={"lines": lines}, export_allowed=plan.export)
    from datetime import UTC, datetime

    payload["provenance"] = {
        "request_batch": batch,
        "source_id": row["id"],
        "source_revision": row["revision"],
        "verified_at": datetime.now(UTC).isoformat(),
        "cache_hit": hit,
        "periods": [p.label for p in analysis.windows(plan)],
        "metrics": [{"name": _label(n), "unit": _label(graph.items[n].unit), "definition": _label(graph.items[n].definition)} for n in plan.names],
        "closing_checks": [{"status": ev.status, "complete": ev.complete, "closed_through": ev.closed_through} for ev in plan.period_evidence],
    }
    if plan.period_evidence:
        current = plan.period_evidence[0]
        payload["period"] = dict(mode=plan.period.mode, label=plan.period.label, status=current.status, closed_through=current.closed_through, calendar=plan.period.calendar)
    if row["config"].get("connection") == "system-hr" and any(graph.items[name].table == "payroll_records" for name in plan.required):
        payload["simulated"] = dataset_name() == "模拟薪酬"
    return payload


async def source_ids_for_export(uid, aid):
    from app.gateway.applications.runtime import hr_sources

    async with database.require_session_factory()() as db:
        policy = await runtime._policy(db, uid, aid)
        try:
            ids = {row["id"] for row in source_options(policy)}
        except PermissionError:
            return set()
    # 旧回答仍可复核历史统计文本。图表只使用新的 Skill 证据协议。
    return ids.union(await hr_sources(uid, aid))
