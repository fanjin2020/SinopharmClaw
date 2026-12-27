"""管理后台的部门范围智能体维护和 Token 用量，所有读取、保存都重新核对权限。"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import defer

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_user_repository
from app.gateway.organization import access_timeline, releases
from app.gateway.organization.controls import audit
from app.gateway.organization.management import managed_companies, managed_users, regional
from app.gateway.persistent_writes import run_drained_write
from app.gateway.routers.agents import _delete_agent_with_memory_cancel, _require_agents_api_enabled, _require_owned_agent_name
from app.gateway.routers.business_roles import _guard, _role_guard
from app.gateway.routers.governance import router as governance_router
from sinopharm.config.agents_config import AgentDisplayName
from sinopharm.persistence.agents.audience import AudiencePatch
from sinopharm.persistence.agents.grants import AgentGrantStore, InvalidGrantAccounts
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, applications
from sinopharm.persistence.governance import versions
from sinopharm.persistence.organization.administration import usage
from sinopharm.persistence.user.model import UserRow

router = APIRouter(prefix="/api/v1/admin", tags=["admin-users"], dependencies=[Depends(_guard)])
router.include_router(governance_router)
BEIJING = ZoneInfo("Asia/Shanghai")


def _agents(request):
    statement = (
        select(AgentRow, UserRow.email, app_agents.c.app_id, applications.c.name, app_agents.c.all_members)
        .join(UserRow, UserRow.id == AgentRow.user_id)
        .outerjoin(app_agents, app_agents.c.agent_id == AgentRow.id)
        .outerjoin(applications, applications.c.id == app_agents.c.app_id)
    )
    if uid := regional(request):
        statement = statement.where(AgentRow.user_id.in_(managed_users(uid)))
    return statement


@router.get("/agents")
async def list_managed_agents(request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory() as session:
        rows = await session.execute(_agents(request).options(defer(AgentRow.soul)).order_by(UserRow.email, AgentRow.name))
        return [
            {
                "id": row.id,
                "app_id": app_id,
                "app_name": app_name,
                "all_members": all_members,
                "follow_up": row.config.get("database_follow_up_context", True),
                "owner": email,
                "display_name": row.config.get("display_name") or row.name,
                "description": row.config.get("description") or "",
                "updated_at": row.updated_at.isoformat(),
            }
            for row, email, app_id, app_name, all_members in rows
        ]


class AgentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: AgentDisplayName = Field(min_length=1)
    description: str = Field(max_length=4000)
    soul: str = Field(max_length=100000)
    follow_up: bool = True


class AgentEdit(AgentBody):
    updated_at: str
    draft: bool = False


class NewAgent(AgentBody):
    app_id: str = Field(min_length=1, max_length=36)


class GrantPatch(AudiencePatch):
    app_id: str
    revision: int
    all_members: bool = False


class GrantBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str
    revision: int
    user_ids: list[UUID]
    company_ids: list[UUID]
    all_members: bool = False


def _settings(body):
    if not body.display_name.strip():
        raise HTTPException(422, "请填写智能体名称")
    return dict(display_name=body.display_name.strip(), description=body.description.strip(), database_follow_up_context=body.follow_up)


@router.post("/agents", status_code=201, dependencies=[Depends(_role_guard)])
async def new_agent(request: Request, body: NewAgent, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    uid = str(request.state.user.id)
    key = uuid4().hex
    name = "sc-" + key
    config = _settings(body)
    async with repo.session_factory.begin() as session:
        # 同一事务创建智能体并归入应用。默认指定名单为空，绝不自动发布给全员。
        await _bump(session, body.app_id)
        session.add(AgentRow(id=key, name=name, user_id=uid, config=config, soul=body.soul))
        await session.flush()
        await session.execute(app_agents.insert().values(agent_id=key, app_id=body.app_id, all_members=False))
    return {"id": key}


async def _bump(db, aid, revision=None):
    a = applications.c
    stmt = applications.update().where(a.id == aid)
    if revision is not None:
        stmt = stmt.where(a.revision == revision)
    if not (await db.execute(stmt.values(revision=a.revision + 1))).rowcount:
        raise HTTPException(409, "应用不存在或已修改，请刷新")


@router.put("/agents/{agent_id}/grants", dependencies=[Depends(_role_guard)])
async def grant_agent(agent_id: UUID, body: GrantBody | GrantPatch, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory.begin() as db:
        await _bump(db, body.app_id, body.revision)
        agent = await db.scalar(select(AgentRow).where(AgentRow.id.in_([str(agent_id), agent_id.hex])).with_for_update())
        if not agent:
            raise HTTPException(404, "找不到智能体")
        link = app_agents.c
        old = await db.scalar(select(link.app_id).where(link.agent_id == agent.id))
        if old and old != body.app_id:
            raise HTTPException(409, "智能体已属于其他应用")
        if old:
            await db.execute(app_agents.update().where(link.agent_id == agent.id).values(all_members=body.all_members))
        else:
            await db.execute(app_agents.insert().values(agent_id=agent.id, app_id=body.app_id, all_members=body.all_members))
        try:
            previous = await access_timeline.recipients(db, agent.id)
            if isinstance(body, GrantPatch):
                users, departments = await db.run_sync(AgentGrantStore.apply_delta, agent.id, agent.user_id, body.delta)
            else:
                users = sorted({str(v) for v in body.user_ids} - {agent.user_id})
                departments = sorted({str(v) for v in body.company_ids})
                await db.run_sync(AgentGrantStore.write_lists, agent.id, users, departments)
            await audit(db, "分配智能体", agent.id, app_id=body.app_id, all_members=body.all_members, account_ids=users, department_ids=departments)
            await access_timeline.agent_changes(db, body.app_id, agent.id, previous, users)
        except InvalidGrantAccounts as exc:
            raise HTTPException(422, str(exc)) from None
    return {"success": True}


@router.delete("/agents/{agent_id}", dependencies=[Depends(_role_guard)])
async def delete_managed_agent(request: Request, agent_id: UUID, updated_at: str, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory() as session:
        record = (await session.execute(_agents(request).where(AgentRow.id.in_([str(agent_id), agent_id.hex])))).first()
        if not record:
            raise HTTPException(404, "智能体已不存在")
        agent = record[0]
        if agent.updated_at.isoformat() != updated_at:
            raise HTTPException(409, "智能体已被修改，请重新确认")
        _require_owned_agent_name(agent.name)
        owner, name = agent.user_id, agent.name
    # 与原智能体删除功能共用记忆清理。按稳定主键复核，防止同名重建时误删。
    result = await run_drained_write("删除后台智能体", _delete_agent_with_memory_cancel, (), name, owner, agent.id, agent.updated_at)
    if result != "deleted":
        raise HTTPException(409, "智能体已变化，请刷新后再试")
    return {"success": True}


@router.put("/agents/{agent_id}")
async def edit_managed_agent(request: Request, agent_id: UUID, body: AgentEdit, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory.begin() as session:
        await repo._serialize_account_role_mutation(session)
        result = await session.execute(_agents(request).where(AgentRow.id.in_([str(agent_id), agent_id.hex])).with_for_update(of=AgentRow))
        pair = result.first()
        if not pair:
            raise HTTPException(404, "智能体不存在或不在管理范围")
        row = pair[0]
        if row.updated_at.isoformat() != body.updated_at:
            raise HTTPException(409, "智能体已被修改，请重新打开")
        # 管理接口不接受创建者、工具、密钥、数据源及账号授权字段。
        selected = await releases.audience(session, row.id)
        review = bool(body.draft or (regional(request) and (selected["all_members"] or selected["users"] or selected["companies"])))
        await releases.publish(session, row, {**releases.snapshot(row), "settings": _settings(body), "soul": body.soul}, draft=review)
    return {"success": True, "pending": review}


@router.get("/agents/{agent_id}/editor")
async def editor(agent_id: UUID, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory() as db:
        row = await db.scalar(_agents(request).where(AgentRow.id.in_([str(agent_id), agent_id.hex])))
        if not row:
            raise HTTPException(404, "找不到智能体")
        history = []
        if not regional(request):
            for v in (await db.execute(select(versions).where(versions.c.agent_id == row.id).order_by(versions.c.created_at.desc()).limit(30))).mappings():
                history.append(dict(id=v["id"], status=v["status"], actor=v["actor"], created_at=v["created_at"], title=v["snapshot"]["settings"].get("display_name")))
        return dict(soul=row.soul, updated_at=row.updated_at.isoformat(), versions=history)


@router.get("/agents/{agent_id}/versions/{key}", dependencies=[Depends(_role_guard)])
async def preview_version(agent_id: UUID, key: UUID, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory() as db:
        v = await db.scalar(select(versions.c.snapshot).where(versions.c.id == str(key), versions.c.agent_id.in_([str(agent_id), agent_id.hex])))
        if not v:
            raise HTTPException(404, "版本不存在")
        return v


@router.post("/agents/{agent_id}/versions/{key}", dependencies=[Depends(_role_guard)])
async def release_agent(agent_id: UUID, key: UUID, updated_at: str, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        row = await db.scalar(_agents(request).where(AgentRow.id.in_([str(agent_id), agent_id.hex])).with_for_update(of=AgentRow))
        if not row or row.updated_at.isoformat() != updated_at:
            raise HTTPException(409, "版本已变化，请刷新")
        await releases.apply_version(db, row, str(key))
        return {"success": True}


def _utc(value: date):
    return datetime.combine(value, time.min, BEIJING).astimezone(UTC)


@router.get("/token-usage")
async def token_usage(
    request: Request,
    group_by: Literal["company", "account", "detail"] = "detail",
    company_id: str | None = None,
    user_id: str | None = None,
    q: str = Query("", max_length=120),
    start: date | None = None,
    end: date | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    repo: SQLiteUserRepository = Depends(get_user_repository),
):
    if end == date.max or (start and end and end < start):
        raise HTTPException(422, "请核对日期区间")
    t = usage.c
    where = []
    if uid := regional(request):
        # 使用发生时的公司快照，历史未知归属的记录仅系统管理员可见。
        scope = managed_companies(uid)
        where.append(t.department_id.in_(select(scope.c.id)))
    for key, col in [(company_id, t.company_id), (user_id, t.user_id)]:
        if key is not None:
            where.append(col == key if key else col.is_(None))
    if start:
        where.append(t.created_at >= _utc(start))
    if end:
        where.append(t.created_at < _utc(end + timedelta(days=1)))
    account = func.coalesce(t.account, UserRow.email)
    if term := q.strip():
        from sqlalchemy import or_

        where.append(or_(*(field.contains(term, autoescape=True) for field in (account, t.employee_name, t.company_name, t.company_code, t.employee_code, t.model_name))))
    source = usage.outerjoin(UserRow, UserRow.id == t.user_id)
    summary = (
        select(func.count().label("records"), func.count(func.distinct(t.user_id)).label("users"), *(func.coalesce(func.sum(t[key]), 0).label(key) for key in ("total_tokens", "total_input_tokens", "total_output_tokens", "llm_call_count")))
        .select_from(source)
        .where(*where)
    )
    details = select(usage, account.label("account_label")).select_from(source).where(*where).order_by(t.created_at.desc(), t.run_id.desc()).offset(offset).limit(limit)
    async with repo.session_factory() as session:
        totals = (await session.execute(summary)).mappings().one()
        if group_by != "detail":
            # 必须在公司和时间过滤之后、分页之前聚合，未采集归属的历史记录单独成组。
            by_company = group_by == "company"
            key = t.company_id if by_company else t.user_id
            # 同一行提取名称、编码，避免改名或调动后各字段分别取最大值。
            rank = func.row_number().over(partition_by=key, order_by=(t.created_at.desc(), t.run_id.desc())).label("n")
            latest = select(key.label("subject"), t.company_name, t.company_code, account.label("account_label"), t.employee_name, rank).select_from(source).where(*where).subquery()
            names = [] if by_company else [func.count(func.distinct(t.company_id)).label("companies")]
            groups = summary.add_columns(key, *names, func.max(t.created_at).label("last_used")).group_by(key).subquery()
            total = await session.scalar(select(func.count()).select_from(groups))
            labels = [latest.c.company_name, latest.c.company_code] if by_company else [latest.c.account_label, latest.c.employee_name]
            page = select(groups, *labels).join(latest, latest.c.subject.is_not_distinct_from(groups.c[key.name])).where(latest.c.n == 1).order_by(groups.c.total_tokens.desc(), groups.c[key.name]).offset(offset).limit(limit)
            return {"summary": totals, "items": (await session.execute(page)).mappings().all(), "total": total}
        records = (await session.execute(details)).mappings().all()
        items = []
        for record in records:
            entry = dict(record)
            for key in ("created_at", "login_at"):
                d = entry[key]
                if d:
                    entry[key] = (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(BEIJING).isoformat()
            items.append(entry)
        return {"summary": totals, "items": items, "total": totals["records"]}
