"""从获准的业务表学习元数据。扫描仅读结构，字段与关联经审核后才可用于聚合。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.gateway.applications import database_access, query_budget
from app.gateway.applications.connectors import independent
from app.gateway.applications.contracts import EXTERNAL_DATABASES, business_schema
from app.gateway.applications.targets import check_target
from app.gateway.data_sources import database
from app.gateway.data_sources.system_dictionary import LABELS as PERSONNEL_FIELD_LABELS
from sinopharm.config.credentials_key import get_credentials_cipher

# 系统库包含登录和密钥等内部表，只开放已有的业务对象。外部连接使用管理员列出的表和视图。
SYSTEM_TABLES = {"organization_units", "personnel_records", "payroll_records"}
REVIEW_VALIDITY = timedelta(hours=72)


async def credential(row):
    return await run_in_threadpool(lambda: get_credentials_cipher().decrypt_text(row["secret"])) if row["secret"] else None


@asynccontextmanager
async def connection(row):
    cfg = row["config"]
    name = cfg["connection"]
    profile = None
    source = None
    if name not in EXTERNAL_DATABASES and name != "system-hr":
        _, profile = await database.load_external_source(name)
        check_target(row["app_id"], dict(host=profile.host, port=profile.port, tls=profile.tls))
        source = query_budget.source_key({"config": {"host": profile.host, "port": profile.port}})
    async with query_budget.budget.admit(row, "sql.read", source=source) as lease:
        if name == "system-hr":
            await database.check_database_sources(["system-hr"])
            async with database.require_session_factory()() as db, db.begin():
                conn = await db.connection()
                lease.connected()
                yield conn, None
        elif profile is not None:
            async with database.external_read_connection(profile) as conn:
                lease.connected()
                yield conn, profile.db_schema
        else:
            context = await database_access.authorize(row["app_id"], cfg)
            async with independent(cfg, row["name"], await credential(row), trusted_context=context) as handle:
                lease.connected()
                yield handle


def _key_metadata(inspector, name, schema):
    """只有覆盖全表的单列约束或唯一索引，才能证明一次关联最多命中一行。"""
    single = {}
    composite = []

    def add(columns, source):
        if not columns or not all(isinstance(key, str) and key for key in columns):
            return
        if len(columns) == 1:
            single.setdefault(columns[0], source)
        elif list(columns) not in composite:
            composite.append(list(columns))

    add(inspector.get_pk_constraint(name, schema=schema).get("constrained_columns"), "主键")
    try:
        constraints = inspector.get_unique_constraints(name, schema=schema)
    except NotImplementedError:
        constraints = []
    for item in constraints:
        add(item.get("column_names"), "唯一约束")
    try:
        indexes = inspector.get_indexes(name, schema=schema)
    except NotImplementedError:
        indexes = []
    for item in indexes:
        options = item.get("dialect_options") or {}
        # 带 WHERE 的局部索引、表达式索引、前缀索引均不能据此推断物理列唯一。
        if not item.get("unique") or item.get("expressions") or item.get("where") is not None:
            continue
        if any(value is not None and key.endswith(("_where", "_length", "_filter_definition")) for key, value in options.items()):
            continue
        add(item.get("column_names"), "唯一索引")
    return single, composite


def _scan(conn, names, schema, previous, system):
    inspector = sa.inspect(conn)
    tables = {}
    links = set()
    for name in sorted(names):
        # 名称用 SQLAlchemy 标识符处理，禁止将字段名或表名拼入 SQL 文本。
        columns = inspector.get_columns(name, schema=schema)
        unique, composite = _key_metadata(inspector, name, schema)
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
                retained = (
                    "label",
                    "aliases",
                    "enabled",
                    "definition",
                    "unit",
                    "owner",
                    "sensitive",
                    "minimum",
                    "breakdown",
                    "calculation",
                    "time_key",
                    "grain",
                    "example",
                    "glossary_ref",
                    "glossary_rules",
                )
                f.update({key: prev[key] for key in retained if key in prev})
            fields[key] = f
        suggested = next((k for k in ("company_unit_id", "company_code", "company_id", "org_code") if k in fields), "")
        if system and name == "organization_units":
            suggested = "id"
        scope = old.get("company_key", suggested)
        if scope not in fields:
            scope = ""
        tables[name] = dict(fields=fields, keys=unique, composite_keys=composite, enabled=old.get("enabled", False), label=old.get("label", name), company_key=scope, mode=old.get("mode", "code" if "code" in scope else "id"))
        for fk in inspector.get_foreign_keys(name, schema=schema):
            target = fk["referred_table"]
            if target in names and fk.get("referred_schema") in (None, schema) and len(fk["constrained_columns"]) == 1:
                links.add((name, fk["constrained_columns"][0], target, fk["referred_columns"][0]))
        for prop in ("dept_key", "dept_map"):
            if prop in old:
                tables[name][prop] = old[prop]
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
        if a == b or tables[a]["fields"][x]["numeric"] != tables[b]["fields"][y]["numeric"]:
            continue
        edge = (a, x, b, y)
        if previous_kind.get(edge) == "foreign" and edge not in observed:
            continue
        origin = "foreign" if edge in observed else ("suggested" if edge in links else "manual")
        rel.append(dict(left=a, column=x, right=b, target=y, origin=origin, enabled=prior.get(edge, False)))
    route_names = {_edges(e): e["route"] for e in previous.get("relations", []) if e.get("route")}
    for edge in rel:
        if _edges(edge) in route_names:
            edge["route"] = route_names[_edges(edge)]
    # 增量扫描保留人工指标与历史口径。依赖失效的版本只存在草稿中，重新审核时逐项拦截。
    retained = {key: previous[key] for key in ("metrics", "derived_dimensions", "editions", "saved_at") if key in previous}
    return dict(tables=tables, relations=rel, scanned_at=datetime.now(UTC).isoformat(), **retained)


def restore_workspace(previous, current):
    """增量扫描保留仍然存在且类型未改变的字段审核记录。"""
    saved = (previous or {}).get("workspace")
    if not saved:
        return
    tables = current["tables"]
    decisions = {}
    for name, marks in saved.get("decisions", {}).items():
        before = previous["tables"].get(name, {}).get("fields", {})
        after = tables.get(name, {}).get("fields", {})
        kept = {k: v for k, v in marks.items() if k in before and k in after and before[k]["type"] == after[k]["type"]}
        if kept:
            decisions[name] = kept
    table = saved["table"] if saved["table"] in tables else next(iter(tables), "")
    current["workspace"] = dict(table=table, decisions=decisions)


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
    try:
        checked = datetime.fromisoformat(row["published"]["scanned_at"])
        return timedelta() <= datetime.now(UTC) - checked <= REVIEW_VALIDITY
    except (TypeError, ValueError, KeyError):
        return False


def verify_published(published, fresh):
    """用本次扫描的真实列、唯一性和外键复核已发布配置，不信任待审的字段开关。"""
    tables = {}
    for name, live in published["tables"].items():
        if name not in fresh["tables"]:
            continue
        fields = fresh["tables"][name]["fields"]
        tables[name] = {**live, "fields": fields, "composite_keys": fresh["tables"][name].get("composite_keys", [])}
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
    from .lineage import assess

    effect = assess(published, fresh)
    return effect is not None and not effect[0]


def scope_path(tables, relations, start, route=""):
    """沿已确认的多对一关系递归找公司键，遇环、断链或多义路径均拒绝。"""
    path = []
    visited = set()
    # 完整路径使用逐段名称。历史单段名称仍允许沿默认边继续，避免改变旧指标。
    segments = route.split("→") if "→" in route else []
    if segments and (any(not s.strip() for s in segments) or len(segments) >= len(tables)):
        raise ValueError("组织路径有空段或超过允许的表数")
    segments = [s.strip() for s in segments]
    name = start
    while name not in visited:
        visited.add(name)
        table = tables.get(name)
        if not table or not table["enabled"]:
            raise ValueError("关联链中存在未启用的表")
        if segments and len(path) == len(segments):
            if not table.get("company_key"):
                raise ValueError("命名路径终点必须配置公司键")
            return name, path
        if not segments and table["company_key"] and (not route or path):
            return name, path
        edges = [r for r in relations if r["left"] == name and r["enabled"]]
        if segments:
            if not path and any(e.get("route") == route for e in edges):
                raise ValueError("旧路径名与多段路径冲突，请先重命名")
            edges = [e for e in edges if e.get("route") == segments[len(path)]]
        elif route and not path:
            edges = [e for e in edges if e.get("route") == route]
        elif len(edges) > 1:
            edges = [e for e in edges if not e.get("route")]
        if len(edges) != 1:
            raise ValueError("请指定公司字段，或确认唯一一条通往公司字段的关联路径")
        path.append(edges[0])
        name = edges[0]["right"]
    raise ValueError("公司权限路径存在循环")


def review(draft, body, *, publishing=True):
    from copy import deepcopy

    from .contracts import GlossaryRef, GlossaryRules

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
        dept = change.get("dept_key", "")
        mapping = change.get("dept_map", {})
        if not isinstance(dept, str) or dept and (dept not in table["fields"] or not key or key == dept or mode != "code"):
            raise ValueError("部门路径需要本表独立的公司编码和部门编码。")
        if not isinstance(mapping, dict) or len(mapping) > 20000 or mapping and not dept or any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 128 or not k or len(k) > 200 for k, v in mapping.items()):
            raise ValueError("请核对部门编码映射。")
        if dept:
            table.update(dept_key=dept, dept_map=mapping)
        else:
            table.pop("dept_key", None)
            table.pop("dept_map", None)
        if (key and key not in table["fields"]) or mode not in ("id", "code"):
            raise ValueError("公司过滤规则不完整")
        table.update(company_key=key, mode=mode, label=str(change.get("label", "")).strip()[:100], enabled=change.get("enabled") is True)
        if publishing and table["enabled"] and not table["label"]:
            raise ValueError(f"请在字段字典中填写表 {name} 的业务名称")
        for col, field in table["fields"].items():
            item = change["fields"][col]
            if not isinstance(item, dict):
                raise ValueError("字段配置错误")
            for attr, model in (("glossary_ref", GlossaryRef), ("glossary_rules", GlossaryRules)):
                if attr in item:
                    if item[attr] is None:
                        field.pop(attr, None)
                    else:
                        field[attr] = model.model_validate(item[attr]).model_dump()
            field.update(label=str(item.get("label", "")).strip()[:100], aliases=str(item.get("aliases", "")).strip()[:300], enabled=item.get("enabled") is True)
            for attr, limit in (("definition", 500), ("unit", 50), ("owner", 80), ("grain", 100), ("example", 200), ("time_key", 255)):
                field[attr] = str(item.get(attr, "")).strip()[:limit]
            field["sensitive"] = item.get("sensitive") is True
            minimum = item.get("minimum", 1)
            if type(minimum) is not int or not 1 <= minimum <= 10000:
                raise ValueError("最小样本数应为 1 至 10000 的整数")
            field["minimum"] = max(2 if field["sensitive"] else 1, minimum)
            if item.get("breakdown") is True and field["enabled"] and field["minimum"] == 1:
                field["breakdown"] = True
            else:
                field.pop("breakdown", None)
            calc = item.get("calculation", "自动")
            if calc not in ("自动", "记录数", "非空数", "去重数", "合计", "平均值", "分布", "最大值", "最小值") or field["time_key"] and field["time_key"] not in table["fields"]:
                raise ValueError("请核对指标口径和时间字段")
            field["calculation"] = calc
            if publishing and table["enabled"] and field["enabled"] and not field["label"]:
                raise ValueError(f"请在字段字典补充 {name}.{col} 的业务含义")
    if body.workspace is not None:
        if body.workspace.table not in tables:
            raise ValueError("当前审核的表已变化，请重新打开草稿")
        for name, marks in body.workspace.decisions.items():
            if name not in tables or not marks.keys() <= tables[name]["fields"].keys():
                raise ValueError("审核记录中有未知字段，请重新打开草稿")
            if any(value == "ignored" and tables[name]["fields"][key]["enabled"] for key, value in marks.items()):
                raise ValueError("已忽略的字段不能同时启用，请恢复后再勾选")
        data["workspace"] = body.workspace.model_dump()
    rel = []
    seen = set()
    for item in body.relations:
        a, x, b, y = _edges(item)
        if not all(isinstance(k, str) for k in (a, x, b, y)) or x not in tables.get(a, {}).get("fields", {}) or not tables.get(b, {}).get("fields", {}).get(y, {}).get("unique"):
            raise ValueError("关联必须指向已识别的单列唯一键")
        if a == b:
            raise ValueError("请关联不同的业务表，不能指向同一张表")
        if tables[a]["fields"][x]["numeric"] != tables[b]["fields"][y]["numeric"]:
            raise ValueError("关联字段与目标唯一键类型不匹配，请核对数值和文本类型")
        if (a, x, b, y) in seen:
            raise ValueError("该关联已存在")
        seen.add((a, x, b, y))
        origin = next((r.get("origin", "manual") for r in draft["relations"] if _edges(r) == (a, x, b, y)), "manual")
        rel.append(dict(left=a, column=x, right=b, target=y, origin=origin, enabled=item.get("enabled") is True))
        route = item.get("route", "")
        if not isinstance(route, str) or "→" in route or len(route) > 64 or (route and any(e["left"] == a and e.get("route") == route for e in rel[:-1])):
            raise ValueError("同表路径名须唯一且不能含路径分隔符 →。")
        if route:
            rel[-1]["route"] = route
    data["relations"] = rel
    if publishing:
        enabled = [name for name, t in tables.items() if t["enabled"]]
        if not enabled:
            raise ValueError("请在字段字典启用业务表并勾选字段，采纳建议仅更新含义")
        if not any(f["enabled"] for name in enabled for f in tables[name]["fields"].values()):
            raise ValueError("请在字段字典勾选至少一个业务字段，保存草稿不会自动启用字段")
        for name in enabled:
            try:
                scope_path(tables, rel, name)
            except ValueError as exc:
                raise ValueError(f"表 {name} 的公司过滤路径无效。{exc}") from None
    data.pop("editions", None)
    data.pop("saved_at", None)
    if publishing:
        data.pop("changes", None)
    return data
