"""普通聊天的候选选择。卡片只绑定本次请求，无执行权限。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.enterprise.router_v3 import experimental, schemas
from app.gateway.applications.contracts import Strict
from app.gateway.data_sources import database
from app.gateway.organization.result_scope import digest
from deerflow.persistence.governance import now
from deerflow.persistence.intelligence_router import choice_cards
from deerflow.tools.dispatch_intent import classify

from . import engine, manager, runtime


class Prompt(Strict):
    thread: str = Field(default="", max_length=128)
    reference: str = Field(default="", max_length=256)
    text: str = Field(min_length=1, max_length=3000)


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


async def offer(request, body, history_limit=None):
    text = body.text.strip()
    if not text or text.startswith("/") or engine.IGNORE.fullmatch(text) or classify(text).kind != "normal":
        return None
    sf = database.require_session_factory()
    async with sf() as db:
        cfg, active, revision = await manager.policy(db)
    if not (cfg.enabled and cfg.chat_choices and cfg.auto_skills and (body.reference or cfg.auto_agents)):
        return None
    # 预检不计入调度量、锚点命中或旁路数据，且不发起外部模型调用。
    agents = await runtime.catalog(request, body.reference, (text,))
    if any(a.joint_blocked or any(k in text for k in a.joints) for a in agents) or sum(len(a.skills) for a in agents) < (1 if active else 2):
        return None
    choice = await runtime.plan(request, text, thread=body.thread, lock=body.reference, history_limit=history_limit, proposal=agents)
    if choice.version != active or choice.operation != "normal" or choice.exact or choice.inherited or choice.tasks or choice.state not in {"ambiguous", "skill_ambiguous"}:
        return None
    wanted = await asyncio.to_thread(ranked, agents, text, choice, cfg)
    choices = [(a, k) for a in agents for k in sorted(a.skills) if a.id + "/" + k in wanted and (choice.state != "skill_ambiguous" or a.id == choice.agent)]
    if not choices or len(choices) == 1 and choice.routing_tier != "bge":
        return None
    uid = str(request.state.user.id)
    card = str(uuid4())
    when = now()
    bound = binding(card, uid, body.thread, text, body.reference, revision, agents)
    async with sf.begin() as db:
        await db.execute(choice_cards.insert().values(id=card, outcome="issued" if cfg.collect_signals else "", binding=bound, members=[[a.app, a.id, k] for a, k in choices], expires_at=when + timedelta(seconds=120)))
    return dict(expires_in=120, items=[dict(agent=a.name, skill=k, title=a.skills[k][:100], token=f"{card}.{i}") for i, (a, k) in enumerate(choices)])


async def consume(request, text, thread, reference, token, *, use_history=True):
    def stale():
        raise HTTPException(409, "候选已过期、已使用或权限发生变化，请重新提交原问题。")

    if not isinstance(token, str) or len(token) > 60 or not text or text.startswith("/"):
        stale()
    card, _, index = token.partition(".")
    if len(card) != 36 or not index.isascii() or not index.isdigit():
        stale()
    sf = database.require_session_factory()
    uid = str(request.state.user.id)
    agents = await runtime.catalog(request, reference, (text,))
    async with sf.begin() as db:
        cfg, active, revision = await manager.policy(db)
        where = sa.and_(choice_cards.c.id == card, choice_cards.c.expires_at > now(), choice_cards.c.binding == binding(card, uid, thread, text, reference, revision, agents))
        items = await db.scalar(sa.select(choice_cards.c.members).where(where))
        if not cfg.enabled or not cfg.auto_skills or not cfg.chat_choices or not items or int(index) >= len(items):
            stale()
        app, aid, skill = items[int(index)]
        a = manager.eligible(agents, aid, skill, app)
        if not a or a.joint_blocked or reference and a.reference != reference:
            stale()
        # 启用统计时保留匿名状态，立即清除绑定和选项。条件更新保证并发提交只接受一次。
        consume_row = choice_cards.update().values(binding="", members=[], outcome="selected") if cfg.collect_signals else choice_cards.delete()
        if (await db.execute(consume_row.where(where, choice_cards.c.expires_at > now()))).rowcount != 1:
            stale()
    # 只替换业务目标，不替换原句、范围或用户。实际执行仍走服务层权限与工坊预检。
    selected = await asyncio.to_thread(engine.route, text, [a], locked=a.id)
    selected.agent, selected.app, selected.reference, selected.skill = a.id, a.app, a.reference, skill
    selected.user, selected.thread, selected.tracked, selected.version = uid, thread if use_history else "", True, active
    selected.state, selected.operation, selected.routing_tier = "skill", "selection", "selection"
    selected.plan_json = schemas.from_choice(selected, agents, text).model_dump()
    if cfg.collect_signals and use_history and thread and cfg.history_limit:
        selected.signal_stamp = digest([uid, thread, text.strip(), a.signatures])
    return selected
