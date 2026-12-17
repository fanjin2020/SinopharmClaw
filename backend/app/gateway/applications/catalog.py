"""从获准的业务表学习元数据。扫描仅读结构，字段与关联经审核后才可用于聚合。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import database_access
from app.gateway.applications.connectors import independent
from app.gateway.applications.contracts import EXTERNAL_DATABASES, business_schema
from app.gateway.applications.targets import check_target
from app.gateway.data_sources import database
from app.gateway.data_sources.query import PERSONNEL_FIELD_LABELS
from deerflow.config.credentials_key import get_credentials_cipher

# 系统库包含登录和密钥等内部表，只开放已有的业务对象。外部连接使用管理员列出的表和视图。
SYSTEM_TABLES = {"organization_units", "personnel_records", "payroll_records"}


async def credential(row):
    return await run_in_threadpool(lambda: get_credentials_cipher().decrypt_text(row["secret"])) if row["secret"] else None


@asynccontextmanager
async def connection(row):
    cfg = row["config"]
    if cfg["connection"] == "system-hr":
        await database.check_database_sources(["system-hr"])
        async with database.require_session_factory()() as db, db.begin():
            yield await db.connection(), None
        return
    if cfg["connection"] in EXTERNAL_DATABASES:
        context = await database_access.authorize(row["app_id"], cfg)
        async with independent(cfg, row["name"], await credential(row), trusted_context=context) as handle:
            yield handle
        return
    _, profile = await database.load_external_source(cfg["connection"])
    check_target(row["app_id"], dict(host=profile.host, port=profile.port, tls=profile.tls))
    async with database.external_read_connection(profile) as conn:
        yield conn, profile.db_schema


def _scan(conn, names, schema, previous, system):
    inspector = sa.inspect(conn)
    tables = {}
    links = set()
    for name in sorted(names):
        # 名称用 SQLAlchemy 标识符处理，禁止将字段名或表名拼入 SQL 文本。
        columns = inspector.get_columns(name, schema=schema)
        keys = inspector.get_pk_constraint(name, schema=schema).get("constrained_columns") or []
        unique = {keys[0]} if len(keys) == 1 else set()
        for item in inspector.get_unique_constraints(name, schema=schema):
            cols = item.get("column_names", [])
            if len(cols) == 1:
                unique.add(cols[0])
        if not columns:
            raise ValueError("未读取到业务字段，请检查表名和只读权限")
        old = previous.get("tables", {}).get(name, {})
        fields = {}
        for c in columns:
            key = c["name"]
            dtype = str(c["type"])
            prev = old.get("fields", {}).get(key, {})
            label = PERSONNEL_FIELD_LABELS.get(key, key) if system and name == "personnel_records" else key
            f = dict(type=dtype, numeric=isinstance(c["type"], (sa.Integer, sa.Numeric, sa.Float)), unique=key in unique, label=(c.get("comment") or label)[:100], aliases="", enabled=False)
            if prev.get("type") == dtype:
                f.update({k: prev[k] for k in ("label", "aliases", "enabled", "definition", "unit", "owner", "sensitive", "minimum", "calculation", "time_key", "grain", "example") if k in prev})
            fields[key] = f
        suggested = next((k for k in ("company_unit_id", "company_code", "company_id", "org_code") if k in fields), "")
        if system and name == "organization_units":
            suggested = "id"
        scope = old.get("company_key", suggested)
        if scope not in fields:
            scope = ""
        tables[name] = dict(fields=fields, enabled=old.get("enabled", False), label=old.get("label", name), company_key=scope, mode=old.get("mode", "code" if "code" in scope else "id"))
        for fk in inspector.get_foreign_keys(name, schema=schema):
            target = fk["referred_table"]
            if target in names and fk.get("referred_schema") in (None, schema) and len(fk["constrained_columns"]) == 1:
                links.add((name, fk["constrained_columns"][0], target, fk["referred_columns"][0]))
    observed = set(links)
    previous_kind = {_edges(r): r.get("origin", "manual") for r in previous.get("relations", [])}
    prior = {_edges(r): r["enabled"] for r in previous.get("relations", [])}
    # 仅生成候选，同名列或者来源库的外键本身不构成上线许可。
    if system and {"personnel_records", "organization_units"} <= names:
        links.add(("personnel_records", "company_unit_id", "organization_units", "id"))
    for a, t in tables.items():
        for b, d in tables.items():
            if a == b:
                continue
            for key in t["fields"].keys() & d["fields"].keys():
                if key != "id" and d["fields"][key]["unique"] and not t["fields"][key]["unique"]:
                    links.add((a, key, b, key))
    rel = []
    for a, x, b, y in sorted(links | prior.keys()):
        if x not in tables.get(a, {}).get("fields", {}) or not tables.get(b, {}).get("fields", {}).get(y, {}).get("unique"):
            continue
        edge = (a, x, b, y)
        if previous_kind.get(edge) == "foreign" and edge not in observed:
            continue
        origin = "foreign" if edge in observed else ("suggested" if edge in links else "manual")
        rel.append(dict(left=a, column=x, right=b, target=y, origin=origin, enabled=prior.get(edge, False)))
    # 增量扫描保留人工指标与历史口径。依赖失效的版本只存在草稿中，重新审核时逐项拦截。
    retained = {key: previous[key] for key in ("metrics", "editions", "saved_at") if key in previous}
    return dict(tables=tables, relations=rel, scanned_at=datetime.now(UTC).isoformat(), **retained)


def _edges(r):
    return tuple(r.get(k) for k in ("left", "column", "right", "target"))


async def discover(row):
    if row["kind"] != "database":
        raise ValueError("只支持学习数据库表结构")
    cfg = row["config"]
    system = cfg["connection"] == "system-hr"
    names = set(cfg.get("tables") or [])
    if system:
        names = names or SYSTEM_TABLES
        if not names <= SYSTEM_TABLES:
            raise ValueError("系统连接仅允许指定的业务表")
    elif cfg["connection"] in EXTERNAL_DATABASES:
        if not names:
            raise ValueError("请先浏览数据库并选择业务表")
        if not business_schema(cfg.get("db_schema", "public")):
            raise ValueError("请选择业务模式，系统模式不开放学习")
    else:
        _, profile = await database.load_external_source(cfg["connection"])
        permitted = {profile.organization_view, profile.personnel_view}
        names = names or permitted
        if not names <= permitted:
            raise ValueError("已登记的人力连接仅允许学习指定视图")
    async with connection(row) as (conn, schema):
        return await conn.run_sync(_scan, names, schema, row["draft"] or {}, system)


def fresh_enough(row):
    """外库发布字典须定期复核，超过三次日检周期不得继续沿用。"""
    if row["kind"] not in ("database", "api") or row["config"].get("connection") == "system-hr" or not row["published"]:
        return True
    from datetime import timedelta

    try:
        checked = datetime.fromisoformat(row["published"]["scanned_at"])
        return timedelta() <= datetime.now(UTC) - checked <= timedelta(hours=72)
    except (TypeError, ValueError, KeyError):
        return False


def verify_published(published, fresh):
    """用本次扫描的真实列、唯一性和外键复核已发布配置，不信任待审的字段开关。"""
    tables = {}
    for name, live in published["tables"].items():
        if name not in fresh["tables"]:
            continue
        fields = fresh["tables"][name]["fields"]
        tables[name] = {**live, "fields": fields}
    observed = {_edges(r) for r in fresh["relations"] if r.get("origin") == "foreign"}
    relations = []
    for edge in published["relations"]:
        a, x, b, y = _edges(edge)
        if x not in tables.get(a, {}).get("fields", {}) or not tables.get(b, {}).get("fields", {}).get(y, {}).get("unique"):
            continue
        if edge.get("origin") == "foreign" and _edges(edge) not in observed:
            continue
        relations.append(edge)
    return dict(tables=tables, relations=relations)


def differences(previous, current):
    """仅比较物理字段，不把管理员编辑中的标签或指标解释当成源库结构变化。"""

    def columns(data):
        return {(table, col): (v["type"], v["unique"]) for table, t in data["tables"].items() for col, v in t["fields"].items()}

    if not previous:
        return {}
    old, new = columns(previous), columns(current)
    changed = {key for key in old.keys() & new.keys() if old[key] != new[key]}
    groups = dict(added=new.keys() - old.keys(), removed=old.keys() - new.keys(), changed=changed)
    return {k: [".".join(key) for key in sorted(values)] for k, values in groups.items() if values}


def compatible(published, fresh):
    current = {_edges(r) for r in fresh.get("relations", []) if r.get("enabled")}
    if any(r.get("enabled") and _edges(r) not in current for r in published.get("relations", [])):
        return False
    for name, t in published["tables"].items():
        candidate = fresh["tables"].get(name, {})
        if t.get("enabled") and any(candidate.get(k) != t.get(k) for k in ("company_key", "mode")):
            return False
        fields = fresh["tables"].get(name, {}).get("fields", {})
        for key, old in t["fields"].items():
            if key not in fields or any(fields[key][k] != old[k] for k in ("type", "unique")):
                return False
    return True


def scope_path(tables, relations, start):
    """沿已确认的多对一关系递归找公司键，遇环、断链或多义路径均拒绝。"""
    path = []
    visited = set()
    name = start
    while name not in visited:
        visited.add(name)
        table = tables[name]
        if not table["enabled"]:
            raise ValueError("关联链中存在未启用的表")
        if table["company_key"]:
            return name, path
        edges = [r for r in relations if r["left"] == name and r["enabled"]]
        if len(edges) != 1:
            raise ValueError("请指定公司字段，或确认唯一一条通往公司字段的关联路径")
        path.append(edges[0])
        name = edges[0]["right"]
    raise ValueError("公司权限路径存在循环")


def review(draft, body, *, publishing=True):
    from copy import deepcopy

    data = deepcopy(draft)
    tables = data["tables"]
    if set(tables) != set(body.tables):
        raise ValueError("表结构已变化，请重新学习")
    for name, table in tables.items():
        change = body.tables[name]
        if not isinstance(change, dict) or not isinstance(change.get("fields"), dict) or set(change["fields"]) != set(table["fields"]):
            raise ValueError("字段清单不匹配")
        key = change.get("company_key", "")
        mode = change.get("mode")
        table.pop("role_ids", None)
        if (key and key not in table["fields"]) or mode not in ("id", "code"):
            raise ValueError("公司过滤规则不完整")
        table.update(company_key=key, mode=mode, label=str(change.get("label", "")).strip()[:100], enabled=change.get("enabled") is True)
        if table["enabled"] and not table["label"]:
            raise ValueError("每张发布表必须确认名称")
        for col, field in table["fields"].items():
            item = change["fields"][col]
            if not isinstance(item, dict):
                raise ValueError("字段配置错误")
            field.update(label=str(item.get("label", "")).strip()[:100], aliases=str(item.get("aliases", "")).strip()[:300], enabled=item.get("enabled") is True)
            for attr, limit in (("definition", 500), ("unit", 50), ("owner", 80), ("grain", 100), ("example", 200), ("time_key", 255)):
                field[attr] = str(item.get(attr, "")).strip()[:limit]
            field["sensitive"] = item.get("sensitive") is True
            minimum = item.get("minimum", 1)
            if type(minimum) is not int or not 1 <= minimum <= 10000:
                raise ValueError("最小样本数应为 1 至 10000 的整数")
            field["minimum"] = max(2 if field["sensitive"] else 1, minimum)
            calc = item.get("calculation", "自动")
            if calc not in ("自动", "记录数", "非空数", "去重数", "合计", "平均值", "分布", "最大值", "最小值") or field["time_key"] and field["time_key"] not in table["fields"]:
                raise ValueError("请核对指标口径和时间字段")
            field["calculation"] = calc
            if field["enabled"] and not field["label"]:
                raise ValueError("请确认启用字段的业务含义")
    rel = []
    seen = set()
    for item in body.relations:
        a, x, b, y = _edges(item)
        if not all(isinstance(k, str) for k in (a, x, b, y)) or x not in tables.get(a, {}).get("fields", {}) or not tables.get(b, {}).get("fields", {}).get(y, {}).get("unique"):
            raise ValueError("关联必须指向已识别的单列唯一键")
        if (a, x, b, y) in seen:
            raise ValueError("该关联已存在")
        seen.add((a, x, b, y))
        origin = next((r.get("origin", "manual") for r in draft["relations"] if _edges(r) == (a, x, b, y)), "manual")
        rel.append(dict(left=a, column=x, right=b, target=y, origin=origin, enabled=item.get("enabled") is True))
    data["relations"] = rel
    active = False
    for name, t in tables.items():
        if t["enabled"] and publishing:
            scope_path(tables, rel, name)
            active |= any(f["enabled"] for f in t["fields"].values())
    if not active and publishing:
        raise ValueError("请至少发布一个字段")
    data.pop("editions", None)
    data.pop("saved_at", None)
    if publishing:
        data.pop("changes", None)
    return data
