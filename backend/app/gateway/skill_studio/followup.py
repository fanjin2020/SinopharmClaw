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
from .slots import Clarification, ambiguous_organization, org_terms, parameters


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


def change(text, month, companies, *, organizations=(), end_month=None, comparison=""):
    """完整匹配限定语，防止把同比、多月或其他新条件静默丢弃。"""
    value = text.strip().rstrip("？?。！!").strip()
    value = re.sub(r"(?<=\d)\s+(?=[年月])|(?<=年)\s+(?=\d)", "", value)
    old = dict(month=month, end_month=end_month, companies=companies, comparison=comparison)
    # 仅覆盖本轮点明的条件。显式单月也要写入空结束月，不能按起始月相等推断继承。
    if compare := re.fullmatch(r"(?:那|再看|改为|换成|改成|再查|看看)?\s*(同比|环比|取消比较)(?:呢|怎么样)?", value):
        old["comparison"] = "" if compare[1] == "取消比较" else compare[1]
        return Trial(**old)
    if organizations and (org := re.fullmatch(r"(?:换成|改成|改为|只看)\s*(.{2,80})", value)):
        codes = org_terms(organizations).get(org[1], set())
        if len(codes) > 1:
            raise ambiguous_organization(org[1], codes)
        if codes:
            old["companies"] = sorted(codes)
            return Trial(**old)
    prefix = r"(?:那|换成|改成|改为|只看|再看|再查|看看)?\s*"
    suffix = r"\s*(?:[，,]?\s*公司[=＝]([\w.-]{1,64}?))?\s*(?:呢|怎么样|再来一次)?"
    part = r"(?:1[0-2]|0?[1-9]|十一|十二|[一二三四五六七八九十])月"
    if missing := re.fullmatch(prefix + rf"({part})(?:[至到~—-]{part})?" + suffix, value):
        raise Clarification("period", "请补充年份，确认要查询的统计期间。", term=missing[1])
    dated = rf"(?:19|20)\d{{2}}(?:年{part}|-\d{{1,2}})"
    interval = re.fullmatch(prefix + rf"({dated}\s*[至到~—-]\s*(?:{dated}|{part})|(?:19|20)\d{{2}}年(?:第?[一二三四1-4]季度|上半年|下半年|{part}))" + suffix, value)
    if interval:
        period = parameters(interval[1], [])
        old.update(month=period.month, end_month=period.end_month)
        if interval[2]:
            old["companies"] = [interval[2]]
        return Trial(**old)
    matched = re.fullmatch(
        prefix + r"(上一个统计月|上个月|上月|下一个统计月|下个月|下月|本月|这个月|同月|(?:19|20)\d{2}(?:年|-)?(?:1[0-2]|0?[1-9])月?)?" + suffix,
        value,
    )
    if not matched or not (matched[1] or matched[2]):
        return None
    if matched[2]:
        old["companies"] = [matched[2]]
    period = matched[1]
    if not period:
        return Trial(**old)
    if period.startswith(("上", "下")):
        index = int(month[:4]) * 12 + int(month[5:]) - 1 + (-1 if period.startswith("上") else 1)
        year, part = divmod(index, 12)
        if not 1900 <= year <= 2099:
            return None
        month = f"{year:04d}-{part + 1:02d}"
    elif period in ("本月", "这个月"):
        month = (datetime.now(UTC) + timedelta(hours=8)).strftime("%Y-%m")
    elif period != "同月":
        month = period[:4] + "-" + period[4:].strip("年月-").zfill(2)
    old.update(month=month, end_month=None)
    return Trial(**old)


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
    try:
        trial = change(body.text, **previous)
        if not trial and re.match(r"^(换成|改成|改为|只看)", body.text.strip()):
            from .access import policy

            async with session()() as db:
                units = (await policy(db, uid, last["ctx"]["app"]))[1]
            trial = change(body.text, **previous, organizations=units)
    except Clarification as exc:
        # 待澄清时不发确认号。点选后重新识别组织并核对本人的实时范围。
        return dict(title=last["title"], previous=old["month"], month=old["month"], companies=[], proof="", state="clarify", reason=exc.detail, **exc.card)
    except ValidationError as exc:
        raise HTTPException(422, "请核对本次统计期间和比较方式。") from exc
    if not trial:
        return None
    # 摘要只检测前后两次请求间的版本漂移。它不授予访问权，不能换会话使用。
    if body.adjusted is not None:
        if body.adjusted.mode != "live":
            expired()
        trial = body.adjusted
    from .assets import prepare
    from .contracts import Blueprint

    ctx = last["ctx"]
    key = ctx["skill"].removeprefix("studio-")
    nonce = str(uuid4())
    async with session().begin() as db:
        item = await release.resolve(db, uid, ctx["app"], ctx["agent"], key)
        if item["stamp"] != old["stamp"]:
            expired()
        _, scope = await prepare(db, uid, ctx["app"], Blueprint.model_validate(item["body"]).steps, trial)
        now = datetime.now(UTC)
        await db.execute(confirmations.delete().where(sa.or_(confirmations.c.expires_at <= now, confirmations.c.source_stamp == last["proof"])))
        try:
            await db.execute(confirmations.insert().values(id=nonce, app_id=ctx["app"], source_stamp=last["proof"], trial_stamp=trial_stamp(trial, scope), expires_at=now + timedelta(minutes=2)))
        except sa.exc.IntegrityError:
            expired()
    return dict(title=last["title"], previous=old["month"], month=trial.month, end_month=trial.end_month, comparison=trial.comparison, companies=trial.companies, proof=nonce, state="confirm", expires_seconds=120)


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
