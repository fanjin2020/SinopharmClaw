"""工坊按已审技能执行查询，仅交付当前账号可核验的业务事实。"""

import json
from dataclasses import dataclass, field
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization import result_scope
from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.studio import bindings
from sinopharm.tools.skill_plan import STUDIO_CHAT_CELL_LIMIT, render_studio_report
from sinopharm.tools.studio_report import period_label

from . import assets, delivery, release
from .access import deny, log, session
from .contracts import Blueprint, Trial
from .interview_sync import execution_guidance
from .slots import parameters as parameters
from .slots import preflight


async def catalog(db, uid, apps, *, automatic=False):
    if not apps:
        return []
    stmt = sa.select(bindings).where(bindings.c.app_id.in_(apps), bindings.c.enabled.is_(True))
    if automatic:
        from sinopharm.persistence.studio import reviews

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
    from sinopharm.persistence.applications import member_apps

    uid = str(request.state.user.id)
    skill = text.split()[0][1:]
    async with session()() as db:
        apps = list(await db.scalars(member_apps(uid)))
        choices = [c for c in await catalog(db, uid, apps) if c["skill"] == skill and (not lock or c["reference"] == lock)]
    if len(choices) != 1:
        raise HTTPException(403, "技能不可用或有多个目标，请在工坊选择已授权的智能体。")
    item = choices[0]
    return Choice(agent=item["agent_id"], skill=skill, app=item["app_id"], reference=item["reference"], user=uid, state="skill", tracked=True, operation="manual")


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
        data["revision"] = item["revision"]
        data["title"] = item["body"]["title"]
        data["export_formats"] = [fmt for fmt in item["export_formats"] if fmt in fresh["export_formats"]] if data["export_allowed"] else []
        data["export_allowed"] = bool(data["export_formats"])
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
    trial: Trial = field(repr=False)
    automatic: bool
    guidance: str
    bindings: list
    plan: object
    review_id: str
    release_epoch: int
    receipt: str = ""
    run_id: str = ""
    scheduled_report: dict | None = None
    scheduled_scope: str | None = field(default=None, repr=False)

    @property
    def studio(self):
        snapshot = dict(key=self.key, agent=self.agent, stamp=self.stamp, month=self.trial.month, end_month=self.trial.end_month, review_id=self.review_id, release_epoch=self.release_epoch)
        if self.scheduled_report:
            snapshot["report"] = self.scheduled_report
        return snapshot

    async def verify(self, content):
        if not self.receipt or self.receipt != content:
            return False
        try:
            await result_scope.authorize_history(self.thread, self.uid, run_id=self.run_id, required=True, executing=True)
            return True
        except HTTPException:
            return False

    async def query(self, queries, run_id):
        failed = '{"error":"授权、步骤或证据核验未通过，请在业务工坊查看。"}'
        if not run_id or self.run_id or [q.step_id for q in queries] != [s.step_id for s in self.plan.steps] or any(q.action != "metric" for q in queries):
            return failed
        self.run_id = run_id
        try:
            await result_scope.authorize_history(self.thread, self.uid, run_id=run_id, required=True, executing=True)
            if self.scheduled_report and self.scheduled_report.get("scope_mode") == "fixed":
                from .subscriptions import check_run_scope

                async with session()() as db:
                    await check_run_scope(db, self)
            data = await execute(self.uid, self.app, self.agent, self.key, self.trial, stamp=self.stamp, automatic=self.automatic)
            if not data["cells"]:
                return failed
            if self.scheduled_report:
                from .subscriptions import verified

                await verified(self, data)
            if len(data["cells"]) > STUDIO_CHAT_CELL_LIMIT:
                from .handoff import save

                # 回执不携带业务条件、组织或单元格。交接存储不可用时停止，不能退回默认范围。
                try:
                    token = await save(self, data)
                except sa.exc.SQLAlchemyError:
                    return failed
                self.receipt = json.dumps({"overflow": {"handoff": token}})
                if await self.verify(self.receipt):
                    return self.receipt
                self.receipt = ""
                return failed
            # 保持聊天回执的证据字段白名单，不能把取数计划、来源或权限信息带入正文。
            visible_fields = ("id", "label", "group", "period", "unit", "value", "state", "version", "kind", "evidence", "method", "diagnostic_note", "net", "median", "mad", "threshold", "sample_size", "pending_reason")
            blocks = [
                {
                    "step_id": s.step_id,
                    "data": {"cells": [{k: c[k] for k in visible_fields if k in c} for c in data["cells"] if c["id"].startswith(s.step_id + ".")]},
                }
                for s in self.plan.steps
            ]
            answer = {"blocks": blocks, "references": data["citations"], "charts": data.get("charts", []), "verification_id": data["proof"][:16]}
            answer.update(title=data["title"], revision=data["revision"], period=period_label(data["cells"]), export_formats=[fmt for fmt in data["export_formats"] if fmt != "html"])
            self.receipt = json.dumps(answer, ensure_ascii=False)
            if await self.verify(self.receipt):
                from .followup import remember

                try:
                    if answer["export_formats"] and (report := render_studio_report(answer, [s.step_id for s in self.plan.steps])):
                        from sinopharm.tools.hr_routing import visible_text

                        await result_scope.record_studio_export(run_id, self.uid, self.stamp, visible_text(report), answer["charts"])
                        answer["export_allowed"] = True
                        self.receipt = json.dumps(answer, ensure_ascii=False)
                    await remember(self)
                    from sinopharm.persistence.intelligence_router import traces

                    async with session().begin() as db:
                        where = sa.and_(traces.c.id == run_id, traces.c.user_id == self.uid)
                        ctx = await db.scalar(sa.select(traces.c.context).where(where))
                        if ctx:
                            summary = dict(
                                periods=len({c["period"] for c in data["cells"]}), status=data["status"], proof=data["proof"][:16], receipt=result_scope.digest(data["proof"]), references=len(data["citations"]), cells=len(data["cells"])
                            )
                            await db.execute(traces.update().where(where).values(context={**ctx, "verified_delivery": summary}))
                except sa.exc.SQLAlchemyError:
                    # 上下文写入失败时仍可交付本轮已核验结果，下一轮需重新确认范围。
                    pass
                return self.receipt
        except HTTPException:
            pass
        self.receipt = ""
        return failed


async def prepare(choice, uid, thread, message):
    from sinopharm.utils.messages import get_original_user_content_text

    key = choice.skill.removeprefix("studio-")
    auto = choice.operation != "manual"
    item = await release.bound(uid, choice.app, choice.agent, key, automatic=auto)
    async with session()() as db:
        agent = await db.get(AgentRow, choice.agent)
        ref = agent.name if uid == agent.user_id else ASSIGNED_AGENT_PREFIX + agent.id
    if ref != choice.reference:
        deny()
    body = Blueprint.model_validate(item["body"])
    if getattr(choice, "continuation", None):
        trial, stamp = choice.continuation
        if stamp != item["stamp"]:
            deny()
    else:
        trial = await preflight(uid, choice.app, body, get_original_user_content_text(message.content, message.additional_kwargs))
    choice.period = trial.month
    steps = [SimpleNamespace(step_id=f"s{i}") for i in range(1, len(body.steps) + 1)]
    guidance = json.dumps(dict(**execution_guidance(body, trial.comparison), steps=[{"step_id": s.step_id, "action": "metric"} for s in steps]), ensure_ascii=False)
    return StudioRun(uid, choice.app, choice.agent, key, thread, item["stamp"], trial, auto, guidance, [(ref, choice.app, choice.skill, None)], SimpleNamespace(steps=steps), item["review_id"], item["release_epoch"])
