"""外库画像的扫描预算、同口径比较与限期快照。任何候选都不得自动改写字典。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from math import isfinite

import sqlalchemy as sa

from app.gateway.organization.result_scope import digest
from deerflow.persistence.evolution import profiles

VERSION = "profile-v2"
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


def bounded_query(table, key, numeric, engine, limit, parent=None):
    """通用只读聚合。限行窗口有顺序偏差，不推断唯一性和全表代表性。"""
    raw = table.c[key]
    if limit is not None:
        block = sa.select(raw)
        if engine in ("oracle", "dameng"):
            block = block.where(sa.literal_column("ROWNUM") <= limit)
        else:
            block = block.limit(limit)
        raw = block.subquery().c[key]

    def hits(condition):
        return sa.func.count(sa.case((condition, 1)))

    # 只在来源库内做模式匹配，不加载或记录样本值。
    text = sa.cast(raw, sa.String(128))

    def like(pattern):
        if engine in ("oracle", "dameng", "mysql"):
            return sa.func.regexp_like(text, pattern)
        return text.regexp_match(pattern)

    args = [
        sa.func.count(),
        sa.func.count(raw),
        sa.func.count(sa.distinct(raw)),
        hits(like(r"^(201[5-9]|202[0-9]|203[0-5])(0[1-9]|1[0-2])$")),
        hits(like(r"^([0-9]{17}[0-9Xx]|1[0-9]{10}|[0-9]{13,19})$")),
        hits(raw < 0) if numeric else sa.literal(0),
        sa.literal(0),
        sa.func.avg(sa.func.length(text)),
        hits(like(r"^[12][0-9]{3}-[01][0-9]-[0-3][0-9]")),
    ]
    if parent is not None:
        args.append(hits(raw.in_(sa.select(parent))))
    return sa.select(*args)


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


async def snapshots(db, source, body, fields, result, method, target):
    now = datetime.now(UTC)
    cfg = source["config"]
    generation = digest([cfg.get(k) for k in ("connection", "host", "port", "database", "db_schema", "username")])
    where = sa.and_(profiles.c.app_id == source["app_id"], profiles.c.source_id == source["id"], profiles.c.generation == generation, profiles.c.table_name == body.table)
    await db.execute(profiles.delete().where(profiles.c.expires_at <= now))
    prev = (await db.execute(sa.select(profiles).where(where, profiles.c.algorithm == VERSION).order_by(profiles.c.created_at.desc()).limit(1500))).mappings().all()
    # 只对最近一个结构版本的缺失列提供参考，禁止跨连接、跨表复用。
    table = source["draft"]["tables"][body.table]
    stamp = digest(sorted((k, f["type"]) for k, f in fields.items()))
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
            desc = dict(field=safe, signature=sig, target=target)
            # 需要旧结构确实没有当前字段。仅有部分列画像时不能推断新增。
            changes = source["draft"].get("changes", [])
            if key not in history and isinstance(changes, dict) and f"{body.table}.{key}" in changes.get("added", []):
                candidates = []
                for old, r in history.items():
                    prior = r["summary"]
                    if old in fields or f"{body.table}.{old}" not in changes.get("removed", []) or r["method"] != method or not prior.get("signature"):
                        continue
                    if pick := candidate(prior["field"], safe, prior["signature"], sig, old, key):
                        candidates.append(pick)
                if candidates:
                    info["review_candidates"] = sorted(candidates, key=lambda x: (-x["profile_similarity"], -x["name_similarity"], x["previous"]))[:3]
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
