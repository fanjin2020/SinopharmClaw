"""工坊接口严格区分会话、应用角色和目录维护权限。调用身份不可由请求体指定。"""

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request, Response

from app.gateway.deps import is_admin_user
from app.gateway.routers.auth import require_session_source
from app.gateway.routers.database_sources import require_database_source_admin
from app.gateway.sensitive_input import SensitiveInputRoute
from app.gateway.skill_studio import access, assets, authoring, delivery, execution, release, workflow
from app.gateway.skill_studio.contracts import Apply, Asset, Blueprint, Decision, Download, Grant, Interview, Reference, Save, Trial
from deerflow.persistence.applications import applications, member_apps
from deerflow.persistence.studio import events


async def private(request: Request, response: Response):
    require_session_source(request)
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/v1/skill-studio", tags=["业务技能工坊"], dependencies=[Depends(private)], route_class=SensitiveInputRoute)
admin = [Depends(require_database_source_admin)]


def user(request):
    return str(request.state.user.id)


@router.get("")
async def applications_for_user(request: Request):
    uid = user(request)
    system = await is_admin_user(request)
    async with access.session()() as db:
        stmt = sa.select(applications.c.id, applications.c.name).where(applications.c.enabled.is_(True))
        if not system:
            stmt = stmt.where(applications.c.id.in_(member_apps(uid)))
        return {"admin": system, "apps": [dict(r) for r in (await db.execute(stmt.order_by(applications.c.name))).mappings()]}


@router.get("/{app}")
async def workspace(request: Request, app: str):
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
        published = [{k: v for k, v in item.items() if k != "body"} | {"title": item["body"]["title"], "purpose": item["body"]["purpose"], "charts": item["body"]["steps"]} for item in items]
        activity = []
        if actor.intersection({"review", "publish"}):
            q = sa.select(events.c.created_at, events.c.operation, events.c.target, events.c.outcome, events.c.details).where(events.c.app_id == app).order_by(events.c.created_at.desc()).limit(60)
            activity = [dict(r) for r in (await db.execute(q)).mappings()]
        return dict(
            actions=sorted(actor if member else actor - {"author"}),
            assets=await assets.listing(db, uid, app) if author else [],
            companies=[dict(code=u.code, name=u.name) for u in allowed[1]] if allowed else [],
            agents=list((await release.targets(db, uid, app)).values()) if author else [],
            drafts=await workflow.mine(db, uid, app) if author else [],
            reviews=await release.queue(db, uid, app, actor) if actor else [],
            documents=await delivery.directory(db, app) if author or system else [],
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


@router.post("/{app}/assets/{key}/{version}", dependencies=admin)
async def change_asset(request: Request, app: str, key: str, version: int, enabled: bool):
    await assets.toggle(user(request), app, key, version, enabled)
    return {"enabled": enabled}


@router.post("/{app}/roles/{role}", dependencies=admin)
async def change_role(request: Request, app: str, role: str, body: Grant):
    await access.grant(user(request), app, role, body.actions)
    return {"saved": True}


@router.post("/{app}/documents", dependencies=admin)
async def update_document(request: Request, app: str, body: Reference, enabled: bool = True):
    await delivery.register(user(request), app, body, enabled)
    return {"saved": True}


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
async def preview(request: Request, app: str, key: str, revision: int, body: Trial):
    return await workflow.test(user(request), app, key, revision, body, admin=await is_admin_user(request))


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

    return await delivery.download(uid, app, key, item["revision"], Blueprint.model_validate(item["body"]), body, refresh)
