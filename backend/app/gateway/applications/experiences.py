"""问答改进闭环。只记录诊断分类，纠正建议须用户主动提交、管理员审核后才参与调度。"""

import logging
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.enterprise.router_v3.reward_scorer import REVIEW_OWNER, decode_rating
from app.gateway.applications import federation, planner, service
from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.applications import app_sources, applications, member_apps
from sinopharm.persistence.intelligence import cases, joint_rules, terms
from sinopharm.persistence.intelligence import observations as events

DIAGNOSTICS = {
    "ok": "已完成查询",
    "empty": "核对期间、数据覆盖、披露阈值和公式分母",
    "denied": "检查应用成员、角色、公司范围和依赖字段授权",
    "miss": "核对已发布业务术语或审核新别名",
    "ambiguous": "核对重名的来源、维度、别名或指标",
    "drift": "重新学习来源并复核受影响的口径",
    "condition": "核对时间范围、统计粒度和筛选条件",
    "read_error": "检查只读连接、接口分页、字段类型和组织映射",
    "timeout": "缩短期间、减少指标并检查来源响应时间",
}


class Feedback(Strict):
    rating: Literal["good", "wrong", "suggest"]
    reason: Literal["", "system", "skill", "conditions", "metric", "stale", "expression"] = ""
    suggestion: str = Field("", max_length=100)


class Decision(Strict):
    accept: bool
    source_id: str = Field("", max_length=36)
    metric: str = Field("", max_length=100)
    alias: str = Field("", max_length=100)


class Case(Strict):
    question: str = Field(min_length=1, max_length=300)
    expected: str = Field(pattern=r"^(拒绝|澄清|可回答|-?\d{1,24}(\.\d{1,12})?)$")
    tolerance: str = Field("0", pattern=r"^\d{1,16}(\.\d{1,12})?$")


def diagnose(response):
    if response.get("deny"):
        return "denied"
    content = response.get("answer", "")
    if response.get("category") == "aggregate":
        return "empty" if "不可计算" in content or "没有符合条件" in content else "ok"
    for pattern, code in [("超时", "timeout"), ("读取失败|连接失败", "read_error"), ("核验已过期|已变化|重新学习|复核|重新发布", "drift"), ("多个|重名|区分|不唯一", "ambiguous"), ("未匹配|没有可匹配|尚未匹配", "miss")]:
        if re.search(pattern, content):
            return code
    return "condition"


async def observe(uid, aid, result, ms, *, run_id=None, outcome=None):
    ctx = result.get("query_context") or {}
    key = str(uuid4())
    try:
        async with database.require_session_factory().begin() as db:
            if not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
                return
            await db.execute(events.insert().values(id=key, app_id=aid, user_id=uid, run_id=run_id or "", outcome=outcome or diagnose(result), duration_ms=ms, source_id=ctx.get("source", ""), metric=(ctx.get("metric") or "")[:255]))
            if run_id:
                from app.enterprise.router_v3.reward_scorer import refresh

                await refresh(db, run_id, uid)
        if "answer" in result:
            result["query_context"] = {**ctx, "feedback_id": key}
    except Exception as exc:
        # 台账故障不影响已经完成授权检查的回答。
        logging.getLogger(__name__).warning("记录查询诊断失败，类型=%s", type(exc).__name__)


async def feedback(uid, key, body):
    async with database.require_session_factory().begin() as db:
        # 带递归组织范围的写语句在 SQLite 上可能报告未知影响行数。先查本人记录及成员资格，再用条件更新做一次性提交。
        aid = await db.scalar(sa.select(events.c.app_id).where(events.c.id == key, events.c.user_id == uid, events.c.app_id.in_(member_apps(uid))))
        if not aid:
            raise HTTPException(404, "未找到可反馈的本人查询")
        update = events.update().where(events.c.id == key, events.c.user_id == uid, events.c.app_id == aid, events.c.rating == "")
        if body.rating == "suggest" and not body.suggestion:
            raise ValueError("请填写希望补充的业务用语")
        if body.reason and body.rating != "wrong":
            raise ValueError("仅纠正业务结果时可选择错误原因")
        rating = "wrong:" + body.reason if body.reason else body.rating
        if (await db.execute(update.values(rating=rating, suggestion=body.suggestion, review="done" if body.rating == "good" else "pending"))).rowcount != 1:
            raise HTTPException(404, "未找到可反馈的本人查询，或已经提交")
        run_id = await db.scalar(sa.select(events.c.run_id).where(events.c.id == key))
        if run_id:
            from app.enterprise.router_v3.reward_scorer import refresh

            await refresh(db, run_id, uid)
    return {"ok": True}


async def decide(aid, key, body):
    async with database.require_session_factory().begin() as db:
        pending = sa.and_(events.c.id == key, events.c.app_id == aid, events.c.review == "pending")
        event = (await db.execute(sa.select(events.c.rating, events.c.user_id, events.c.run_id).where(pending))).first()
        if not event:
            service.conflict()
        _, reason = decode_rating(event.rating)
        row = events.update().where(pending)
        if not (await db.execute(row.values(review="accepted" if body.accept else "dismissed"))).rowcount:
            service.conflict()
        if reason:
            if body.alias or body.metric or body.source_id:
                raise ValueError("纠错复核不能同时批准别名")
            if event.run_id:
                from app.enterprise.router_v3.reward_scorer import refresh

                await refresh(db, event.run_id, event.user_id)
        elif body.accept:
            if not re.fullmatch(r"[\w一-龥]{2,60}", body.alias) or re.search(r"\d{4,}|公司|月份|同比|环比|全集团|去年|今年|本月|上月", body.alias):
                raise ValueError("词条需为 2 到 60 字业务用语，不能包含时间、组织范围或连续编号")
            source = await service.source_row(db, aid, body.source_id)
            pub = source["published"] or {}
            if not source["enabled"] or not any(m["name"] == body.metric for m in pub.get("metrics", [])):
                raise ValueError("请选择当前应用的已发布指标")
            known = [m for p in await db.scalars(sa.select(app_sources.c.published).where(app_sources.c.app_id == aid)) for m in (p or {}).get("metrics", [])]
            known.extend(p["rule"] for p in await db.scalars(sa.select(joint_rules.c.published).where(joint_rules.c.app_id == aid)) if p)
            if planner.matches(body.alias, known)[0] or any(body.alias.casefold() in m["name"].casefold() for m in known):
                raise ValueError("词条与现有指标冲突，请使用有区分度的别名")
            await db.execute(terms.insert().values(app_id=aid, source_id=body.source_id, alias=body.alias.casefold(), metric=body.metric, signature=federation.signature(pub)))
        await audit(db, "审核问答纠正", key, 应用=aid, 通过=body.accept, 原因=reason, 复核方向=REVIEW_OWNER.get(reason, "metrics"))
    return {"ok": True}


async def expand(db, aid, text, sources, only):
    # 用户提出的自由文本永不进入 SQL。只允许将审核过的词条解析成原指标名。
    aliases = (await db.execute(sa.select(terms).where(terms.c.app_id == aid))).mappings().all()
    hits = []
    for term in aliases:
        if only and term["source_id"] != only:
            continue
        alias = term["alias"]
        pattern = re.escape(alias)
        if alias.isascii():
            pattern = r"(?<![A-Za-z0-9_])" + pattern + r"(?![A-Za-z0-9_])"
        hits.extend((m.start(), m.end(), term) for m in re.finditer(pattern, text, re.I))
    if not hits:
        return None
    hits.sort(key=lambda hit: (hit[0], hit[1]))
    source_ids = {t["source_id"] for _, _, t in hits}
    if len(source_ids) != 1 or any(right[0] < left[1] for left, right in zip(hits, hits[1:])):
        return {"deny": "当前问题包含歧义或跨来源的学习词条，请分别查询。"}
    if len({t["alias"] for _, _, t in hits}) > 1 and any(not re.fullmatch(r"\s*(?:[,，、]|和|与|及|以及)\s*", text[left[1] : right[0]]) for left, right in zip(hits, hits[1:])):
        return {"deny": "多个学习词条请用明确的并列连接词，或分别查询。"}
    source = next((s for s in sources if s["id"] in source_ids), None)
    if not source or not source["permissions"] or {t["signature"] for _, _, t in hits} != {federation.signature(source["published"])}:
        return {"deny": "该词条授权或来源版本已失效，请管理员复核。"}
    # 从原问句定位并一次替换。指标名不会再被当成另一个词条，其他条件原样交给计划器。
    expanded = text
    for start, end, term in reversed(hits):
        expanded = expanded[:start] + term["metric"] + expanded[end:]
    return {"source": source["id"], "text": expanded}


async def discard(aid, key, *, owner=None):
    table = terms if owner is None else cases
    where = (table.c.app_id == aid) & (table.c.id == key)
    if owner is not None:
        where &= cases.c.owner == owner
    async with database.require_session_factory().begin() as db:
        if not (await db.execute(table.delete().where(where))).rowcount:
            raise HTTPException(404, "未找到对应项")
        await audit(db, "撤回学习词条" if owner is None else "移除质量用例", key, 应用=aid)
    return {"ok": True}


async def add_case(uid, aid, body):
    key = str(uuid4())
    async with database.require_session_factory().begin() as db:
        if not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
            raise HTTPException(403, "请先取得应用使用权")
        await db.execute(cases.insert().values(id=key, app_id=aid, owner=uid, **body.model_dump()))
        await audit(db, "添加标准问答用例", key, 应用=aid)
    return {"id": key}


async def case_basis(db, aid):
    """只记录线上口径的摘要。编辑草稿不会把已验收的用例标旧。"""
    rule_rows = await db.execute(sa.select(joint_rules.c.id, joint_rules.c.published).where(joint_rules.c.app_id == aid, joint_rules.c.published.is_not(None)).order_by(joint_rules.c.id))
    rules = [(key, rule) for key, rule in rule_rows if rule]
    dependencies = {sid for _, rule in rules for sid in rule.get("snapshots", {})}
    query = (
        sa.select(app_sources)
        .join(applications, applications.c.id == app_sources.c.app_id)
        .where(
            sa.or_(app_sources.c.app_id == aid, app_sources.c.id.in_(dependencies)),
            applications.c.enabled.is_(True),
            app_sources.c.enabled.is_(True),
            app_sources.c.published.is_not(None),
        )
        .order_by(app_sources.c.id)
    )
    sources = [federation.published_stamp(row) for row in (await db.execute(query)).mappings() if row["kind"] != "web" and row["published"]]
    return digest([sources, rules])


async def run_case(uid, aid, key, *, persist=True):
    from app.gateway.applications.runtime import dispatch

    where = (cases.c.owner == uid) & (cases.c.id == key) & (cases.c.app_id == aid)
    async with database.require_session_factory()() as db:
        row = (await db.execute(sa.select(cases).where(where))).mappings().first()
        if not row or not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
            raise HTTPException(404, "没有可执行的用例")
        basis = await case_basis(db, aid) if persist else None
    measured = {}
    response = await dispatch(uid, aid, row["question"], "data", measurement=measured) or {}
    code = diagnose(response)
    values = measured.get("values", [])
    expected = row["expected"]
    if expected == "拒绝":
        passed = code == "denied"
    elif expected == "澄清":
        passed = code in {"condition", "miss", "ambiguous"}
    elif expected == "可回答":
        passed = code == "ok"
    else:
        passed = bool(code == "ok" and len(values) == 1 and values[0] is not None and abs(values[0] - Decimal(expected)) <= Decimal(row["tolerance"]))
    result = dict(passed=passed, outcome=code, at=datetime.now(UTC).isoformat())
    if not persist:
        return result
    async with database.require_session_factory().begin() as db:
        await db.execute(cases.update().where(where).values(last_result={**result, "basis": basis}))
        await audit(db, "运行标准问答用例", key, 应用=aid, 通过=passed)
    return result


async def dashboard(uid, aid):
    async with database.require_session_factory()() as db:
        since = datetime.now(UTC) - timedelta(days=30)
        query = sa.select(events.c.outcome, sa.func.count(), sa.func.avg(events.c.duration_ms)).where(events.c.app_id == aid, events.c.created_at >= since).group_by(events.c.outcome)
        stats = [dict(kind=k, count=n, ms=int(ms), hint=DIAGNOSTICS[k]) for k, n, ms in await db.execute(query)]
        votes = {}
        for code, count in await db.execute(sa.select(events.c.rating, sa.func.count()).where(events.c.app_id == aid, events.c.created_at >= since, events.c.rating != "").group_by(events.c.rating)):
            rating, _ = decode_rating(code)
            votes[rating] = votes.get(rating, 0) + count
        # 按相同业务建议的频次排序，不提取原始提问或拼接用户画像。每条记录仍单独审核。
        c = events.c
        frequency = sa.case((c.suggestion == "", 1), else_=sa.func.count().over(partition_by=(c.suggestion, c.metric))).label("frequency")
        queue = sa.select(c.id, c.created_at, c.metric, c.suggestion, c.outcome, c.rating, frequency).where(c.app_id == aid, c.review == "pending").order_by(frequency.desc(), c.created_at, c.id).limit(100)
        pending = []
        for row in (await db.execute(queue)).mappings():
            rating, reason = decode_rating(row["rating"])
            pending.append(dict(row, rating=rating, reason=reason, owner=REVIEW_OWNER.get(reason, "metrics")))
        metrics = {s: federation.signature(p) for s, p in await db.execute(sa.select(app_sources.c.id, app_sources.c.published).where(app_sources.c.app_id == aid, app_sources.c.enabled.is_(True)))}
        words = [{**t, "active": metrics.get(t["source_id"]) == t["signature"]} for t in (await db.execute(sa.select(terms).where(terms.c.app_id == aid))).mappings()]
        checks = []
        if await db.scalar(member_apps(uid).where(applications.c.id == aid)):
            owned = (await db.execute(sa.select(cases).where(cases.c.owner == uid, cases.c.app_id == aid).order_by(cases.c.created_at.desc()))).mappings().all()
            basis = await case_basis(db, aid) if any(case["last_result"] for case in owned) else None
            for case in owned:
                item = dict(case)
                if item["last_result"]:
                    result = dict(item["last_result"])
                    # 兼容历史结果。没有口径摘要的用例先复测一次。
                    result["stale"] = result.pop("basis", None) != basis
                    item["last_result"] = result
                checks.append(item)
        return dict(stats=stats, feedback=votes, pending=pending, terms=words, cases=checks)
