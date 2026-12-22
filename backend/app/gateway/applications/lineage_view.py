"""以物理列定位已公布依赖。旧版或不确定引用以待复核展示。"""

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import catalog, federation, lineage, planner, service
from app.gateway.skill_studio import assets as studio
from deerflow.persistence.applications import app_agents, applications
from deerflow.persistence.intelligence import joint_rules
from deerflow.persistence.studio import assets, bindings, reviews, versions

LIMIT = 200
PAGE = 40


def metric_columns(pub, metric):
    anchor, route = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
    top = pub["tables"][anchor]
    fields = {(anchor, top[key]) for key in ("company_key", "dept_key") if top.get(key)}
    fields.update((metric.table, key) for key in (metric.field, metric.time_key, *(rule.field for rule in metric.filters)) if key)
    for edge in route:
        fields.update(((edge["left"], edge["column"]), (edge["right"], edge["target"])))
    return fields


def metric_edges(pub, graph, key):
    exact = set()
    rows = []
    for name, metric in graph.items.items():
        if not metric.formula and key in metric_columns(pub, metric):
            exact.add(name)
            rows.append(node("基础指标", name, ".".join(key)))
    for _ in graph.items:
        new = {name: [ref for kind, ref in tokens if kind == "ref" and ref in exact] for name, tokens in graph.program.items() if name not in exact}
        new = {name: refs for name, refs in new.items() if refs}
        if not new:
            break
        exact.update(new)
        rows.extend(node("复合指标", name, "、".join(refs)) for name, refs in sorted(new.items()))
    return exact, rows


def node(kind, label, parent, certainty="确定", status="有效"):
    return dict(kind=kind, label=label, parent=parent, certainty=certainty, status=status)


async def read(aid, sid, table, column, offset, revision):
    async with service.database.require_session_factory()() as db:
        source = await service.source_row(db, aid, sid)
        if revision is not None and revision != source["revision"]:
            raise HTTPException(409, "来源已变更，请从第一页重新查询")
        pub = source["published"] or {}
        fields = [dict(table=name, column=key) for name, obj in sorted(pub.get("tables", {}).items()) if obj.get("enabled") for key in sorted(obj["fields"])]
        key = (table, column)
        if (table or column) and dict(table=table, column=column) not in fields:
            raise HTTPException(404, "当前发布版本没有该字段")
        rows, capped = [], False
        if table and column:
            rows, capped = await downstream(db, source, pub, key)
        return dict(
            fields=fields[offset : offset + PAGE] if not table else [],
            rows=rows[offset : offset + PAGE],
            next_offset=offset + PAGE if offset + PAGE < (len(rows) if table else len(fields)) and offset + PAGE <= 5000 else None,
            truncated=capped or len(fields) > 5040,
            revision=source["revision"],
            published=bool(pub),
        )


async def downstream(db, source, pub, key):
    aid, sid = source["app_id"], source["id"]
    graph = lineage.Graph(pub.get("metrics", []))
    exact, rows = metric_edges(pub, graph, key)
    capped = False

    async def bounded(query):
        nonlocal capped
        data = (await db.execute(query.limit(LIMIT + 1))).mappings().all()
        capped |= len(data) > LIMIT
        return data[:LIMIT]

    joints = {}
    for rule in await bounded(sa.select(joint_rules.c.id, joint_rules.c.published).where(joint_rules.c.app_id == aid, joint_rules.c.published.is_not(None)).order_by(joint_rules.c.id)):
        live = rule["published"]
        if not live:
            continue
        matched = [part["metric"] for part in live["rule"]["parts"] if part["source_id"] == sid and part["metric"] in exact]
        if matched:
            label = live["rule"]["name"]
            joints[rule["id"]] = (label, live)
            current = live.get("snapshots", {}).get(sid) == federation.signature(pub) and catalog.fresh_enough(source)
            rows.append(node("联合指标", label, "、".join(matched), status="本来源口径匹配，其他输入待核" if current else "待复核"))

    linked = {}
    for item in await bounded(sa.select(assets.c.asset_id, assets.c.version, assets.c.mapping, assets.c.definition, assets.c.enabled).where(assets.c.app_id == aid).order_by(assets.c.asset_id, assets.c.version.desc())):
        ref = item["mapping"]
        field_used = False
        if ref.get("source_id") == sid:
            name = ref.get("metric", "")
            field_used = name in exact
            for leaf in graph.leaves(name) if name in graph.items else ():
                metric = graph.items[leaf]
                _, path = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
                field_used |= key == (metric.table, ref.get("person_key"))
                for group in ref.get("groups", ()):
                    try:
                        dim = planner.dimension(pub, [metric.table, *(edge["right"] for edge in path)], group)
                    except ValueError:
                        continue
                    field_used |= bool(dim and key == (dim[0], dim[1]))
            valid = catalog.fresh_enough(source) and studio.matches_source(ref, source)
            parent = name or "来源配置"
        elif ref.get("joint_id") in joints:
            parent, live = joints[ref["joint_id"]]
            field_used = True
            valid = ref.get("signature") == studio.joint_mapping({"id": ref["joint_id"], "published": live})["signature"]
        else:
            continue
        label = item["definition"]["name"] + " · V" + str(item["version"])
        certainty = "确定" if field_used else "来源级可能"
        linked[item["asset_id"], item["version"]] = (label, certainty, valid and item["enabled"])
        rows.append(node("资产版本", label, parent, certainty, "待复核" if not valid else "已启用" if item["enabled"] else "已停用"))

    if linked:
        query = (
            sa.select(bindings.c.agent_id, bindings.c.enabled, bindings.c.revoked, versions.c.body, app_agents.c.agent_id.label("assigned"), applications.c.enabled.label("app_enabled"))
            .join(reviews, sa.and_(reviews.c.id == bindings.c.review_id, reviews.c.app_id == aid))
            .join(versions, sa.and_(versions.c.id == reviews.c.version_id, versions.c.app_id == aid))
            .join(applications, applications.c.id == aid)
            .outerjoin(app_agents, sa.and_(app_agents.c.agent_id == bindings.c.agent_id, app_agents.c.app_id == aid))
            .where(bindings.c.app_id == aid)
            .order_by(bindings.c.id)
        )
        for item in await bounded(query):
            refs = [linked[(step.get("asset_id"), step.get("version"))] for step in item["body"].get("steps", []) if (step.get("asset_id"), step.get("version")) in linked]
            if not refs:
                continue
            title = item["body"]["title"]
            certainty = "确定" if any(ref[1] == "确定" for ref in refs) else "来源级可能"
            status = "已撤销" if item["revoked"] else "已停用" if not item["enabled"] or not item["app_enabled"] or not item["assigned"] else "待复核" if not all(ref[2] for ref in refs) else "绑定启用"
            rows.append(node("业务技能", title, "、".join(sorted({ref[0] for ref in refs})), certainty, status))
            if item["assigned"]:
                rows.append(node("智能体", item["agent_id"], title, certainty, status))
    if not source["enabled"] or not catalog.fresh_enough(source):
        for row in rows:
            if row["status"] == "有效":
                row["status"] = "来源待复核"
    return rows, capped
