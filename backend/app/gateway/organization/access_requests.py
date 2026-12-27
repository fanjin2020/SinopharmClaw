"""每个申请只对应一项已开放的权限。审批时复核原目标，不自动取数。"""

from typing import Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.gateway.organization import access_diagnosis as diagnosis
from app.gateway.organization import access_request_grants as single
from app.gateway.organization.access_timeline import delta, record, toggle
from app.gateway.organization.controls import audit
from sinopharm.persistence.access_reviews import access_requests as tickets
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, applications, member_apps
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.user.model import UserRow

Plan = diagnosis.MetricCheck | diagnosis.JointCheck | diagnosis.SkillCheck


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    user_id: UUID
    app: str = Field(min_length=1, max_length=36)
    agent: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    plan: Plan | None = None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "reject", "withdraw"]


def eligible(uid):
    return sa.select(UserRow.token_version).where(UserRow.id == uid, UserRow.disabled.is_(False), employment_ok(uid))


async def usable(db, uid, app, agent):
    query = AgentGrantStore._for_recipient(sa.select(AgentRow.id), uid)
    return bool(await db.scalar(query.where(AgentRow.id == agent, app_agents.c.app_id == app)))


async def check(db, uid, app, agent, plan):
    if not await usable(db, uid, app, agent):
        return "agent_denied"
    if plan:
        return await diagnosis.check(db, uid, TypeAdapter(Plan).validate_python(plan), {})
    return "agent_ready"


async def log(db, actor, row, action, before, after, **extra):
    uid, app, key = row["user_id"], row["app_id"], row["id"]
    plan = row.get("plan") or {}
    scope = {"app_id": app or None, "approval": key}
    if plan.get("kind") == "department":
        scope["department_id"] = plan["department_id"]
    target = {k: plan[k] for k in ("role_id", "department_id", "include_descendants", "valid_until") if k in plan}
    await audit(db, action, uid, actor_id=actor, app_id=app or None, approval=key, **(target or {"agent_id": row["agent_id"]}), **extra)
    rows = [delta(uid, "补权申请", before, after, **scope)]
    if after == "已批准":
        if plan.get("kind") == "department":
            value = "含下级" if plan["include_descendants"] else "本部门"
            rows.append(delta(uid, "部门授权", "无", value + (" · 至 " + plan["valid_until"] if plan["valid_until"] else ""), **scope))
        elif plan.get("kind") == "role":
            rows.append(toggle(uid, "业务角色 · " + plan["name"], True, **scope))
        else:
            rows.append(toggle(uid, "智能体使用权 · " + row["label"], True, **scope))
    await record(db, actor, action, rows)


async def offer(db, actor, body, manager=None):
    if actor == str(body.user_id):
        raise HTTPException(403, "不能向本人开放申请")
    if isinstance(body, single.SingleItem):
        uid = str(body.user_id)
        token_version = await db.scalar(eligible(uid).with_for_update())
        if token_version is None:
            raise HTTPException(409, "账号或任职不可用")
        name, revision = await single.validate(db, manager, uid, body)
        plan = body.model_dump(mode="json", exclude={"user_id", "label"})
        plan["name"] = name
        # 复用目录目标列，类型前缀和服务端计划共同绑定对象，客户端不能指定其他写入项。
        target = body.kind + ":" + (plan.get("role_id") or plan["department_id"])
        return await create(db, actor, uid, plan.get("app", ""), target, body.label, token_version, revision, plan)
    if manager:
        raise HTTPException(403, "智能体使用权请转系统管理员")
    uid, aid, agent = str(body.user_id), body.app, body.agent
    if body.plan and (body.plan.app != aid or body.plan.agent != agent):
        raise HTTPException(422, "预检计划与申请目标不一致")
    version = await db.scalar(eligible(uid).with_for_update())
    allowed = member_apps(uid).where(applications.c.id == aid)
    target = diagnosis.agent_rows(aid).where(AgentRow.id == agent, AgentRow.user_id != uid)
    if version is None or not await db.scalar(allowed) or not await db.scalar(target) or await usable(db, uid, aid, agent):
        raise HTTPException(409, "请先核对应用成员、任职及智能体使用资格")
    revision = await db.scalar(sa.select(applications.c.revision).where(applications.c.id == aid))
    return await create(db, actor, uid, aid, agent, body.label, version, revision, body.plan.model_dump(mode="json") if body.plan else None)


async def create(db, actor, uid, aid, agent, label, version, revision, plan):
    t = tickets.c
    duplicate = sa.select(t.id).where(t.user_id == uid, t.agent_id == agent, t.status.in_(["offered", "pending"]))
    if await db.scalar(duplicate):
        raise HTTPException(409, "该账号已有同项申请，请先处理")
    row = dict(id=str(uuid4()), user_id=uid, app_id=aid, agent_id=agent, status="offered", label=label, token_version=version, revision=revision, plan=plan)
    await db.execute(tickets.insert().values(**row))
    await log(db, actor, row, "开放补权申请", "未开放", "可申请")
    return {"id": row["id"]}


def public(row, status):
    # 仅披露允许展示的申请别名，不返回真实资源、角色、计划或拒绝细节。
    result = dict(id=row["id"], label=row["label"], status=status)
    if single.kind(row) in {"role", "department"}:
        result.update({k: row["plan"][k] for k in ("kind", "include_descendants", "valid_until") if k in row["plan"]})
    return result


def current(uid):
    t = tickets.c
    kind = t.plan["kind"].as_string()
    linked = sa.exists(sa.select(app_agents.c.agent_id).where(app_agents.c.agent_id == t.agent_id, app_agents.c.app_id == t.app_id))
    return sa.and_(t.token_version == eligible(uid).scalar_subquery(), sa.or_(kind == "department", sa.and_(t.app_id.in_(member_apps(uid)), sa.or_(kind == "role", linked))))


async def mine(db, uid):
    t = tickets.c
    query = sa.select(tickets, current(uid).label("current")).where(t.user_id == uid).order_by(t.created_at.desc()).limit(100)
    result = []
    for row in (await db.execute(query)).mappings():
        status = row["status"]
        if status in {"approved", "offered", "pending"} and not row["current"]:
            status = "unavailable"
        elif status == "approved" and single.kind(row) in {"role", "department"}:
            if not await single.ready(db, row):
                status = "unavailable"
        elif status == "approved":
            outcome = await check(db, uid, row["app_id"], row["agent_id"], row["plan"])
            if outcome not in {"agent_ready", "plan_ready"}:
                status = "unavailable" if outcome == "agent_denied" else "limited"
        result.append(public(row, status))
    return result


async def submit(db, uid, key):
    t = tickets.c
    row = (await db.execute(sa.select(tickets).where(t.id == key, t.user_id == uid))).mappings().first()
    if not row:
        raise HTTPException(404, "未找到可申请项")
    # 部门展开会生成 WITH RECURSIVE，SQLite 对这类语句的 rowcount 可为 -1。
    # 只认本次条件更新真正返回的申请编号，拒绝重放和资格变化。
    changed = await db.scalar(tickets.update().where(t.id == key, t.user_id == uid, t.status == "offered", current(uid)).values(status="pending").returning(t.id))
    if changed != key:
        raise HTTPException(409, "申请已提交或不可用，请刷新")
    await log(db, uid, row, "提交补权申请", "可申请", "待系统管理员审批")
    return public(row, "pending")


async def decide(db, actor, key, action, manager=None, *, agent_guard=None):
    t = tickets.c
    expected = "offered" if action == "withdraw" else "pending"
    row = (await db.execute(sa.select(tickets).where(t.id == key, t.status == expected).with_for_update())).mappings().first()
    if not row:
        raise HTTPException(409, "申请已变化，请刷新")
    uid = row["user_id"]
    item = single.kind(row) in {"role", "department"}
    if manager:
        if not item:
            raise HTTPException(403, "智能体使用权请转系统管理员")
        await single.delegated(db, manager, uid, single.from_row(row))
    status = {"approve": "approved", "reject": "rejected", "withdraw": "withdrawn"}[action]
    outcome = None
    if action == "approve":
        if actor == uid:
            raise HTTPException(403, "不能批准本人的申请")
        version = await db.scalar(eligible(uid).with_for_update())
        if version != row["token_version"]:
            raise HTTPException(409, "账号身份或任职已变化，请重新开放申请")
        if item:
            outcome = await single.apply(db, manager, row)
        else:
            if agent_guard:
                agent_guard()
            outcome = await grant_agent(db, row)
    changed = await db.execute(tickets.update().where(t.id == key, t.status == expected).values(status=status, outcome=outcome))
    if not changed.rowcount:
        raise HTTPException(409, "申请已变化，请刷新")
    label = {"approve": "已批准", "reject": "已拒绝", "withdraw": "已撤回"}[action]
    await log(db, actor, row, "补权申请" + label, "可申请" if action == "withdraw" else "待系统管理员审批", label, diagnosis=outcome)
    return dict(status=status, outcome=outcome)


async def grant_agent(db, row):
    uid, app, agent = row["user_id"], row["app_id"], row["agent_id"]
    a = applications.c
    bumped = await db.execute(applications.update().where(a.id == app, a.enabled.is_(True), a.revision == row["revision"]).values(revision=a.revision + 1))
    target = diagnosis.agent_rows(app).where(AgentRow.id == agent, AgentRow.user_id != uid).with_for_update()
    if not bumped.rowcount or not await db.scalar(target) or not await db.scalar(member_apps(uid).where(a.id == app)) or await usable(db, uid, app, agent):
        raise HTTPException(409, "应用、账号或授权已变更，请拒绝过期申请后重新核对")
    await db.execute(agent_account_grants.insert().values(user_id=uid, agent_id=agent))
    outcome = await check(db, uid, app, agent, row["plan"])
    if outcome == "agent_denied":
        raise HTTPException(409, "使用资格预检失败，未写入授权")
    return outcome
