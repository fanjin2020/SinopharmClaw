"""读取应用内的元数据血缘。物理节点与授权影响分别建模。"""

from typing import Literal

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel

from app.gateway.applications import catalog, federation, lineage, planner, service
from app.gateway.organization.result_scope import digest
from app.gateway.skill_studio import assets as studio
from sinopharm.persistence.applications import app_agents, applications
from sinopharm.persistence.governance import fields as column_grants
from sinopharm.persistence.intelligence import enterprise_glossary, joint_rules
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.role_scope import role_apps, role_resources
from sinopharm.persistence.studio import assets, bindings, reviews, versions

LIMIT = 200
PAGE = 40
MAX_OFFSET = 5000

NodeKind = Literal["field", "metric", "formula", "joint", "asset", "skill", "agent", "role", "glossary"]
EdgeKind = Literal["field_input", "formula_input", "joint_input", "metric_asset", "joint_asset", "asset_field", "source_asset", "asset_step", "agent_binding", "role_impact", "glossary_reference", "definition_revision"]
Certainty = Literal["exact", "possible"]
Stage = Literal["published", "historical", "draft", "current"]

LABELS = dict(field="物理列", metric="基础指标", formula="复合指标", joint="联合指标", asset="资产版本", skill="业务技能", agent="智能体", role="业务角色", glossary="企业术语")


class Destination(BaseModel):
    section: Literal["fields", "metrics", "joint", "roles", "assets", "skills"]
    app: str
    source: str | None = None
    metric: str | None = None
    anchor: str | None = None


class Node(BaseModel):
    id: str
    resource_id: str
    version: str
    kind: NodeKind
    label: str
    stage: Stage = "current"
    destination: Destination | None = None


class Edge(BaseModel):
    id: str
    version: str
    source: str
    target: str
    kind: EdgeKind
    certainty: Certainty
    status: str
    purposes: list[str]


class DependencyGraph:
    def __init__(self):
        self.nodes: dict[str, Node] = {}
        self.edges: dict[str, Edge] = {}

    def add(self, kind: NodeKind, identity: list[str], version: str, label: str, destination: Destination | None = None, *, stage: Stage = "current") -> Node:
        resource_id = digest(["metric" if kind == "formula" else kind, identity])
        item = Node(id=digest([resource_id, version]), resource_id=resource_id, version=version, kind=kind, label=label, destination=destination, stage=stage)
        self.nodes[item.id] = item
        return item

    def connect(self, source: Node, target: Node, kind: EdgeKind, certainty: Certainty = "exact", status="有效", purposes=(), evidence=None):
        edge_id = digest([source.resource_id, target.resource_id, kind])
        version = digest([edge_id, source.version, target.version, certainty, status, purposes, evidence])
        self.edges[version] = Edge(id=edge_id, version=version, source=source.id, target=target.id, kind=kind, certainty=certainty, status=status, purposes=list(purposes))


class Field(BaseModel):
    table: str
    column: str


class Row(BaseModel):
    kind: str
    label: str
    parent: str
    certainty: str
    status: str


class Result(BaseModel):
    fields: list[Field]
    rows: list[Row]
    nodes: list[Node]
    edges: list[Edge]
    next_offset: int | None
    truncated: bool
    revision: int
    snapshot: str | None
    published: bool
    warnings: list[str]


def metric_columns(pub, metric):
    anchor, route = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
    top = pub["tables"][anchor]
    fields = {(anchor, top[key]) for key in ("company_key", "dept_key") if top.get(key)}
    fields.update((metric.table, key) for key in (metric.field, metric.time_key, *(rule.field for rule in metric.filters)) if key)
    for edge in route:
        fields.update(((edge["left"], edge["column"]), (edge["right"], edge["target"])))
    return fields


async def read(aid, sid, table, column, offset, revision, snapshot=None):
    async with service.database.require_session_factory()() as db:
        source = await service.source_row(db, aid, sid)
        if revision is not None and revision != source["revision"]:
            raise HTTPException(409, "来源已变更，请从第一页重新查询")
        pub = source["published"] or {}
        fields = [dict(table=name, column=key) for name, obj in sorted(pub.get("tables", {}).items()) if obj.get("enabled") for key in sorted(obj["fields"])]
        if (table or column) and dict(table=table, column=column) not in fields:
            raise HTTPException(404, "当前发布版本没有该字段")
        nodes, edges, warnings, stamp = [], [], [], None
        count = len(fields)
        capped = False
        if table and column:
            graph, root, capped, warnings = await downstream(db, source, pub, (table, column))
            count = len(graph.edges)
            # 下游绑定与授权独立于来源修订号，分页同时核对图谱快照。
            stamp = digest([list(graph.edges), [item.model_dump() for item in graph.nodes.values()], capped, warnings])
            if snapshot is not None and snapshot != stamp:
                raise HTTPException(409, "血缘关系已变更，请从第一页重新查询")
            edges = list(graph.edges.values())[offset : offset + PAGE]
            page_ids = dict.fromkeys([root.id, *(key for edge in edges for key in (edge.source, edge.target))])
            nodes = [graph.nodes[key] for key in page_ids]
        return dict(
            fields=fields[offset : offset + PAGE] if not table else [],
            rows=[
                dict(kind=LABELS[graph.nodes[edge.target].kind], label=graph.nodes[edge.target].label, parent=graph.nodes[edge.source].label, certainty="确定" if edge.certainty == "exact" else "来源级可能", status=edge.status)
                for edge in edges
            ],
            nodes=[item.model_dump() for item in nodes],
            edges=[edge.model_dump() for edge in edges],
            next_offset=offset + PAGE if offset + PAGE < count and offset + PAGE <= MAX_OFFSET else None,
            truncated=capped or count > MAX_OFFSET + PAGE,
            revision=source["revision"],
            snapshot=stamp,
            published=bool(pub),
            warnings=warnings,
        )


async def downstream(db, source, pub, key):
    aid, sid = source["app_id"], source["id"]
    graph = DependencyGraph()
    capped = False
    warnings = []
    table, column = key
    field = pub["tables"][table]["fields"][column]
    source_version = federation.signature(pub)
    root = graph.add("field", [aid, sid, table, column], digest([source_version, field]), ".".join(key), Destination(section="fields", app=aid, source=sid), stage="published")
    healthy = bool(source["enabled"] and catalog.fresh_enough(source))

    async def bounded(query):
        nonlocal capped
        data = (await db.execute(query.limit(LIMIT + 1))).mappings().all()
        capped |= len(data) > LIMIT
        return data[:LIMIT]

    # 已发布配置仍可能包含历史脏数据。循环或无效配置不参与确定性传播。
    try:
        metrics = lineage.Graph(pub.get("metrics", []))
    except (TypeError, ValueError, KeyError):
        metrics = lineage.Graph([])
        warnings.append("发布指标配置失效或存在循环，相关关系无法确认。")
    exact = {}
    raw_metrics = {item.name: item.model_dump(mode="json") for item in metrics.items.values()}
    for name, metric in sorted(metrics.items.items()):
        if metric.formula:
            continue
        try:
            matches = key in metric_columns(pub, metric)
        except (ValueError, KeyError):
            if "部分指标的关联路径不可用。" not in warnings:
                warnings.append("部分指标的关联路径不可用。")
            continue
        if matches:
            exact[name] = graph.add("metric", [aid, sid, name], digest([source_version, raw_metrics[name]]), name, Destination(section="metrics", app=aid, source=sid, metric=name), stage="published")
            graph.connect(root, exact[name], "field_input", status="有效" if healthy else "来源待复核")
    # 指标图已过循环检查。先求可达集合，再添加所有可达公式输入，保留汇合分支。
    remaining = {name for name in metrics.program if any(leaf in exact for leaf in metrics.leaves(name))}
    for name in sorted(remaining):
        exact[name] = graph.add("formula", [aid, sid, name], digest([source_version, raw_metrics[name]]), name, Destination(section="metrics", app=aid, source=sid, metric=name), stage="published")
    for name in sorted(remaining):
        for ref in metrics.dependencies[name]:
            if ref in exact:
                graph.connect(exact[ref], exact[name], "formula_input", status="有效" if healthy else "来源待复核")

    joints = {}
    query = sa.select(joint_rules.c.id, joint_rules.c.published, joint_rules.c.draft, joint_rules.c.revision).where(joint_rules.c.app_id == aid, joint_rules.c.published.is_not(None)).order_by(joint_rules.c.id)
    for rule in await bounded(query):
        live = rule["published"]
        if not live:
            continue
        matched = {part["metric"] for part in live["rule"]["parts"] if part["app_id"] == aid and part["source_id"] == sid and part["metric"] in exact}
        if matched:
            destination = Destination(section="joint", app=aid, source=sid, anchor="lineage-joint-" + rule["id"])
            item = graph.add("joint", [aid, rule["id"]], digest(live), live["rule"]["name"], destination, stage="published")
            current = live.get("snapshots", {}).get(sid) == source_version and healthy
            joints[rule["id"]] = (item, live, current)
            for name in sorted(matched):
                graph.connect(exact[name], item, "joint_input", status="本来源口径匹配，其他输入待核" if current else "待复核")
            if rule["draft"] != live["rule"]:
                draft = graph.add("joint", [aid, rule["id"]], "草稿 " + str(rule["revision"]), rule["draft"]["name"], destination, stage="draft")
                graph.connect(item, draft, "definition_revision", status="草稿待发布")

    linked = {}
    query = sa.select(assets.c.asset_id, assets.c.version, assets.c.mapping, assets.c.definition, assets.c.enabled).where(assets.c.app_id == aid).order_by(assets.c.asset_id, assets.c.version.desc())
    for item in await bounded(query):
        ref = item["mapping"]
        if ref.get("source_id") == sid:
            name = ref.get("metric", "")
            parent, kind, certainty = root, "source_asset", "possible"
            if name in exact:
                parent, kind, certainty = exact[name], "metric_asset", "exact"
            elif name in metrics.items and asset_field_matches(metrics, pub, key, ref):
                kind, certainty = "asset_field", "exact"
            try:
                matches = studio.matches_source(ref, source)
            except (TypeError, ValueError, KeyError):
                matches = False
            if not matches:
                # 历史快照失配时，同名在线指标不能证明资产继续使用此列。
                parent, kind, certainty = root, "source_asset", "possible"
            valid = healthy and matches
        elif ref.get("joint_id") in joints:
            parent, live, current = joints[ref["joint_id"]]
            kind, certainty = "joint_asset", "exact"
            matches = ref.get("signature") == studio.joint_mapping({"id": ref["joint_id"], "published": live})["signature"]
            if not matches:
                parent, kind, certainty = root, "source_asset", "possible"
            valid = current and matches
        else:
            continue
        label = item["definition"]["name"] + " · V" + str(item["version"])
        version = str(item["version"])
        destination = Destination(section="assets", app=aid, source=sid, anchor=f"lineage-asset-{item['asset_id']}-{version}")
        asset = graph.add("asset", [aid, item["asset_id"]], version, label, destination, stage="published")
        linked[item["asset_id"], item["version"]] = (asset, certainty, valid and item["enabled"])
        graph.connect(parent, asset, kind, certainty, "已停用" if not item["enabled"] else "已启用" if valid else "待复核")

    if linked:
        query = (
            sa.select(
                bindings.c.agent_id,
                bindings.c.enabled,
                bindings.c.revoked,
                bindings.c.id,
                bindings.c.epoch,
                reviews.c.id.label("review"),
                versions.c.body,
                versions.c.draft_id,
                versions.c.revision,
                app_agents.c.agent_id.label("assigned"),
                applications.c.enabled.label("app_enabled"),
            )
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
            destination = Destination(section="skills", app=aid, source=sid, anchor="lineage-review-" + item["review"])
            skill = graph.add("skill", [aid, item["draft_id"]], str(item["revision"]), item["body"]["title"], destination, stage="published")
            for asset, certainty, valid in refs:
                graph.connect(asset, skill, "asset_step", certainty, "有效" if valid else "待复核")
            if item["assigned"]:
                agent = graph.add("agent", [aid, item["agent_id"]], "current", item["agent_id"])
                certainty = "exact" if any(ref[1] == "exact" for ref in refs) else "possible"
                status = "已撤销" if item["revoked"] else "已停用" if not item["enabled"] or not item["app_enabled"] else "待复核" if not all(ref[2] for ref in refs) else "绑定启用"
                # 绑定代次属于边，避免把绑定版本当成智能体的版本。
                graph.connect(skill, agent, "agent_binding", certainty, status, evidence=[item["id"], item["epoch"]])

    query = (
        sa.select(business_roles.c.id, business_roles.c.name, column_grants.c.permissions)
        .select_from(role_resources)
        .join(role_apps, role_apps.c.role_id == role_resources.c.role_id)
        .join(business_roles, business_roles.c.id == role_apps.c.role_id)
        .outerjoin(column_grants, sa.and_(column_grants.c.role_id == role_resources.c.role_id, column_grants.c.source_id == sid, column_grants.c.table_key == table))
        .where(role_apps.c.app_id == aid, role_resources.c.source_id == sid, role_resources.c.table_key == table)
        .order_by(business_roles.c.id)
    )
    for entry in await bounded(query):
        purposes = sorted((entry["permissions"] or {}).get(column, []))
        if purposes:
            destination = Destination(section="roles", app=aid, source=sid, anchor="lineage-role-" + entry["id"])
            role = graph.add("role", [aid, entry["id"]], digest([entry["name"]]), entry["name"], destination)
            graph.connect(root, role, "role_impact", status="字段用途授权" if healthy else "来源待复核", purposes=purposes)

    refs = [(root, field.get("glossary_ref")), *((item, raw_metrics[name].get("glossary_ref")) for name, item in exact.items())]
    await glossary_edges(db, graph, aid, refs)
    metric_revisions(graph, source, pub, exact)
    return graph, root, capped, warnings


def metric_revisions(graph, source, published, exact):
    """旧指标快照用于查阅差异，其字段关系不按现行字典推断。"""
    draft = source["draft"] or {}
    live = {item["name"]: item for item in published.get("metrics", [])}
    next_draft = {item["name"]: item for item in draft.get("metrics", [])}
    editions = draft.get("editions", [])
    if editions and editions[0]["metrics"] == published.get("metrics", []):
        editions = editions[1:]
    for old in reversed(editions):
        for item in old["metrics"]:
            name = item["name"]
            current = exact.get(name)
            if current:
                kind = "formula" if item.get("formula") else "metric"
                history = graph.add(kind, [source["app_id"], source["id"], name], str(old["version"]), name, stage="historical")
                graph.connect(history, current, "definition_revision", status="历史口径，已发布字段关系需另行复核")
    for name, current in exact.items():
        item = next_draft.get(name)
        if item and item != live[name]:
            kind = "formula" if item.get("formula") else "metric"
            changed = graph.add(kind, [source["app_id"], source["id"], name], "草稿 " + str(source["revision"]), name, current.destination, stage="draft")
            graph.connect(current, changed, "definition_revision", status="草稿待发布")


def asset_field_matches(metrics, pub, key, ref):
    for leaf in metrics.leaves(ref["metric"]):
        metric = metrics.items[leaf]
        if key == (metric.table, ref.get("person_key")):
            return True
        try:
            _, path = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
        except (ValueError, KeyError):
            continue
        for group in ref.get("groups", ()):
            try:
                dim = planner.dimension(pub, [metric.table, *(edge["right"] for edge in path)], group)
            except (ValueError, KeyError):
                continue
            if dim and key == (dim[0], dim[1]):
                return True
    return False


async def glossary_edges(db, graph, aid, refs):
    keys = {ref["term_id"] for _, ref in refs if ref}
    if not keys:
        return
    terms = enterprise_glossary.c
    query = sa.select(terms.id, terms.published, terms.history).where(terms.id.in_(keys))
    entries = {row["id"]: row for row in (await db.execute(query)).mappings()}
    for item, ref in refs:
        if not ref:
            continue
        entry = entries.get(ref["term_id"])
        live = entry["published"] if entry else None
        version = ref["version"]
        history = entry["history"] if entry else []
        match = live if live and live["version"] == version else next((old for old in history if old["version"] == version), None)
        label = match["term"]["name"] if match else "术语版本待核"
        term = graph.add("glossary", [aid, ref["term_id"]], str(version), label, stage="published" if live and live["version"] == version else "historical")
        graph.connect(term, item, "glossary_reference", status="有效" if live and live["version"] == version else "待复核")
