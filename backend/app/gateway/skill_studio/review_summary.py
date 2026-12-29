"""只读工单摘要。绑定、审核与试跑证据各自限定到已获准的一页记录。"""

import sqlalchemy as sa
from pydantic import ValidationError

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.studio import events, reviews, trials

from .contracts import Blueprint
from .review_directory import load


def _checks(checks, body):
    # 单元格、原始状态、分组指纹、台账摘要和试跑凭据都不进入审核页面。
    if not isinstance(checks, list) or not checks or not all(isinstance(c, dict) and type(c.get("passed")) is bool for c in checks):
        return None
    if [c.get("month") for c in checks] != [case["month"] for case in body["cases"]]:
        return None
    allowed = {s["asset_id"] for s in body["steps"]}
    result = []
    for check in checks:
        summary = {"month": check["month"], "passed": check["passed"]}
        for key in ("compared", "matched", "missing"):
            if type(check.get(key)) is int and check[key] >= 0:
                summary[key] = check[key]
        if type(check.get("states_matched")) is bool:
            summary["states_matched"] = check["states_matched"]
        matched = check.get("matched_assets")
        if isinstance(matched, list) and all(isinstance(key, str) and key in allowed for key in matched):
            summary["matched_assets"] = matched
        result.append(summary)
    return result


async def _evidence(db, app, visible):
    if not visible:
        return
    # 申请只接受当时最新的本人真实试跑。按申请时间找候选，再以提交事件的摘要核对。
    # 批量查询避免每张工单回扫全部试跑记录，也不能拿申请之后的新试跑补历史证据。
    latest = (
        sa.select(trials.c.id)
        .where(trials.c.app_id == app, trials.c.version_id == reviews.c.version_id, trials.c.author == reviews.c.author, trials.c.mode == "live", trials.c.created_at <= reviews.c.created_at)
        .order_by(trials.c.created_at.desc())
        .limit(1)
        .correlate(reviews)
        .scalar_subquery()
    )
    query = (
        sa.select(reviews.c.id, reviews.c.version_id, events.c.details, trials.c.proof, trials.c.checks)
        .select_from(reviews)
        .join(events, sa.and_(events.c.target == reviews.c.id, events.c.actor == reviews.c.author, events.c.app_id == app, events.c.operation == "submit", events.c.outcome == "ok"))
        .outerjoin(trials, trials.c.id == latest)
        .where(reviews.c.app_id == app, reviews.c.id.in_(visible))
    )
    for rid, version, event, proof, checks in await db.execute(query):
        if not isinstance(event, dict) or event.get("version", version) != version:
            continue
        item = visible[rid]
        # 旧申请可能只有总数。缺失不代表对账数为零。
        if type(event.get("compared")) is int and event["compared"] >= 0:
            item["compared"] = event["compared"]
        if proof and event.get("version") == version and event.get("evidence") == digest([proof, checks]):
            summary = _checks(checks, item["body"])
            if summary:
                item["checks"] = summary


def _contents(row, body, directory):
    # 审核与发布角色可以复核本应用送审口径，但没有因此获得业务取数、组织明细或字段映射权限。
    projected = body.model_dump(include={"title", "purpose", "rules", "questions", "steps"})
    projected["cases"] = [dict(month=case.month, expected=case.expected) for case in body.cases]
    projected["references"] = [dict(edition=ref.edition) for ref in body.references]
    details = []
    for step in body.steps:
        data = directory.definitions.get((step.asset_id, step.version))
        if not data or "meaning" not in data["definition"] or "unit" not in data["mapping"]:
            details.append(None)
            continue
        definition = data["definition"]
        details.append(dict(definition=definition["meaning"], unit=data["mapping"]["unit"], require_balance=bool(definition.get("require_balance"))))
    return dict(
        body=projected,
        revision=row["revision"],
        automatic=row["automatic"],
        asset_names=[directory.label(step.asset_id, step.version) for step in body.steps],
        asset_details=details,
    )


async def summaries(db, app, rows, active, permitted):
    # 按当前指针对照。过滤或翻页不会漏掉已发布版，不回读未送审的私有修订。
    keys = set()
    for row in rows:
        binding = active.get((row["agent_id"], row["draft_id"]))
        if binding and not binding["revoked"] and binding["review_id"] != row["id"]:
            keys.add((binding["review_id"], row["agent_id"], row["draft_id"], row["author"]))
    history = []
    if keys:
        identity = sa.tuple_(reviews.c.id, reviews.c.agent_id, reviews.c.draft_id, reviews.c.author)
        history = (await db.execute(permitted.where(reviews.c.status == "published", identity.in_(keys)))).mappings().all()
    items = {row["id"]: row for row in [*rows, *history]}
    bodies = {}
    for rid, row in items.items():
        try:
            bodies[rid] = Blueprint.model_validate(row["body"])
        except ValidationError:
            # 不识别的历史结构也不能原样透传。
            continue
    directory = await load(db, app, [items[rid]["body"] for rid in bodies])
    visible = {rid: _contents(items[rid], body, directory) for rid, body in bodies.items()}
    previous = {(r["agent_id"], r["draft_id"], r["author"]): visible[r["id"]] for r in history if r["id"] in visible}
    result = {}
    for row in rows:
        if row["id"] not in visible:
            continue
        item = result[row["id"]] = dict(visible[row["id"]])
        binding = active.get((row["agent_id"], row["draft_id"]))
        base = previous.get((row["agent_id"], row["draft_id"], row["author"]))
        if not binding:
            item["baseline"] = None
        elif binding["review_id"] != row["id"] and base and not binding["revoked"]:
            item["baseline"] = dict(base, live=binding["enabled"])
    # 订阅仅支持本人读取。没有跨账号统计授权，不能将本人的数量当作绑定影响总数。
    await _evidence(db, app, result)
    return directory, result


def project(row, summary):
    # 只交付审批页需要的元数据。不可见时不能通过意见、规则或原始工单字段还原内容。
    data = {key: row[key] for key in ("id", "app_id", "draft_id", "created_at", "author", "agent_id", "revision", "automatic", "status")}
    if summary:
        return dict(data, **summary, reason=row["reason"])
    body = dict(title="受限申请", purpose="无法安全读取该版本，请复核申请。", steps=[], rules=[], questions=[], cases=[], references=[])
    return dict(data, body=body, reason="", content_restricted=True)
