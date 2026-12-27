"""从审核字典提取物理依赖。授权、统计与检索分别比较，不用标签代替物理身份。"""

from copy import deepcopy

import sqlalchemy as sa

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.evolution import concepts, edges

from .metrics import Graph, terms

METRIC_ANNOTATIONS = {"aliases", "glossary_ref", "glossary_rules"}


def field_contract(field):
    # 术语引用用来辅助复核，变更引用或其审核注释不更改字段授权用途。
    return {k: v for k, v in (field or {}).items() if k not in ("label", "aliases", "example", "glossary_ref", "glossary_rules")}


def dependency_graph(pub):
    links = set()
    for table, t in pub.get("tables", {}).items():
        if not t.get("enabled"):
            continue
        for key in ("company_key", "dept_key"):
            if t.get(key):
                links.add((table + "." + t[key], "scope:" + table, "scope"))
        for key, field in t["fields"].items():
            if field.get("enabled"):
                links.add((table + "." + key, "field:" + table + "." + key, "field"))
                if field.get("time_key"):
                    links.add((table + "." + field["time_key"], "field:" + table + "." + key, "time"))
    for edge in pub.get("relations", []):
        if edge.get("enabled"):
            k = "scope:" + edge["left"]
            links.add((edge["left"] + "." + edge["column"], k, "join"))
            links.add((edge["right"] + "." + edge["target"], k, "join"))
            links.add(("scope:" + edge["right"], k, "path"))
    for rule in pub.get("derived_dimensions", []):
        links.add((rule["table"] + "." + rule["field"], "dimension:" + rule["name"], "dimension"))
    graph = Graph(pub.get("metrics", []))
    for name, m in graph.items.items():
        dest = "metric:" + name
        if m.formula:
            for kind, key in graph.program[name]:
                if kind == "ref":
                    links.add(("metric:" + key, dest, "formula"))
        else:
            links.add(("scope:" + m.table, dest, "filter"))
            for k in [m.field, m.time_key, *(q.field for q in m.filters)]:
                if k:
                    links.add((m.table + "." + k, dest, "metric"))
    return sorted(links)


def projection(pub):
    out = {k: v for k, v in (pub or {}).items() if k not in ("scanned_at", "changes", "workspace", "saved_at", "editions", "suspended_metrics")}
    out["tables"] = {}
    for name, table in (pub or {}).get("tables", {}).items():
        if table.get("enabled"):
            obj = {k: v for k, v in table.items() if k not in ("label", "fields", "keys", "composite_keys")}
            obj["fields"] = {key: field_contract(field) for key, field in table["fields"].items() if field.get("enabled") or key in (table.get("company_key"), table.get("dept_key")) or field.get("unique")}
            out["tables"][name] = obj
    out["relations"] = [e for e in out.get("relations", []) if e["enabled"]]
    out["metrics"] = [{k: v for k, v in m.items() if k not in METRIC_ANNOTATIONS} for m in out.get("metrics", [])]
    if not out.get("derived_dimensions"):
        out.pop("derived_dimensions", None)
    return out


def core(pub):
    keys = set()
    for name, table in pub["tables"].items():
        if not table.get("enabled"):
            continue
        for key in ("company_key", "dept_key"):
            if table.get(key):
                keys.add((name, table[key]))
        for group in table.get("composite_keys", []):
            keys.update((name, k) for k in group)
        for key, item in table["fields"].items():
            if item.get("unique"):
                keys.add((name, key))
    for link in pub.get("relations", []):
        if link.get("enabled"):
            keys.update([(link["left"], link["column"]), (link["right"], link["target"])])
    return keys


def assess(pub, fresh):
    """整源暂停仅用于关键路径或缺失依赖。其余变更产生禁用字段和受影响指标的闭包。"""
    from .catalog import _edges

    observed = {_edges(e) for e in fresh.get("relations", []) if e.get("enabled")}
    if any(_edges(e) not in observed for e in pub.get("relations", []) if e.get("enabled")):
        return None
    essential = core(pub)
    bad = set()
    for name, t in pub["tables"].items():
        if not t.get("enabled"):
            continue
        item = fresh["tables"].get(name)
        if not item or any(t.get(k) != item.get(k) for k in ("company_key", "dept_key", "mode")):
            return None
        if t.get("composite_keys") and t["composite_keys"] != item.get("composite_keys"):
            return None
        for k, old in t["fields"].items():
            other = item["fields"].get(k)
            if other and all(old.get(i) == other.get(i) for i in ("type", "unique")):
                continue
            if (name, k) in essential:
                return None
            if old.get("enabled"):
                bad.add((name, k))
    missing = {name + "." + k for name, k in bad}
    links = dependency_graph(pub)
    for _ in range(len(pub.get("metrics", [])) + 2):
        delta = {to for src, to, _ in links if src in missing} - missing
        if not delta:
            break
        missing.update(delta)
    return bad, sorted(v[7:] for v in missing if v.startswith("metric:"))


def suspend(pub, impact):
    checked = deepcopy(pub)
    bad, metrics = impact
    for name, k in bad:
        checked["tables"][name]["fields"][k]["enabled"] = False
    checked["metrics"] = [m for m in checked.get("metrics", []) if m["name"] not in metrics]
    if "derived_dimensions" in checked:
        checked["derived_dimensions"] = [rule for rule in checked["derived_dimensions"] if (rule["table"], rule["field"]) not in bad]
    return checked


def signature_for(pub, metric, person="", groups=(), *, include_scope=False, graph=None):
    """稳定签名覆盖本资产用到的公式、字段、分组和过滤路径，不带其他指标。"""
    from .catalog import scope_path
    from .planner import dimension

    if graph is None:
        graph = Graph(pub["metrics"])
    required = {metric}
    todo = [metric]
    while todo:
        for kind, other in graph.program.get(todo.pop(), []):
            if kind == "ref" and other not in required:
                required.add(other)
                todo.append(other)
    fields = {}
    rules = []
    for item in sorted(required):
        m = graph.items[item]
        if m.formula:
            continue
        anchor, path = scope_path(pub["tables"], pub["relations"], m.table, getattr(m, "route", ""))
        group_tables = [m.table, *(e["right"] for e in path)]
        table = pub["tables"][anchor]
        rules.append([anchor, path, table.get("company_key"), table.get("mode"), table.get("dept_map"), table.get("dept_key")])
        if include_scope:
            # 组织键和连接键即使不开放展示，也参与过滤。老资产的签名格式保持不变。
            scope = {(anchor, table[key]) for key in ("company_key", "dept_key") if table.get(key)}
            for edge in path:
                scope.update(((edge["left"], edge["column"]), (edge["right"], edge["target"])))
            rules.append([[t, k, field_contract(pub["tables"][t]["fields"][k])] for t, k in sorted(scope)])
        used = {(m.table, k) for k in [m.field, m.time_key, person, *(q.field for q in m.filters)] if k}
        for group in groups:
            dim = dimension(pub, group_tables, group)
            if dim:
                used.add((dim[0], dim[1]))
                rules.append((*dim[:3], dim[3].model_dump(mode="json")) if len(dim) == 4 else dim)
        for t, k in sorted(used):
            field = pub["tables"][t]["fields"][k]
            if not field.get("enabled"):
                raise ValueError("依赖列已暂停")
            fields[t + "." + k] = field_contract(field)
    contracts = [graph.items[key].model_dump(exclude=METRIC_ANNOTATIONS) for key in sorted(required)]
    return digest([pub.get("origin_version"), rules, fields, contracts])


async def sync(db, app, sid, pub):
    """发布与依赖快照写入同一事务。只从已审指标投影，不生成已审核的问法。"""
    await db.execute(edges.delete().where(edges.c.source_id == sid))
    previous = {r["target"]: r for r in (await db.execute(sa.select(concepts).where(concepts.c.source_id == sid).order_by(concepts.c.revision))).mappings()}
    current = {}
    if pub:
        stamp = digest(projection(pub))
        records = [dict(app_id=app, source_id=sid, stamp=stamp, upstream=a, downstream=b, kind=c) for a, b, c in dependency_graph(pub)]
        if records:
            await db.execute(edges.insert(), records)
        for name, m in Graph(pub.get("metrics", [])).items.items():
            current[name] = dict(terms=terms(m), definition=m.definition, unit=m.unit, contract=signature_for(pub, name))
    for name in set(previous) | set(current):
        prior = previous.get(name)
        entry = current.get(name)
        if prior and prior["status"] == "active":
            if entry == prior["definition"]:
                continue
            await db.execute(concepts.update().where(concepts.c.id == prior["id"]).values(status="stale"))
        if entry:
            await db.execute(concepts.insert().values(app_id=app, source_id=sid, target=name, revision=prior["revision"] + 1 if prior else 1, stamp=digest(entry), definition=entry, status="active"))


async def history(aid, sid):
    from .service import database, source_row

    async with database.require_session_factory()() as db:
        await source_row(db, aid, sid)
        query = sa.select(concepts).where(concepts.c.app_id == aid, concepts.c.source_id == sid).order_by(concepts.c.created_at.desc(), concepts.c.revision.desc()).limit(300)
        rows = (await db.execute(query)).mappings()
        return [
            dict(target=row["target"], revision=row["revision"], terms=row["definition"]["terms"], unit=row["definition"]["unit"], definition=row["definition"]["definition"], stamp=row["stamp"][:16], active=row["status"] == "active")
            for row in rows
        ]
