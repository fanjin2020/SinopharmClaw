"""人力快照图表。所有比例以本次授权范围的有效主职人数为分母。"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4

from app.gateway.data_sources.profile import BANDS, GROUP_FIELDS

W, H = A4
INK = "#122D45"
DARK = "#0C2B46"
TEAL = "#007E77"
JADE = "#39D0B2"
BLUE = "#3E6ADB"
AMBER = "#E79536"
GRAY = "#425D73"
LINE = "#DBE5EB"
PAPER = "#EEF3F7"
WHITE = "#FFFFFF"
PALETTE = (TEAL, BLUE, AMBER, "#8064AD", "#C77967", "#58A4AA")
# 记录编号用于同日排序，姓名只计完整性。一个字段只列一次，便于与表结构比对。
FIELD_GROUPS = [
    ("身份与去重", "record_id psncode psnname", "按人员编码去重，同日取记录编号最大的一条。姓名只统计填写情况。"),
    ("任职有效性", "begindate enddate ismainjob effstatus", "先取统计日已生效的最新主职，再核对有效状态和失效日。"),
    ("公司归属", "company_unit_id finorgname un2name", "按公司标识计单位数。法人名称与二级公司简称分别统计，空值保留。"),
    ("部门归属", "department_unit_id deptname", "按部门标识计部门数。同名部门合并计算人数，便于比较职能规模。"),
    ("岗位与职级", "postname jobname statename", "按主职统计岗位和职级，单列在岗状态。"),
    ("变动记录", "trnsevent reasonname", "统计当前记录的变动事件和原因。计算期间流动需另取历史数据。"),
    ("年龄与工龄", "birthdate joinworkdate", "按统计日计算周岁及首次参加工作以来的整年数，异常日期单列。"),
    ("人员结构", "sex political nationality isjw", "分别汇总性别、政治面貌、国籍和境内外标志。"),
    ("教育背景", "education degree school major", "分别统计最高学历、学位、院校和专业。"),
    ("地域分布", "jobadress origin", "按任职地点、籍贯原值汇总，未做行政区划标准化。"),
]
FIELD_PAGES = {field: title for title, fields, _ in FIELD_GROUPS for field in fields.split()}


def valid_profile(item) -> bool:
    """只允许有完整维度、总数可核对的工具快照参与绘图。"""
    if not isinstance(item, dict):
        return False
    try:
        date.fromisoformat(item["as_of"])
        total = item["total"]
        if type(total) is not int or not 0 < total <= 10**10:
            return False
        if any(type(item[k]) is not int or not 0 <= item[k] <= total for k in ("names", "departments", "companies", "end_dated")):
            return False
        if len(item["sizes"]) != 2 or any(not (type(a) is int and type(b) is int and 0 < a <= b <= total) for a, b in item["sizes"]):
            return False
        groups = item["groups"]
        if not isinstance(groups, dict) or set(groups) != set(GROUP_FIELDS) | set(BANDS):
            return False
        for key, rows in groups.items():
            if not isinstance(rows, list) or len(rows) > (3000 if key == "un2name" else 9):
                return False
            if any(not isinstance(text, str) or not text.strip() or len(text) > 512 or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF or ch in "\ufffe\uffff" for ch in text) or type(n) is not int or n <= 0 for text, n in rows):
                return False
            if sum(n for _, n in rows) != total:
                return False
            if key in GROUP_FIELDS and (type(item["distinct"][key]) is not int or not 1 <= item["distinct"][key] <= total):
                return False
    except (TypeError, ValueError, KeyError, IndexError):
        return False
    return True


class ProfilePages:
    """固定页面使用同一坐标和字体。二级公司过多时自动续页。"""

    def __init__(self, data, font, *, source="", highlight=None, quality=""):
        self.p = data
        self.g = data["groups"]
        self.total = data["total"]
        self.font = font
        self.source = source
        self.highlight = highlight
        self.quality = quality
        self.pages = [self.overview, self.organizations]
        self.more = self.g["un2name"][6:]
        self.pages.extend([self.continued] * ((len(self.more) + 13) // 14))
        self.pages.extend([self.positions, self.education, self.locations, self.events, self.method])

    def text(self, x, y, label, size=10, color=INK, align="left", limit=None, *, bold=False):
        label = " ".join(str(label).split())
        face = "Helvetica-Bold" if bold and label.isascii() else self.font
        if limit:
            size = max(7, min(size, size * limit / max(1, self.c.stringWidth(label, face, size))))
            if self.c.stringWidth(label, face, size) > limit:
                while label and self.c.stringWidth(label + "…", self.font, size) > limit:
                    label = label[:-1]
                face = self.font
                label += "…"
        self.c.setFillColor(HexColor(color))
        self.c.setFont(face, size)
        draw = {"left": self.c.drawString, "right": self.c.drawRightString, "center": self.c.drawCentredString}[align]
        draw(x, H - y, label)
        if bold and not label.isascii():
            # 中文字体在精简服务器上可能只有常规字重，轻微叠印提升标题辨识度。
            draw(x + min(0.48, size * 0.023), H - y, label)

    def box(self, x, y, w, h, color=WHITE, r=8):
        self.c.setFillColor(HexColor(color))
        self.c.roundRect(x, H - y - h, w, h, min(r, w / 2, h / 2), stroke=0, fill=1)

    def line(self, y, x=36, w=523):
        self.box(x, y, w, 0.7, LINE, 0)

    def pct(self, n):
        ratio = (Decimal(n) * 100 / self.total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{ratio}%"

    def draw(self, canvas, index):
        self.c = canvas
        self.index = index
        canvas.saveState()
        self.box(0, 0, W, H, PAPER, 0)
        self.box(36, 27, 6, 14, TEAL, 1)
        self.box(45, 32, 5, 9, BLUE, 1)
        self.text(58, 39, "SinopharmClaw", 11, INK, bold=True)
        self.text(559, 39, (self.source or "授权范围内的人员快照") + "    /    " + self.p["as_of"], 9, GRAY, "right")
        self.line(54)
        self.pages[index]()
        self.line(797)
        self.text(36, 817, "人力资源分析报告     /     " + (self.source or "有效主职人员") + "     /     单位为人", 8.5, GRAY)
        self.text(559, 817, f"{index + 1:02d}", 10, TEAL, "right", bold=True)
        canvas.restoreState()

    def heading(self, title, note):
        self.box(36, 73, 4, 24, TEAL, 1)
        self.text(50, 94, title, 23, bold=True)
        self.text(559, 94, f"{self.index + 1:02d}", 26, "#7590A4", "right", bold=True)
        self.text(36, 119, note, 10, GRAY, limit=523)

    def title(self, x, y, title, aside="", w=523):
        self.text(x + 16, y + 26, title, 13, bold=True)
        self.text(x + w - 16, y + 25, aside, 8.5, GRAY, "right", w * 0.54)

    def insight(self, y, title, body):
        self.box(36, y, 523, 65, "#E1F1EF")
        self.box(36, y, 4, 65, TEAL, 2)
        self.text(52, y + 24, title, 11.5, "#00605C", limit=490, bold=True)
        self.text(52, y + 45, body, 9.5, INK, limit=490)

    def bars(self, rows, x, y, w, h, labelw, *, color=TEAL, percent=True, segmented=False):
        """每组条形按本图最大值缩放，右侧同时列出人数和占比。"""
        peak = max(n for _, n in rows)
        step = min(41, h / len(rows))
        y += (h - step * len(rows)) / 2
        bw = w - labelw - (99 if percent else 53)
        for i, (label, n) in enumerate(rows):
            yy = y + i * step + step / 2
            shade = "#97AABA" if label in ("其余类别合计", "未填报", "日期待核") else color
            if segmented:
                shade = self._tone(i, label)
            self.text(x, yy + 3, label, 10.2, INK, limit=labelw - 8)
            self.box(x + labelw, yy - 3.7, bw, 7.4, "#E8EFF2", 3)
            self.box(x + labelw, yy - 3.7, bw * n / peak, 7.4, shade, 3)
            self.text(x + w - (51 if percent else 0), yy + 3, f"{n:,}", 10, INK, "right", 49, bold=True)
            if percent:
                self.text(x + w, yy + 3, self.pct(n), 9, GRAY, "right")

    def columns(self, key, x, y, w, h):
        rows = self.g[key]
        step = w / len(rows)
        peak = max(n for _, n in rows)
        base = y + h - 25
        for fraction in (0.5, 1.0):
            self.line(base - (h - 55) * fraction, x, w)
        for i, (label, n) in enumerate(rows):
            center = x + (i + 0.5) * step
            height = (h - 55) * n / peak
            bw = min(50, step * 0.56)
            self.box(center - bw / 2, base - height, bw, height, TEAL if n == peak else BLUE, 3)
            self.text(center, base - height - 9, f"{n:,}", 10, INK, "center", step - 3, bold=True)
            self.text(center, base + 17, label, 9, GRAY, "center", step - 3)
        self.line(base, x, w)

    def pie(self, key, x, y, w, h, *, hole=True):
        rows = self.g[key]
        if len(rows) > 4:
            self.bars(rows, x, y, w, h, 66, percent=False)
            return
        radius = min(56, h * 0.405, w * 0.224)
        center = x + radius + 1
        top = y + h / 2
        angle = 90
        for i, (_, n) in enumerate(rows):
            fraction = n / self.total * 360
            self.c.setFillColor(HexColor(self._tone(i, rows[i][0])))
            self.c.wedge(center - radius, H - top - radius, center + radius, H - top + radius, angle - fraction, fraction, stroke=0, fill=1)
            angle -= fraction
        if hole:
            self.c.setFillColor(HexColor(WHITE))
            self.c.circle(center, H - top, radius * 0.64, stroke=0, fill=1)
            self.text(center, top + 4, self.pct(rows[0][1]), 11, TEAL, "center", radius * 1.15, bold=True)
        lx = center + radius + 12
        step = min(36, h / len(rows))
        for i, (label, n) in enumerate(rows):
            ty = top + (i - (len(rows) - 1) / 2) * step
            self.box(lx, ty - 9, 6, 6, self._tone(i, label), 2)
            self.text(lx + 11, ty - 2, label, 9.5, INK, limit=x + w - lx - 11)
            self.text(lx + 11, ty + 11, f"{n:,}   {self.pct(n)}", 9.4, INK, limit=x + w - lx - 11, bold=True)

    def overview(self):
        """首页把规模、年龄、性别和三个核心占比放在同一视野内。"""
        c = self.c
        self.box(0, 0, W, 268, DARK, 0)
        # 页眉曲线为纯矢量装饰，留在标题与数字之外，不代表历史趋势。
        c.saveState()
        c.setLineWidth(0.65)
        for i in range(24):
            c.setStrokeColor(HexColor("#156278" if i % 4 else "#228984"))
            c.bezier(305 + i * 6, H + 12, 448, H - 24 - i * 2, 450 + i * 3, H - 137, W + 12, H - 60 - i * 5)
        c.restoreState()
        self.box(36, 29, 6, 14, JADE, 1)
        self.box(45, 34, 5, 9, "#78ABFF", 1)
        self.text(58, 41, "SinopharmClaw", 12, WHITE, bold=True)
        self.text(36, 97, "人力资源分析报告", 30, WHITE, bold=True)
        self.text(37, 124, f"统计日  {self.p['as_of']}      {self.source or '授权范围内的有效主职人员'}", 11, "#BBE1EE", limit=365)
        self.box(36, 148, 523, 0.65, "#347187", 0)
        for x, title, value, size in [(36, "有效主职人数", self.total, 40), (289, "覆盖公司", self.p["companies"], 32), (435, "覆盖部门", self.p["departments"], 32)]:
            self.text(x, 177, title, 11, JADE)
            self.text(x, 226, f"{value:,}", size, WHITE, limit=218 if x == 36 else 120, bold=True)
        self.box(36, 283, 245, 229)
        self.title(36, 283, "性别构成", "人数与占比", 245)
        self.pie("sex", 50, 323, 219, 171)
        self.box(293, 283, 266, 229)
        self.title(293, 283, "年龄分布", "按周岁", 266)
        self.columns("age", 304, 337, 244, 150)
        self.box(36, 527, 523, 164)
        self.title(36, 527, "主要群体", "每个维度中人数最多的类别")
        for i, (label, key) in enumerate([("职级", "jobname"), ("学历", "education"), ("工龄", "years")]):
            category, n = max(self.g[key], key=lambda r: r[1])
            y = 582 + i * 40
            self.text(52, y, label, 10.5, GRAY)
            self.text(104, y, category, 11, INK, limit=123, bold=True)
            self.box(231, y - 8, 150, 9, LINE, 4)
            self.box(231, y - 8, 150 * n / self.total, 9, PALETTE[i], 4)
            self.text(464, y, f"{n:,}", 12, INK, "right", 70, bold=True)
            self.text(541, y, self.pct(n), 11, TEAL, "right", bold=True)
        if self.highlight:
            self.insight(709, *self.highlight)
        else:
            age, n = max(self.g["age"], key=lambda row: row[1])
            self.insight(709, f"年龄分组中，{age}共 {n:,} 人，占 {self.pct(n)}", "按人员编码去重。统计日已失效的记录和兼职不计入总数。各项占比分别四舍五入。")

    def composition(self, key, x, y, w, *, limit=6):
        """按总人数绘制组成条。长列表仅显示原始明细条形图，不把未显示项并入其他公司。"""
        rows = self.g[key]
        if len(rows) > limit:
            return
        left = x
        for i, (name, n) in enumerate(rows):
            width = w * n / self.total
            self.box(left, y, width, 11, self._tone(i, name), 0)
            left += width

    @staticmethod
    def _tone(i, label):
        return "#859BAD" if label in ("其余类别合计", "未填报", "日期待核") else PALETTE[i % len(PALETTE)]

    def organizations(self):
        self.heading("组织与人员分布", "公司、部门按唯一标识计数。下图按二级公司简称和部门名称汇总人数。")
        self.box(36, 140, 523, 140)
        self.title(36, 140, "单位规模", "只计有有效主职人员的单位")
        for i, (title, key) in enumerate([("公司", "companies"), ("部门", "departments")]):
            low, high = self.p["sizes"][i]
            count = self.p[key]
            yy = 207 + i * 42
            self.text(52, yy, title, 11, GRAY)
            self.text(112, yy, f"{count:,} 个单位", 11)
            self.text(248, yy, f"平均 {self.total / count:,.1f} 人", 11)
            self.text(539, yy, f"均为 {low:,} 人" if low == high else f"{low:,} 至 {high:,} 人", 11, TEAL, "right")
        self.box(36, 294, 523, 201)
        self.title(36, 294, "二级公司分布", "后续单位见下页" if self.more else "所有填报类别及空值")
        self.composition("un2name", 52, 339, 490)
        self.bars(self.g["un2name"][:6], 52, 360, 490, 121, 172, segmented=not self.more)
        self.box(36, 509, 523, 185)
        self.title(36, 509, "部门职能分布", f"按部门名称汇总，共 {self.p['distinct']['deptname']} 类")
        self.bars(self.g["deptname"], 52, 548, 490, 133, 125, color=BLUE)
        count = self.p["distinct"]["finorgname"]
        empty = dict(self.g["un2name"]).get("未填报", 0)
        self.insight(
            709,
            f"法人公司名称共 {count:,} 类，二级公司未填报 {empty:,} 人（{self.pct(empty)}）",
            "核对未填报人员是否直属总部，确认前保留为空。各公司同名部门合并展示，部门总数按标识去重。" if empty else "公司名称与组织标识分别汇总。两者数量不一致时，应核对同名公司及法人归属。",
        )

    def continued(self):
        start = (self.index - 2) * 14
        self.heading("二级公司分布（续）", "沿用同一统计日及总人数。每个二级公司单列，占比以全部有效主职人员为分母。")
        rows = self.more[start : start + 14]
        self.box(36, 142, 523, 624)
        self.title(36, 142, "二级公司简称", f"第 {7 + start} 至 {6 + start + len(rows)} 项")
        self.bars(rows, 52, 183, 490, 564, 232)

    def positions(self):
        self.heading("岗位、职级与工龄", "岗位反映当前工作分工。工龄从首次参加工作日期起算，包含进入本单位之前的工作经历。")
        self.box(36, 140, 523, 287)
        self.title(36, 140, "岗位人数", f"共 {self.p['distinct']['postname']} 类，最多单列前八类")
        self.bars(self.g["postname"], 52, 177, 490, 236, 146)
        self.box(36, 443, 251, 248)
        self.title(36, 443, "职级构成", w=251)
        self.pie("jobname", 50, 484, 222, 175, hole=False)
        self.box(301, 443, 258, 248)
        self.title(301, 443, "工龄分布", "按整年", 258)
        self.columns("years", 309, 490, 242, 174)
        label, n = self.g["jobname"][0]
        shown = sum(n for k, n in self.g["postname"] if k != "其余类别合计")
        self.insight(709, f"{label}共 {n:,} 人，占 {self.pct(n)}", f"单独列示的岗位共覆盖 {shown:,} 人（{self.pct(shown)}）。同人数岗位按名称排序，位置先后不代表重要程度。")

    def education(self):
        self.heading("学历、学位与专业", "学历与学位是两个独立维度。院校和专业使用人员记录中的名称，按当前人员数汇总。")
        for x, key, title, hole in [(36, "education", "最高学历", False), (304, "degree", "最高学位", True)]:
            self.box(x, 140, 255, 194)
            self.title(x, 140, title, w=255)
            self.pie(key, x + 14, 181, 227, 135, hole=hole)
        self.box(36, 349, 523, 208)
        self.title(36, 349, "毕业院校", f"共 {self.p['distinct']['school']} 类")
        self.bars(self.g["school"], 52, 386, 490, 156, 155, color=BLUE)
        self.box(36, 572, 523, 202)
        self.title(36, 572, "所学专业", f"共 {self.p['distinct']['major']} 类")
        self.bars(self.g["major"], 52, 612, 490, 148, 155)

    def locations(self):
        self.heading("地域与人员构成", "任职地点与籍贯按原始地名分别展示。两项独立分布无法反映个人迁移路径。")
        for x, key, title, tone in [(36, "jobadress", "任职地点", TEAL), (304, "origin", "籍贯", BLUE)]:
            self.box(x, 140, 255, 305)
            self.title(x, 140, title, f"共 {self.p['distinct'][key]} 类", 255)
            self.bars(self.g[key], x + 13, 182, 229, 246, 111, color=tone, percent=False)
        self.box(36, 461, 255, 230)
        self.title(36, 461, "政治面貌", w=255)
        self.pie("political", 49, 509, 228, 153)
        self.box(304, 461, 255, 230)
        self.title(304, 461, "国籍与境内外分布", w=255)
        for i, (title, key) in enumerate([("国籍", "nationality"), ("境内外", "isjw")]):
            y = 525 + i * 81
            label, n = self.g[key][0]
            self.text(320, y, title + "  /  " + label, 10, GRAY, limit=135)
            self.text(542, y, self.pct(n), 11, TEAL, "right", bold=True)
            self.text(320, y + 29, f"{n:,}", 19, INK, bold=True)
            self.text(542, y + 29, f"其他 {self.total - n:,} 人", 9, GRAY, "right")
        self.insight(709, "地域数据使用建议", "先统一省、市、区名称及历史区划，再进行区域对比。地点较多时单列人数前八项，其余计入合计。")

    def events(self):
        self.heading("任职状态与变动记录", "本页描述统计日仍然有效的主职记录。变动事件按当前记录的事件类型归类。")
        self.box(36, 140, 523, 136)
        self.title(36, 140, "任职状态", "各维度分别统计最多的一类")
        for i, key in enumerate(("ismainjob", "effstatus", "statename")):
            label, n = self.g[key][0]
            x = 52 + i * 166
            self.text(x, 199, label, 11, GRAY, limit=144)
            self.text(x, 237, f"{n:,}", 19, INK, limit=84, bold=True)
            self.text(x + 91, 236, self.pct(n), 10, TEAL)
        self.box(36, 291, 523, 172)
        self.title(36, 291, "当前记录的变动原因", "事件分布   " + "   ".join(f"{label} {n:,}" for label, n in self.g["trnsevent"]))
        self.composition("reasonname", 52, 331, 490)
        self.bars(self.g["reasonname"], 52, 348, 490, 103, 136, segmented=True)
        self.box(36, 478, 523, 216)
        self.title(36, 478, "当前记录已生效时长", f"已填结束日期 {self.p['end_dated']:,} 人")
        self.columns("start", 55, 516, 483, 157)
        self.insight(709, "期间离职率无法从当前快照推算", "需另取统计期间的离职事件、期初和期末人数，确认分母口径后再计算。当前记录的生效时长也不等同于司龄。")

    def method(self):
        self.heading("统计口径与字段核对", "29 个原始字段分别用于筛选、去重、组织关联和分组汇总。报告不列出员工个人明细。")
        self.box(36, 140, 523, 552)
        for i, (title, keys, note) in enumerate(FIELD_GROUPS):
            y = 165 + i * 54
            self.text(52, y, title, 10.5, TEAL)
            self.text(158, y, "    ".join(keys.split()), 9.5, INK, limit=379, bold=True)
            self.text(52, y + 19, note, 9, GRAY, limit=490)
            if i < 9:
                self.line(y + 31, 52, 490)
        note = self.quality or "各图按同一人数基数计算，百分比四舍五入。结束日期等于统计日的任职已失效。"
        self.insight(709, f"姓名已填写 {self.p['names']:,} 人（{self.pct(self.p['names'])}）    /    未填 {self.total - self.p['names']:,} 人", note)
