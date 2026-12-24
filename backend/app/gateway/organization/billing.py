"""按北京时间归集月度费用。以运行台账为总数，以调用明细核对，未知费用不记零。"""

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.organization.writes import insert_unique
from sinopharm.persistence.governance import calls, prices, results, statements
from sinopharm.persistence.organization.administration import usage

TZ = ZoneInfo("Asia/Shanghai")
MONTH = r"^20[0-9]{2}-(0[1-9]|1[0-2])$"


class Tariff(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=256)
    month: str = Field(pattern=MONTH)
    input_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    output_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    cache_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)


def cost(rate, inputs, outputs, cache):
    if not rate or min(inputs, outputs, cache) < 0 or cache > inputs:
        return None
    return ((inputs - cache) * rate["input_rate"] + cache * rate["cache_rate"] + outputs * rate["output_rate"]) / Decimal(1000000)


def interval(month):
    y, m = map(int, month.split("-"))
    return datetime(y, m, 1, tzinfo=TZ).astimezone(UTC), datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=TZ).astimezone(UTC)


async def statement(db, month):
    closed = await db.scalar(sa.select(statements.c.summary).where(statements.c.month == month))
    if closed:
        return dict(closed, closed=True)
    start, end = interval(month)
    rates = {}
    for p in (await db.execute(sa.select(prices).where(prices.c.month <= month).order_by(prices.c.month))).mappings():
        rates[p["model"]] = p
    u = usage.c
    c = calls.c
    query = sa.select(usage, results.c.app_id, results.c.agent).outerjoin(results, results.c.run_id == u.run_id).where(u.created_at >= start, u.created_at < end).order_by(u.created_at, u.run_id)
    amounts = (
        sa.select(c.run_id, c.model, sa.func.sum(c.input_tokens), sa.func.sum(c.output_tokens), sa.func.sum(c.cache_tokens), sa.func.count())
        .join(usage, u.run_id == c.run_id)
        .where(u.created_at >= start, u.created_at < end)
        .group_by(c.run_id, c.model)
    )
    buckets = {}
    total = Decimal(0)
    pending = records = tokens = unassigned = 0
    rows = await db.stream(query)
    async for batch in rows.mappings().partitions(400):
        details = {}
        # 明细聚合限制在当前页，避免一个账期内所有运行的调用明细常驻内存。
        for rid, model, i, o, h, n in await db.execute(amounts.where(c.run_id.in_([r["run_id"] for r in batch]))):
            details.setdefault(rid, []).append((model, i, o, h, n))
        for r in batch:
            records += 1
            tokens += r["total_tokens"]
            info = details.get(r["run_id"], [])
            issues = []
            if not r["company_id"] or not r["user_id"]:
                unassigned += 1
                issues.append("归属待核实")
            if r["status"] in ("running", "pending"):
                issues.append("运行未完成")
            if (
                not info
                or sum(a[4] for a in info) != r["llm_call_count"]
                or sum(a[1] for a in info) != r["total_input_tokens"]
                or sum(a[2] for a in info) != r["total_output_tokens"]
                or r["total_tokens"] != r["total_input_tokens"] + r["total_output_tokens"]
            ):
                issues.append("调用明细待核实")
                info = [(r["model_name"] or "未识别", r["total_input_tokens"], r["total_output_tokens"], 0, r["llm_call_count"])]
            if any(a.get("missing_usage_calls") for a in (r["token_usage_by_model"] or {}).values()):
                issues.append("缺少用量")
            amounts = [cost(rates.get(m), i, o, h) for m, i, o, h, _ in info]
            if None in amounts or any(m == "unknown" for m, *_ in info):
                issues.append("缺价或计数异常")
            if issues:
                pending += 1
            for (m, i, o, h, n), amount in zip(info, amounts, strict=True):
                key = (r["company_id"], r["user_id"], r["app_id"], r["agent"], m, tuple(issues))
                item = buckets.setdefault(
                    key,
                    dict(
                        company_id=r["company_id"],
                        user_id=r["user_id"],
                        app=r["app_id"],
                        agent=r["agent"],
                        model=m,
                        price_id=(rates.get(m) or {}).get("id"),
                        calls=0,
                        inputs=0,
                        outputs=0,
                        cache=0,
                        amount=None if issues else Decimal(0),
                        issues=issues,
                    ),
                )
                item.update(account=r["account"], company=r["company_name"], calls=item["calls"] + n, inputs=item["inputs"] + i, outputs=item["outputs"] + o, cache=item["cache"] + h)
                if not issues:
                    total += amount
                    item["amount"] += amount
    for entry in buckets.values():
        if entry["amount"] is not None:
            entry["amount"] = format(entry["amount"], "f")
    return dict(
        month=month,
        closed=False,
        records=records,
        tokens=tokens,
        pending=pending,
        unassigned=unassigned,
        total=format(total, "f"),
        currency="CNY",
        items=list(buckets.values()),
        rates=[{k: str(p[k]) for k in ("id", "month", "model", "input_rate", "output_rate", "cache_rate")} for p in rates.values()],
    )


async def close_month(db, month, actor):
    if month >= datetime.now(TZ).strftime("%Y-%m"):
        raise HTTPException(409, "只能结算已结束的月份")
    report = await statement(db, month)
    if report["closed"] or not report["records"] or report["pending"]:
        raise HTTPException(409, "账期已关账、无记录或存在待核实运行")
    if not await insert_unique(db, statements, [statements.c.month], month=month, actor=actor, summary=report):
        raise HTTPException(409, "账期已由其他管理员关账，请刷新。")
    return dict(report, closed=True)
