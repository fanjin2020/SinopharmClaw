"""只延续当前会话最后一条已核验的工坊结果。范围、角色和版本始终由服务端重新确认。"""

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field, ValidationError

from app.gateway.dispatching import manager
from app.gateway.organization.result_scope import digest
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.evolution import confirmations
from sinopharm.persistence.intelligence_router import traces

from . import release
from .access import session
from .contracts import Strict, Trial
from .slots import CODE, Clarification, ambiguous_organization, org_terms, parameters


class Initial(Strict):
    thread: str = Field("", max_length=128)
    text: str = Field(max_length=180)
    reference: str = Field("", max_length=256)


class FollowUp(Strict):
    thread: str = Field(min_length=1, max_length=128)
    text: str = Field(max_length=180)
    reference: str = Field(default="", max_length=256)
    clear: bool = False
    adjusted: Trial | None = None


_PART = r"(?:1[0-2]|0?[1-9]|十一|十二|[一二三四五六七八九十])月"
_DATED = rf"(?:19|20)\d{{2}}(?:年{_PART}|-\d{{1,2}})"
_PERIOD = re.compile(
    rf"{_DATED}\s*[至到~—-]\s*(?:{_DATED}|{_PART})|(?:19|20)\d{{2}}年(?:第?[一二三四1-4]季度|上半年|下半年|{_PART})"
    r"|(?:19|20)\d{2}(?:年|-)?(?:1[0-2]|0?[1-9])月?|上一个统计月|上个月|上月|下一个统计月|下个月|下月|本月|这个月|同月"
)
_PREFIX = re.compile(r"(?:那|换成|改成|改为|改到|换到|只看|仅看|再看|再查|看看|增加|加上)\s*")
_COMPARISON = re.compile(r"同比|环比|取消比较|不比较|(?:与|和|跟)?(?:去年|上年)同期(?:对比|比较|比)|对比(?:去年|上年)同期")
_YEAR_REFERENCE = re.compile(r"(?:去年|上年)同期")
# 只有明确的工坊追问才在识别不完整时拦下，普通聊天仍交给原调度流程。
_FOLLOWUP = re.compile(rf"改成|改为|改到|换成|换到|只看|仅看|公司[=＝]|[^\s，,]{{1,80}}公司(?:[，,、；;\s]|同比|环比|$)|{_COMPARISON.pattern}|{_YEAR_REFERENCE.pattern}|{_PERIOD.pattern}|{_PART}")


def _normalize(text):
    value = text.strip().rstrip("？?。！!").strip()
    value = re.sub(r"(?<=\d)\s+(?=[年月])|(?<=年)\s+(?=\d)", "", value)
    return re.sub(r"(呢|怎么样|再来一次)$", "", value).strip()


def _year_reference(term, month, end_month, comparison):
    """保留上次区间的两个端点，用户选定含义后只替换原句中的歧义词。"""
    if month[:4] == "1900":
        return Clarification("period", "去年同期超出支持范围，请重新指定统计期间。", term=term)
    start = f"{int(month[:4]) - 1}{month[4:]}"
    end = f"{int(end_month[:4]) - 1}{end_month[4:]}" if end_month else ""
    period = start + ("至" + end if end else "")
    pending = Clarification("year_reference", "“去年同期”是要改统计期间，还是保留本次期间与去年同期比较？", term=term)
    pending.card["alternatives"] = [
        dict(label="改统计期间为 " + period.replace("至", " 至 "), replacement="改为" + period),
        dict(label="保留统计期间，改为同比" if comparison else "保留统计期间，增加同比", replacement="同比"),
    ]
    return pending


def _period_change(token, month):
    if token in ("上一个统计月", "上个月", "上月", "下一个统计月", "下个月", "下月"):
        index = int(month[:4]) * 12 + int(month[5:]) - 1 + (-1 if token.startswith("上") else 1)
        year, part = divmod(index, 12)
        if not 1900 <= year <= 2099:
            raise Clarification("period", "统计月份超出支持范围，请重新选择。", term=token)
        return f"{year:04d}-{part + 1:02d}", None
    if token in ("本月", "这个月"):
        return (datetime.now(UTC) + timedelta(hours=8)).strftime("%Y-%m"), None
    if token == "同月":
        return month, None
    if re.fullmatch(r"\d{4}(?:年|-)?\d{1,2}月?", token):
        return token[:4] + "-" + token[4:].strip("年月-").zfill(2), None
    period = parameters(re.sub(r"\s+", "", token), [])
    return period.month, period.end_month


def change(text, month, companies, *, organizations=(), end_month=None, comparison="", clarify_unknown=False):
    """逐项消费整句。未点明的条件继承，冲突或剩余限定语都不能生成可执行参数。"""
    value = _normalize(text)
    names = org_terms(organizations)
    labels = sorted(names, key=len, reverse=True)
    selected = set()
    updates = {}
    while value:
        original = value
        prefix = _PREFIX.match(value)
        if prefix:
            value = value[prefix.end() :]
            if prefix[0].strip() in ("增加", "加上") and not _COMPARISON.match(value):
                raise Clarification("conditions", "请写出完整的公司名单或统计期间，避免把追加条件误当成替换。")
        # 公司名称按已授权目录最长匹配，显式编码仍由 prepare 校验实时范围。
        label = next((name for name in labels if value.startswith(name)), None)
        if label or (code := CODE.match(value)):
            if selected and prefix and prefix[0].strip() in ("只看", "仅看", "换成", "改成", "改为", "改到", "换到"):
                raise Clarification("organization", "出现多次公司范围变更，请合并成一份要查询的公司名单。")
            if label:
                if len(names[label]) != 1:
                    raise ambiguous_organization(label, names[label])
                selected.update(names[label])
                value = value[len(label) :]
            else:
                selected.add(code[1])
                value = value[code.end() :]
        elif compare := _COMPARISON.match(value):
            if "comparison" in updates:
                raise Clarification("conditions", "请选择一种比较方式。")
            updates["comparison"] = "" if compare[0] in ("取消比较", "不比较") else "环比" if compare[0] == "环比" else "同比"
            value = value[compare.end() :]
        elif year := _YEAR_REFERENCE.match(value):
            raise _year_reference((prefix[0] if prefix else "") + year[0], month, end_month, comparison)
        elif period := _PERIOD.match(value):
            if "month" in updates:
                raise Clarification("conditions", "请明确一个统计月或连续月份区间。")
            updates["month"], updates["end_month"] = _period_change(period[0], month)
            value = value[period.end() :]
        elif missing := re.match(_PART, value):
            raise Clarification("period", "请补充年份，确认要查询的统计期间。", term=missing[0])
        else:
            if clarify_unknown:
                pending = Clarification("conditions", "仍有未确认的公司或筛选条件，请核对原句。")
                pending.card["unresolved"] = original
                raise pending
            return None
        value = value.lstrip(" ，,、；;\t\n")
        if selected and value.startswith(("和", "及")) and not _COMPARISON.match(value):
            value = value[1:].lstrip()
            if not value:
                raise Clarification("organization", "请补充完整的公司名单。")
    if not selected and not updates:
        return None
    values = dict(month=month, end_month=end_month, comparison=comparison, companies=sorted(selected) if selected else companies)
    return Trial(**{**values, **updates})


async def remember(run):
    if not run.thread:
        return
    async with session().begin() as db:
        where = sa.and_(traces.c.id == run.run_id, traces.c.user_id == run.uid, traces.c.thread_id == run.thread, traces.c.skill == release.name(run.key), traces.c.agent_id == run.agent)
        ctx = await db.scalar(sa.select(traces.c.context).where(where))
        if not ctx or ctx.get("app") != run.app:
            return
        info = dict(stamp=run.stamp, month=run.trial.month, companies=run.trial.companies, end_month=run.trial.end_month, comparison=run.trial.comparison)
        await db.execute(traces.update().where(where).values(context={**ctx, "studio_context": info}))


def expired():
    raise HTTPException(409, "查询条件、会话或授权已变化，请重新选择技能、月份和公司。")


async def recent(uid, thread, reference, limit, *, clear=False):
    if not thread or limit == 0:
        return None
    async with session().begin() as db:
        policy, _, _ = await manager.policy(db)
        if not policy.enabled or not policy.inherit or not policy.history_limit:
            return None
        row = (
            await db.execute(
                sa.select(traces.c.id, traces.c.context)
                .where(traces.c.user_id == uid, traces.c.thread_id == thread, traces.c.created_at >= datetime.now(UTC) - timedelta(hours=policy.history_hours))
                .order_by(traces.c.created_at.desc(), traces.c.id.desc())
                .limit(1)
            )
        ).first()
        if not row:
            return None
        ctx = row.context
        previous = ctx.get("studio_context")
        if not previous or ctx.get("depth", 0) >= min(policy.history_limit, limit if limit is not None else policy.history_limit):
            return None
        if clear:
            # 保留当时的调度事实，单独标记此条记录不再用于任何上下文继承。
            await db.execute(traces.update().where(traces.c.id == row.id, traces.c.user_id == uid).values(context={**ctx, "studio_context": None, "cleared": True}))
            return None
        agent = await db.get(AgentRow, ctx["agent"])
        if not agent:
            expired()
        ref = agent.name if uid == agent.user_id else ASSIGNED_AGENT_PREFIX + agent.id
        if reference and ref != reference:
            return None
        key = ctx["skill"].removeprefix("studio-")
        item = await release.resolve(db, uid, ctx["app"], ctx["agent"], key)
        if previous["stamp"] != item["stamp"]:
            expired()
        return dict(ctx=ctx, previous=previous, title=item["body"]["title"], reference=ref, proof=digest([row.id, uid, thread, ref, ctx["skill"], item["stamp"], previous]))


async def suggest(uid, body, limit):
    last = await recent(uid, body.thread, body.reference, limit, clear=body.clear)
    if not last:
        return None
    old = last["previous"]
    previous = dict(month=old["month"], companies=old["companies"], end_month=old.get("end_month"), comparison=old.get("comparison", ""))
    card = dict(title=last["title"], previous=old["month"], previous_end_month=old.get("end_month"))
    try:
        trial = change(body.text, **previous)
        if not trial and _FOLLOWUP.match(re.sub(r"^(?:那|再看|再查|看看)\s*", "", _normalize(body.text))):
            from .access import policy

            async with session()() as db:
                units = (await policy(db, uid, last["ctx"]["app"]))[1]
            trial = change(body.text, **previous, organizations=units, clarify_unknown=True)
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        # 待澄清时不发确认号。点选后重新识别组织并核对本人的实时范围。
        extra = exc.card if isinstance(exc, Clarification) else {}
        return dict(**card, month=old["month"], companies=[], proof="", state="clarify", reason=exc.detail, **extra)
    except ValidationError:
        return dict(**card, month=old["month"], companies=[], proof="", state="clarify", reason="请核对本次统计期间和比较方式。")
    if not trial:
        return None
    # 摘要只检测前后两次请求间的版本漂移。它不授予访问权，不能换会话使用。
    if body.adjusted is not None:
        if body.adjusted.mode != "live":
            expired()
        trial = body.adjusted
    from .assets import prepare
    from .availability import inspect_plans
    from .contracts import Blueprint

    ctx = last["ctx"]
    key = ctx["skill"].removeprefix("studio-")
    nonce = str(uuid4())
    async with session().begin() as db:
        item = await release.resolve(db, uid, ctx["app"], ctx["agent"], key)
        if item["stamp"] != old["stamp"]:
            expired()
        plans, scope = await prepare(db, uid, ctx["app"], Blueprint.model_validate(item["body"]).steps, trial)
        # 复用本次核验的计划和公司范围，逐月展示主期间及比较基期的关账证据。
        card["availability"] = (await inspect_plans(db, plans, trial)).model_dump()
        now = datetime.now(UTC)
        await db.execute(confirmations.delete().where(sa.or_(confirmations.c.expires_at <= now, confirmations.c.source_stamp == last["proof"])))
        try:
            await db.execute(confirmations.insert().values(id=nonce, app_id=ctx["app"], source_stamp=last["proof"], trial_stamp=trial_stamp(trial, scope), expires_at=now + timedelta(minutes=2)))
        except sa.exc.IntegrityError:
            expired()
    return dict(**card, month=trial.month, end_month=trial.end_month, comparison=trial.comparison, companies=trial.companies, proof=nonce, state="confirm", expires_seconds=120)


def trial_stamp(trial, scope):
    return digest([scope, trial.month, trial.end_month or trial.month, trial.comparison, sorted(set(trial.companies))])


async def confirm(uid, thread, reference, text, limit):
    from app.gateway.dispatching.engine import Choice

    parts = text.split(maxsplit=2)
    if len(parts) != 3:
        expired()
    last = await recent(uid, thread, reference, limit)
    if not last:
        expired()
    trial = parameters(parts[2], [])
    ctx = last["ctx"]
    from .assets import prepare
    from .contracts import Blueprint

    # 一次性条件确认只保存摘要，按账号、会话、版本、权限与查询条件原子消费。
    async with session().begin() as db:
        item = await release.resolve(db, uid, ctx["app"], ctx["agent"], ctx["skill"].removeprefix("studio-"))
        if item["stamp"] != last["previous"]["stamp"]:
            expired()
        _, scope = await prepare(db, uid, ctx["app"], Blueprint.model_validate(item["body"]).steps, trial)
        used = await db.execute(
            confirmations.delete().where(
                confirmations.c.id == parts[1], confirmations.c.app_id == ctx["app"], confirmations.c.source_stamp == last["proof"], confirmations.c.trial_stamp == trial_stamp(trial, scope), confirmations.c.expires_at > datetime.now(UTC)
            )
        )
        if used.rowcount != 1:
            expired()
    return Choice(
        agent=ctx["agent"],
        skill=ctx["skill"],
        app=ctx["app"],
        reference=last["reference"],
        user=uid,
        thread=thread,
        state="skill",
        tracked=True,
        operation="manual",
        inherited=True,
        depth=ctx.get("depth", 0) + 1,
        period=trial.month,
        continuation=(trial, last["previous"]["stamp"]),
    )
