"""用同一份已校验的授权统计生成 Word 和 Excel 原生图表。"""

import io

from openpyxl import Workbook
from openpyxl.chart import BarChart, DoughnutChart, PieChart, Reference
from openpyxl.chart.data_source import AxDataSource, NumData, NumVal, StrData, StrRef, StrVal
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.series import DataPoint
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.gateway.report_charts import BLUE, INK, TEAL

# 每个主题占一页，分类较多的构成图自动改为条形图。二级公司单独处理，始终保留全量。
SECTIONS = (
    ("人员结构", (("sex", "性别构成", "ring"), ("age", "年龄分布", "col"), ("education", "最高学历", "pie"), ("years", "工龄分布", "col"))),
    ("组织与岗位", (("un2name", "二级公司", "bar"), ("jobname", "职级构成", "ring"), ("postname", "岗位分布", "bar"), ("deptname", "部门职能", "bar"))),
    ("人才与任职", (("degree", "最高学位", "ring"), ("major", "所学专业", "bar"), ("reasonname", "当前记录变动原因", "bar"), ("start", "当前记录生效时长", "col"))),
)
EXTRA = {
    "finorgname": "法人公司",
    "ismainjob": "主职标志",
    "effstatus": "有效状态",
    "trnsevent": "当前记录变动事件",
    "statename": "在岗状态",
    "isjw": "境内外",
    "jobadress": "任职地点",
    "political": "政治面貌",
    "nationality": "国籍",
    "school": "毕业院校",
    "origin": "籍贯",
}


def _sections(profile):
    for title, items in SECTIONS:
        # 公司过多时完整清单另列，避免让上千个名称挤进一个坐标轴。
        yield title, [("political", "政治面貌", "ring") if key == "un2name" and len(profile["groups"][key]) > 8 else (key, label, kind) for key, label, kind in items]


def _cell(sheet, row, col, value, *, header=False, size=10):
    cell = sheet.cell(row, col, value)
    if isinstance(value, str):
        # 分类名来自数据库，等号开头的文本也只能按普通字符串写入。
        cell.data_type = "s"
    else:
        cell.number_format = "#,##0"
    cell.font = Font(name="微软雅黑", size=size, bold=header or size > 10, color="FFFFFF" if header else INK[1:])
    if header:
        cell.fill = PatternFill("solid", fgColor=TEAL[1:])
    cell.alignment = Alignment(horizontal="center" if header else "left" if isinstance(value, str) else "right", vertical="center")
    return cell


def _chart(sheet, first, rows, kind):
    if kind in ("pie", "ring") and len(rows) > 4:
        kind = "bar"
    circular = kind in ("pie", "ring")
    if circular:
        chart = DoughnutChart(holeSize=62) if kind == "ring" else PieChart()
        chart.legend.position = "b"
        chart.firstSliceAng = 270
    else:
        chart = BarChart()
        chart.type = kind
        chart.legend = None
        chart.gapWidth = 60
        chart.y_axis.scaling.min = 0
        chart.y_axis.majorGridlines = None
        chart.y_axis.delete = True
        chart.x_axis.delete = False
        chart.x_axis.tickLblPos = "low"
        chart.x_axis.tickLblSkip = 1
        if kind == "bar":
            chart.x_axis.scaling.orientation = "maxMin"
            chart.y_axis.crosses = "max"
    chart.width, chart.height = 12, 7
    last = first + len(rows) - 1
    chart.add_data(Reference(sheet, min_col=4, min_row=first, max_row=last))
    series = chart.series[0]
    # 同时写入单元格引用和缓存，保证独立打开 Word、预览文件时不依赖 Excel 重算。
    labels = StrData(ptCount=len(rows), pt=[StrVal(idx=i, v=label) for i, (label, _) in enumerate(rows)])
    series.cat = AxDataSource(strRef=StrRef(f=str(Reference(sheet, min_col=3, min_row=first, max_row=last)), strCache=labels))
    series.val.numRef.numCache = NumData(formatCode="#,##0", ptCount=len(rows), pt=[NumVal(idx=i, v=n) for i, (_, n) in enumerate(rows)])
    peak = max(n for _, n in rows)
    for i, (label, n) in enumerate(rows):
        point = DataPoint(idx=i)
        shade = ("#45B9B0", "#87ADF2", "#F7C469", "#C4ABF0")[i] if circular else TEAL if n == peak else BLUE
        if label in ("未填报", "其余类别合计", "日期待核"):
            shade = "#839BAC"
        point.graphicalProperties.solidFill = shade[1:]
        point.graphicalProperties.line.noFill = True
        series.dPt.append(point)
    chart.dLbls = DataLabelList(showVal=not circular, showPercent=circular, showLegendKey=False, showCatName=False, showSerName=False)
    chart.dLbls.numFmt = "0.00%" if circular else "#,##0"
    if not circular:
        chart.dLbls.dLblPos = "outEnd"
        chart.y_axis.scaling.max = peak * 1.50
    if circular and min(n for _, n in rows) / sum(n for _, n in rows) < 0.04:
        # 狭小扇区的标签会重叠，使用外侧引导线。
        chart.dLbls.showLeaderLines = True
        chart.dLbls.dLblPos = "outEnd"
    return chart


def _prepare(sheet, title, last_col):
    sheet.sheet_view.showGridLines = False
    sheet.column_dimensions["A"].width = 2
    _cell(sheet, 2, 2, title, size=14)
    _cell(sheet, 3, 2, sheet.title)
    sheet.row_dimensions[2].height = 24
    for col in range(2, last_col + 1):
        sheet.cell(2, col).border = Border(bottom=Side(style="thin", color="A5D7D5"))
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
    sheet.page_margins.left = sheet.page_margins.right = sheet.page_margins.top = sheet.page_margins.bottom = 0.25


def _write_rows(sheet, first, title, rows):
    for i, (label, value) in enumerate(rows, first):
        _cell(sheet, i, 2, title)
        _cell(sheet, i, 3, label)
        _cell(sheet, i, 4, value)
        sheet.row_dimensions[i].height = 14
    return first + len(rows)


def add_excel_charts(book, profile):
    from openpyxl.worksheet.pagebreak import Break

    dashboard = book.create_sheet("人力图表", 0)
    data = book.create_sheet("汇总数据", 1)
    book.active = dashboard
    _prepare(dashboard, "人力资源分析报告", 15)
    _prepare(data, "有效主职人数统计", 4)
    for col in range(2, 16):
        dashboard.column_dimensions[get_column_letter(col)].width = 10.5
    for name, width in (("B", 26), ("C", 59), ("D", 18)):
        data.column_dimensions[name].width = width
    _cell(data, 5, 2, f"统计日 {profile['as_of']}，数据取自本次授权查询，各维度分别统计。")
    for col, label in enumerate(("统计维度", "类别", "人数"), 2):
        _cell(data, 6, col, label, header=True)
    data.freeze_panes = "D7"
    data.print_title_rows = "1:6"
    groups = profile["groups"]
    first = {}
    row = 7
    labels = {key: label for _, specs in SECTIONS for key, label, _ in specs} | EXTRA
    for key, title in labels.items():
        first[key] = row
        row = _write_rows(data, row, title, groups[key])
    _cell(dashboard, 5, 2, f"统计日 {profile['as_of']}    有效主职 {profile['total']:,} 人    覆盖 {profile['companies']:,} 家公司、{profile['departments']:,} 个部门")
    for idx, (section, specs) in enumerate(_sections(profile)):
        start = 7 + idx * 34
        for j, (key, label, kind) in enumerate(specs):
            column, top = (2 if j % 2 == 0 else 9), start + (j // 2) * 17
            for col in range(column, column + 6):
                _cell(dashboard, top, col, "", header=True)
            dashboard.merge_cells(start_row=top, start_column=column, end_row=top, end_column=column + 5)
            _cell(dashboard, top, column, f"{section}    {label}（{'占比' if kind in ('ring', 'pie') and len(groups[key]) <= 4 else '人'}）", header=True)
            dashboard.row_dimensions[top].height = 19
            dashboard.add_chart(_chart(data, first[key], groups[key], kind), f"{get_column_letter(column)}{top + 1}")
        if idx < len(SECTIONS) - 1:
            dashboard.row_breaks.append(Break(id=start + 33))
    dashboard.print_area = "B2:O108"


def _word_chart(document, paragraph, index, label, kind, rows, date):
    """将图表及其编辑数据嵌入文档，禁止使用网络链接或本地文件引用。"""
    from docx.opc.constants import CONTENT_TYPE as CT
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Mm
    from lxml import etree

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "汇总数据"
    sheet.column_dimensions["B"].width = 26
    sheet.column_dimensions["C"].width = 48
    sheet.column_dimensions["D"].width = 16
    for col, name in enumerate(("统计维度", "类别", "人数"), 2):
        _cell(sheet, 1, col, name, header=True)
    end = _write_rows(sheet, 2, label, rows)
    _cell(sheet, end + 1, 2, f"来源为 {date} 授权范围有效主职汇总")
    chart = _chart(sheet, 2, rows, kind)
    data = io.BytesIO()
    workbook.save(data)
    package = document.part.package
    embedded = Part(PackURI(f"/word/embeddings/data{index}.xlsx"), CT.SML_SHEET, data.getvalue(), package)
    # Word 与 Excel 使用同一种 DrawingML。仅在此处对接 openpyxl 的图表序列化接口。
    uri = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    root = chart._write()
    reference = etree.SubElement(root, f"{{{uri}}}externalData")
    reference.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "rId1")
    etree.SubElement(reference, f"{{{uri}}}autoUpdate", val="0")
    part = Part(PackURI(f"/word/charts/chart{index}.xml"), CT.DML_CHART, etree.tostring(root, encoding="UTF-8"), package)
    part.load_rel(RT.PACKAGE, embedded, "rId1")
    ref = document.part.relate_to(part, RT.CHART)
    xml = f"""<w:drawing {nsdecls("w", "wp", "a", "r")} xmlns:c="{uri}">
      <wp:inline><wp:extent cx="{Mm(80)}" cy="{Mm(70)}"/>
      <wp:docPr id="{index}" name="人力图表{index}"/>
      <a:graphic><a:graphicData uri="{uri}"><c:chart r:id="{ref}"/></a:graphicData></a:graphic>
      </wp:inline></w:drawing>"""
    paragraph.add_run()._r.append(parse_xml(xml))


def add_word_charts(document, profile):
    from docx.shared import Mm, Pt, RGBColor

    groups = profile["groups"]
    for page, (topic, specs) in enumerate(_sections(profile)):
        title = document.add_heading("人力资源分析报告" if page == 0 else topic, 1)
        title.paragraph_format.page_break_before = page != 0
        subtitle = f"{profile['as_of']}    有效主职 {profile['total']:,} 人    {profile['companies']:,} 家公司    {profile['departments']:,} 个部门"
        document.add_paragraph(subtitle)
        table = document.add_table(rows=2, cols=2)
        table.autofit = False
        for j, (key, label, kind) in enumerate(specs):
            rows = groups[key]
            slot = table.cell(j // 2, j % 2)
            slot.width = Mm(85)
            caption = slot.paragraphs[0]
            caption.paragraph_format.space_before = Pt(8)
            caption.paragraph_format.space_after = Pt(3)
            caption.paragraph_format.keep_with_next = True
            name = caption.add_run(label)
            name.bold = True
            name.font.color.rgb = RGBColor.from_string(TEAL[1:])
            graphic = slot.add_paragraph()
            graphic.paragraph_format.line_spacing = 1.0
            graphic.paragraph_format.space_after = Pt(1)
            _word_chart(document, graphic, page * 4 + j + 1, label, kind, rows, profile["as_of"])
            label, n = max(rows, key=lambda r: r[1])
            info = slot.add_paragraph()
            info.paragraph_format.space_before = Pt(3)
            info.paragraph_format.space_after = Pt(5)
            brief = label if len(label) < 14 else label[:13] + "…"
            stat = info.add_run(f"{brief}    {n:,} 人    {n / profile['total']:.2%}")
            stat.font.size = Pt(9)
            stat.font.color.rgb = RGBColor.from_string(INK[1:])
        note = (
            "按人员编码去重。年龄按统计日周岁计算，工龄从首次参加工作之日起算。",
            "部门按名称汇总。二级公司完整清单见后页。" if len(groups["un2name"]) > 8 else "部门按名称汇总。二级公司归属缺失的人员单列为未填报。",
            "变动原因描述当前主职记录。生效时长从这条记录的开始日期计算，不能据此推算司龄。",
        )[page]
        paragraph = document.add_paragraph(note)
        paragraph.paragraph_format.space_before = Pt(7)
    if len(groups["un2name"]) > 8:
        document.add_heading("二级公司完整分布", 1).paragraph_format.page_break_before = True
        table = document.add_table(rows=0, cols=2)
        table.style = "Light Shading Accent 1"
        for label, count in groups["un2name"]:
            left, right = table.add_row().cells
            left.text, right.text = label, f"{count:,} 人"
    document.add_page_break()
