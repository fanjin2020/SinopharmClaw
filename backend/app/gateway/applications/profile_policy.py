"""外库画像的扫描预算、同口径比较与限期快照。任何候选都不得自动改写字典。"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from math import isfinite

import sqlalchemy as sa

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.evolution import profiles

VERSION = "profile-v3"
SIZE = 50_000


@dataclass(frozen=True)
class Budget:
    mode: str
    target: int | None


def budget(estimate, columns):
    # 行数只能帮助控制成本，未知或宽表默认使用有限窗口。
    if estimate is not None and 0 < estimate <= 200_000 and columns * estimate <= 400_000:
        return Budget("full", None)
    return Budget("bounded", SIZE)


async def estimate_rows(conn, engine, schema, table):
    sql = {
        "postgresql": "SELECT c.reltuples FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:s AND c.relname=:t AND c.relkind='r'",
        "mysql": "SELECT TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA=:s AND TABLE_NAME=:t AND TABLE_TYPE='BASE TABLE'",
        "oracle": "SELECT NUM_ROWS FROM ALL_TABLES WHERE OWNER=:s AND TABLE_NAME=:t",
    }.get(engine)
    if not sql:
        return None
    value = await conn.scalar(sa.text(sql), {"s": schema, "t": table})
    return int(value) if value is not None and isfinite(value) and value > 0 else None


# 先按字段字典和字段名拦截个人标识，再在库内用模式复核值。
SENSITIVE_FIELD = re.compile(
    r"身份证|证件号码|银行卡|联系电话|手机号|手机号码|电子邮件|邮箱|"
    r"(?:^|_)(?:email|e_mail|phone|telephone|mobile|idcard|id_card|identity_number|bank_card|card_number)(?:_|$)",
    re.IGNORECASE,
)
PII_PATTERNS = (
    r"^([0-9]{17}[0-9Xx]|[0-9]{6}[0-9]{2}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])[0-9]{3})$",
    r"^(\+86[ -]?)?1[3-9][0-9]{9}$",
    r"^[^[:space:]@]+@[^[:space:]@.]+(\.[^[:space:]@.]+)+$",
    r"^([0-9][ -]?){12,18}[0-9]$",
)


def restricted_field(key, field):
    return bool(field.get("sensitive") or SENSITIVE_FIELD.search(key) or SENSITIVE_FIELD.search(field.get("label") or ""))


def _observations(col, numeric, engine, *, median=False, parent=None):
    # 不在评估结果中带出样本值。文本长度限制避免在外库处理过长字段。
    raw = sa.cast(col, sa.String(128))

    def hits(condition):
        return sa.func.count(sa.case((condition, 1)))

    def like(pattern):
        if engine in ("oracle", "dameng", "mysql"):
            return sa.func.regexp_like(raw, pattern)
        return raw.regexp_match(pattern)

    args = [
        sa.func.count(col),
        sa.func.count(sa.distinct(col)),
        hits(like(r"^(201[5-9]|202[0-9]|203[0-5])(0[1-9]|1[0-2])$")),
        hits(sa.or_(*(like(pattern) for pattern in PII_PATTERNS))),
        hits(col < 0) if numeric else sa.literal(0),
        sa.func.percentile_disc(0.5).within_group(col) > 500000 if numeric and median else sa.literal(0),
        sa.func.avg(sa.func.length(raw)),
        hits(like(r"^[12][0-9]{3}-[01][0-9]-[0-3][0-9]")),
    ]
    if parent is not None:
        args.append(hits(col.in_(sa.select(parent))))
    return args


def batched_query(table, fields, engine, limit, parent=None):
    """每批字段共用一个行窗口和一条聚合语句。"""
    window = table
    if limit is not None:
        block = sa.select(*(table.c[key] for key in fields))
        if engine in ("oracle", "dameng"):
            block = block.where(sa.literal_column("ROWNUM") <= limit)
        else:
            block = block.limit(limit)
        window = block.subquery()
    args = [sa.func.count()]
    for key, numeric in fields.items():
        args.extend(_observations(window.c[key], numeric, engine, median=engine == "postgresql" and limit is None, parent=parent))
    return sa.select(*args).select_from(window)


def bounded_query(table, key, numeric, engine, limit, parent=None):
    return batched_query(table, {key: numeric}, engine, limit, parent)


async def configure_timeout(conn, engine):
    """设置独立会话的数据库或驱动预算，保留请求整体时限。"""
    if engine in ("postgresql", "vastbase"):
        await conn.execute(sa.text("SET LOCAL statement_timeout = '8500ms'"))
    elif engine == "mysql":
        await conn.execute(sa.text("SET SESSION max_execution_time = 8500"))
    elif engine == "oracle":
        raw = await conn.get_raw_connection()
        driver = raw.driver_connection
        if not hasattr(driver, "call_timeout"):
            raise ValueError("当前 Oracle 驱动不支持执行时限，画像未运行。")
        driver.call_timeout = 8500
    # 达梦由只读连接的 connection_timeout 限制执行。服务器版本需验收底层取消行为。


def signature(info, numeric):
    if info.get("restricted", True):
        return {}
    features = [info.get("null_rate"), info.get("distinct_rate"), int(numeric), info.get("length_norm"), info.get("negative_rate") if numeric else None, info.get("month_rate"), info.get("date_rate"), 0]
    return dict(features=features, valid=[x is not None for x in features], version=VERSION)


def candidate(left, right, before, after, old, new):
    if not before or not after or before.get("version") != VERSION or after.get("version") != VERSION:
        return None
    if any(left.get(k) != right.get(k) for k in ("type", "numeric", "unit")) or any(f.get("sensitive") or f.get("unique") or f.get("key") for f in (left, right)):
        return None
    pairs = [(x, y) for x, y in zip(before["features"], after["features"], strict=True) if x is not None and y is not None]
    if len(pairs) < 5:
        return None
    # 该值只用于排列人工复核顺序，不是改名概率，也不迁移旧权限。
    sim = 1 - sum(abs(a - b) for a, b in pairs) / len(pairs)
    return dict(previous=old, current=new, profile_similarity=round(sim, 4), name_similarity=round(SequenceMatcher(None, old.casefold(), new.casefold()).ratio(), 4), requires_review=True)


def generation_for(source):
    config = source["config"]
    return digest([config.get(k) for k in ("connection", "host", "port", "database", "db_schema", "username")])


def schema_stamp(fields):
    return digest(sorted((k, f["type"]) for k, f in fields.items()))


def scope(source, table):
    return sa.and_(profiles.c.app_id == source["app_id"], profiles.c.source_id == source["id"], profiles.c.generation == generation_for(source), profiles.c.table_name == table)


async def model_hints(db, source, table_name, table, keys):
    """只转译当前版本全表画像中的粗粒度提示，不返回比例、明细或样本数。"""
    fields = table["fields"]
    protected = set(table.get("keys") or {}) | {table.get("company_key"), table.get("dept_key")}
    protected.update(k for part in table.get("composite_keys", []) for k in part)
    allowed = [k for k in keys if k not in protected and not fields[k].get("unique") and not restricted_field(k, fields[k])]
    if not allowed:
        return {}
    c = profiles.c
    ranked = (
        sa.select(c.column_name, c.summary, c.method, c.sample_size, sa.func.row_number().over(partition_by=c.column_name, order_by=(c.created_at.desc(), c.id.desc())).label("position"))
        .where(scope(source, table_name), c.column_name.in_(allowed), c.schema_stamp == schema_stamp(fields), c.algorithm == VERSION, c.expires_at > datetime.now(UTC))
        .subquery()
    )
    hints = {}
    for key, summary, method, size in await db.execute(sa.select(ranked.c.column_name, ranked.c.summary, ranked.c.method, ranked.c.sample_size).where(ranked.c.position == 1)):
        if method != "full" or size is None or size < 100 or summary.get("restricted") or summary.get("source_revision") != source["revision"]:
            continue
        features = summary.get("signature", {}).get("features", [])
        if len(features) != 8:
            continue
        null_rate, distinct_rate, _, _, _, month_rate, date_rate, _ = features
        labels = []
        if null_rate is not None and null_rate >= 0.2:
            labels.append("空值较多，请确认缺失口径")
        if distinct_rate is not None and distinct_rate <= 0.1:
            labels.append("重复值较多，请核对是否属于分类")
        if month_rate is not None and month_rate >= 0.98:
            labels.append("多数值符合年月格式")
        if date_rate is not None and date_rate >= 0.98:
            labels.append("多数值符合日期格式")
        if labels:
            hints[key] = labels
    return dict(sorted(hints.items()))


async def snapshots(db, source, body, fields, result, method, target):
    now = datetime.now(UTC)
    generation = generation_for(source)
    where = scope(source, body.table)
    await db.execute(profiles.delete().where(profiles.c.expires_at <= now))
    prev = (await db.execute(sa.select(profiles).where(where, profiles.c.algorithm == VERSION).order_by(profiles.c.created_at.desc()).limit(1500))).mappings().all()
    # 只对最近一个结构版本的缺失列提供参考，禁止跨连接、跨表复用。
    table = source["draft"]["tables"][body.table]
    stamp = schema_stamp(fields)
    previous = next((r["schema_stamp"] for r in prev if r["schema_stamp"] != stamp), None)
    history = {}
    for r in prev:
        if r["schema_stamp"] == previous:
            history.setdefault(r["column_name"], r)
    items = []
    for key, info in result.items():
        f = fields[key]
        safe = dict(
            type=f["type"], numeric=bool(f.get("numeric")), unit=f.get("unit", ""), unique=bool(f.get("unique")), key=key in (table.get("company_key"), table.get("dept_key")) or any(key in part for part in table.get("composite_keys", []))
        )
        desc = {"restricted": True}
        if not info["restricted"]:
            sig = signature(info, safe["numeric"])
            desc = dict(field=safe, signature=sig, target=target, source_revision=source.get("revision"))
            # 需要旧结构确实没有当前字段。仅有部分列画像时不能推断新增。
            changes = source["draft"].get("changes", [])
            if key not in history and isinstance(changes, dict) and f"{body.table}.{key}" in changes.get("added", []):
                candidates = []
                for old, r in history.items():
                    prior = r["summary"]
                    if old in fields or f"{body.table}.{old}" not in changes.get("removed", []) or r["method"] != method or prior.get("target") != target or not prior.get("signature"):
                        continue
                    if pick := candidate(prior["field"], safe, prior["signature"], sig, old, key):
                        candidates.append(pick)
                if candidates:
                    info["review_candidates"] = sorted(candidates, key=lambda x: (-x["profile_similarity"], -x["name_similarity"], x["previous"]))[:3]
                    desc["review_candidates"] = info["review_candidates"]
        items.append(
            dict(
                app_id=source["app_id"],
                source_id=source["id"],
                generation=generation,
                table_name=body.table,
                column_name=key,
                schema_stamp=stamp,
                algorithm=VERSION,
                method=method,
                sample_size=info.get("sample_size"),
                summary=desc,
                expires_at=now + timedelta(days=30),
            )
        )
    if items:
        await db.execute(profiles.insert(), items)
