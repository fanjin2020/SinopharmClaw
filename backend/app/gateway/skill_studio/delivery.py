"""制度只做有版本的引用。导出由服务端重新执行，禁用客户端自传正文与长期下载链接。"""

import asyncio
import re

import sqlalchemy as sa
from fastapi import HTTPException, Response

from app.gateway.organization.result_scope import digest
from app.gateway.report_export import MEDIA_TYPES, render_report
from deerflow.persistence.studio import documents

from .access import deny, log, session


async def directory(db, app):
    return list(await db.scalars(sa.select(documents.c.reference).where(documents.c.app_id == app, documents.c.enabled.is_(True))))


async def register(uid, app, ref, enabled):
    if ref.valid_from > ref.valid_until:
        raise HTTPException(422, "制度有效期有误。")
    doc = ref.model_dump()
    fingerprint = digest(doc)
    async with session().begin() as db:
        await db.execute(documents.delete().where(documents.c.app_id == app, documents.c.signature == fingerprint))
        await db.execute(documents.insert().values(app_id=app, reference=doc, signature=fingerprint, enabled=enabled))
        await log(db, uid, app, "reference", fingerprint, enabled=enabled)


async def check(db, app, body, month=None):
    if not body.references:
        return
    approved = await directory(db, app)
    if any(ref.model_dump() not in approved or month and not ref.valid_from <= month <= ref.valid_until for ref in body.references):
        raise HTTPException(409, "制度引用已停用、未审核或不适用本期。")


async def lookup(uid, ref):
    from deerflow.config.app_config import get_app_config
    from deerflow.knowledge import KnowledgeRequestContext
    from deerflow.knowledge.providers import resolve_knowledge_provider, search_provider
    from deerflow.knowledge_scope import execution_scope

    config = await asyncio.to_thread(get_app_config)
    if not config.knowledge_base.scope_selection_enabled:
        deny()
    provider = resolve_knowledge_provider(config)
    scope = execution_scope({"version": 1, "mode": "selected", "dataset_ids": [ref.dataset], "document_filters": [{"dataset_id": ref.dataset, "document_ids": [ref.document]}]})
    context = KnowledgeRequestContext(user_id=uid, scope=scope)
    listing = await provider.documents(ref.dataset, context=context, page=1, page_size=100, search=ref.edition)
    if not any(i.id == ref.document and i.name == ref.edition and i.selectable for i in listing.items):
        deny()
    result = await search_provider(provider, ref.edition, scope=scope, user_id=uid, agent_name=None)
    # 只交付可复核的出处，不把文档正文、链接或命中片段当成新的系统指令。
    source = next((hit.source for hit in result.hits if hit.source and hit.source.title == ref.edition), None)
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


def escaped(value):
    return re.sub(r"([\\`*_|\[\]<>])", r"\\\1", " ".join(str(value).split()))


def render(body, revision, result, kind):
    labels = {"pending": "待结账", "unavailable": "无可披露数据", "undefined": "不可计算"}
    lines = ["# " + escaped(body.title), f"技能版本 V{revision}　核验号 {result['proof'][:16]}", "", "| 证据 | 期间 | 指标 | 分组 | 数值 | 单位 | 口径版本 |", "|---|---|---|---|---:|---|---|"]
    for c in result["cells"]:
        values = [c["id"], c["period"], c["label"], c["group"] or "授权汇总", c["value"] if c["value"] is not None else labels[c["state"]], c["unit"], c["version"]]
        lines.append("|" + "|".join(map(escaped, values)) + "|")
    for item in result.get("citations", []):
        lines.extend(["", "制度依据　" + escaped(item["title"]) + (f"　第 {item['page']} 页" if item["page"] else "")])
    content = render_report("\n".join(lines), kind)
    return excel_charts(content, body, result) if kind == "xlsx" else content


def excel_charts(content, body, result):
    """图表只引用同一回执的分组；保留原表的十进制文本，避免金额被 Excel 截断。"""
    from decimal import Decimal
    from io import BytesIO

    from openpyxl import load_workbook
    from openpyxl.chart import BarChart, PieChart, Reference
    from openpyxl.styles import Font, PatternFill

    book = load_workbook(BytesIO(content))
    for index, step in enumerate(body.steps, 1):
        values = [c for c in result["cells"] if c["asset_id"] == step.asset_id]
        if step.chart == "table" or not step.group or not 1 <= len(values) <= 24 or any(c["value"] is None or not c["group"] for c in values):
            continue
        numbers = [Decimal(c["value"]) for c in values]
        if min(numbers) < 0 or not max(numbers) or any(len(n.as_tuple().digits) > 15 or abs(n.adjusted()) > 300 for n in numbers):
            continue
        sheet = book.create_sheet(f"图表 {index}")
        sheet.column_dimensions["A"].width = 40
        sheet.column_dimensions["B"].width = 22
        for col, text in enumerate((step.group, values[0]["label"]), 1):
            header = sheet.cell(1, col, text)
            header.data_type = "s"
            header.fill = PatternFill("solid", fgColor="0E756D")
            header.font = Font(bold=True, color="FFFFFF")
        for line, (c, value) in enumerate(zip(values, numbers, strict=True), 2):
            sheet.cell(line, 1, c["group"]).data_type = "s"
            sheet.cell(line, 2, value)
        chart = PieChart() if step.chart == "pie" and len(values) <= 8 else BarChart()
        if isinstance(chart, BarChart):
            chart.type = "col"
            chart.legend = None
            chart.y_axis.title = values[0]["unit"]
        chart.title = values[0]["label"] + " · " + values[0]["period"]
        chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=len(values) + 1), titles_from_data=True)
        chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=len(values) + 1))
        chart.width = 20
        chart.height = 11
        sheet.add_chart(chart, "D2")
    output = BytesIO()
    book.save(output)
    return output.getvalue()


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
