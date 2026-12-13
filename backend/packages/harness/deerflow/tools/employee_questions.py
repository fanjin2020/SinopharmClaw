"""识别本人档案问题。会话历史只决定话题和月份，不决定员工或可读范围。"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal, cast

from deerflow.agents.middlewares.account_identity import identity_intent

Section = Literal["overview", "identity", "code", "job", "education", "service", "age", "entry", "team", "pay"]


@dataclass(frozen=True)
class PersonalQuestion:
    section: Section
    month: int | None = None


# 仅接管主语明确的本人请求。分析、改写、批量比较和查询他人仍由通用调度处理。
_OTHER = re.compile(
    r"公司员工|我司|我们|我公司|同事的|我的下属|他|她|别人|所有人|名单|翻译|改写|润色|写一|导出|报告|制度|模板|统计|分布|比较|对比|筛选|不要|不用|不查|无需|换个话题|新问题|如何|怎么算|为什么|什么是|你的|你自己|您自己|你本人|[“”‘’「」《》:：]"
)
_PREFIX = re.compile(
    r"^(?:你好|请问|请|麻烦|能否|能不能|能|你能|你可以|可以|你|帮我|给我|替我|我想知道|我想了解|我想|把|将|"
    r"查一下|查询|查查|查下|查看|查|看一下|看看|告诉我|说说|说一下|列出|给出|显示|展示|提供|介绍|详细|完整|具体|一下子|一下|下|再|那)+"
)
_FIELDS = {
    "code": r"工号|员工号|员工编码|人员编码|员工编号",
    "job": r"岗位|职务|职位|职级|任职信息|任职地点|工作地点|上班地点|在岗状态|主职|做什么工作|什么岗位",
    "education": r"学历|学位|毕业院校|毕业学校|大学|学校|专业|教育经历|教育背景|毕业于哪[所个家]学校|哪[所个家]大学毕业",
    "service": r"工龄|参加工作|工作年限|工作了多少年|工作几年|工作多久",
    "age": r"年龄|多大|几岁",
    "entry": r"入职日期|入职时间|何时入职|什么时候入职|哪年入职|司龄",
}
_DETAIL = re.compile(
    r"(?:个人|员工|人事|人员|本人|基本|详细|完整|全部|具体|更多|档案|简历|资料|信息|情况|简介|履历|"
    r"介绍|说明|展示|列出|发给我|告诉我|给我|说说|说|看|一下子|一下|下|一遍|点|清楚|一点|些|再|展开|补充|都有哪些|有哪些|是什么|的|发我|吧|呢|吗|嘛|呀|啊|讲讲|讲|一些|更|地|得)++"
)
_PAY = re.compile(r"工资|薪水|薪资|薪酬|实发收入|应发收入|月薪")
_MONTH = re.compile(r"(?<!\d)(?:(\d{4})年?)?(1[0-2]|0?[1-9])月|(?<!\d)(\d{4})(0[1-9]|1[0-2])(?!\d)")
_RELATIVE = re.compile(r"(?:那|再看|换成|还有)?(?:上上个?月|上个?月|这个月|当月|本月|(?:\d{4}年)?(?:0?[1-9]|1[0-2])月|\d{4}(?:0[1-9]|1[0-2]))(?:的|呢|哪|吗|呀|是多少)*$")


def _compact(question: str) -> str:
    return re.sub(r"[\s，、,？！!?。.]", "", question)


def _pay_month(text: str, today: date, previous: int | None = None) -> int:
    if match := _MONTH.search(text):
        return int(match[1] or match[3] or today.year) * 100 + int(match[2] or match[4])
    if "上月" in text or "上个月" in text:
        year, month = divmod(previous, 100) if previous else (today.year, today.month)
        months = year * 12 + month - (3 if "上上" in text else 2)
        return months // 12 * 100 + months % 12 + 1
    return today.year * 100 + today.month


def _direct(text: str, today: date, follow: bool) -> PersonalQuestion | None:
    if not text or len(text) > 96 or _OTHER.search(text):
        return None
    rest = _PREFIX.sub("", text)
    subject = re.match(r"^(?:当前登录(?:用户|账号|员工)|本人|自己|我)(?:本人)?(?:的|得)?", rest)
    if not subject and not follow:
        return None
    body = rest[subject.end() :] if subject else rest
    if re.fullmatch(r"(?:一?[点些])?[吧呢吗嘛呀啊]?", body) and re.search(r"介绍|详细|具体", text):
        return PersonalQuestion("overview")
    if _DETAIL.fullmatch(body) and re.search(r"信息|档案|资料|介绍|情况|简历|履历|详细|具体|展开|简介", body):
        return PersonalQuestion("overview")
    if re.fullmatch(r"(?:同部门|部门|所在部门|部门里|部门的|所在部门的)?(?:同事|同部门同事|员工|人)?(?:一共|总共|共有|有)?(?:多少|几)(?:个|位|名)?(?:人|同事|员工|位同事|个同事)?(?:呢|啊|呀)?", body) and re.search(r"同事|部门", body):
        return PersonalQuestion("team")
    if _PAY.search(body) and not re.search(r"年度|全年|季度|年终奖|明细|别人|以外|怎么算|怎么|[至到]|[一二三四五六七八九十]月", body):
        clean = _MONTH.sub("", body)
        if len(_MONTH.findall(body)) > 1:
            return None
        if re.fullmatch(r"(?:个人|上上个?月|上个?月|这个月|当月|本月|工资|薪水|薪资|薪酬|实发收入|应发收入|月薪|发了|多少钱|是多少|多少|情况|呢|的|啊|呀|吗|有|现在|今年|是)+", clean):
            return PersonalQuestion("pay", _pay_month(body, today))
    # 剩余词需都是提问修饰词，避免把“我的岗位有多少人”等统计当成本人查询。
    found = [key for key, pattern in _FIELDS.items() if re.search(pattern, body)]
    if found:
        rest = body
        for key in found:
            rest = re.sub(_FIELDS[key], "", rest)
        if re.fullmatch(r"(?:和|与|及|以及|的|是|在|有|什么时候|什么|多少|哪[里个儿所家]|几|年|时间|日期|最[高新]|首次|呢|吗|吧|呀|啊|分别|一下|介绍|详细|下|现在|目前|今年|多长|了|多久|为|具体)*+", rest):
            return PersonalQuestion(cast(Section, found[0]) if len(found) == 1 else "overview")
    return None


def personal_question(question: str, previous: Iterable[str], today: date) -> PersonalQuestion | None:
    """按相邻用户问题追溯身份话题，遇到新话题立即停止。"""
    text = _compact(question)
    if explicit := _direct(text, today, False):
        return explicit
    short = _direct(text, today, True)
    month = _RELATIVE.fullmatch(text)
    if not (short or month):
        return None
    anchor = None
    months = []
    for prior in previous:
        raw = _compact(prior)
        if identity_intent(raw):
            anchor = PersonalQuestion("identity")
            break
        if explicit := _direct(raw, today, False):
            anchor = explicit
            break
        if _RELATIVE.fullmatch(raw):
            months.append(raw)
        elif month or not _direct(raw, today, True):
            break
    if not anchor:
        return None
    if month:
        if anchor.section != "pay":
            return None
        value = anchor.month
        for raw in [*reversed(months), text]:
            value = _pay_month(raw, today, value)
        return PersonalQuestion("pay", value)
    return short


def needs_personal_tool(text: str) -> bool:
    """措辞复杂但指向本人时允许模型选择本人档案，不开放按姓名检索的替代路径。"""
    text = _compact(text)
    return bool(
        not _OTHER.search(text)
        and not _PAY.search(text)
        and re.search(
            r"(?:我的|本人|我个人|我所学|我从事|我毕业|我目前的|我现在的).{0,16}"
            r"(?:档案|教育|专业|毕业|学校|学历|履历|背景|学位|个人信息|个人资料|职业经历|工作经历|任职经历|岗位职责|岗位背景|职级情况|基本信息|个人情况|详细信息)",
            text,
        )
    )


def render_personal(result: dict) -> str:
    """直接回答只格式化已授权字段，不补写缺失信息。"""
    if result.get("error"):
        return result["error"]
    fields = result.get("my_profile")
    if not fields:
        return "本次未取得可用的本人档案，请核对绑定和访问权限。"
    lines = []
    groups = {"姓名": "身份与组织", "岗位": "任职情况", "最高学历": "教育背景", "首次参加工作日期": "工作经历"}
    detailed = len(fields) > 6
    for label, value in fields.items():
        if detailed and label in groups:
            lines.append(f"\n**{groups[label]}**\n")
        value = "未记录" if value is None or not str(value).strip() else " ".join(str(value).split())
        value = re.sub(r"([\\\x60*_\[\]<>|])", r"\\\1", value)
        lines.append(f"- **{label}**　{value}")
    heading = "您的个人基本信息" if detailed else "本人查询结果"
    return f"**{heading}**（截至 {result['as_of']}）\n\n" + "\n".join(lines)
