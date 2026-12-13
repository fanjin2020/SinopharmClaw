"""管理后台的公司范围智能体维护和 Token 用量，所有读取、保存都重新核对权限。"""

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_user_repository
from app.gateway.organization.management import managed_companies, managed_users, regional
from app.gateway.routers.agents import _require_agents_api_enabled
from app.gateway.routers.business_roles import _guard
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.organization.administration import usage
from deerflow.persistence.user.model import UserRow

router = APIRouter(prefix="/api/v1/admin", tags=["admin-users"], dependencies=[Depends(_guard)])
BEIJING = ZoneInfo("Asia/Shanghai")


def _agents(request):
    statement = select(AgentRow, UserRow.email).join(UserRow, UserRow.id == AgentRow.user_id)
    if uid := regional(request):
        statement = statement.where(AgentRow.user_id.in_(managed_users(uid)))
    return statement


@router.get("/agents")
async def list_managed_agents(request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    async with repo._sf() as session:
        rows = await session.execute(_agents(request).order_by(UserRow.email, AgentRow.name))
        return [
            {"id": row.id, "owner": email, "display_name": row.config.get("display_name") or row.name, "description": row.config.get("description") or "", "soul": row.soul or "", "updated_at": row.updated_at.isoformat()}
            for row, email in rows
        ]


class AgentEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=120)
    description: str = Field(max_length=4000)
    soul: str = Field(max_length=100000)
    updated_at: str


@router.put("/agents/{agent_id}")
async def edit_managed_agent(request: Request, agent_id: UUID, body: AgentEdit, repo: SQLiteUserRepository = Depends(get_user_repository)):
    _require_agents_api_enabled()
    if not body.display_name.strip():
        raise HTTPException(422, "智能体名称不能为空")
    async with repo._sf.begin() as session:
        await repo._serialize_account_role_mutation(session)
        result = await session.execute(_agents(request).where(AgentRow.id.in_([str(agent_id), agent_id.hex])).with_for_update())
        pair = result.first()
        if not pair:
            raise HTTPException(404, "智能体不存在或不在管理范围")
        row = pair[0]
        if row.updated_at.isoformat() != body.updated_at:
            raise HTTPException(409, "智能体已被修改，请重新打开")
        # 管理接口不接受创建者、工具、密钥、数据源及账号授权字段。
        row.config = {**row.config, "display_name": body.display_name.strip(), "description": body.description.strip()}
        row.soul = body.soul
    return {"success": True}


def _utc(value: date):
    return datetime.combine(value, time.min, BEIJING).astimezone(UTC)


@router.get("/token-usage")
async def token_usage(
    request: Request, q: str = Query("", max_length=120), start: date | None = None, end: date | None = None, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), repo: SQLiteUserRepository = Depends(get_user_repository)
):
    if end == date.max or (start and end and end < start):
        raise HTTPException(422, "请核对日期区间")
    t = usage.c
    where = []
    if uid := regional(request):
        # 使用发生时的公司快照，历史未知归属的记录仅系统管理员可见。
        scope = managed_companies(uid)
        where.append(t.company_id.in_(select(scope.c.id)))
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
    async with repo._sf() as session:
        totals = (await session.execute(summary)).mappings().one()
        records = (await session.execute(details)).mappings().all()
        items = []
        for record in records:
            entry = dict(record)
            for key in ("created_at", "login_at"):
                d = entry[key]
                if d:
                    entry[key] = (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(BEIJING).isoformat()
            items.append(entry)
        return {"summary": totals, "items": items}
