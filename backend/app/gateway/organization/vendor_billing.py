"""独立读取调用与费率凭据，只保存脱敏核对快照和人工处理结果。"""

import hashlib
import json
from decimal import Decimal
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.billing import interval, zero_candidate
from app.gateway.organization.controls import audit
from app.gateway.organization.vendor_matching import MAX_ROWS, Bill, Redacted, Reference, compare
from sinopharm.persistence.applications import applications
from sinopharm.persistence.governance import as_utc, billing_reviews, calls, now, prices, results, statements
from sinopharm.persistence.organization.administration import usage
from sinopharm.persistence.vendor_billing import bills, checks

PAGE_SIZE = 20


class Decision(Redacted):
    decision: Literal["verified", "escalated"]
    reference: Reference


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source(bill):
    data = bill.model_dump()
    data["rows"].sort(key=lambda r: r["line_id"])
    data["links"].sort(key=lambda r: r["call_id"])
    return _digest(data)


async def _rate(db, bill):
    summary = await db.scalar(sa.select(statements.c.summary).where(statements.c.month == bill.month))
    if summary is not None:
        price = next((p for p in summary.get("rates", []) if p["model"] == bill.model), None)
    else:
        query = sa.select(prices).where(prices.c.model == bill.model, prices.c.month <= bill.month).order_by(prices.c.month.desc()).limit(1)
        price = (await db.execute(query)).mappings().first()
    if not price:
        return None, summary is not None
    fields = ("model", "month", "id", "input_rate", "output_rate", "cache_rate")
    return {k: str(price[k]) for k in fields}, summary is not None


async def _platform(db, bill):
    start, end = interval(bill.month)
    u, c, z = usage.c, calls.c, billing_reviews.c
    # 先按与月度账单相同的运行时间、应用和运行主键取数，跨模型运行须验证整笔总量。
    query = (
        sa.select(
            u.run_id,
            u.created_at,
            u.status,
            u.model_name,
            u.total_tokens,
            u.total_input_tokens,
            u.total_output_tokens,
            u.llm_call_count,
            u.token_usage_by_model,
            z.subject.label("certified"),
            c.id.label("call_id"),
            c.model,
            c.input_tokens,
            c.output_tokens,
            c.cache_tokens,
        )
        .select_from(usage)
        .outerjoin(results, results.c.run_id == u.run_id)
        .outerjoin(billing_reviews, sa.and_(z.kind == "zero", z.month == bill.month, z.subject == u.run_id))
        .outerjoin(calls, c.run_id == u.run_id)
        .where(u.created_at >= start, u.created_at < end, sa.func.coalesce(results.c.app_id, u.meter_app) == bill.app_id)
        .order_by(u.run_id, c.id)
    )
    platform = []
    run = []
    stream = await db.stream(query)
    try:
        async for row in stream.mappings():
            if run and row["run_id"] != run[0]["run_id"]:
                _collect_run(platform, run, bill.model)
                run.clear()
            if len(platform) > MAX_ROWS or len(run) >= MAX_ROWS:
                raise HTTPException(422, f"单次核对最多支持 {MAX_ROWS} 条平台凭据，未截断或导入")
            run.append(row)
        if run:
            _collect_run(platform, run, bill.model)
    finally:
        await stream.close()
    if len(platform) > MAX_ROWS:
        raise HTTPException(422, f"本月该应用模型超过 {MAX_ROWS} 条平台凭据，未截断或导入")
    if not platform and not await db.scalar(sa.select(applications.c.id).where(applications.c.id == bill.app_id)):
        raise HTTPException(422, "找不到映射的应用及其调用记录，请核对项目凭据")
    return platform


def _collect_run(platform, rows, model):
    u = rows[0]
    stamp = as_utc(u["created_at"]).isoformat()
    if u["call_id"] is None and u["certified"] and zero_candidate(u, False):
        return
    invalid = (
        u["call_id"] is None
        or u["status"] in ("running", "pending", "unverified")
        or u["llm_call_count"] != len(rows)
        or u["total_input_tokens"] + u["total_output_tokens"] != u["total_tokens"]
        or sum(r["input_tokens"] for r in rows) != u["total_input_tokens"]
        or sum(r["output_tokens"] for r in rows) != u["total_output_tokens"]
        or any(t.get("missing_usage_calls") for t in (u["token_usage_by_model"] or {}).values())
        or any(min(r["input_tokens"], r["output_tokens"], r["cache_tokens"]) < 0 or r["cache_tokens"] > r["input_tokens"] for r in rows)
    )
    lines = [r for r in rows if r["model"] == model]
    if not lines and invalid and (u["model_name"] in (None, "unknown", model) or model in (u["token_usage_by_model"] or {})):
        # 未上报调用时保留运行凭据和台账原值，不将其认定为零调用或精确的模型用量。
        platform.append(dict(run_id=u["run_id"], call_id=None, started=stamp, inputs=u["total_input_tokens"], outputs=u["total_output_tokens"], cache=0, issue="missing"))
    for r in lines:
        platform.append(dict(run_id=r["run_id"], call_id=r["call_id"], started=stamp, inputs=r["input_tokens"], outputs=r["output_tokens"], cache=r["cache_tokens"], issue="invalid" if invalid else None))


async def _existing(db, bill):
    b = bills.c
    scope = sa.and_(b.month == bill.month, b.model == bill.model, sa.or_(b.app_id == bill.app_id, sa.and_(b.provider == bill.provider, b.project == bill.project)))
    old = (await db.execute(sa.select(bills).where(scope))).mappings().first()
    if old and old["digest"] != _source(bill):
        raise HTTPException(409, "本期该厂商项目或平台应用的模型已有核对记录，禁止覆盖或重复认领")
    return old


async def preview(db, bill: Bill):
    old = await _existing(db, bill)
    if old:
        items = await db.scalars(sa.select(checks.c.evidence).where(checks.c.bill_id == old["id"]).order_by(checks.c.id))
        return dict(existing=True, terms=old["terms"], items=items.all(), digest=old["digest"])
    rate, sealed = await _rate(db, bill)
    terms = dict(bill.model_dump(exclude={"rows", "links"}), rate=rate, sealed=sealed)
    tariff = {key: Decimal(value) for key, value in rate.items() if key.endswith("_rate")} if rate else None
    items = compare(bill, await _platform(db, bill), tariff)
    if not items:
        raise HTTPException(422, "双方均无可核对记录")
    return dict(existing=False, terms=terms, items=items, digest=_digest([terms, items]))


async def save(db, bill: Bill, digest: str, actor: str):
    report = await preview(db, bill)
    if report["existing"]:
        return dict(added=0)
    if report["digest"] != digest:
        raise HTTPException(409, "明细、费率或核对口径已变化，请重新预览")
    bid = str(uuid4())
    fields = bill.model_dump(include={"month", "provider", "project", "app_id", "model"})
    # 调用方与核账、关账共用管理员写锁，数据库另有两个唯一键兜底。
    await db.execute(bills.insert().values(id=bid, **fields, actor=actor, digest=_source(bill), terms=report["terms"]))
    await db.execute(checks.insert(), [dict(bill_id=bid, category=item["category"], evidence=item) for item in report["items"]])
    await audit(db, "导入脱敏厂商账单", bid, actor_id=actor, month=bill.month, lines=len(bill.rows), checks=len(report["items"]), reference=bill.reference)
    return dict(added=len(bill.rows))


async def history(db, month, page):
    joined = checks.join(bills, checks.c.bill_id == bills.c.id)
    total = await db.scalar(sa.select(sa.func.count()).select_from(joined).where(bills.c.month == month))
    pending = sa.and_(checks.c.decision.is_(None), checks.c.category != "matched")
    query = (
        sa.select(checks, bills.c.terms, bills.c.created_at, bills.c.actor).select_from(joined).where(bills.c.month == month).order_by(pending.desc(), bills.c.created_at.desc(), checks.c.id).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    )
    items = []
    for row in (await db.execute(query)).mappings():
        data = dict(row)
        data["resolution_reference"] = data.pop("reference")
        data.update(data.pop("terms"))
        data.update(data.pop("evidence"))
        for key in ("created_at", "reviewed_at"):
            if data[key] is not None:
                data[key] = as_utc(data[key]).isoformat()
        items.append(data)
    return dict(items=items, count=total, page_size=PAGE_SIZE)


async def resolve(db, check_id, body: Decision, actor: str):
    changed = await db.execute(checks.update().where(checks.c.id == check_id, checks.c.category != "matched", checks.c.decision.is_(None)).values(decision=body.decision, reference=body.reference, reviewer=actor, reviewed_at=now()))
    if changed.rowcount != 1:
        raise HTTPException(409, "该项无需处理或已由他人处理，请刷新")
    await audit(db, "处理厂商账单差异", check_id, actor_id=actor, decision=body.decision, reference=body.reference)
    return dict(success=True)
