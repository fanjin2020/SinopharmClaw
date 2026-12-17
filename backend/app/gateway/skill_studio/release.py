"""应用发布独立于个人技能文件。只替换经过审核的绑定指针，历史版本不被覆盖。"""

import json
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from deerflow.config.app_config import get_app_config
from deerflow.persistence.agents.access_model import agent_account_grants
from deerflow.persistence.agents.base import parse_agent_config
from deerflow.persistence.agents.grants import AgentGrantStore
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import agent_departments, app_agents, member_apps
from deerflow.persistence.studio import bindings, reviews, versions
from deerflow.skills.mutations.assets import PackageFile, PackageSnapshot
from deerflow.skills.mutations.scanner import CandidateScanner

from . import assets, workflow
from .access import deny, log, require, session
from .contracts import Blueprint, Trial


def name(key):
    return "studio-" + key


async def scan(body, key):
    # 扫描和运行均从同一不可变结构生成内容。文件仅用于内存扫描，不进入个人技能目录。
    content = f"---\nname: {name(key)}\ndescription: 受控业务技能\n---\n" + json.dumps(body, ensure_ascii=False, sort_keys=True)
    snapshot = PackageSnapshot((PackageFile("SKILL.md", content.encode(), False),))
    try:
        result = await CandidateScanner(get_app_config).scan(snapshot, name(key))
    except TimeoutError as exc:
        raise HTTPException(503, "扫描超时，请重试。") from exc
    if result.decision != "allow":
        raise HTTPException(409, "未通过安全检查，请核对扫描服务和候选内容。" + result.reason_code)
    return result.policy_version


async def targets(db, uid, app, *, all_agents=False):
    stmt = sa.select(AgentRow, app_agents.c.all_members).join(app_agents, app_agents.c.agent_id == AgentRow.id).where(app_agents.c.app_id == app)
    if not all_agents:
        granted = AgentGrantStore._for_recipient(sa.select(AgentRow.id), uid).subquery()
        stmt = stmt.where(sa.or_(AgentRow.user_id == uid, AgentRow.id.in_(sa.select(granted.c.id))), sa.literal(app).in_(member_apps(uid)))
    result = {}
    for row, everyone in await db.execute(stmt):
        cfg = parse_agent_config(row.config or {}, row.name)
        cap = cfg.database_capabilities
        if cap.data_query and cap.skill_guidance:
            result[row.id] = dict(id=row.id, name=cfg.display_name or row.name, everyone=everyone, auto=cap.auto_route, owner=row.user_id)
    return result


async def audience(db, app, agent):
    target = (await targets(db, None, app, all_agents=True)).get(agent)
    if not target:
        deny()
    users = sorted(await db.scalars(sa.select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == agent)))
    companies = sorted(await db.scalars(sa.select(agent_departments.c.department_unit_id).where(agent_departments.c.agent_id == agent)))
    return digest([app, target, users, companies])


async def submit(uid, app, key, request, *, admin=False):
    async with session()() as db:
        await require(db, uid, app, "author", admin)
        old = (await db.execute(sa.select(reviews).where(reviews.c.author == uid, reviews.c.ticket == request.ticket))).mappings().first()
        row = await workflow.owned(db, uid, app, key, request.revision, latest=True)
        if old:
            if old["version_id"] != row["id"] or old["agent_id"] != request.agent_id or old["automatic"] != request.automatic:
                workflow.conflict()
            return dict(id=old["id"], status=old["status"])
        target = (await targets(db, uid, app)).get(request.agent_id)
        if not target or request.automatic and not target["auto"]:
            deny()
        await workflow.passed(db, row, uid, app)
        signature = await audience(db, app, request.agent_id)
    policy = await scan(row["body"], key)
    async with session().begin() as db:
        await require(db, uid, app, "author", admin)
        await workflow.owned(db, uid, app, key, request.revision, latest=True)
        if signature != await audience(db, app, request.agent_id):
            workflow.conflict()
        rid = str(uuid4())
        await db.execute(
            reviews.insert().values(
                id=rid, app_id=app, draft_id=key, version_id=row["id"], agent_id=request.agent_id, author=uid, audience=signature, status="pending", reviewer="", reason="", automatic=request.automatic, ticket=request.ticket, policy=policy
            )
        )
        await log(db, uid, app, "submit", rid, version=row["id"])
        return dict(id=rid, status="pending")


def tickets(app):
    return sa.select(reviews, versions.c.body, versions.c.revision, versions.c.digest).join(versions, versions.c.id == reviews.c.version_id).where(reviews.c.app_id == app)


async def queue(db, uid, app, grants):
    stmt = tickets(app)
    if not grants.intersection({"review", "publish"}):
        stmt = stmt.where(reviews.c.author == uid)
    targets_by_id = await targets(db, None, app, all_agents=True)
    from deerflow.persistence.studio import assets as definitions

    labels = {(asset, ver): spec["name"] for asset, ver, spec in await db.execute(sa.select(definitions.c.asset_id, definitions.c.version, definitions.c.definition).where(definitions.c.app_id == app))}
    result = []
    for item in (await db.execute(stmt.order_by(reviews.c.created_at.desc()).limit(200))).mappings():
        binding = await pointer(db, app, item["agent_id"], item["draft_id"])
        target = targets_by_id.get(item["agent_id"])
        live = bool(binding and binding["review_id"] == item["id"] and binding["enabled"])
        result.append(
            dict(
                **item,
                asset_names=[labels.get((s["asset_id"], s["version"]), "已失效") for s in item["body"]["steps"]],
                live=live,
                epoch=binding["epoch"] if binding else 0,
                target=target and target["name"],
                everyone=bool(target and target["everyone"]),
                changed=not target or item["audience"] != await audience(db, app, item["agent_id"]),
                own=item["author"] == uid,
            )
        )
    return result


async def pointer(db, app, agent, key):
    return (await db.execute(sa.select(bindings).where(bindings.c.app_id == app, bindings.c.agent_id == agent, bindings.c.draft_id == key))).mappings().first()


async def propose(db, row):
    from app.gateway.dispatching import engine, manager
    from deerflow.persistence.intelligence_router import samples

    skill = name(row["draft_id"])
    agent = engine.Agent(row["agent_id"], row["app_id"], "", "", {skill: row["body"]["title"]})
    conflicts = 0
    for question in row["body"]["questions"]:
        try:
            sample = manager.values_for(manager.Sample(question=question, agent_id=agent.id, skill=skill), [agent])
        except ValueError as exc:
            raise HTTPException(422, "调度问法未通过脱敏或意图校验，请修改后重新提交。") from exc
        if await db.scalar(sa.select(samples.c.id).where(samples.c.fingerprint == sample["fingerprint"])):
            conflicts += 1
            continue
        await db.execute(samples.insert().values(**sample))
    return conflicts


async def decide(uid, app, rid, decision, *, admin=False):
    op = decision.action
    expected = {"approve": "pending", "reject": "pending", "publish": "approved", "rollback": "published"}
    async with session()() as db:
        await require(db, uid, app, "review" if op in ("approve", "reject") else "publish", admin)
        row = (await db.execute(tickets(app).where(reviews.c.id == rid))).mappings().first()
        if not row:
            deny()
        if op != "disable" and row["author"] == uid:
            deny()
        if op != "disable" and row["status"] != expected[op]:
            if op == "publish" and row["status"] == "published":
                return {"status": "published"}
            workflow.conflict()
    if op in ("publish", "rollback") and await scan(row["body"], row["draft_id"]) != row["policy"]:
        raise HTTPException(409, "扫描策略已变化，需要重新提交。")
    key = row["draft_id"]
    agent = row["agent_id"]
    async with session().begin() as db:
        await require(db, uid, app, "review" if op in ("approve", "reject") else "publish", admin)
        if op not in ("reject", "disable"):
            if row["audience"] != await audience(db, app, agent):
                raise HTTPException(409, "智能体受众或能力已变化，请重新申请。")
            await verify_mapping(db, app, row["body"])
            if op != "rollback":
                version = await workflow.owned(db, row["author"], app, key, row["revision"], latest=True)
                await workflow.passed(db, version, row["author"], app)

        status = {"approve": "approved", "reject": "rejected", "publish": "published"}.get(op)
        if status:
            values = {"status": status}
            if op != "publish":
                values.update(reviewer=uid, reason=decision.reason)
            change = await db.execute(reviews.update().where(reviews.c.id == rid, reviews.c.status == expected[op]).values(**values))
            if change.rowcount != 1:
                workflow.conflict()
        conflicts = 0
        if op in ("publish", "rollback", "disable"):
            old = await pointer(db, app, agent, key)
            if (old["epoch"] if old else 0) != decision.epoch or op == "disable" and (not old or old["review_id"] != rid):
                workflow.conflict()
            update = dict(review_id=rid, enabled=op != "disable", epoch=decision.epoch + 1)
            if old:
                if (await db.execute(bindings.update().where(bindings.c.id == old["id"], bindings.c.epoch == decision.epoch).values(**update))).rowcount != 1:
                    workflow.conflict()
            else:
                await db.execute(bindings.insert().values(app_id=app, draft_id=key, agent_id=agent, **update))
            if op == "publish" and row["automatic"]:
                conflicts = await propose(db, row)
        await log(db, uid, app, op, rid, epoch=decision.epoch, conflicts=conflicts, reason=decision.reason)
        return {"status": status or op, "conflicts": conflicts}


async def verify_mapping(db, app, body):
    from deerflow.persistence.studio import assets as registry

    from .contracts import Asset
    from .delivery import check

    await check(db, app, Blueprint.model_validate(body))
    for step in body["steps"]:
        data = (await db.execute(sa.select(registry).where(registry.c.app_id == app, registry.c.asset_id == step["asset_id"], registry.c.version == step["version"], registry.c.enabled.is_(True)))).mappings().first()
        if not data:
            deny()
        meta = data["mapping"]
        spec = Asset(**data["definition"], **{k: meta[k] for k in ("source_id", "metric", "joint_id", "person_key") if k in meta})
        if digest(await assets.mapping(db, app, spec)) != data["signature"]:
            assets.stale()


async def resolve(db, uid, app, agent, key, *, automatic=False):
    binding = await pointer(db, app, agent, key)
    if not binding or not binding["enabled"] or agent not in await targets(db, uid, app):
        deny()
    row = (await db.execute(tickets(app).where(reviews.c.id == binding["review_id"], reviews.c.status == "published"))).mappings().first()
    if not row or row["audience"] != await audience(db, app, agent) or automatic and not row["automatic"]:
        deny()
    body = Blueprint.model_validate(row["body"])
    from .delivery import check

    await check(db, app, body)
    _, scope = await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month))
    proof = digest([row["digest"], row["id"], scope, binding["epoch"]])
    return dict(id=key, agent_id=agent, revision=row["revision"], body=row["body"], stamp=proof, automatic=row["automatic"])


async def bound(uid, app, agent, key, *, automatic=False):
    async with session()() as db:
        return await resolve(db, uid, app, agent, key, automatic=automatic)
