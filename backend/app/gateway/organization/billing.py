"""按北京时间归集月度费用。以运行台账为总数，以调用明细核对，未知费用不记零。"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.organization.billing_pages import SIZE, LedgerPage
from app.gateway.organization.controls import audit
from app.gateway.organization.writes import insert_unique
from sinopharm.persistence.governance import adjustments, billing_pages, billing_reviews, calls, now, prices, results, statements
from sinopharm.persistence.organization.administration import usage
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

TZ = ZoneInfo("Asia/Shanghai")
MONTH = r"^20[0-9]{2}-(0[1-9]|1[0-2])$"


class Tariff(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=256)
    month: str = Field(pattern=MONTH)
    input_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    output_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    replaces: str = Field("", max_length=36)
    reference: str = Field("", max_length=80, pattern=r"^[\w./-]*$")
    cache_rate: Decimal = Field(ge=0, max_digits=18, decimal_places=8)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    month: str = Field(pattern=MONTH)
    kind: Literal["account", "zero"]
    subject: str = Field(min_length=1, max_length=64)
    company_code: str = Field("", max_length=255)
    reference: str = Field(min_length=3, max_length=80, pattern=r"^[\w./-]+$")
    revision: int = Field(0, ge=0)


def zero_candidate(row, has_detail):
    # 仅允许人工明确核实未发起调用的失败终态。缺失上报或迟到明细不能按零处理。
    return (
        row["status"] in {"interrupted", "cancelled", "canceled", "error", "failed", "timeout"}
        and not has_detail
        and not row["token_usage_by_model"]
        and all(row[k] == 0 for k in ("llm_call_count", "total_tokens", "total_input_tokens", "total_output_tokens"))
    )


async def review(db, body: Review, actor: str):
    """调用方与关账共用写锁，审核记录只作用于指定账期。"""
    if await db.scalar(sa.select(statements.c.month).where(statements.c.month == body.month)):
        raise HTTPException(409, "该月已关账，不能调整费用。")
    start, end = interval(body.month)
    u = usage.c
    scope = sa.and_(u.created_at >= start, u.created_at < end)
    company_id = company_name = None
    if body.kind == "account":
        if not await db.scalar(sa.select(u.run_id).where(scope, u.user_id == body.subject, sa.or_(u.company_id.is_(None), u.company_id == "")).limit(1)):
            raise HTTPException(409, "该账号没有待分摊费用。")
        units = (await db.execute(sa.select(Unit.id, Unit.name).where(Unit.kind == "company", Unit.active, Unit.code == body.company_code).limit(2))).all()
        if len(units) != 1:
            raise HTTPException(422, "公司编码必须唯一对应一家启用的公司。")
        company_id, company_name = units[0]
    else:
        row = (await db.execute(sa.select(usage).where(scope, u.run_id == body.subject))).mappings().first()
        detail = await db.scalar(sa.select(calls.c.id).where(calls.c.run_id == body.subject).limit(1))
        if body.company_code or not row or not zero_candidate(row, detail is not None):
            raise HTTPException(409, "该运行不符合零调用核实条件。")
    key = dict(month=body.month, kind=body.kind, subject=body.subject)
    values = dict(company_id=company_id, company_name=company_name, reference=body.reference, actor=actor, reviewed_at=now(), revision=body.revision + 1)
    if body.revision:
        updated = await db.execute(billing_reviews.update().filter_by(**key, revision=body.revision).values(**values))
        ok = updated.rowcount == 1
    else:
        ok = await insert_unique(db, billing_reviews, list(billing_reviews.primary_key), **key, **values)
    if not ok:
        raise HTTPException(409, "核账记录已变更，请刷新重试。")
    await audit(db, "核定费用归属" if body.kind == "account" else "核实零调用", body.subject, actor_id=actor, month=body.month, company_id=company_id, reference=body.reference, revision=body.revision + 1)
    return {"revision": body.revision + 1}


def cost(rate, inputs, outputs, cache):
    if not rate or min(inputs, outputs, cache) < 0 or cache > inputs:
        return None
    return ((inputs - cache) * rate["input_rate"] + cache * rate["cache_rate"] + outputs * rate["output_rate"]) / Decimal(1000000)


def interval(month):
    y, m = map(int, month.split("-"))
    return datetime(y, m, 1, tzinfo=TZ).astimezone(UTC), datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=TZ).astimezone(UTC)


async def calculate(db, month, page=1, review_page=1, state="all", search="", *, seal=False, frozen=None):
    start, end = interval(month)
    rates = {}
    if frozen is None:
        for p in (await db.execute(sa.select(prices).where(prices.c.month <= month).order_by(prices.c.month, prices.c.model))).mappings():
            rates[p["model"]] = p
    else:
        # 重算只用封存时确认的费率，后续补登的历史价格不能重写封存值。
        for rate in frozen:
            rates[rate["model"]] = {key: Decimal(val) if key.endswith("_rate") else val for key, val in rate.items()}
    u, c = usage.c, calls.c
    account = billing_reviews.alias("account_review")
    zero = billing_reviews.alias("zero_review")
    owner = sa.func.coalesce(sa.func.nullif(u.company_id, ""), account.c.company_id)
    app = sa.func.coalesce(results.c.app_id, u.meter_app)
    agent = sa.func.coalesce(results.c.agent, u.meter_kind)
    query = (
        sa.select(usage, app.label("app_id"), agent.label("agent"), owner.label("owner"), account.c.revision.label("assigned_revision"), account.c.company_name.label("assigned_company"), zero.c.subject.label("zero_id"))
        .outerjoin(results, results.c.run_id == u.run_id)
        .outerjoin(account, sa.and_(account.c.kind == "account", account.c.month == month, account.c.subject == u.user_id))
        .outerjoin(zero, sa.and_(zero.c.kind == "zero", zero.c.month == month, zero.c.subject == u.run_id))
        .where(u.created_at >= start, u.created_at < end)
        .order_by(u.user_id, owner, app, agent, u.created_at, u.run_id)
    )
    output = LedgerPage(db, month, page, review_page, state, search, seal)
    amounts_query = (
        sa.select(
            c.run_id,
            c.model,
            sa.func.sum(c.input_tokens),
            sa.func.sum(c.output_tokens),
            sa.func.sum(c.cache_tokens),
            sa.func.count(),
            sa.func.max(sa.case((sa.or_(c.cache_tokens > c.input_tokens, c.input_tokens < 0, c.output_tokens < 0, c.cache_tokens < 0), 1), else_=0)),
        )
        # 下方只传入本账期已选中的运行主键，避免每批重新扫描整月台账。
        .group_by(c.run_id, c.model)
    )
    certified_zero = 0
    buckets = {}
    total = Decimal(0)
    pending = records = tokens = unassigned = 0
    rows = await db.stream(query)
    async for batch in rows.mappings().partitions(400):
        details = {}
        invalid_runs = set()
        # 明细聚合限制在当前页，避免一个账期内所有运行的调用明细常驻内存。
        for rid, model, i, o, h, n, invalid in await db.execute(amounts_query.where(c.run_id.in_([r["run_id"] for r in batch]))):
            details.setdefault(rid, []).append((model, i, o, h, n))
            if invalid:
                invalid_runs.add(rid)
        for r in batch:
            records += 1
            tokens += r["total_tokens"]
            info = details.get(r["run_id"], [])
            issues = []
            owner = (r["user_id"], r["owner"], r["app_id"], r["agent"])
            if output.owner != owner:
                await output.flush(buckets)
                output.owner = owner
            if zero_candidate(r, bool(info)):
                if r["zero_id"]:
                    certified_zero += 1
                    continue
                output.review("zero", r["run_id"], r["run_id"])
            if not r["company_id"] and r["user_id"]:
                uid = r["user_id"]
                r = dict(r, company_id=r["owner"], company_name=r["assigned_company"])
                output.review("account", uid, r["account"] or uid, r["company_name"], r["assigned_revision"] or 0)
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
            line_amounts = [cost(rates.get(m), i, o, h) for m, i, o, h, _ in info]
            if r["run_id"] in invalid_runs or None in line_amounts or any(m == "unknown" for m, *_ in info):
                issues.append("缺价或计数异常")
            if issues:
                pending += 1
            for (m, i, o, h, n), amount in zip(info, line_amounts, strict=True):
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
    await output.flush(buckets, final=True)
    carry = Decimal(0)
    if frozen is None:
        carry = sum((Decimal(x) for x in await db.scalars(sa.select(adjustments.c.delta).where(adjustments.c.target == month))), Decimal(0))
    return dict(
        month=month,
        closed=False,
        records=records,
        tokens=tokens,
        pending=pending,
        unassigned=unassigned,
        total=format(total + carry, "f"),
        base_total=format(total, "f"),
        adjusted=format(carry, "f"),
        currency="CNY",
        review_queue=output.queue,
        review_count=output.reviews,
        item_count=output.lines,
        page_size=SIZE,
        certified_zero=certified_zero,
        items=output.items,
        rates=[{k: str(p[k]) for k in ("id", "month", "model", "input_rate", "output_rate", "cache_rate")} for p in rates.values()],
    )


class Adjustment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["adjustment"]
    month: str = Field(pattern=MONTH)
    target: str = Field(pattern=MONTH)
    reference: str = Field(min_length=3, max_length=80, pattern=r"^[\w./-]+$")
    revision: int = Field(ge=0)
    delta: Decimal = Field(allow_inf_nan=False)


async def statement(db, month, page=1, review_page=1, state="all", search=""):
    sealed = (await db.execute(sa.select(statements).where(statements.c.month == month))).mappings().first()
    if not sealed:
        return await calculate(db, month, page, review_page, state, search)
    report = sealed["summary"]
    if "items" in report:
        lines = report["items"][(page - 1) * SIZE : page * SIZE]
    else:
        lines = await db.scalar(sa.select(billing_pages.c["items"]).where(billing_pages.c.month == month, billing_pages.c.page == page))
    current = await calculate(db, month, frozen=report["rates"])
    history = (await db.execute(sa.select(adjustments).where(adjustments.c.month == month).order_by(adjustments.c.revision))).mappings().all()
    paid = sum((Decimal(r["delta"]) for r in history), Decimal(0))
    expected = Decimal(report.get("base_total", report["total"])) + paid
    delta = None if current["pending"] else format(Decimal(current["base_total"]) - expected, "f")
    start, end = interval(month)
    # 保留原账单，只展示需要核对的运行标识。历史月份不得以今天的价格自动冲账。
    late = (
        await db.scalars(
            sa.select(usage.c.run_id).outerjoin(calls, calls.c.run_id == usage.c.run_id).where(usage.c.created_at >= start, usage.c.created_at < end, calls.c.created_at > sealed["created_at"]).distinct().order_by(usage.c.run_id).limit(100)
        )
    ).all()
    diff = dict(delta=delta, revision=len(history), pending=current["pending"], records=current["records"], tokens=current["tokens"], runs=late, approved=[{k: r[k] for k in ("target", "reference", "revision", "delta")} for r in history])
    return dict(report, closed=True, items=lines or [], page_size=SIZE, item_count=report.get("item_count", len(report.get("items", []))), review_queue=[], difference=diff)


async def adjust(db, body, actor):
    if body.target <= body.month or await db.scalar(sa.select(statements.c.month).where(statements.c.month == body.target)):
        raise HTTPException(409, "补差只能记入后续未封存账期。")
    original = await statement(db, body.month)
    diff = original.get("difference")
    if not diff or diff["pending"] or not body.delta or diff["revision"] != body.revision or Decimal(diff["delta"]) != body.delta:
        raise HTTPException(409, "差额或版本已变化，或仍有未核实费用，请重新核对。")
    revision = body.revision + 1
    details = {k: diff[k] for k in ("runs", "records", "tokens")}
    if not await insert_unique(db, adjustments, list(adjustments.primary_key), month=body.month, revision=revision, target=body.target, reference=body.reference, actor=actor, details=details, delta=format(body.delta, "f")):
        raise HTTPException(409, "差额已处理，请刷新。")
    await audit(db, "核准封存后补差", body.month, actor_id=actor, period=body.target, delta=format(body.delta, "f"), reference=body.reference, revision=revision)
    return {"revision": revision}


async def close_month(db, month, actor):
    if month >= datetime.now(TZ).strftime("%Y-%m"):
        raise HTTPException(409, "只能结算已结束的月份")
    if await db.scalar(sa.select(statements.c.month).where(statements.c.month == month)):
        raise HTTPException(409, "账期已关账")
    async with db.begin_nested():
        report = await calculate(db, month, seal=True)
        if (not report["records"] and not Decimal(report["adjusted"])) or report["pending"]:
            raise HTTPException(409, "账期无记录或存在待核实运行")
        snapshot = {k: v for k, v in report.items() if k not in ("items", "review_queue")}
        if not await insert_unique(db, statements, [statements.c.month], month=month, actor=actor, summary=snapshot):
            raise HTTPException(409, "账期已由其他管理员关账，请刷新。")
    return dict(report, closed=True)
