"""工坊接口严格区分会话、应用角色和目录维护权限。调用身份不可由请求体指定。"""

from typing import Annotated, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request, Response

from app.gateway.deps import is_admin_user
from app.gateway.dispatching.choices import Prompt as RoutePrompt
from app.gateway.routers.auth import require_session_source
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute
from app.gateway.skill_studio import access, assets, authoring, availability, delivery, execution, followup, handoff, parallel, release, workflow
from app.gateway.skill_studio.contracts import Apply, Asset, Blueprint, Decision, Download, Grant, Interview, Preview, Reference, Save, Trial
from sinopharm.persistence.applications import applications, member_apps
from sinopharm.persistence.studio import events


async def private(request: Request, response: Response):
    require_session_source(request)
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/v1/skill-studio", tags=["业务技能工坊"], dependencies=[Depends(private)], route_class=SensitiveInputRoute)
admin = [Depends(require_database_source_admin)]


def user(request):
    return str(request.state.user.id)


@router.get("")
async def applications_for_user(request: Request, home: bool = False):
    uid = user(request)
    system = await is_admin_user(request)
    async with access.session()() as db:
        stmt = sa.select(applications.c.id, applications.c.name).where(applications.c.enabled.is_(True))
        if not system:
            stmt = stmt.where(applications.c.id.in_(member_apps(uid)))
        apps = [dict(r) for r in (await db.execute(stmt.order_by(applications.c.name))).mappings()]
        result = {"admin": system, "apps": apps}
        if home:
            from app.gateway.skill_studio.home import directory

            result["home"] = await directory(db, uid, apps, system)
        return result


@router.post("/route-options")
async def route_options(request: Request, body: RoutePrompt):
    from app.gateway.dispatching.choices import offer
    from app.gateway.organization.runtime_policy import effective_preferences
    from app.gateway.routers.agents import _require_agents_api_enabled

    _require_agents_api_enabled()
    prefs = await effective_preferences(access.session(), request.state.user)
    return await offer(request, body, getattr(prefs, "chat_history_turns", None))


@router.post("/handoff")
async def preview_handoff(request: Request, body: handoff.Handoff):
    return await handoff.restore(user(request), body.token)


@router.post("/handoff/execute")
async def execute_handoff(request: Request, body: handoff.Handoff):
    return await handoff.restore(user(request), body.token, execute=True)


@router.post("/follow-up")
async def follow_up(request: Request, body: followup.FollowUp):
    from app.gateway.organization.runtime_policy import effective_preferences

    settings = await effective_preferences(access.session(), request.state.user)
    return await followup.suggest(user(request), body, getattr(settings, "chat_history_turns", None))


@router.post("/conditions")
async def initial_conditions(request: Request, body: followup.Initial):
    # 只预检明确点选的工坊技能，不把普通聊天送去二次分类。
    import re

    from fastapi import HTTPException

    command, _, message = body.text.strip().partition(" ")
    if not re.fullmatch(r"/studio-(?!confirm$)[\w-]{1,64}", command):
        raise HTTPException(422, "请重新选择工坊技能。")
    choice = await execution.manual(request, body.text, body.reference)
    item = await release.bound(user(request), choice.app, choice.agent, choice.skill.removeprefix("studio-"))
    async with access.session()() as db:
        units = (await access.policy(db, user(request), choice.app))[1]
    from app.gateway.skill_studio import slots
    from app.gateway.skill_studio.contracts import Blueprint

    card = dict(title=item["body"]["title"], month="", previous="", proof="", companies=[], command=command, options=[dict(name=o.name, code=o.code) for o in units[:1500]])
    if slots.STOP.search(message):
        return {"state": "cancelled"}
    try:
        trial, status = await slots.preflight(user(request), choice.app, Blueprint.model_validate(item["body"]), body.text, with_availability=True)
    except HTTPException as err:
        if err.status_code != 422:
            raise
        # 原词保留在浏览器供用户修订。尚未确认的条件不生成可执行查询。
        extra = err.card if isinstance(err, slots.Clarification) else {}
        if not message.strip() and extra.get("kind") == "period":
            return dict(**card, state="period", **extra)
        return dict(**card, state="clarify", reason=err.detail, **extra)
    card.update(state="confirm", month=trial.month, end_month=trial.end_month, companies=trial.companies, comparison=trial.comparison, availability=status.model_dump())
    return card


@router.get("/compare/options")
async def compare_options(request: Request):
    return await parallel.choices(str(request.state.user.id))


@router.post("/compare")
async def compare(request: Request, body: parallel.Compare):
    return await parallel.compare(str(request.state.user.id), body)


@router.post("/compare/proposal")
async def propose_joint(request: Request, body: parallel.Compare):
    return await parallel.propose(user(request), body)


@router.get("/{app}")
async def workspace(
    request: Request, app: str, review_page: Annotated[int, Query(ge=1)] = 1, review_state: Literal["", "pending", "approved", "published", "rejected", "revoked"] = "", review_search: Annotated[str, Query(max_length=100)] = ""
):
    uid = user(request)
    system = await is_admin_user(request)
    async with access.session()() as db:
        member = bool(await db.scalar(member_apps(uid).where(applications.c.id == app)))
        if not member and not system:
            access.deny()
        actor = await access.actions(db, uid, app, system)
        allowed = await access.policy(db, uid, app) if member else None
        author = "author" in actor and member
        items = await execution.catalog(db, uid, [app]) if member else []
        from app.gateway.dispatching import manager
        from app.gateway.skill_studio.home import with_usage

        policy, _, _ = await manager.policy(db)
        published = []
        for item in await with_usage(db, uid, items):
            body = item["body"]
            automatic = item["automatic"] and policy.enabled and policy.auto_skills and policy.auto_agents
            published.append({k: v for k, v in item.items() if k not in ("body", "review_id", "release_epoch", "export_allowed")} | {"title": body["title"], "purpose": body["purpose"], "charts": body["steps"], "auto_ready": automatic})
        activity = []
        review_meta = {"count": 0}
        if actor.intersection({"review", "publish"}):
            q = sa.select(events.c.created_at, events.c.operation, events.c.target, events.c.outcome).where(events.c.app_id == app).order_by(events.c.created_at.desc()).limit(60)
            activity = [dict(r) for r in (await db.execute(q)).mappings()]
        return dict(
            actions=sorted(actor if member else actor - {"author"}),
            assets=await assets.listing(db, uid, app) if author else [],
            companies=[dict(code=u.code, name=u.name) for u in allowed[1]] if allowed else [],
            agents=list((await release.targets(db, uid, app)).values()) if author else [],
            drafts=await workflow.mine(db, uid, app) if author else [],
            reviews=await release.queue(db, uid, app, actor, page=review_page, state=review_state, search=review_search, meta=review_meta) if actor else [],
            review_meta=review_meta,
            documents=await delivery.directory(db, app) if author or system else [],
            document_registry=await delivery.registry(db, app) if system else [],
            published=published,
            events=activity,
        )


@router.get("/{app}/registry", dependencies=admin)
async def registry(app: str):
    async with access.session()() as db:
        return await authoring.registry_view(db, app)


@router.post("/{app}/assets", dependencies=admin)
async def add_asset(request: Request, app: str, body: Asset, asset_id: str | None = None, expected: int = 0):
    return await assets.register(user(request), app, body, asset_id, expected)


@router.post("/{app}/assets/sync", dependencies=admin)
async def sync_assets(request: Request, app: str, include_stale: bool = True):
    return await assets.sync_published(user(request), app, include_stale=include_stale)


@router.get("/{app}/insights")
async def skill_insights(request: Request, app: str, days: int = 30):
    from datetime import UTC, datetime, timedelta

    import sqlalchemy as sa

    uid = user(request)
    is_admin = await is_admin_user(request)
    window_days = max(1, min(days, 90))
    since = datetime.now(UTC) - timedelta(days=window_days)
    async with access.session()() as db:
        stmt = sa.select(events.c.target, events.c.operation, events.c.actor, events.c.created_at).where(
            events.c.app_id == app,
            events.c.created_at >= since,
            events.c.operation.in_(("execute", "download")),
        )
        if not is_admin:
            from app.gateway.skill_studio.home import personal_activity

            await access.policy(db, uid, app)
            items = await execution.catalog(db, uid, [app])
            stmt = stmt.where(personal_activity(uid, items))
        rows = (await db.execute(stmt.order_by(events.c.created_at.desc()).limit(5000))).all()
    by_skill: dict[str, dict] = {}
    all_users: set[str] = set()
    total_runs = 0
    total_downloads = 0
    for target, op, actor, created_at in rows:
        bucket = by_skill.setdefault(target, {"runs": 0, "downloads": 0, "users": set(), "last_run_at": None})
        if actor:
            bucket["users"].add(actor)
            all_users.add(actor)
        stamp = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
        if op == "execute":
            bucket["runs"] += 1
            total_runs += 1
            if bucket["last_run_at"] is None:
                bucket["last_run_at"] = stamp
        elif op == "download":
            bucket["downloads"] += 1
            total_downloads += 1
    return {
        "days": window_days,
        "total_runs": total_runs,
        "total_downloads": total_downloads,
        "active_users": len(all_users),
        "skills": {
            key: {
                "runs": val["runs"],
                "downloads": val["downloads"],
                "unique_users": len(val["users"]),
                "last_run_at": val["last_run_at"],
            }
            for key, val in by_skill.items()
        },
    }


@router.post("/{app}/assets/{key}/{version}", dependencies=admin)
async def change_asset(request: Request, app: str, key: str, version: int, enabled: bool):
    await assets.toggle(user(request), app, key, version, enabled)
    return {"enabled": enabled}


@router.get("/{app}/roles", dependencies=admin)
async def studio_roles(app: str):
    async with access.session()() as db:
        return await access.roles(db, app)


@router.post("/{app}/roles/{role}", dependencies=admin)
async def change_role(request: Request, app: str, role: str, body: Grant):
    await access.grant(user(request), app, role, body.actions, body.expected)
    return {"saved": True}


@router.post("/{app}/documents", dependencies=admin)
async def update_document(request: Request, app: str, body: Reference, enabled: bool = True, archived: bool = False):
    await delivery.register(user(request), app, body, enabled, archived=archived)
    return {"saved": True}


@router.post("/{app}/availability")
async def check_availability(request: Request, app: str, body: availability.AvailabilityRequest) -> availability.Availability:
    return await availability.check(user(request), app, body, admin=await is_admin_user(request))


@router.post("/{app}/interview")
async def interview(request: Request, app: str, body: Interview):
    return await authoring.interview(user(request), app, body, admin=await is_admin_user(request))


@router.post("/{app}/drafts")
async def save(request: Request, app: str, body: Save):
    return await workflow.save(user(request), app, body.body, body.draft_id, body.revision, admin=await is_admin_user(request))


@router.get("/{app}/drafts/{key}/{revision}")
async def version(request: Request, app: str, key: str, revision: int):
    return await workflow.load(user(request), app, key, revision, admin=await is_admin_user(request))


@router.post("/{app}/drafts/{key}/{revision}/test")
async def preview(request: Request, app: str, key: str, revision: int, body: Preview):
    trial = Trial.model_validate(body.model_dump(exclude={"baselines", "regression"}))
    return await workflow.test(user(request), app, key, revision, trial, admin=await is_admin_user(request), baselines=body.baselines, regression=body.regression)


@router.post("/{app}/drafts/{key}/submit")
async def submit(request: Request, app: str, key: str, body: Apply):
    return await release.submit(user(request), app, key, body, admin=await is_admin_user(request))


@router.post("/{app}/reviews/{ticket}")
async def decide(request: Request, app: str, ticket: str, body: Decision):
    return await release.decide(user(request), app, ticket, body, admin=await is_admin_user(request))


@router.post("/{app}/published/{agent}/{key}/execute")
async def run(request: Request, app: str, agent: str, key: str, body: Trial):
    return await execution.execute(user(request), app, agent, key, body)


@router.post("/{app}/drafts/{key}/{revision}/download")
async def export_draft(request: Request, app: str, key: str, revision: int, body: Download):
    uid = user(request)
    system = await is_admin_user(request)
    row = await workflow.load(uid, app, key, revision, admin=system)

    async def refresh():
        return await workflow.test(uid, app, key, revision, body.trial, admin=system, export=True)

    return await delivery.download(uid, app, key, revision, Blueprint.model_validate(row["body"]), body, refresh)


@router.post("/{app}/published/{agent}/{key}/download")
async def export_live(request: Request, app: str, agent: str, key: str, body: Download):
    uid = user(request)
    item = await release.bound(uid, app, agent, key)

    async def refresh():
        return await execution.execute(uid, app, agent, key, body.trial, stamp=item["stamp"], export=True)

    result = await delivery.download(uid, app, key, item["revision"], Blueprint.model_validate(item["body"]), body, refresh)
    from app.gateway.dispatching.behavior import signal

    await signal(uid, "", "download", proof=body.proof, app=app, skill="studio-" + key, agent=agent)
    return result
