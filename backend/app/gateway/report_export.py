"""对已授权的单条回答离线排版。输入只解析文字与表格，不执行脚本、公式或外部资源。"""

import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from xml.sax.saxutils import escape

from markdown_it import MarkdownIt

from deerflow.config.database_capabilities import ReportFormat

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_PDF_LOCK = Lock()
_MAX_CHARS = 200_000


@dataclass
class Block:
    text: str = ""
    level: int = 0
    rows: list[list[str]] | None = None


def _blocks(markdown: str) -> list[Block]:
    if not markdown.strip() or len(markdown) > _MAX_CHARS:
        raise ValueError("仅支持非空且不超过 20 万字符的回答")
    if re.search(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]", markdown):
        raise ValueError("报告含有不可打印的控制字符")
    # 同一份中间结果供三个格式使用，表格、段落和标题顺序保持一致。
    result = []
    table = None
    level = 0
    bullet = ""
    numbers = []
    cells = 0
    for token in MarkdownIt("commonmark", {"html": False}).enable("table").parse(markdown):
        kind = token.type
        if kind == "heading_open":
            level = int(token.tag[1])
        elif kind == "heading_close":
            level = 0
        elif kind in ("ordered_list_open", "bullet_list_open"):
            numbers.append(int(token.attrGet("start") or 1) if kind == "ordered_list_open" else 0)
        elif kind in ("ordered_list_close", "bullet_list_close"):
            numbers.pop()
        elif kind == "list_item_open":
            bullet = "• "
            if numbers[-1]:
                bullet = f"{numbers[-1]}. "
                numbers[-1] += 1
        elif kind == "table_open":
            table = []
        elif kind == "tr_open" and table is not None:
            table.append([])
        elif kind == "table_close":
            result.append(Block(rows=table))
            table = None
        elif kind in ("inline", "fence", "code_block"):
            text = token.content if kind != "inline" else "".join("\n" if item.type in ("softbreak", "hardbreak") else item.content for item in token.children or [] if item.type in ("text", "code_inline", "softbreak", "hardbreak", "image"))
            if table is not None:
                cells += 1
                if cells > 16000 or len(table[-1]) >= 32 or len(text) > 8000:
                    raise ValueError("单条回答的表格过大，请拆分后导出")
                table[-1].append(text)
            elif text.strip():
                result.append(Block(bullet + text.strip(), level))
            bullet = ""
        if len(result) > 5000:
            raise ValueError("报告段落过多，请拆分后导出")
    if not result:
        raise ValueError("没有可以导出的正文")
    return result


def _font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    name = "SCChinese"
    if name in pdfmetrics.getRegisteredFontNames():
        return name
    for path in (os.getenv("SC_REPORT_FONT"), "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "C:/Windows/Fonts/msyh.ttc", "/System/Library/Fonts/STHeiti Medium.ttc"):
        if path and Path(path).is_file():
            pdfmetrics.registerFont(TTFont(name, path, subfontIndex=0))
            return name
    # 精简环境保留标准简体中文字体，生产镜像使用随文件嵌入的中文字体。
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    return "STSong-Light"


def _pdf(blocks: list[Block], output: io.BytesIO, profile: dict | None = None, images=()) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    from app.gateway.report_charts import ProfilePages

    font = _font()
    charts = ProfilePages(profile, font) if profile else None
    chart_count = len(charts.pages) if charts else 0
    width, height = A4
    margin = 18 * mm
    navy = colors.HexColor("#173247")
    teal = colors.HexColor("#006C63")
    muted = colors.HexColor("#526A7A")
    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=25 * mm, bottomMargin=20 * mm, title="智能体报告", author="SinopharmClaw")

    def decoration(canvas, _doc):
        if charts and canvas.getPageNumber() <= chart_count:
            charts.draw(canvas, canvas.getPageNumber() - 1)
            return
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 10)
        canvas.setFillColor(teal)
        canvas.drawString(margin, height - 15 * mm, "SinopharmClaw")
        canvas.setStrokeColor(teal)
        canvas.line(margin, height - 18 * mm, width - margin, height - 18 * mm)
        canvas.setFillColor(muted)
        canvas.setFont(font, 9)
        canvas.drawRightString(width - margin, height - 15 * mm, "附录    原始回答与统计表" if charts else "报告摘要")
        canvas.drawRightString(width - margin, 11 * mm, f"第 {canvas.getPageNumber()} 页")
        canvas.restoreState()

    def style(size, color=navy, **options):
        return ParagraphStyle("report", fontName=font, fontSize=size, textColor=color, wordWrap="CJK", leading=size * (1.4 if charts else 1.65), **options)

    def paragraph(text, fmt):
        return Paragraph(escape(text).replace("\n", "<br/>"), fmt)

    styles = [style(11, spaceAfter=7), style(18, spaceAfter=12, keepWithNext=True), style(13, teal, spaceBefore=8, spaceAfter=5, keepWithNext=True)]
    # 图表由页面回调绘制。加一个不占可见区域的占位元素，避免长报告被误判为连续空页。
    story = []
    if images:
        from reportlab.platypus import Image

        for item in images:
            story.extend([Image(item, width=doc.width - 16, height=(doc.width - 16) * 1020 / 1800), Spacer(1, 12)])
    for _ in range(chart_count):
        story.extend((Spacer(1, 1), PageBreak()))
    for block in blocks:
        if not block.rows:
            story.append(paragraph(block.text, styles[min(2, block.level)]))
            continue
        rows = block.rows
        cols = len(rows[0])
        if cols > 12:
            raise ValueError("表格超过 12 列，请改用 Excel 导出")
        # 长文本列多分配宽度，金额、百分比和人数不被挤成单字列。
        weights = [max(5, min(24, max(len(c) for c in column))) ** 0.65 for column in zip(*rows, strict=True)]
        widths = [(doc.width - 12) * weight / sum(weights) for weight in weights]
        cell = style((9.5 if charts else 10) if cols <= 6 else 8)
        head = style(cell.fontSize, teal)
        data = [[paragraph(value, cell if n else head) for value in row] for n, row in enumerate(rows)]
        tab = LongTable(data, colWidths=widths, repeatRows=1, splitInRow=1, spaceAfter=9)
        tab.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E3F1EE")),
                    ("LINEABOVE", (0, 0), (-1, 0), 1, teal),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.45, colors.HexColor("#C8D9DE")),
                    ("TOPPADDING", (0, 0), (-1, -1), 3 if charts else 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3 if charts else 5),
                ]
            )
        )
        story.append(tab)
    doc.build(story, onFirstPage=decoration, onLaterPages=decoration)


def _docx(blocks: list[Block], output: io.BytesIO, profile: dict | None, images=()) -> None:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    document = Document()
    if images:
        from docx.shared import Inches

        for item in images:
            document.add_picture(item, width=Inches(6))
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.top_margin, section.bottom_margin = Mm(22), Mm(20)
    section.left_margin, section.right_margin = Mm(20), Mm(20)
    section.header.paragraphs[0].text = "SinopharmClaw    /    人力资源分析" if profile else "SinopharmClaw    /    报告摘要"
    for name, size, color in (("Normal", 11, "173247"), ("Heading 1", 18, "173247"), ("Heading 2", 14, "006C63"), ("Heading 3", 12, "006C63")):
        fmt = document.styles[name]
        fmt.font.name = "Microsoft YaHei"
        fmt.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
        fmt.font.size = Pt(size)
        fmt.font.color.rgb = RGBColor.from_string(color)
    if profile:
        from app.gateway.report_office import add_word_charts

        add_word_charts(document, profile)
        document.styles["Normal"].paragraph_format.space_after = Pt(4)
        document.styles["Normal"].paragraph_format.line_spacing = 1.1
    for block in blocks:
        if block.rows:
            tab = document.add_table(rows=len(block.rows), cols=len(block.rows[0]))
            tab.style = "Light Shading Accent 1"
            if profile:
                from docx.oxml import OxmlElement

                tab.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for row, cells in zip(tab.rows, block.rows, strict=True):
                for dest, text in zip(row.cells, cells, strict=True):
                    dest.text = text
                    if profile:
                        dest.paragraphs[0].paragraph_format.space_after = Pt(2)
                        dest.paragraphs[0].paragraph_format.space_before = Pt(2)
                        for run in dest.paragraphs[0].runs:
                            run.font.size = Pt(10)
        elif block.level:
            document.add_heading(block.text, level=min(3, block.level))
        else:
            document.add_paragraph(block.text)
    document.save(output)


def _xlsx(blocks: list[Block], output: io.BytesIO, profile: dict | None) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "报告"
    columns = max([3] + [len(b.rows[0]) for b in blocks if b.rows])
    for i in range(1, columns + 1):
        sheet.column_dimensions[get_column_letter(i)].width = 30
    line = 1
    for block in blocks:
        for index, values in enumerate(block.rows or [[block.text]]):
            header = bool(block.level or (block.rows and index == 0))
            if not block.rows:
                sheet.merge_cells(start_row=line, end_row=line, start_column=1, end_column=columns)
            for col, value in enumerate(values, 1):
                if len(value) > 32767:
                    raise ValueError("单元格过长，请改用 Word 导出")
                cell = sheet.cell(row=line, column=col)
                # 来自模型的任意文本都按字符串落盘，避免公式执行、编码丢失和日期误转。
                cell.value = value
                cell.data_type = "s"
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.font = Font(name="微软雅黑", bold=header, color="FFFFFF" if header else "173247")
                if header:
                    cell.fill = PatternFill("solid", fgColor="006C63")
            width = 14 if block.rows else 14 * columns
            lines = max(sum(1 + len(part) // width for part in v.split("\n")) for v in values)
            sheet.row_dimensions[line].height = min(400, 9 + 18 * lines)
            line += 1
        if block.rows:
            line += 1
    if profile:
        from app.gateway.report_office import add_excel_charts

        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        add_excel_charts(book, profile)
    book.save(output)


def render_report(markdown: str, kind: ReportFormat, *, profile: dict | None = None, images=()) -> bytes:
    if kind not in MEDIA_TYPES:
        raise ValueError("未知的导出格式")
    if profile is not None:
        from app.gateway.report_charts import valid_profile
        from deerflow.tools.hr_verification import verified_body

        if not valid_profile(profile) or not verified_body(markdown, {"profile": profile, "summary": {"headcount": profile["total"]}, "as_of": profile["as_of"]}):
            raise ValueError("报告正文与图表快照未通过核验")
    blocks = _blocks(markdown)
    output = io.BytesIO()
    if kind == "pdf":
        # ReportLab 的字体注册及字形子集共享进程状态，不能并发写入同一字体。
        with _PDF_LOCK:
            _pdf(blocks, output, profile, images)
    elif kind == "docx":
        _docx(blocks, output, profile, images)
    else:
        _xlsx(blocks, output, profile)
    return output.getvalue()
