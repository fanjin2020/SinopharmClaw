"""有效权限、变更审计和费用结算。仅挂载在管理后台的管理员会话路由下。"""

from typing import Annotated, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError

from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from app.gateway.deps import get_user_repository
from app.gateway.organization import access_diagnosis, billing
from app.gateway.organization.controls import audit, operator
from app.gateway.organization.management import check_account, managed_companies, regional
from app.gateway.routers.access_reviews import admin as review_router
from app.gateway.routers.business_roles import _role_guard
from app.gateway.routers.vendor_billing import router as vendor_billing_router
from sinopharm.persistence.access_reviews import audit_readers
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import agent_departments, app_agents, app_departments, app_users, applications, member_apps
from sinopharm.persistence.governance import audit_events, calls, prices, statements
from sinopharm.persistence.organization.access import department_ids, organization_user_grants
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.role_scope import assigned_roles
from sinopharm.persistence.user.model import UserRow

router = APIRouter()
router.include_router(review_router)
system = [Depends(_role_guard)]
router.include_router(vendor_billing_router, dependencies=system)


@router.get("/organization-impact/{unit_id}", dependencies=system)
async def organization_impact(unit_id: UUID, active: bool, parent: str = Query("", max_length=255), repo: SQLiteUserRepository = Depends(get_user_repository)):
    from app.gateway.organization.impact import preview

    async with repo.session_factory() as db:
        return await preview(db, str(unit_id), parent.strip(), active)


@router.get("/effective/{user_id}")
async def effective(user_id: UUID, request: Request, repo: SQLiteUserRepository = Depends(get_user_repository)):
    uid = str(user_id)
    manager = regional(request)
    async with repo.session_factory() as db:
        await check_account(db, manager, uid)
        row = await db.get(UserRow, uid)
        if not row:
            raise HTTPException(404, "账号不存在")
        active = not row.disabled and bool(await db.scalar(sa.select(employment_ok(uid))))
        scope = department_ids(uid)
        allowed = member_apps(uid)
        if manager:
            tree = managed_companies(manager)
            scope = scope.where(scope.selected_columns.id.in_(sa.select(tree.c.id)))
            allowed = allowed.where(applications.c.id.in_(member_apps(manager)))
        companies = (await db.execute(sa.select(Unit.code, Unit.name).where(Unit.id.in_(scope)).order_by(Unit.code))).mappings().all()
        items = []
        if active:
            for aid, name in await db.execute(sa.select(applications.c.id, applications.c.name).where(applications.c.id.in_(allowed)).order_by(applications.c.name)):
                direct = await db.scalar(sa.select(app_users.c.app_id).where(app_users.c.app_id == aid, app_users.c.user_id == uid))
                inherited = await db.scalar(sa.select(app_departments.c.app_id).where(app_departments.c.app_id == aid, app_departments.c.department_unit_id.in_(scope)).limit(1))
                if not direct and not inherited:
                    continue
                roles = list(await db.scalars(sa.select(business_roles.c.name).where(business_roles.c.id.in_(assigned_roles(uid, aid)))))
                link = app_agents.c
                assigned = sa.select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == uid)
                grouped = sa.select(agent_departments.c.agent_id).where(agent_departments.c.department_unit_id.in_(scope))
                agents = (
                    sa.select(AgentRow.name, AgentRow.config)
                    .join(app_agents, link.agent_id == AgentRow.id)
                    .where(link.app_id == aid, sa.or_(AgentRow.user_id == uid, link.all_members.is_(True), AgentRow.id.in_(assigned), AgentRow.id.in_(grouped)))
                )
                if manager:
                    from app.gateway.organization.management import managed_users

                    agents = agents.where(AgentRow.user_id.in_(managed_users(manager)))
                metrics = []
                if not manager:
                    # 显示经逐跳表授权与列用途过滤的结果。不为解释权限而执行任何业务查询。
                    from app.gateway.applications import catalog, runtime
                    from app.gateway.data_sources.access import business_access

                    _, _, sources = await runtime._policy(db, uid, aid)
                    # 按应用只复核一次人事、薪酬角色，不随字段数量重复查库。
                    people_allowed = await business_access(db, uid) if aid == "hr" else None
                    salary_allowed = await business_access(db, uid, payroll=True) if aid == "hr" else None
                    for src in sources:
                        pub = src.get("published") or {}
                        if not pub or not catalog.fresh_enough(src):
                            continue
                        for (table, col), actions in sorted(src["columns"].items()):
                            item = pub["tables"].get(table, {})
                            field = item.get("fields", {}).get(col, {})
                            if not actions or not item.get("enabled") or not field.get("enabled"):
                                continue
                            _, path = catalog.scope_path(pub["tables"], pub["relations"], table)
                            chain = {table, *[edge["right"] for edge in path]}
                            if not chain <= src["permissions"]:
                                continue
                            if src["config"].get("connection") == "system-hr":
                                if people_allowed is None:
                                    people_allowed = await business_access(db, uid)
                                    salary_allowed = await business_access(db, uid, payroll=True)
                                if "personnel_records" in chain and not people_allowed:
                                    continue
                                if "payroll_records" in chain and not salary_allowed:
                                    continue
                            metrics.append(dict(source=src["name"], name=field["label"], actions=sorted(actions), minimum=field.get("minimum", 1)))
                items.append(
                    dict(app=name, metrics=metrics, source="直接与部门继承" if direct and inherited else "直接授权" if direct else "部门继承", roles=roles, agents=[cfg.get("display_name") or key for key, cfg in await db.execute(agents)])
                )
        result = dict(active=active, companies=companies if active else [], applications=items, partial=bool(manager))
        reader = manager or uid
        result["audit_reader"] = bool(await db.scalar(sa.select(audit_readers.c.user_id).where(audit_readers.c.user_id == reader)))
        if not manager:
            result["regional_admin"] = row.system_role == "regional_admin"
            grant = organization_user_grants.c
            periods = sa.select(Unit.name, Unit.code, grant.include_descendants, grant.valid_until).join(organization_user_grants, grant.department_unit_id == Unit.id).where(grant.user_id == uid)
            result["grants"] = (await db.execute(periods.order_by(Unit.name))).mappings().all()
        return result


@router.get("/effective/{user_id}/diagnosis-options", dependencies=system)
async def diagnosis_options(user_id: UUID, app: str = Query("", max_length=100), agent: str = Query("", max_length=100), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return await access_diagnosis.options(db, str(user_id), app, agent)


@router.post("/effective/{user_id}/diagnosis", dependencies=system)
async def diagnose(
    user_id: UUID,
    request: Request,
    body: Annotated[access_diagnosis.MetricCheck | access_diagnosis.JointCheck | access_diagnosis.SkillCheck, Body(discriminator="kind")],
    repo: SQLiteUserRepository = Depends(get_user_repository),
):
    async with repo.session_factory.begin() as db:
        return await access_diagnosis.diagnose(db, str(request.state.user.id), str(user_id), body)


@router.get("/operations/metrics", dependencies=system)
async def operations_metrics():
    """仅系统管理员会话可查看进程级指标，避免向分级管理员展示全局运行情况。"""
    from app.gateway.operations import window

    return window.snapshot()


@router.get("/audit", dependencies=system)
async def events(q: str = Query("", max_length=100), offset: int = Query(0, ge=0), repo: SQLiteUserRepository = Depends(get_user_repository)):
    a = audit_events.c
    stmt = sa.select(audit_events).order_by(a.created_at.desc(), a.id.desc()).offset(offset).limit(50)
    if q.strip():
        stmt = stmt.where(sa.or_(*(x.contains(q.strip(), autoescape=True) for x in (a.actor, a.target, a.action))))
    async with repo.session_factory() as db:
        return (await db.execute(stmt)).mappings().all()


@router.get("/billing/calls/{run_id}", dependencies=system)
async def model_calls(run_id: str, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory() as db:
        return (await db.execute(sa.select(calls).where(calls.c.run_id == run_id).order_by(calls.c.created_at))).mappings().all()


@router.get("/billing", dependencies=system)
async def monthly(
    month: str = Query(pattern=billing.MONTH),
    page: int = Query(1, ge=1),
    review_page: int = Query(1, ge=1),
    state: Literal["all", "pending", "assigned"] = "all",
    search: str = Query("", max_length=80),
    repo: SQLiteUserRepository = Depends(get_user_repository),
):
    async with repo.session_factory() as db:
        return await billing.statement(db, month, page, review_page, state, search)


@router.post("/billing/prices", dependencies=system)
async def set_price(body: billing.Tariff, repo: SQLiteUserRepository = Depends(get_user_repository)):
    try:
        async with repo.session_factory.begin() as db:
            await repo._serialize_account_role_mutation(db)
            if await db.scalar(sa.select(statements.c.month).where(statements.c.month == body.month)):
                raise HTTPException(409, "不能更改已关账月份的费率")
            values = body.model_dump(exclude={"reference", "replaces"})
            previous = None
            if body.replaces:
                from uuid import uuid4

                match = sa.and_(prices.c.model == body.model, prices.c.month == body.month, prices.c.id == body.replaces)
                previous = (await db.execute(sa.select(prices).where(match))).mappings().first()
                if not previous or len(body.reference) < 3:
                    raise HTTPException(409, "请核对原费率版本并填写更正凭证。")
                # 已封存账期使用随账单保存的费率，新版本只影响未封存月份。
                if (await db.execute(prices.update().where(match).values(**values, id=str(uuid4())))).rowcount != 1:
                    raise HTTPException(409, "费率已变化，请重新核对。")
            else:
                await db.execute(prices.insert().values(**values))
            await audit(db, "更正费率" if previous else "登记费率", body.model, previous={k: str(v) for k, v in previous.items()} if previous else None, rate=body.model_dump(mode="json"))
    except IntegrityError:
        raise HTTPException(409, "该模型当月已登记费率，请勿重复录入") from None
    return {"success": True}


@router.post("/billing/review", dependencies=system)
async def review_charge(body: billing.Review | billing.Adjustment, repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        if isinstance(body, billing.Adjustment):
            return await billing.adjust(db, body, operator.get())
        return await billing.review(db, body, operator.get())


@router.post("/billing/close", dependencies=system)
async def settle(month: str = Query(pattern=billing.MONTH), repo: SQLiteUserRepository = Depends(get_user_repository)):
    async with repo.session_factory.begin() as db:
        await repo._serialize_account_role_mutation(db)
        report = await billing.close_month(db, month, operator.get())
        await audit(db, "月度关账", month, total_amount=report["total"], run_count=report["records"])
        return report


@router.get("/channel-deliveries", dependencies=system)
async def deliveries(page: Annotated[int, Query(ge=1)] = 1, state: Literal["all", "pending", "isolated"] = "all", search: Annotated[str, Query(max_length=128)] = ""):
    from app.channels.service import get_channel_service

    service = get_channel_service()
    enabled = bool(service and service.is_channel_enabled("github"))
    result = dict(service_running=bool(service and service.get_status()["service_running"]), enabled=enabled, writable=False)
    if not service or service.webhook_inbox is None:
        return result
    try:
        await service.webhook_inbox.check_storage()
        params = dict(page=page, state=state, search=search) if page != 1 or state != "all" or search else {}
        return dict(result, writable=True, **await service.webhook_inbox.overview(**params))
    except sa.exc.SQLAlchemyError:
        return result


@router.post("/channel-deliveries", dependencies=system)
async def resolve_delivery(
    delivery_id: str = Body(..., min_length=1, max_length=128), action: Literal["retry", "isolate", "clear"] = Body(...), confirmation: str = Body("", max_length=128), repo: SQLiteUserRepository = Depends(get_user_repository)
):
    from sinopharm.persistence.channel_webhook_inbox import ChannelWebhookInbox

    if action == "clear" and confirmation != delivery_id:
        raise HTTPException(422, "清理前请再次输入完整交付编号。")
    async with repo.session_factory.begin() as db:
        if not await ChannelWebhookInbox.resolve(db, delivery_id, action):
            raise HTTPException(409, "回调不存在、正在处理或状态已变化，请刷新。")
        await audit(db, "回调处置", delivery_id, operation=action)
    return {"ok": True}
