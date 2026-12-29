"""应用发布独立于个人技能文件。只替换经过审核的绑定指针，历史版本不被覆盖。"""

import json
import os
from collections import defaultdict
from itertools import batched
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.result_scope import digest
from app.gateway.organization.writes import insert_unique
from sinopharm.config.app_config import get_app_config
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.base import parse_agent_config
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import agent_departments, app_agents, member_apps
from sinopharm.persistence.studio import bindings, events, reviews, versions
from sinopharm.skills.mutations.assets import PackageFile, PackageSnapshot
from sinopharm.skills.mutations.scanner import CandidateScanner

from . import assets, workflow
from .access import deny, log, require, session
from .contracts import Blueprint, Trial
from .interview_sync import publication_conflicts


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


def studio_formats(cap):
    # 未配置格式名单时沿用工坊的四种交付。显式名单只能收窄，不能推导 HTML 权限。
    formats = list(cap.export_formats)
    if "export_formats" not in cap.model_fields_set:
        formats.append("html")
    return formats


async def targets(db, uid, app, *, all_agents=False, include_formats=False):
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
            if include_formats:
                result[row.id]["formats"] = studio_formats(cap)
    return result


async def audience_map(db, app, targets_by_id):
    if not targets_by_id:
        return {}
    users, departments = defaultdict(list), defaultdict(list)
    for ids in batched(targets_by_id, 900):
        for agent, uid in await db.execute(sa.select(agent_account_grants.c.agent_id, agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id.in_(ids))):
            users[agent].append(uid)
        for agent, dep in await db.execute(sa.select(agent_departments.c.agent_id, agent_departments.c.department_unit_id).where(agent_departments.c.agent_id.in_(ids))):
            departments[agent].append(dep)
    return {key: digest([app, target, sorted(users[key]), sorted(departments[key])]) for key, target in targets_by_id.items()}


async def audience(db, app, agent):
    target = (await targets(db, None, app, all_agents=True)).get(agent)
    if not target:
        deny()
    return (await audience_map(db, app, {agent: target}))[agent]


def _check_publication(body):
    # 已发布的旧版本仍可查询和停用。提交、批准或重新上线时再核对文案与实际步骤。
    conflicts = publication_conflicts(Blueprint.model_validate(body))
    if conflicts:
        raise HTTPException(422, " ".join(conflicts))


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
        _check_publication(row["body"])
        trial = await workflow.passed(db, row, uid, app)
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
        if trial["id"] != (await workflow.passed(db, row, uid, app))["id"]:
            workflow.conflict()
        # 申请固定到本次核验内容。审批人只看核对项数，不读取金额、分组或独立报表原文。
        await log(db, uid, app, "submit", rid, version=row["id"], evidence=digest([trial["proof"], trial["checks"]]), compared=sum(c.get("compared", 0) for c in trial["checks"]))
        return dict(id=rid, status="pending")


def tickets(app):
    return sa.select(reviews, versions.c.body, versions.c.revision, versions.c.digest).join(versions, versions.c.id == reviews.c.version_id).where(reviews.c.app_id == app)


async def queue(db, uid, app, grants, *, page=1, state="", search="", meta=None):
    from sinopharm.persistence.studio import drafts

    from . import review_summary

    permitted = tickets(app).join(drafts, drafts.c.id == reviews.c.draft_id).where(versions.c.app_id == app, versions.c.draft_id == reviews.c.draft_id, drafts.c.app_id == app, drafts.c.author == reviews.c.author)
    if not grants.intersection({"review", "publish"}):
        permitted = permitted.where(reviews.c.author == uid if "author" in grants else sa.false())

    result = []
    # 先按当前审批权限过滤再统计，避免普通作者从总数推断其他人的申请。
    stmt = permitted
    if state:
        stmt = stmt.where(reviews.c.status == state)
    if search.strip():
        term = search.strip()
        stmt = stmt.where(sa.or_(*(col.contains(term, autoescape=True) for col in (reviews.c.id, reviews.c.draft_id, reviews.c.agent_id))))
    if meta is not None:
        meta["count"] = await db.scalar(sa.select(sa.func.count()).select_from(stmt.subquery()))
    rows = (await db.execute(stmt.order_by(reviews.c.created_at.desc(), reviews.c.id.desc()).offset((page - 1) * 50).limit(50))).mappings().all()
    if not rows:
        return result
    targets_by_id = await targets(db, None, app, all_agents=True)
    selected = {item["agent_id"] for item in rows}
    scopes = await audience_map(db, app, {k: t for k, t in targets_by_id.items() if k in selected})
    pairs = sa.tuple_(bindings.c.agent_id, bindings.c.draft_id)
    query = sa.select(bindings).where(bindings.c.app_id == app, pairs.in_({(r["agent_id"], r["draft_id"]) for r in rows}))
    active = {(b["agent_id"], b["draft_id"]): b for b in (await db.execute(query)).mappings()}
    directory, summaries = await review_summary.summaries(db, app, rows, active, permitted)
    for item in rows:
        binding = active.get((item["agent_id"], item["draft_id"]))
        target = targets_by_id.get(item["agent_id"])
        current_binding = bool(binding and binding["review_id"] == item["id"])
        live = bool(current_binding and binding["enabled"] and not binding["revoked"])
        issue = ""
        if live:
            try:
                directory.verify(item["body"])
            except (HTTPException, ValueError, KeyError):
                issue = "资产、制度或已发布来源发生变化，请复核映射与版本。"
        result.append(
            dict(
                **review_summary.project(item, summaries.get(item["id"])),
                live=live,
                current_binding=current_binding,
                revoked=bool(binding and binding["revoked"]),
                issue=issue,
                epoch=binding["epoch"] if binding else 0,
                target=target and target["name"],
                everyone=bool(target and target["everyone"]),
                changed=not target or item["audience"] != scopes.get(item["agent_id"]),
                own=item["author"] == uid,
                separate_publisher_needed=os.getenv("SC_STUDIO_SEPARATE_REVIEWER") == "1" and item["reviewer"] == uid,
            )
        )
    return result


async def pointer(db, app, agent, key):
    return (await db.execute(sa.select(bindings).where(bindings.c.app_id == app, bindings.c.agent_id == agent, bindings.c.draft_id == key))).mappings().first()


async def propose(db, row):
    from app.gateway.dispatching import engine, manager
    from sinopharm.persistence.intelligence_router import samples

    skill = name(row["draft_id"])
    agent = engine.Agent(row["agent_id"], row["app_id"], "", "", {skill: row["body"]["title"]})
    conflicts = 0
    for question in row["body"]["questions"]:
        try:
            sample = manager.values_for(manager.Sample(question=question, agent_id=agent.id, skill=skill), [agent])
        except ValueError as exc:
            raise HTTPException(422, "调度问法未通过脱敏或意图校验，请修改后重新提交。") from exc
        if not await insert_unique(db, samples, [samples.c.fingerprint], **sample):
            conflicts += 1
    return conflicts


async def decide(uid, app, rid, decision, *, admin=False):
    op = decision.action
    closing = op in ("disable", "revoke")
    expected = {"approve": "pending", "reject": "pending", "publish": "approved", "rollback": "published"}
    async with session()() as db:
        await require(db, uid, app, "review" if op in ("approve", "reject") else "publish", admin)
        row = (await db.execute(tickets(app).where(reviews.c.id == rid))).mappings().first()
        if not row:
            deny()
        if not closing and row["author"] == uid:
            deny()
        if op == "publish" and row["reviewer"] == uid and os.getenv("SC_STUDIO_SEPARATE_REVIEWER") == "1":
            raise HTTPException(403, "请由不同于本次审核人的发布人发布。")
        if not closing and row["status"] != expected[op]:
            if op == "publish" and row["status"] == "published":
                return {"status": "published"}
            workflow.conflict()
    if op in ("approve", "publish", "rollback"):
        _check_publication(row["body"])
    if op in ("publish", "rollback") and await scan(row["body"], row["draft_id"]) != row["policy"]:
        raise HTTPException(409, "扫描策略已变化，需要重新提交。")
    key = row["draft_id"]
    agent = row["agent_id"]
    async with session().begin() as db:
        await require(db, uid, app, "review" if op in ("approve", "reject") else "publish", admin)
        if op != "reject" and not closing:
            if row["audience"] != await audience(db, app, agent):
                raise HTTPException(409, "智能体受众或能力已变化，请重新申请。")
            await verify_mapping(db, app, row["body"])
            if op != "rollback":
                version = await workflow.owned(db, row["author"], app, key, row["revision"], latest=True)
                trial = await workflow.passed(db, version, row["author"], app)
                evidence = await db.scalar(sa.select(events.c.details).where(events.c.app_id == app, events.c.operation == "submit", events.c.target == rid))
                if evidence and evidence.get("evidence") and evidence["evidence"] != digest([trial["proof"], trial["checks"]]):
                    raise HTTPException(409, "申请后的试跑数据或对账依据已改变，请重新提交审核。")

        status = {"approve": "approved", "reject": "rejected", "publish": "published"}.get(op)
        if status:
            values = {"status": status}
            if op != "publish":
                values.update(reviewer=uid, reason=decision.reason)
            change = await db.execute(reviews.update().where(reviews.c.id == rid, reviews.c.status == expected[op]).values(**values))
            if change.rowcount != 1:
                workflow.conflict()
        conflicts = 0
        if op in ("publish", "rollback") or closing:
            old = await pointer(db, app, agent, key)
            if (old["epoch"] if old else 0) != decision.epoch or closing and (not old or old["review_id"] != rid):
                workflow.conflict()
            if old and old["revoked"]:
                raise HTTPException(409, "该绑定已经安全撤销，请通过新技能发起审核。")
            if op == "disable" and not old["enabled"]:
                workflow.conflict()
            update = dict(review_id=rid, enabled=not closing, revoked=op == "revoke", epoch=decision.epoch + 1)
            if old:
                if (await db.execute(bindings.update().where(bindings.c.id == old["id"], bindings.c.epoch == decision.epoch).values(**update))).rowcount != 1:
                    workflow.conflict()
            elif not await insert_unique(db, bindings, [bindings.c.draft_id, bindings.c.agent_id], app_id=app, draft_id=key, agent_id=agent, **update):
                workflow.conflict()
            if op == "publish" and row["automatic"]:
                conflicts = await propose(db, row)
        await log(db, uid, app, op, rid, epoch=decision.epoch, conflicts=conflicts, reason=decision.reason)
        return {"status": status or op, "conflicts": conflicts}


async def verify_mapping(db, app, body):
    from .review_directory import load

    directory = await load(db, app, [body])
    directory.verify(body)


async def resolve(db, uid, app, agent, key, *, automatic=False, history=None):
    binding = await pointer(db, app, agent, key)
    if not binding or binding["revoked"] or (history is None and not binding["enabled"]):
        deny()
    target = (await targets(db, uid, app, include_formats=True)).get(agent)
    if not target:
        deny()
    review_id, epoch = binding["review_id"], binding["epoch"]
    if history is not None and "review_id" in history:
        # 已交付结果从记录的发布版本复核，同时复核当前调用人的权限和撤销状态。
        review_id, epoch = history["review_id"], history.get("release_epoch")
        if type(epoch) is not int or not 1 <= epoch <= binding["epoch"]:
            deny()
    elif history is not None and not binding["enabled"]:
        # 旧运行只保存印记。已退役指针仍可核对紧邻退役前的同一版本。
        epoch -= 1
    row = (await db.execute(tickets(app).where(reviews.c.id == review_id, reviews.c.agent_id == agent, reviews.c.draft_id == key, reviews.c.status == "published"))).mappings().first()
    if not row or history is None and (row["audience"] != await audience(db, app, agent) or automatic and not row["automatic"]):
        deny()
    body = Blueprint.model_validate(row["body"])
    from . import delivery

    if history is None:
        await delivery.check(db, app, body)
    elif body.references:
        from .compute import windows

        months, _ = windows(Trial(month=history["month"], end_month=history.get("end_month")))
        references = await delivery.directory(db, app, history=True)
        for month in months:
            delivery.check_references(references, body, month)
    plans, scope = await assets.prepare(db, uid, app, body.steps, Trial(month=body.cases[0].month))
    proof = digest([row["digest"], row["id"], scope, epoch])
    # 只在已完成当前账号授权编译后生成指标视图，未授权资产不进入调度索引。
    from app.gateway.applications import disclosure, metrics

    terms = []
    for plan in plans:
        terms.append(plan.info["name"])
        if not plan.joint:
            graph = metrics.Graph(plan.row["published"]["metrics"])
            terms.extend(metrics.terms(graph.items[plan.plan.names[0]]))
    return dict(
        id=key,
        agent_id=agent,
        revision=row["revision"],
        body=row["body"],
        stamp=proof,
        automatic=row["automatic"],
        single_source=len(plans) == 1 and not plans[0].joint,
        asset_view=" ".join(dict.fromkeys(terms))[:500],
        review_id=review_id,
        release_epoch=epoch,
        protected=any(floor > 1 for plan in plans for _, source, part in (plan.plan.inputs if plan.joint else [(None, plan.row, plan.plan)]) for _, floor, _ in disclosure.plan_leaves(source, part)),
        export_allowed=all(plan.plan.export and plan.info["allow_export"] for plan in plans),
        export_formats=target["formats"],
    )


async def bound(uid, app, agent, key, *, automatic=False):
    async with session()() as db:
        return await resolve(db, uid, app, agent, key, automatic=automatic)
