"""普通聊天的候选选择。卡片只绑定本次请求，无执行权限。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field
from sqlalchemy.dialects import postgresql, sqlite

from app.enterprise.router_v3 import experimental, schemas
from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.applications import applications
from sinopharm.persistence.governance import now
from sinopharm.persistence.intelligence_router import choice_cards, choice_limits
from sinopharm.tools.dispatch_intent import classify

from . import engine, manager, runtime

REQUESTS_PER_MINUTE = 20
ACTIVE_CARDS = 5
CARD_TTL = 120


def actor_key(uid):
    return digest(["dispatch-choice", uid])


def active_cards(key):
    return sa.select(sa.func.count()).select_from(choice_cards).where(choice_cards.c.actor_key == key, choice_cards.c.expires_at > now(), choice_cards.c.binding != "")


async def admit(db, key):
    """使用共享数据库按账号串行计数，在计算业务候选前拒绝超配额请求。"""
    minute = int(now().timestamp()) // 60
    insert = (postgresql.insert if db.bind.dialect.name == "postgresql" else sqlite.insert)(choice_limits)
    expired = choice_limits.c.window_start < minute
    statement = insert.values(actor_key=key, window_start=minute, requests=1).on_conflict_do_update(
        index_elements=[choice_limits.c.actor_key],
        set_={"window_start": minute, "requests": sa.case((expired, 1), else_=choice_limits.c.requests + 1)},
        where=sa.or_(expired, choice_limits.c.requests < REQUESTS_PER_MINUTE),
    )
    if (await db.execute(statement)).rowcount != 1:
        raise HTTPException(429, "候选请求过于频繁，请稍后重试。", headers={"Retry-After": "60"})


class Prompt(Strict):
    thread: str = Field(default="", max_length=128)
    reference: str = Field(default="", max_length=256)
    text: str = Field(min_length=1, max_length=3000)
    refine: str = Field(default="", max_length=60)


def binding(card, uid, thread, text, reference, revision, agents):
    # 权限、目录、条件或选中的智能体有变化，旧选项立即失效。
    stamp = sorted((a.app, a.id, a.reference, a.name, a.signatures, a.skills, a.sources, a.joints, a.asset_views, a.joint_blocked) for a in agents)
    return digest([card, uid, thread, text.strip(), reference, revision, stamp])


def ranked(agents, text, choice, cfg):
    """有冻结校准时沿用完整集合。没有有效校准时只列相近的有效词面命中。"""
    if choice.options:
        return set(choice.options)
    if choice.routing_tier == "bge" or choice.state not in {"ambiguous", "skill_ambiguous"}:
        return set()
    rows = experimental.compare(agents, text, encoded=[], include_scores=True)
    if not rows or rows["unknown"]:
        return set()
    best = rows["score"]
    return {k for k, v in rows["all_scores"].items() if v > 0 and v >= best * 0.65 and best - v <= cfg.margin}


def describe(agent, skill, token):
    # 仅展示已授权的公开用途。普通技能没有统一的期间契约，不推测其导出或数据权限。
    studio = skill in agent.asset_views
    return dict(
        app=agent.app,
        agent=agent.name,
        skill=skill,
        title=agent.skills[skill][:500] or "未提供用途说明",
        period="指定统计月份或连续区间（最多 12 个月）" if studio else "按技能说明提供期间",
        actions="只读查询" if studio else "调用技能，数据权限另行核验",
        token=token,
    )


def stale():
    raise HTTPException(409, "候选已过期、已使用或权限发生变化，请重新提交原问题。")


def card_identity(token, uid):
    if not isinstance(token, str) or len(token) > 60:
        stale()
    card, _, index = token.partition(".")
    if len(card) != 36 or not index.isascii() or not index.isdigit():
        stale()
    owner = sa.or_(choice_cards.c.actor_key == actor_key(uid), choice_cards.c.actor_key.is_(None))
    live = sa.and_(owner, choice_cards.c.id == card, choice_cards.c.expires_at > now(), choice_cards.c.binding != "")
    return card, int(index), live


async def refine(request, body, uid, sf):
    """卡片依次从应用到目录再到待确认目标。每次换号，旧卡和并发请求不能复用。"""
    card, index, live = card_identity(body.refine, uid)
    async with sf() as db:
        if not await db.scalar(sa.select(choice_cards.c.id).where(live)):
            stale()
    text = body.text.strip()
    agents = await runtime.catalog(request, body.reference, (text,))
    async with sf.begin() as db:
        cfg, _, revision = await manager.policy(db)
        if not (cfg.enabled and cfg.chat_choices and cfg.auto_skills and (body.reference or cfg.auto_agents)):
            stale()
        previous = binding(card, uid, body.thread, text, body.reference, revision, agents)
        where = sa.and_(live, choice_cards.c.binding == previous, choice_cards.c.expires_at > now())
        members = await db.scalar(sa.select(choice_cards.c.members).where(where))
        if not members or index >= len(members) or not isinstance(members[index], dict):
            stale()
        entry = members[index]
        app = entry["app"]
        allowed = [a for a in agents if a.app == app and not a.joint_blocked and (not body.reference or a.reference == body.reference)]
        if entry["stage"] == "scope":
            stage = "catalog"
            rows = [(a, k) for a in allowed for k in sorted(a.skills)]
            new_members = [dict(stage=stage, app=app, agent=a.id, skill=k) for a, k in rows]
        elif entry["stage"] == "catalog":
            stage = "confirm"
            skill = entry["skill"]
            agent = manager.eligible(allowed, entry["agent"], skill, app)
            if not agent or not skill:
                stale()
            rows = [(agent, skill)]
            new_members = [[app, agent.id, skill, "supplement"]]
        else:
            stale()
        if not rows:
            stale()
        next_card = str(uuid4())
        updated = (
            choice_cards.update()
            .where(where, choice_cards.c.expires_at > now())
            .values(
                id=next_card,
                members=new_members,
                binding=binding(next_card, uid, body.thread, text, body.reference, revision, agents),
                expires_at=now() + timedelta(seconds=CARD_TTL),
            )
        )
        if (await db.execute(updated)).rowcount != 1:
            stale()
    return dict(stage=stage, expires_in=CARD_TTL, items=[describe(a, k, f"{next_card}.{i}") for i, (a, k) in enumerate(rows)])


async def offer(request, body, history_limit=None):
    text = body.text.strip()
    if not text or text.startswith("/") or engine.IGNORE.fullmatch(text) or classify(text).kind != "normal":
        # 已携带补选凭据的请求必须明确失败，不能被当作无需预览的普通新问题。
        if body.refine:
            stale()
        return None
    sf = database.require_session_factory()
    async with sf() as db:
        cfg, active, revision = await manager.policy(db)
    if not (cfg.enabled and cfg.chat_choices and cfg.auto_skills and (body.reference or cfg.auto_agents)):
        if body.refine:
            stale()
        return None
    uid = str(request.state.user.id)
    key = actor_key(uid)
    async with sf.begin() as db:
        await admit(db, key)
        already_open = not body.refine and await db.scalar(active_cards(key)) >= ACTIVE_CARDS
    if body.refine:
        return await refine(request, body, uid, sf)
    if already_open:
        return None
    # 预检不计入调度量、锚点命中或旁路数据，且不发起外部模型调用。
    agents = await runtime.catalog(request, body.reference, (text,))
    if any(a.joint_blocked or any(k in text for k in a.joints) for a in agents) or not any(a.skills for a in agents):
        return None
    choice = await runtime.plan(request, text, thread=body.thread, lock=body.reference, history_limit=history_limit, proposal=agents)
    if choice.version != active or choice.operation != "normal" or choice.exact or choice.inherited or choice.tasks or choice.invalid_plan or choice.state not in {"ambiguous", "skill_ambiguous", "unmatched", "agent"}:
        return None
    wanted = await asyncio.to_thread(ranked, agents, text, choice, cfg)
    # 已定位应用或专属助手时绝不扩展范围。自动调度尚未定位应用时，先由本人指定一个应用。
    available = [a for a in agents if a.skills and (not choice.app or choice.app == a.app) and (not body.reference or a.reference == body.reference)]
    if not available:
        return None
    choices = [(a, k) for a in available for k in sorted(a.skills) if a.id + "/" + k in wanted and (choice.state != "skill_ambiguous" or a.id == choice.agent)]
    if len(choices) == 1 and choice.routing_tier != "bge":
        choices = []
    apps = sorted({a.app for a in available})
    # 可执行条目沿用旧数组格式，应用入口和待复核条目为对象，不能作为执行令牌提交。
    members = [[a.app, a.id, k] for a, k in choices] + [dict(stage="scope", app=app) for app in apps]
    card = str(uuid4())
    bound = binding(card, uid, body.thread, text, body.reference, revision, agents)
    async with sf.begin() as db:
        # 计算候选时不持锁。写入前锁定同一配额行并复核在途卡片数与策略。
        updated = await db.execute(choice_limits.update().where(choice_limits.c.actor_key == key).values(requests=choice_limits.c.requests))
        if updated.rowcount != 1 or (await manager.policy(db))[2] != revision or await db.scalar(active_cards(key)) >= ACTIVE_CARDS:
            return None
        names = dict((await db.execute(sa.select(applications.c.id, applications.c.name).where(applications.c.id.in_(apps)))).tuples().all())
        await db.execute(choice_cards.insert().values(id=card, actor_key=key, outcome="issued" if cfg.collect_signals else "", binding=bound, members=members, expires_at=now() + timedelta(seconds=CARD_TTL)))
    scopes = [dict(app=app, name=names.get(app, app), token=f"{card}.{i}") for i, app in enumerate(apps, len(choices))]
    return dict(expires_in=CARD_TTL, scopes=scopes, items=[describe(a, k, f"{card}.{i}") for i, (a, k) in enumerate(choices)], can_continue=choice.state in {"agent", "unmatched"})


async def consume(request, text, thread, reference, token, *, use_history=True):
    if not text or text.startswith("/"):
        stale()
    sf = database.require_session_factory()
    uid = str(request.state.user.id)
    card, index, live = card_identity(token, uid)
    async with sf() as db:
        if not await db.scalar(sa.select(choice_cards.c.id).where(live)):
            stale()
    agents = await runtime.catalog(request, reference, (text,))
    async with sf.begin() as db:
        cfg, active, revision = await manager.policy(db)
        where = sa.and_(live, choice_cards.c.expires_at > now(), choice_cards.c.binding == binding(card, uid, thread, text, reference, revision, agents))
        items = await db.scalar(sa.select(choice_cards.c.members).where(where))
        if not cfg.enabled or not cfg.auto_skills or not cfg.chat_choices or not items or index >= len(items) or not isinstance(items[index], list):
            stale()
        app, aid, skill, *origin = items[index]
        a = manager.eligible(agents, aid, skill, app)
        if not a or a.joint_blocked or reference and a.reference != reference:
            stale()
        # 启用统计时保留匿名状态，立即清除绑定和选项。条件更新保证并发提交只接受一次。
        consume_row = choice_cards.update().values(binding="", members=[], actor_key=None, outcome="selected") if cfg.collect_signals else choice_cards.delete()
        if (await db.execute(consume_row.where(where, choice_cards.c.expires_at > now()))).rowcount != 1:
            stale()
    # 只替换业务目标，不替换原句、范围或用户。实际执行仍走服务层权限与工坊预检。
    selected = await asyncio.to_thread(engine.route, text, [a], locked=a.id)
    selected.agent, selected.app, selected.reference, selected.skill = a.id, a.app, a.reference, skill
    selected.user, selected.thread, selected.tracked, selected.version = uid, thread if use_history else "", True, active
    selected.state, selected.operation, selected.routing_tier = "skill", "selection", "supplement" if origin else "selection"
    selected.plan_json = schemas.from_choice(selected, agents, text).model_dump()
    if cfg.collect_signals and use_history and thread and cfg.history_limit:
        selected.signal_stamp = digest([uid, thread, text.strip(), a.signatures])
    return selected
