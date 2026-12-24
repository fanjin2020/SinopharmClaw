"""只对本轮原始用户指令分流，技能、历史和工具输出不参与意图选择。"""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

from langchain_core.messages import AIMessage

from sinopharm.config.database_capabilities import ReportFormat
from sinopharm.utils.llm_text import strip_think_blocks
from sinopharm.utils.thread_id import THREAD_ID_PATTERN

_FORMATS: dict[ReportFormat, str] = {"pdf": "PDF", "docx": "Word", "xlsx": "Excel"}
_FORMAT_RE = re.compile(r"(?<![a-z])(?:pdf|word|docx?|excel|xlsx?)(?![a-z])", re.I)
_REPORT = re.compile(r"报告|月报|年报|季报|周报|人力分析|人员分析|report")
_REFRESH = re.compile(r"最新数据|实时数据|重新(?:查|统计|取数|获取|计算)|刷新数据|更新数据|重新生成|refresh|latest data")
_NO_READ = re.compile(r"(?:不要|无需|不必|不用|禁止|不再|别)(?:再|重新)?(?:查|查询|取数|读取|访问|连接)|仅用原文|仅凭上述|不查库")
_EDIT = re.compile(r"精简|压缩|改写|润色|翻译|归纳|概括|缩写|排版|缩短|扩写|整理成|总结(?:上|刚才|这|前)|rewrite|summari[sz]e|translate")
_REFERENCE = re.compile(r"以上|上面|上述|上次|上一|上份|这份|这个|刚[才刚]|之前|前一|原文|前面|previous|last report")
_ADD = re.compile(r"补充|加一|增加|添加|再加|加上|新增")
_READ = re.compile(
    r"查(?:一?下|询|看|库|找|出|人数|公司|部门|员工|人员|组织|今年|今天|本月|现在)|统计|列出|有多少|多少[人家个]|几[人家个]|占[比多]|分布|排名|名单|明细|分组|总数|headcount|how many|list (?:the )?(?:employees|companies|departments)"
)
_TOPIC = re.compile(r"公司|部门|入职|离职|在职|在岗|人数|人力|员工|人员|职工|组织|工龄|年龄|学历|职级|岗位|人才|编制|性别|学位|男女|调动|授权范围|数据源|数据库|字段|花名册|员工号|[0-9]{5}|staff|employees?|turnover|personnel")
_METHOD = re.compile(r"如何|怎么|怎样|是什么|什么是|有什么区别|是指|意思|概念|定义|规则|方法|原理|流程|手续|举例|示例|模板|公式|为什么|有哪些步骤|可以.*吗|你能.*吗|how (?:do|can|to)|what (?:is|does)")
_FOLLOWUP = re.compile(r"^(?:其中|那.{1,28}呢|换成|继续按|按.+(?:拆|分|看)|这些人|这批|再按|还有.+呢)")
_BUSINESS = re.compile(
    r"我(?:们)?(?:属于|在哪|所在|的公司|的部门|能查|可以查|有权)|(?:哪些|哪家|哪个|所属)(?:公司|部门)|(?:公司|部门|人员|员工|组织)(?:有哪些|列表|信息|架构|情况|数量|有几|总计)"
    r"|多少|入离职|男女比例|离职率|年龄段|在岗率|画像|趋势|结构|分析|对比|现状|规模|字段|数据源|数据库|同比|环比|headcount|turnover rate"
)
# 只收紧本人请求的工具权限，不从问句推导查询字段、日期、金额或答复内容。
_PRIVATE = re.compile(
    r"我是谁|我叫什|我属于|我在哪|我所在|我(?:的|本人|个人)?(?:身份|姓名|名字|个人|基本信息|详细信息|档案|年龄|学历|学位|专业|工龄|司龄|毕业|岗位|职级|教育|同事|员工号|人员编码)"
    r"|本人|我(?:的|本人|个人)?(?!们|公司|部门|单位|集团|团队|权限|授权)[^，。？]{0,14}(?:工资|薪资|实发|年终奖|工资单)(?!分布|汇总|报告)"
)
_RECALL = re.compile(r"(?:刚才|刚刚|上个问题|上一个问题|上一轮|上次).{0,12}(?:问|说|是什么|啥)")

_KIND = Literal["recall", "personal", "chat", "data", "report", "supplement", "rewrite", "export"]


@dataclass(frozen=True)
class Turn:
    kind: _KIND
    formats: tuple[ReportFormat, ...] = ()


def decide_turn(question: str) -> Turn:
    """优先识别既有报告的操作。显式刷新和指标补查才回到受限数据通道。"""
    text = re.sub(r"\s+", " ", question.strip().lower())
    formats = tuple(dict.fromkeys("pdf" if word == "pdf" else "xlsx" if word.startswith(("xls", "excel")) else "docx" for word in _FORMAT_RE.findall(text)))
    report = bool(_REPORT.search(text))
    reference = bool(_REFERENCE.search(text))
    editing = bool(_EDIT.search(text))
    if _NO_READ.search(text):
        if formats and not editing:
            return Turn("export", formats)
        return Turn("rewrite" if reference or editing else "chat", formats)
    if _RECALL.search(text) and not editing and not _READ.search(text):
        return Turn("recall")
    if _PRIVATE.search(text) and not editing and not re.search(r"怎么算|如何计算|怎么计算|制度|模板|公司薪酬分布", text):
        return Turn("personal", formats)
    if _METHOD.search(text) and not re.search(r"(?:帮我|请|再|并|实际)(?:查|统计|计算|生成)|查询.+(?:人数|名单)|我属于|我在哪|发了多少|实发多少|应发多少", text):
        return Turn("chat")
    if _REFRESH.search(text):
        return Turn("report" if report else "data", formats)
    if report and re.search(r"29\s*列|全(?:部)?字段", text) and re.search(r"饼|柱|图表|分析|涵盖|生成", text):
        return Turn("report", formats)
    if _ADD.search(text) and _TOPIC.search(text) and (report or reference or "分析" in text):
        return Turn("supplement", formats)
    if editing:
        return Turn("rewrite", formats)
    if formats and reference and re.search(r"导出|转成|转为|转换|保存|输出|export", text):
        return Turn("export", formats)
    if re.search(r"工资|薪资|薪酬|年终奖|实发收入|应发收入|五险二金|payroll", text):
        return Turn("report" if report else "data", formats)
    if formats and not _READ.search(text) and (reference or not report or not _TOPIC.search(text) and re.search(r"导出|转成|转为|转换|保存|输出|export", text)):
        return Turn("export", formats)
    if report and re.search(r"人力|员工|人员|组织|部门|公司|统计|入职|离职|hr\b|personnel|月报|年报|季报|周报", text):
        return Turn("report", formats)
    if report and re.search(r"(?:出一份|生成|帮我出|给我出|来一份|提供|做一份|制作)(?:一份)?(?:本月|季度|年度|综合|完整|分析|图表| )*报告", text):
        return Turn("report", formats)
    if _FOLLOWUP.search(text) or (_TOPIC.search(text) and (_READ.search(text) or _BUSINESS.search(text) or re.search(r"^查|^(?:我|本|各|集团)|(?:人数|架构|名册|分布|人员|员工)$", text))):
        return Turn("data", formats)
    return Turn("chat", formats)


def visible_text(content: object) -> str:
    """只取最终文字段，防止把推理、工具参数或图片传给文件生成器。"""
    if isinstance(content, list):
        content = "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in content if isinstance(part, str) or isinstance(part, dict) and part.get("type") in ("text", "output_text"))
    if not isinstance(content, str):
        return ""
    return strip_think_blocks(content).strip()


def last_answer(messages: list) -> AIMessage | None:
    """只在当前线程的既有快照里找最近的可见正文，不遍历其他线程。"""
    for msg in reversed(messages):
        if not isinstance(msg, AIMessage) or msg.tool_calls or msg.invalid_tool_calls or msg.name == "summary":
            continue
        if msg.additional_kwargs.get("hide_from_ui") or msg.additional_kwargs.get("report_download"):
            continue
        if visible_text(msg.content):
            return msg
    return None


def download_links(thread_id: str, message_id: str | None, formats: tuple[ReportFormat, ...]) -> str:
    if not message_id or not re.fullmatch(THREAD_ID_PATTERN, thread_id):
        return ""
    target = f"/api/threads/{thread_id}/report?message_id={quote(message_id, safe='')}"
    return "　".join(f"[下载{_FORMATS[fmt]}]({target}&format={fmt})" for fmt in formats)
