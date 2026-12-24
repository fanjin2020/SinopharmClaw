"""跨应用并列查看。每侧独立授权、独立出具回执，禁止根据缺项填零或自动派生公式。"""

import asyncio
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import federation
from app.gateway.organization.result_scope import digest
from app.gateway.organization.writes import insert_unique
from sinopharm.persistence.applications import applications, member_apps
from sinopharm.persistence.governance import now
from sinopharm.persistence.studio import events

from . import assets, delivery, execution, release
from .access import deny, log, session
from .contracts import Blueprint, Key, Month, Strict, Trial


class Target(Strict):
    app: Key
    agent: Key
    key: Key


class Compare(Strict):
    left: Target
    right: Target
    month: Month


def eligible(body):
    return len(body.steps) == 1 and body.steps[0].group == "公司" and not body.steps[0].diagnostics and not body.steps[0].ranking and not body.steps[0].distribution and not body.steps[0].factor_asset


async def choices(uid):
    async with session()() as db:
        apps = dict((await db.execute(sa.select(applications.c.id, applications.c.name).where(applications.c.id.in_(member_apps(uid))))).all())
        return [
            dict(app=x["app_id"], agent=x["agent_id"], key=x["id"], title=" · ".join((apps[x["app_id"]], x["agent_name"], x["body"]["title"])))
            for x in await execution.catalog(db, uid, list(apps))
            if x["single_source"] and eligible(Blueprint.model_validate(x["body"]))
        ]


async def check(db, uid, t, trial):
    item = await release.resolve(db, uid, t.app, t.agent, t.key)
    body = Blueprint.model_validate(item["body"])
    if not eligible(body):
        raise HTTPException(422, "并列对比需要两个不同应用的单一公司分组技能，不支持排名截断。")
    plans, scope = await assets.prepare(db, uid, t.app, body.steps, trial)
    plan = plans[0]
    if plan.joint:
        raise HTTPException(422, "仅支持各自独立的单源指标。")
    await delivery.check(db, t.app, body, trial.month)
    return dict(
        stamp=item["stamp"],
        scope=scope,
        org=sorted(plan.scope.items()),
        nodes=sorted(plan.row.get("_department_ids", ())),
        name=plan.info["name"],
        unit=plan.info["unit"],
        source_id=plan.row["id"],
        metric=plan.plan.names[0],
        version=federation.signature(plan.row["published"]),
    )


def align(info, results):
    codes = [c for _, c in info[0]["org"]]
    rows = {code: [None, None] for code in codes}
    for n, result in enumerate(results):
        if sorted(codes) != sorted(result["companies"]):
            deny()
        for cell in result["cells"]:
            group = cell["group"]
            if not group and cell["state"] != "value":
                if cell["state"] == "pending":
                    for pair in rows.values():
                        pair[n] = dict(state="pending", value=None)
                continue
            if group not in rows or rows[group][n] is not None or cell["kind"] != "base" or cell["unit"] != info[n]["unit"]:
                raise HTTPException(409, "来源的公司编码、单位或口径无法对齐。")
            rows[group][n] = dict(state=cell["state"], value=cell["value"], id=cell["id"])
    return [dict(company=k, values=[x or dict(state="unavailable", value=None) for x in pair]) for k, pair in sorted(rows.items())]


def coverage(info, rows):
    """可比公司数按双方均有数值计算。拒绝比较时不披露任一侧的差集。"""
    left, right = info
    same = left["org"] == right["org"] and left["nodes"] == right["nodes"]
    if not same:
        return dict(same_scope=False)
    return dict(same_scope=True, companies=len(left["org"]), departments=len(left["nodes"]), comparable=sum(all(x["state"] == "value" for x in r["values"]) for r in rows))


async def checked_pair(db, uid, targets, trial):
    if targets[0].app == targets[1].app:
        raise HTTPException(422, "请选择属于不同应用的技能。")
    info = [await check(db, uid, t, trial) for t in targets]
    if info[0]["org"] != info[1]["org"] or info[0]["nodes"] != info[1]["nodes"]:
        raise HTTPException(403, "两侧授权范围不一致，未执行对比。")
    pair = digest(sorted((t.app, t.agent, t.key, i["stamp"]) for t, i in zip(targets, info, strict=True)))
    return info, pair


async def recent_count(db, uid, pair):
    return await db.scalar(sa.select(sa.func.count()).select_from(events).where(events.c.actor == uid, events.c.operation == "parallel", events.c.target == pair, events.c.created_at >= now() - timedelta(days=30)))


async def propose(uid, body):
    targets = tuple(sorted((body.left, body.right), key=lambda target: (target.app, target.agent, target.key)))
    async with session().begin() as db:
        info, pair = await checked_pair(db, uid, targets, Trial(month=body.month))
        if await recent_count(db, uid, pair) < 10:
            raise HTTPException(409, "近 30 天已核验对比不足十次，暂不能提交提案。")
        if info[0]["source_id"] == info[1]["source_id"]:
            raise HTTPException(422, "联合指标需要两个不同数据来源。")
        parts = [dict(label=label, app_id=t.app, source_id=i["source_id"], metric=i["metric"]) for label, t, i in zip("AB", targets, info, strict=True)]
        snapshots = {i["source_id"]: i["version"] for i in info}
        home = targets[0].app
        existing = await db.scalar(sa.select(events.c.id).where(events.c.operation == "joint-proposal", events.c.target == pair, events.c.app_id.in_([t.app for t in targets])).order_by(events.c.created_at, events.c.id).limit(1))
        if existing:
            return {"id": existing}
        key = str(uuid5(NAMESPACE_URL, f"studio-joint-proposal/{home}/{pair}"))
        # 只登记已发布口径及快照版本。提案无数值、公式、组织范围或授权信息。
        await insert_unique(db, events, [events.c.id], id=key, app_id=home, actor=uid, operation="joint-proposal", target=pair, outcome="pending", details=dict(parts=parts, snapshots=snapshots))
    return {"id": key}


def proposal_pending(aid):
    parties = events.c.details["parts"]
    visible = sa.or_(events.c.app_id == aid, parties[0]["app_id"].as_string() == aid, parties[1]["app_id"].as_string() == aid)
    return sa.and_(visible, events.c.operation == "joint-proposal", events.c.outcome == "pending")


async def proposals(db, aid, snapshots):
    stmt = sa.select(events.c.id, events.c.target, events.c.details).where(proposal_pending(aid)).order_by(events.c.created_at.desc(), events.c.id).limit(60)
    proposals_by_pair = {}
    for key, pair, details in await db.execute(stmt):
        proposals_by_pair.setdefault(pair, dict(id=key, parts=details["parts"], stale=any(snapshots.get(source) != version for source, version in details["snapshots"].items())))
    return list(proposals_by_pair.values())


async def consume(db, aid, key, parts, snapshots):
    where = sa.and_(proposal_pending(aid), events.c.id == key)
    item = (await db.execute(sa.select(events.c.target, events.c.details).where(where))).first()
    if not item or parts != item.details["parts"] or snapshots != item.details["snapshots"]:
        raise HTTPException(409, "提案口径已变化或已办理，请重新核对来源。")
    if not (await db.execute(events.update().where(proposal_pending(aid), events.c.target == item.target).values(outcome="draft"))).rowcount:
        raise HTTPException(409, "提案已办理，请刷新联合指标列表。")


async def compare(uid, body):
    targets = (body.left, body.right)
    trial = Trial(month=body.month)
    async with session()() as db:
        info, pair = await checked_pair(db, uid, targets, trial)
    # 等到两边全部结束。任一失败都不返回另一侧的结果。
    outputs = await asyncio.gather(*(execution.execute(uid, t.app, t.agent, t.key, trial, stamp=i["stamp"]) for t, i in zip(targets, info, strict=True)), return_exceptions=True)
    for item in outputs:
        if isinstance(item, BaseException):
            raise item
    rows = align(info, outputs)
    async with session().begin() as db:
        for n, t in enumerate(targets):
            if info[n] != await check(db, uid, t, trial) or outputs[n]["scope"] != info[n]["scope"]:
                deny()
        app = min(x.app for x in targets)
        await log(db, uid, app, "parallel", pair)
        count = await recent_count(db, uid, pair)
    return dict(month=body.month, rows=rows, coverage=coverage(info, rows), heads=[dict(name=x["name"], unit=x["unit"], proof=y["proof"][:16], citations=y["citations"]) for x, y in zip(info, outputs, strict=True)], suggest=count >= 10)
