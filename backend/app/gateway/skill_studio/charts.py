"""按证据编号绘图，图表协议只含可见的结果，不自行汇总隐藏组。"""

import os
from decimal import Decimal, localcontext
from io import BytesIO
from pathlib import Path

COLORS = ["#007f78", "#3871b2", "#de8544", "#8a62b2", "#699747", "#9e4656", "#437985", "#bb923d"]
CHANGE_DOWN = "#bb4558"


def chartable(value):
    if value is None:
        return False
    number = Decimal(value)
    return number.is_finite() and len(number.as_tuple().digits) <= 15 and abs(number.adjusted()) <= 100


def points(name, cells):
    return dict(name=name, ids=[c["id"] for c in cells], values=[c["value"] for c in cells])


def pareto(step, subset, rows, title):
    # 累计序列由已通过披露核验的分布步骤交付。截断榜单或缺组时只保留证据表。
    if not getattr(step, "distribution", False) or step.ranking or step.group != "公司" or len(rows) < 2:
        return None
    groups = [c["group"] for c in rows]
    if not all(groups) or len(set(groups)) != len(groups) or len({c["unit"] for c in rows}) != 1:
        return None
    if any(c["state"] != "value" or Decimal(c["value"]) <= 0 for c in rows):
        return None
    totals = [c for c in subset if c["kind"] == "total" and c["state"] == "value"]
    shares = [c for c in subset if c.get("component") == "cumulative" and c["state"] == "value" and chartable(c["value"]) and c["unit"] == "%"]
    if len(totals) != 1 or len(shares) != len(rows) or shares[-1]["value"] != "100" or [c["group"] for c in shares] != groups:
        return None
    return dict(title=title + " · 帕累托", kind="pareto", unit=rows[0]["unit"], labels=groups, series=[points(rows[0]["label"], rows), points("累计占比", shares)])


def waterfall(step, subset, rows, title):
    if not getattr(step, "factor_asset", None) or len(rows) != 1:
        return None
    current = rows[0]
    evidence = [c for c in subset if c["kind"] in ("baseline", "factor") and c["group"] == current["group"]]
    if len(evidence) != 3 or [c.get("component") or c["kind"] for c in evidence] != ["baseline", "quantity", "unit"]:
        return None
    cells = [*evidence, current]
    if any(c["state"] != "value" or c["unit"] != current["unit"] or not chartable(c["value"]) for c in cells):
        return None
    start, quantity, unit, end = [Decimal(c["value"]) for c in cells]
    with localcontext() as ctx:
        # 图形只需要两段柱的起点。金额始终引用原证据，分解不闭合就不绘图。
        ctx.prec = 256
        midpoint = start + quantity
        if midpoint + unit != end:
            return None
    return dict(
        title=title + (f" · {current['group']}" if current["group"] else "") + " · 贡献瀑布",
        kind="waterfall",
        unit=current["unit"],
        labels=["基期", "数量贡献", "单位量贡献", "本期"],
        offsets=["0", str(start), str(midpoint), "0"],
        series=[points(current["label"], cells)],
    )


def specs(body, cells):
    out = []
    derivatives = []
    for step in body.steps:
        if step.chart == "table":
            continue
        subset = [c for c in cells if c["asset_id"] == step.asset_id]
        target = "delta" if step.chart == "diverging" and any(c.get("kind") == "delta" for c in subset) else "base"
        rows = [c for c in subset if c.get("kind", "base") == target]
        if not rows or any(not chartable(c["value"]) for c in rows):
            continue
        names = list(dict.fromkeys(c["group"] for c in rows))
        dates = list(dict.fromkeys(c["period"] for c in rows))
        kind = step.chart
        series = []
        if len(dates) > 1:
            labels = dates
            groups = {(c["period"], c["group"]): c for c in rows}
            if len(groups) != len(names) * len(dates) or len(names) > 8:
                continue
            for name in names:
                series.append((name or rows[0]["label"], [groups[d, name] for d in dates]))
        else:
            labels = [c["group"] or c["period"] for c in rows]
            series = [(rows[0]["label"], rows)]
        if len(labels) > 24 or len(out) >= 6:
            continue
        title = rows[0]["label"] + " · " + dates[0] + (" 至 " + dates[-1] if len(dates) > 1 else "")
        if len(dates) == 1:
            base = [c for c in subset if c.get("kind", "base") == "base"]
            if all(chartable(c["value"]) for c in base):
                derivatives.extend(spec for spec in (pareto(step, subset, base, title), waterfall(step, subset, base, title)) if spec)
        if kind == "dual":
            rates = [c for c in subset if c.get("kind") == "rate"]
            if len(series) != 1 or len(rates) != len(labels) or not all(chartable(c["value"]) for c in rates):
                continue
            series.append(("变化率 (%)", rates))
        if kind == "pie" and (len(series) > 1 or len(dates) > 1 or len(labels) > 8 or min(Decimal(c["value"]) for c in rows) < 0 or not any(Decimal(c["value"]) for c in rows)):
            kind = "bar"
        if kind == "stacked" and (not step.distribution or any(Decimal(c["value"]) < 0 for c in rows)):
            kind = "bar"
        out.append(dict(title=title, kind=kind, unit=rows[0]["unit"], labels=labels, series=[points(name, group) for name, group in series]))
    return (out + derivatives)[:6]


def excel(content, charts):
    from openpyxl import load_workbook
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.chart.marker import DataPoint
    from openpyxl.chart.shapes import GraphicalProperties
    from openpyxl.styles import Font, PatternFill

    book = load_workbook(BytesIO(content))
    for i, spec in enumerate(charts, 1):
        sheet = book.create_sheet(f"图表 {i}")
        for j, series in enumerate(spec["series"], 2):
            for k, v in enumerate(series["values"], 2):
                sheet.cell(k, j, Decimal(v))
        for i2, text in enumerate(spec["labels"], 2):
            sheet.cell(i2, 1, text).data_type = "s"
        for j, name in enumerate(["期间或分组", *(s["name"] for s in spec["series"])], 1):
            header = sheet.cell(1, j, name)
            header.data_type = "s"
            header.fill = PatternFill("solid", fgColor="007F78")
            header.font = Font(color="FFFFFF", bold=True)
            sheet.column_dimensions[header.column_letter].width = 24
        kind = spec["kind"]
        dual = kind in ("dual", "pareto")
        chart = PieChart() if kind == "pie" else LineChart() if kind == "trend" else BarChart()
        if isinstance(chart, BarChart):
            chart.type = "col"
            if kind == "stacked":
                chart.grouping = "stacked"
                chart.overlap = 100
        if kind != "pie":
            chart.y_axis.title = spec["unit"]
        chart.title = spec["title"]
        n = len(spec["labels"]) + 1
        categories = Reference(sheet, min_col=1, min_row=2, max_row=n)
        if kind == "waterfall":
            # 工作表保留证据原值。四根辅助序列只定位正负方向的浮动柱，支持跨过零轴。
            chart.grouping, chart.overlap = "stacked", 100
            for k, (offset, value) in enumerate(zip(spec["offsets"], spec["series"][0]["values"], strict=True), 2):
                start, change = Decimal(offset), Decimal(value)
                low, high = sorted((start, start + change))
                positive, negative = max(low, 0), min(high, 0)
                for j, geometry in enumerate((positive, negative, max(high, 0) - positive, min(low, 0) - negative), 4):
                    sheet.cell(k, j, geometry)
            chart.add_data(Reference(sheet, min_col=4, max_col=7, min_row=2, max_row=n))
            for j, item in enumerate(chart.series):
                item.graphicalProperties.line.noFill = True
                if j < 2:
                    item.graphicalProperties.noFill = True
                else:
                    item.data_points = [DataPoint(idx=k, spPr=GraphicalProperties(solidFill=(CHANGE_DOWN if Decimal(v) < 0 else COLORS[0])[1:])) for k, v in enumerate(spec["series"][0]["values"])]
            chart.legend = None
            for column in ("D", "E", "F", "G"):
                sheet.column_dimensions[column].hidden = True
            chart.visible_cells_only = False
        else:
            chart.add_data(Reference(sheet, min_col=2, max_col=2 if dual else len(spec["series"]) + 1, min_row=1, max_row=n), titles_from_data=True)
        chart.set_categories(categories)
        if dual:
            line = LineChart()
            line.add_data(Reference(sheet, min_col=3, min_row=1, max_row=n), titles_from_data=True)
            line.set_categories(categories)
            line.y_axis.axId = 200
            line.y_axis.title = "%"
            if kind == "pareto":
                line.y_axis.scaling.min, line.y_axis.scaling.max = 0, 100
            chart.y_axis.crosses = "max"
            chart += line
        if kind in ("pareto", "waterfall"):
            for j, series in enumerate(spec["series"], 8):
                sheet.cell(1, j, series["name"] + " · 证据编号").data_type = "s"
                for k, identifier in enumerate(series["ids"], 2):
                    sheet.cell(k, j, identifier).data_type = "s"
        chart.width = 22
        chart.height = 12
        sheet.add_chart(chart, f"A{n + 3}")
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def image(spec):
    from PIL import Image, ImageDraw, ImageFont

    fontfile = next((s for s in [os.environ.get("SC_REPORT_FONT"), "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"] if s and Path(s).is_file()), None)
    if not fontfile:
        return None
    img = Image.new("RGB", (1800, 1020), "#f5f9fb")
    draw = ImageDraw.Draw(img)

    def label(x, y, txt, size=29, anchor="lm", color="#173451"):
        draw.text((x, y), str(txt), font=ImageFont.truetype(fontfile, size), fill=color, anchor=anchor)

    series = spec["series"]
    kind = spec["kind"]
    dual = kind in ("dual", "pareto")
    label(68, 62, spec["title"][:33] + "  " + spec["unit"], 39)
    if kind == "pie":
        nums = list(map(float, series[0]["values"]))
        angle = -90
        for i, (key, num) in enumerate(zip(spec["labels"], nums, strict=True)):
            end = angle + 360 * num / sum(nums)
            if num > 0:
                draw.pieslice((110, 160, 880, 930), angle, end, fill=COLORS[i], outline="white", width=5)
            angle = end
            label(975, 220 + i * 86, key[:13] + "   " + series[0]["values"][i], 30, color=COLORS[i])
    else:
        n = len(spec["labels"])
        w = 1420 / n
        for i, key in enumerate(spec["labels"]):
            if n <= 12 or i % 2 == 0:
                label(200 + w * (i + 0.5), 900, key[: max(3, min(15, int(w / 24)))], 24, "mm")

        def scale(nums, right=False):
            lo = min([0, *nums])
            hi = max([0, *nums])
            span = hi - lo or 1
            for j in range(6):
                y = 850 - 128 * j
                if not right:
                    draw.line((200, y, 1620, y), fill="#dce7ec", width=2)
                label(1640 if right else 180, y, f"{lo + span * j / 5:.5g}" + ("%" if right else ""), 23, "lm" if right else "rm")
            return lambda v: 850 - (v - lo) * 640 / span

        vals = [list(map(float, s["values"])) for s in series]
        offsets = [float(v) for v in spec.get("offsets", [])]
        if kind == "waterfall":
            axis = offsets + [start + v for start, v in zip(offsets, vals[0], strict=True)]
        elif kind == "stacked":
            axis = [sum(v) for v in zip(*vals, strict=True)]
        else:
            axis = vals[0] if dual else sum(vals, [])
        y = scale(axis)
        for j, nums in enumerate(vals):
            color = COLORS[j]
            label(70 + j * 420, 122 + (j // 4) * 46, series[j]["name"][:14], 26, color=color) if j < 4 else label(70 + (j - 4) * 420, 168, series[j]["name"][:14], 26, color=color)
            if kind == "trend" or dual and j:
                axis = scale(nums, True) if dual else y
                pts = [(200 + w * (i + 0.5), axis(v)) for i, v in enumerate(nums)]
                draw.line(pts, fill=color, width=7)
                for x0, y0 in pts:
                    draw.ellipse((x0 - 8, y0 - 8, x0 + 8, y0 + 8), fill=color)
                continue
            for i, v in enumerate(nums):
                stack = kind == "stacked"
                bottom = offsets[i] if offsets else sum(vs[i] for vs in vals[:j]) if stack else 0
                width = 0.72 * w / (1 if stack or dual else len(series))
                x = 200 + w * (i + 0.14) + (0 if stack else j * width)
                a, b = sorted([y(bottom), y(bottom + v)])
                draw.rectangle((x, a, x + width - 1, b), fill=CHANGE_DOWN if v < 0 else color)
    label(68, 974, "以附表证据格为准，类别名称按版面缩写。", 23, color="#617288")
    result = BytesIO()
    img.save(result, format="PNG", dpi=(300, 300))
    result.seek(0)
    return result


def from_evidence(body, batches):
    """证据编号用来限制导出的图表，只允许采用正文确认引用的证据。"""
    from types import SimpleNamespace

    lines = {line.strip() for line in body.splitlines()}
    result = []
    for batch in batches:
        kind = batch.get("chart")
        if kind not in ("trend", "bar", "pie"):
            continue
        values = batch.get("values", [])
        cells = []
        steps = {}
        for value, line in zip(values, batch["evidence"]["lines"], strict=True):
            if line not in lines:
                continue
            label = value["metric"]
            steps.setdefault(label, SimpleNamespace(asset_id=label, chart=kind))
            cells.append(dict(value, asset_id=label, label=label))
        result.extend(specs(SimpleNamespace(steps=steps.values()), cells))
        if len(result) >= 6:
            break
    return result[:6]
