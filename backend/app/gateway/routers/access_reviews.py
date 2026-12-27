"""个人会话仅提交服务器开放的申请项。管理路由另受管理后台会话依赖保护。"""

from datetime import date
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_current_user_from_request, get_user_repository
from app.gateway.organization import access_request_grants as single
from app.gateway.organization import access_requests as flow
from app.gateway.organization import access_timeline as timeline
from app.gateway.organization.controls import audit
from app.gateway.organization.management import check_account, regional
from app.gateway.routers.agents import _require_agents_api_enabled
from app.gateway.routers.auth import require_session_source
from app.gateway.routers.business_roles import _role_guard
from sinopharm.persistence.access_reviews import access_requests as tickets
from sinopharm.persistence.access_reviews import audit_readers
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import applications
from sinopharm.persistence.user.model import UserRow

personal = APIRouter(prefix="/api/v1/access-requests", dependencies=[Depends(require_session_source)], tags=["个人补权申请"])
admin = APIRouter()
system = [Depends(_role_guard)]


async def applicant(response: Response, user=Depends(get_current_user_from_request)):
    if user.disabled:
        raise HTTPException(403, "账号不可用")
    response.headers["Cache-Control"] = "private, no-store"
    return str(user.id)


@personal.get("")
async def my_requests(uid: str = Depends(applicant), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await flow.mine(db, uid)


@personal.post("/{key}")
async def submit_request(key: UUID, uid: str = Depends(applicant), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as db:
        return await flow.submit(db, uid, str(key))


@admin.get("/access-requests/options")
async def request_options(user_id: UUID, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await single.options(db, str(user_id), regional(request))


@admin.get("/access-requests")
async def queue(request: Request, user_id: UUID | None = None, offset: int = Query(0, ge=0), repo: SQLiteUserRepository = Depends(get_user_repository)):
    manager = regional(request)
    if manager and not user_id:
        raise HTTPException(403, "请在辖区账号内查看可委派申请")
    t = tickets.c
    query = (
        sa.select(t.id, t.user_id, t.label, t.status, t.outcome, t.created_at, t.plan, applications.c.name, UserRow.email, AgentRow.name.label("agent_name"), AgentRow.config)
        .select_from(tickets.outerjoin(applications, applications.c.id == t.app_id).outerjoin(UserRow, UserRow.id == t.user_id).outerjoin(AgentRow, AgentRow.id == t.agent_id))
        .where(t.user_id == str(user_id) if user_id else t.status == "pending")
        .order_by(t.created_at.desc(), t.id.desc())
        .offset(offset)
        .limit(50)
    )
    async with repo.session_factory() as db:
        if manager:
            await check_account(db, manager, str(user_id))
            query = query.where(t.token_version == UserRow.token_version, t.plan["kind"].as_string().in_(["role", "department"]), t.status.in_(["offered", "pending"]))
        output = []
        for row in (await db.execute(query)).mappings():
            if manager:
                try:
                    await single.delegated(db, manager, row["user_id"], single.from_row(row))
                except HTTPException as exc:
                    if exc.status_code in {403, 404, 409}:
                        continue
                    raise
            item = dict(row)
            item["agent_name"] = (item.pop("config") or {}).get("display_name") or item["agent_name"]
            output.append(item)
        return output


@admin.post("/access-requests")
async def open_request(body: flow.Offer | single.RoleOffer | single.DepartmentOffer, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    manager = regional(request)
    if isinstance(body, flow.Offer):
        await _role_guard(request)
        _require_agents_api_enabled()
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        await check_account(db, manager, str(body.user_id))
        return await flow.offer(db, str(request.state.user.id), body, manager)


@admin.post("/access-requests/{key}")
async def review_request(key: UUID, body: flow.Decision, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        return await flow.decide(db, str(request.state.user.id), str(key), body.action, regional(request), agent_guard=_require_agents_api_enabled)


class ReadAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@admin.put("/audit-readers/{user_id}", dependencies=system)
async def set_reader(user_id: UUID, body: ReadAccess, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    uid = str(user_id)
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        if body.enabled and not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid, UserRow.system_role == "regional_admin", UserRow.disabled.is_(False)).with_for_update()):
            raise HTTPException(409, "仅可向启用的分级管理员开放辖区审计")
        previous = await db.execute(audit_readers.delete().where(audit_readers.c.user_id == uid))
        if body.enabled:
            await db.execute(audit_readers.insert().values(user_id=uid))
        if bool(previous.rowcount) != body.enabled:
            actor = str(request.state.user.id)
            await audit(db, "辖区审计只读授权", uid, actor_id=actor, enabled=body.enabled)
            await timeline.record(db, actor, "辖区审计只读授权", [timeline.toggle(uid, "辖区审计", body.enabled)])
    return {"enabled": body.enabled}


@admin.get("/access-timeline")
async def access_history(
    request: Request,
    account: str = Query("", max_length=512),
    application: str = Query("", max_length=100),
    department: str = Query("", max_length=100),
    approval: str = Query("", max_length=36),
    start: date | None = None,
    end: date | None = None,
    offset: int = Query(0, ge=0),
    repo: SQLiteUserRepository = Depends(get_user_repository),
):
    async with repo.session_factory() as db:
        return await timeline.history(db, regional(request), account=account, application=application, department=department, approval=approval, start=start, end=end, offset=offset)
