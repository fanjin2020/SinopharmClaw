"""从管理目录预览变更影响。只读配置，禁止打开业务库或展示员工数据。"""

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.governance import fields
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.organization.role_scope import role_resources
from sinopharm.persistence.studio import assets, bindings, reviews, versions


def path_signature(data, name):
    from . import catalog

    if not data or not data["tables"].get(name, {}).get("enabled"):
        return None
    anchor, edges = catalog.scope_path(data["tables"], data["relations"], name)
    root = data["tables"][anchor]
    return anchor, root.get("mode"), root.get("company_key"), root.get("dept_key"), root.get("dept_map"), [catalog._edges(e) for e in edges], [r for r in data["relations"] if r.get("enabled") and r.get("route")]


def retained(old, new, name, permissions):
    """预检和写入共享同一套授权保留规则，避免页面低报影响。"""
    if not new["tables"].get(name, {}).get("enabled") or path_signature(old, name) != path_signature(new, name):
        return {}
    from .lineage import field_contract

    prior = (old or {}).get("tables", {}).get(name, {}).get("fields", {})
    fields = new["tables"][name]["fields"]
    return {k: v for k, v in permissions.items() if k in fields and fields[k]["enabled"] and field_contract(fields[k]) == field_contract(prior.get(k))}


def changes(old, new, permissions):
    def exposed(data):
        return {name + "." + key: field for name, table in data["tables"].items() if table["enabled"] for key, field in table["fields"].items() if field["enabled"]}

    a, b = exposed(old), exposed(new)
    differences = {
        "新增": sorted(b.keys() - a.keys()),
        "移除": sorted(a.keys() - b.keys()),
        "变更": sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
        "过滤路径": sorted(k for k in old["tables"].keys() | new["tables"].keys() if path_signature(old, k) != path_signature(new, k)),
    }
    before = {m["name"]: m for m in old.get("metrics", [])}
    after = {m["name"]: m for m in new.get("metrics", [])}
    differences["指标"] = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    lost = sum(len(p) - len(retained(old, new, t, p)) for _, t, p in permissions)
    return dict(withdrawn=lost, changes={k: dict(count=len(v), names=v[:10]) for k, v in differences.items() if v})


async def overview(db, row, checked=None):
    sid = row["id"]
    app = row["app_id"]
    resources = sorted((k, t) for k, t in await db.execute(sa.select(role_resources.c.role_id, role_resources.c.table_key).where(role_resources.c.source_id == sid)))
    roles = {k for k, _ in resources}
    permissions = list((await db.execute(sa.select(fields.c.role_id, fields.c.table_key, fields.c.permissions).where(fields.c.source_id == sid).order_by(fields.c.role_id, fields.c.table_key))).all())
    joint = {key for key, pub in await db.execute(sa.select(joint_rules.c.id, joint_rules.c.published).where(joint_rules.c.published.is_not(None))) if sid in pub.get("snapshots", {})}
    affected = {}
    for key, version, meta, spec in await db.execute(sa.select(assets.c.asset_id, assets.c.version, assets.c.mapping, assets.c.definition).where(assets.c.enabled.is_(True))):
        if meta.get("source_id") == sid or meta.get("joint_id") in joint:
            affected[(key, version)] = spec["name"]
    links = []
    if affected:
        query = sa.select(bindings.c.id, bindings.c.epoch, versions.c.body).join(reviews, reviews.c.id == bindings.c.review_id).join(versions, versions.c.id == reviews.c.version_id).where(bindings.c.enabled.is_(True))
        for key, epoch, body in await db.execute(query):
            if any((s["asset_id"], s["version"]) in affected for s in body["steps"]):
                links.append((key, epoch, body["title"]))
    stamp = digest([app, sid, row["revision"], resources, [list(c) for c in permissions], sorted(joint), sorted(affected), sorted(links)])
    delta = changes(row["published"], checked, permissions) if checked and row["published"] else {}
    return dict(**delta, stamp=stamp, roles=len(roles), grants=sum(len(v) for _, _, v in permissions), joint=len(joint), assets=len(affected), bindings=len(links), names=sorted({v for _, _, v in links})[:8])


async def confirm(db, row, stamp):
    # 旧客户端仍按来源版本校验，新客户端同时检查预览后有没有授权或绑定变化。
    if stamp and (await overview(db, row))["stamp"] != stamp:
        raise HTTPException(409, "关联的角色、指标或技能已变化，请重新预览影响后提交。")
