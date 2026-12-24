"""制度只做有版本的引用。导出由服务端重新执行，禁用客户端自传正文与长期下载链接。"""

import asyncio
import re
from decimal import Decimal

import sqlalchemy as sa
from fastapi import HTTPException, Response

from app.gateway.organization.result_scope import digest
from app.gateway.organization.writes import insert_unique
from app.gateway.report_export import MEDIA_TYPES, render_report
from sinopharm.persistence.studio import documents

from .access import deny, log, session


async def directory(db, app, *, history=False):
    allowed = documents.c.enabled.is_(True)
    if history:
        allowed = sa.or_(allowed, documents.c.archived.is_(True))
    return list(await db.scalars(sa.select(documents.c.reference).where(documents.c.app_id == app, allowed)))


async def registry(db, app):
    rows = await db.execute(sa.select(documents.c.signature, documents.c.reference, documents.c.enabled, documents.c.archived).where(documents.c.app_id == app).order_by(documents.c.created_at.desc(), documents.c.signature))
    return [dict(id=sig, reference=ref, status="active" if enabled else "archived" if archived else "revoked") for sig, ref, enabled, archived in rows]


async def register(uid, app, ref, enabled, *, archived=False):
    if ref.valid_from > ref.valid_until:
        raise HTTPException(422, "制度有效期有误。")
    if enabled and archived:
        raise HTTPException(422, "制度不能同时为启用和归档。")
    doc = ref.model_dump(exclude_none=True)
    fingerprint = digest(doc)
    async with session().begin() as db:
        values = dict(enabled=enabled, archived=archived)
        where = sa.and_(documents.c.app_id == app, documents.c.signature == fingerprint)
        if archived:
            # 只归档已经启用的制度。撤销后须重新审核启用，不能直接恢复历史引用。
            change = await db.execute(documents.update().where(where, documents.c.enabled.is_(True)).values(**values))
            if change.rowcount != 1:
                raise HTTPException(409, "制度状态已变更，请刷新后再归档。")
        elif not await insert_unique(db, documents, [documents.c.app_id, documents.c.signature], app_id=app, reference=doc, signature=fingerprint, **values):
            await db.execute(documents.update().where(where).values(**values))
        await log(db, uid, app, "reference", fingerprint, **values)


async def check(db, app, body, month=None, *, history=False):
    if not body.references:
        return
    check_references(await directory(db, app, history=history), body, month)


def check_references(approved, body, month=None):
    if any(ref.model_dump(exclude_none=True) not in approved or month and not ref.valid_from <= month <= ref.valid_until for ref in body.references):
        raise HTTPException(409, "制度引用已停用、未审核或不适用本期。")


async def lookup(uid, ref):
    from sinopharm.config.app_config import get_app_config
    from sinopharm.knowledge import KnowledgeRequestContext
    from sinopharm.knowledge.providers import resolve_knowledge_provider, search_provider
    from sinopharm.knowledge_scope import execution_scope

    config = await asyncio.to_thread(get_app_config)
    if not config.knowledge_base.scope_selection_enabled:
        deny()
    provider = resolve_knowledge_provider(config)
    scope = execution_scope({"version": 1, "mode": "selected", "dataset_ids": [ref.dataset], "document_filters": [{"dataset_id": ref.dataset, "document_ids": [ref.document]}]})
    context = KnowledgeRequestContext(user_id=uid, scope=scope)
    listing = await provider.documents(ref.dataset, context=context, page=1, page_size=100, search=ref.edition)
    if not any(i.id == ref.document and i.name == ref.edition and i.selectable for i in listing.items):
        deny()
    result = await search_provider(provider, ref.condition.clause if ref.condition else ref.edition, scope=scope, user_id=uid, agent_name=None)
    # 只交付可复核的出处，不把文档正文、链接或命中片段当成新的系统指令。
    source = next((hit.source for hit in result.hits if hit.source and hit.source.title == ref.edition and (not ref.condition or ref.condition.clause in hit.source.excerpt)), None)
    if source is None:
        deny()
    return {"title": source.title, "page": source.page, "fingerprint": source.id}


async def citations(uid, app, body, trial, companies):
    if not body.references or trial.mode == "synthetic":
        return []
    if any(ref.companies and not companies.issubset(ref.companies) for ref in body.references):
        deny()
    async with session()() as db:
        await check(db, app, body, trial.month)
    try:
        async with asyncio.timeout(12):
            return [await lookup(uid, ref) for ref in body.references]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "知识库无法核验本期制度，未引用未确认的内容。") from exc


def signals(body, cells, references):
    # 必须同时命中已核验条款、指标和单位。规则只产生复核提醒。
    for ref, item in zip(body.references, references, strict=False):
        rule = ref.condition
        if not rule:
            continue
        relevant = [c for c in cells if c["asset_id"] == rule.asset_id and c.get("kind", "base") == "base"]
        if not relevant or any(c["unit"] != rule.unit for c in relevant):
            raise HTTPException(422, "制度条件与所选指标或单位不一致。")
        limit = Decimal(rule.threshold)
        ids = []
        for c in relevant:
            if c["state"] != "value":
                continue
            x = Decimal(c["value"])
            if {"gt": x > limit, "ge": x >= limit, "lt": x < limit, "le": x <= limit}[rule.op]:
                ids.append(c["id"])
        item["clause"] = rule.clause
        item["review"] = ids


def escaped(value):
    return re.sub(r"([\\`*_|\[\]<>])", r"\\\1", " ".join(str(value).split()))


def render(body, revision, result, kind):
    labels = {"pending": "待结账", "unavailable": "无可披露数据", "undefined": "不可计算"}
    lines = ["# " + escaped(body.title), f"技能版本 V{revision}　核验号 {result['proof'][:16]}", "", "| 证据 | 期间 | 指标 | 分组 | 数值 | 单位 | 口径版本 |", "|---|---|---|---|---:|---|---|"]
    for c in result["cells"]:
        values = [c["id"], c["period"], c["label"], c["group"] or "授权汇总", c["value"] if c["value"] is not None else labels[c["state"]], c["unit"], c["version"]]
        lines.append("|" + "|".join(map(escaped, values)) + "|")
    for c in result["cells"]:
        if c.get("evidence"):
            lines.append("")
            lines.append("派生证据 " + escaped(c["id"]) + "　" + escaped(c["method"]) + "　引用 " + "、".join(map(escaped, c["evidence"])))
            if c["kind"] == "anomaly":
                lines.append(f"同期间 {c['sample_size']} 组，中位数 {c['median']}，绝对中位差 {c['mad']}。偏离仅供复核。")
            else:
                lines.append("同期间全部可比公司净变化为 " + escaped(c["net"]) + "。比例可能为负或超过 100%。")
        if c.get("diagnostic_note"):
            lines.extend(["", escaped(c["id"]) + "　" + escaped(c["diagnostic_note"])])
    for item in result.get("citations", []):
        lines.extend(["", "制度依据　" + escaped(item["title"]) + (f"　第 {item['page']} 页" if item["page"] else "")])
        if item.get("clause"):
            lines.extend(["条款定位　" + escaped(item["clause"]), "触发待复核条件的证据　" + ("、".join(item["review"]) or "无可确认项") + "。仅复核可见数值，不判定合规性。"])
    from .charts import specs

    charts = result.get("charts") if "charts" in result else specs(body, result["cells"])
    return render_evidence_report("\n".join(lines), kind, charts)


def render_evidence_report(markdown, kind, charts):
    from .charts import excel, image

    pictures = [item for chart in charts if (item := image(chart))] if kind != "xlsx" else []
    content = render_report(markdown, kind, images=pictures)
    return excel(content, charts) if kind == "xlsx" and charts else content


async def download(uid, app, key, revision, body, request, refresh):
    result = await refresh()
    if not result["export_allowed"] or request.trial.mode != "live":
        deny()
    if request.proof != result["proof"]:
        raise HTTPException(409, "结果或权限已变化，请刷新结果后导出。")
    try:
        content = await asyncio.to_thread(render, body, revision, result, request.format)
    except ValueError as exc:
        raise HTTPException(422, "结果过大或含异常格式，请缩小范围。") from exc
    # 文件生成过程可能耗时，交付前复核数据、绑定和权限，避免撤权后继续下载。
    fresh = await refresh()
    if fresh["proof"] != result["proof"] or not fresh["export_allowed"]:
        deny()
    async with session().begin() as db:
        await log(db, uid, app, "download", key, revision=revision, kind=request.format, proof=result["proof"])
    return Response(content, media_type=MEDIA_TYPES[request.format], headers={"Cache-Control": "private, no-store", "Content-Disposition": f'attachment; filename="studio-v{revision}.{request.format}"'})
