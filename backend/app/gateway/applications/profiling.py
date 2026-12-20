"""仅在获准的外库执行有限预算的只读聚合。不给模型传值，不输出小群体的计数。"""

import asyncio
from typing import Literal

import sqlalchemy as sa
from pydantic import Field

from . import catalog, profile_policy
from .contracts import Name, Strict
from .service import conflict, database, source_row


class Profile(Strict):
    table: Name
    columns: list[Name] = Field(min_length=1, max_length=24)
    revision: int
    consent: Literal[True]
    parent_table: Name | None = None
    parent_key: Name | None = None


def describe(total, present, ndv, valid_month=0, risky=0, negative=0, large=False):
    if total < 20 or present < 20 or total - present in range(1, 5):
        return dict(unique_candidate=False, month=False, restricted=True, note="样本不足或有小组，未披露画像")
    return dict(
        unique_candidate=present == total == ndv,
        month=valid_month / present >= 0.98,
        restricted=bool(risky),
        low_cardinality=ndv <= 30,
        null_rate=round((total - present) / total, 2),
        distinct_rate=round(ndv / present, 2),
        review_sign=0.01 <= negative / present <= 0.1,
        review_scale=bool(large),
    )


def query(table, key, numeric, parent=None):
    col = table.c[key]
    raw = sa.cast(col, sa.Text)

    def hits(condition):
        return sa.func.count(sa.case((condition, 1)))

    month = raw.regexp_match(r"^(201[5-9]|202[0-9]|203[0-5])(0[1-9]|1[0-2])$")
    personal = raw.regexp_match(r"^([0-9]{17}[0-9Xx]|1[0-9]{10}|[0-9]{13,19})$")
    args = [sa.func.count(), sa.func.count(col), sa.func.count(sa.distinct(col)), hits(month), hits(personal)]
    if numeric:
        args.extend([hits(col < 0), sa.func.percentile_disc(0.5).within_group(col) > 500000])
    else:
        args.extend([sa.literal(0), sa.false()])
    args.extend([sa.func.avg(sa.func.length(raw)), hits(raw.regexp_match(r"^[12][0-9]{3}-[01][0-9]-[0-3][0-9]"))])
    if parent is not None:
        args.append(hits(col.in_(sa.select(parent))))
    return sa.select(*args).select_from(table)


async def run(aid, sid, body, *, record=True):
    from .profile_benchmark import statement as profile_statement

    async with database.require_session_factory()() as db:
        source = await source_row(db, aid, sid)
    if source["revision"] != body.revision:
        conflict()
    draft = source["draft"] or {}
    table = draft.get("tables", {}).get(body.table, {})
    fields = table.get("fields", {})
    engine = source["config"].get("connection")
    if engine == "postgres":
        engine = "postgresql"
    if source["kind"] != "database" or engine not in catalog.EXTERNAL_DATABASES or not source["enabled"]:
        raise ValueError("仅支持已启用、已获准且具备统计能力的外部数据库。")
    if not set(body.columns) <= fields.keys() or len(set(body.columns)) != len(body.columns):
        raise ValueError("请使用当前已选表的实际字段。")
    parent = None
    if body.parent_table or body.parent_key:
        target = draft["tables"].get(body.parent_table, {})
        if body.parent_table == body.table or len(body.columns) != 1 or not target.get("fields", {}).get(body.parent_key, {}).get("unique"):
            raise ValueError("包含率仅限一列与同来源另一张表的物理唯一键。")
    result = {}
    # 数据库超时独立于 HTTP 请求，避免用户关页后仍持续扫描大表。
    try:
        async with asyncio.timeout(10), catalog.connection(source) as (conn, schema):
            if engine in ("postgresql", "vastbase"):
                await conn.execute(sa.text("SET LOCAL statement_timeout = '8500ms'"))
            estimate = await profile_policy.estimate_rows(conn, engine, schema, body.table)
            policy = profile_policy.budget(estimate, len(body.columns))
            t = sa.table(body.table, *(sa.column(k) for k in body.columns), schema=schema)
            if body.parent_table:
                parent = sa.table(body.parent_table, sa.column(body.parent_key), schema=schema).c[body.parent_key]
            for key in body.columns:
                field = fields[key]
                limited = policy.mode == "bounded"
                numeric = bool(field.get("numeric"))
                if field.get("sensitive"):
                    result[key] = {"restricted": True, "note": "敏感字段不作画像。"}
                    continue
                statement = profile_statement(t, key, numeric, engine, policy, parent)
                values = (await conn.execute(statement)).one()
                info = describe(*values[:7])
                if info["restricted"]:
                    result[key] = {"restricted": True, "note": "限制披露，请复核字段用途及敏感级别。"}
                    continue
                total, present = values[:2]
                info.update(
                    sample_size=total,
                    method=policy.mode,
                    month_rate=round(values[3] / present, 2),
                    negative_rate=round(values[5] / present, 2),
                    date_rate=round(values[8] / present, 2),
                    length_norm=min(1.0, round(float(values[7] or 0) / 128, 3)),
                )
                if engine != "postgresql" or limited:
                    info.pop("review_scale", None)
                if limited:
                    info.update(unique_candidate=False, note="仅统计有限窗口，结果可能受行顺序影响，不推断唯一性。")
                elif parent is not None:
                    info["relation_candidate"] = values[9] / present >= 0.98
                result[key] = info
    except (TimeoutError, sa.exc.DBAPIError, sa.exc.CompileError, NotImplementedError):
        if not result:
            raise ValueError("统计未完成，保留结构。请检查版本、统计权限和时间预算，或减少列数。") from None
    async with database.require_session_factory()() as db, db.begin():
        current = await source_row(db, aid, sid)
        if current["revision"] != body.revision or not current["enabled"]:
            conflict()
        if record:
            await profile_policy.snapshots(db, current, body, fields, result, policy.mode, policy.target)
    return dict(fields=result, incomplete=len(result) < len(body.columns), method=policy.mode, target=policy.target, estimate=estimate if any(not x["restricted"] for x in result.values()) else None, engine=engine)
