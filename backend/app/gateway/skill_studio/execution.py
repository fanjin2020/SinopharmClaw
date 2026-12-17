"""工坊只提供可核验的业务事实。回答仍由智能体按已审技能生成。"""

import json
import re
from dataclasses import dataclass
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization import result_scope
from deerflow.config.agents_config import ASSIGNED_AGENT_PREFIX
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.studio import bindings

from . import assets, delivery, release
from .access import deny, log, session
from .contracts import Blueprint, Trial


async def catalog(db, uid, apps, *, automatic=False):
    if not apps:
        return []
    stmt = sa.select(bindings).where(bindings.c.app_id.in_(apps), bindings.c.enabled.is_(True))
    if automatic:
        from deerflow.persistence.studio import reviews

        stmt = stmt.join(reviews, reviews.c.id == bindings.c.review_id).where(reviews.c.automatic.is_(True))
    items = []
    for row in (await db.execute(stmt)).mappings():
        try:
            item = await release.resolve(db, uid, row["app_id"], row["agent_id"], row["draft_id"], automatic=automatic)
            agent = await db.get(AgentRow, row["agent_id"])
            ref = agent.name if agent.user_id == uid else ASSIGNED_AGENT_PREFIX + agent.id
            body = Blueprint.model_validate(item["body"])
            await delivery.check(db, row["app_id"], body)
        except HTTPException:
            continue
        items.append({**item, "reference": ref, "agent_name": agent.name, "app_id": row["app_id"], "skill": release.name(item["id"])})
    return items


async def manual(request, text, lock):
    from app.gateway.dispatching.engine import Choice
    from deerflow.persistence.applications import member_apps

    uid = str(request.state.user.id)
    skill = text.split()[0][1:]
    async with session()() as db:
        apps = list(await db.scalars(member_apps(uid)))
        choices = [c for c in await catalog(db, uid, apps) if c["skill"] == skill and (not lock or c["reference"] == lock)]
    if len(choices) != 1:
        raise HTTPException(403, "技能不可用或有多个目标，请在工坊选择已授权的智能体。")
    item = choices[0]
    return Choice(agent=item["agent_id"], skill=skill, app=item["app_id"], reference=item["reference"], user=uid, state="skill", tracked=True, operation="manual")


def parameters(text, labels):
    # 仅接受可无歧义还原的月份和显式公司编码。未识别的限定条件不能被丢弃。
    text = re.sub(r"^/studio-[\w-]+\s*", "", text.strip())
    months = list(re.finditer(r"(?<!\d)((?:19|20)\d{2})(?:年|-)?(1[0-2]|0?[1-9])月?(?!\d)", text))
    if len(months) != 1:
        raise HTTPException(422, "请指定一个明确的统计月份，例如 2026-01。")
    m = months[0]
    text = text[: m.start()] + " " + text[m.end() :]
    companies = re.findall(r"公司[=＝]([\w.-]+)", text)
    text = re.sub(r"公司[=＝][\w.-]+", " ", text)
    for label in sorted(labels, key=len, reverse=True):
        if not re.search(r"\d", label):
            text = text.replace(label, " ")
    if re.sub(r"请|为我|帮我|生成|出具|制作|查询|执行|运行|一份|的|报告|统计|汇总|[，。！？,?!\s]", "", text):
        raise HTTPException(422, "存在技能未定义的条件。请在工坊按月份和公司选择执行范围。")
    return Trial(month=f"{m[1]}-{int(m[2]):02d}", companies=companies)


async def execute(uid, app, agent, key, trial, *, export=False, stamp=None, automatic=False):
    if trial.mode != "live":
        deny()
    try:
        item = await release.bound(uid, app, agent, key, automatic=automatic)
        if stamp and stamp != item["stamp"]:
            deny()
        data = await assets.run(uid, app, Blueprint.model_validate(item["body"]), trial, export=export)
        fresh = await release.bound(uid, app, agent, key, automatic=automatic)
        if item["stamp"] != fresh["stamp"]:
            deny()
        data["proof"] = result_scope.digest([item["stamp"], data["proof"]])
        async with session().begin() as db:
            await log(db, uid, app, "execute", key, revision=item["revision"], cells=len(data["cells"]), agent=agent, automatic=automatic)
        return data
    except HTTPException as exc:
        async with session().begin() as db:
            await log(db, uid, app, "execute", key, str(exc.status_code), agent=agent)
        raise


@dataclass
class StudioRun:
    uid: str
    app: str
    agent: str
    key: str
    thread: str
    stamp: str
    trial: Trial
    automatic: bool
    guidance: str
    bindings: list
    plan: object
    receipt: str = ""
    run_id: str = ""

    @property
    def studio(self):
        return dict(key=self.key, agent=self.agent, stamp=self.stamp, month=self.trial.month)

    async def verify(self, content):
        if not self.receipt or self.receipt != content:
            return False
        try:
            await result_scope.authorize_history(self.thread, self.uid, run_id=self.run_id, required=True)
            return True
        except HTTPException:
            return False

    async def query(self, queries, run_id):
        failed = '{"error":"授权、步骤或证据核验未通过，请在业务工坊查看。"}'
        if not run_id or self.run_id or [q.step_id for q in queries] != [s.step_id for s in self.plan.steps] or any(q.action != "metric" for q in queries):
            return failed
        self.run_id = run_id
        try:
            await result_scope.authorize_history(self.thread, self.uid, run_id=run_id, required=True)
            data = await execute(self.uid, self.app, self.agent, self.key, self.trial, stamp=self.stamp, automatic=self.automatic)
            if len(data["cells"]) > 80 or any(c["state"] != "value" for c in data["cells"]):
                return failed
            blocks = [{"step_id": s.step_id, "data": {"cells": [{k: c[k] for k in ("id", "label", "group", "period", "unit", "value", "state")} for c in data["cells"] if c["id"].startswith(s.step_id + ".")]}} for s in self.plan.steps]
            self.receipt = json.dumps({"blocks": blocks, "references": data["citations"]}, ensure_ascii=False)
            if await self.verify(self.receipt):
                return self.receipt
        except HTTPException:
            pass
        self.receipt = ""
        return failed


async def prepare(choice, uid, thread, message):
    from deerflow.utils.messages import get_original_user_content_text

    key = choice.skill.removeprefix("studio-")
    auto = choice.operation != "manual"
    item = await release.bound(uid, choice.app, choice.agent, key, automatic=auto)
    async with session()() as db:
        agent = await db.get(AgentRow, choice.agent)
        ref = agent.name if uid == agent.user_id else ASSIGNED_AGENT_PREFIX + agent.id
    if ref != choice.reference:
        deny()
    body = Blueprint.model_validate(item["body"])
    # 待审样本不能提前参与意图匹配，也不能吞掉问题中的额外业务条件。
    from deerflow.persistence.intelligence_router import samples

    async with session()() as db:
        approved = list(await db.scalars(sa.select(samples.c.question).where(samples.c.approved.is_(True), samples.c.agent_id == choice.agent, samples.c.app_id == choice.app, samples.c.skill == choice.skill)))
    trial = parameters(get_original_user_content_text(message.content, message.additional_kwargs), [body.title, *approved])
    steps = [SimpleNamespace(step_id=f"s{i}") for i in range(1, len(body.steps) + 1)]
    guidance = json.dumps(dict(title=body.title, purpose=body.purpose, rules=body.rules, steps=[{"step_id": s.step_id, "action": "metric"} for s in steps]), ensure_ascii=False)
    return StudioRun(uid, choice.app, choice.agent, key, thread, item["stamp"], trial, auto, guidance, [(ref, choice.app, choice.skill, None)], SimpleNamespace(steps=steps))
