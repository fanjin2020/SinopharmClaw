"""只解释当前技能能兑现的条件。所有识别结果在编译时按实时授权再检查。"""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.gateway.applications import periods

from .contracts import Trial

STOP = re.compile(r"取消|先别|不要查|别查|停止|不查|不要生成|关闭.*(?:窗口|弹窗)|只解释|怎么(?:用|下载|关闭)|按钮在哪")
MONTHS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
CODE = re.compile(r"公司[=＝]([A-Za-z0-9_.-]{1,64})(?![A-Za-z0-9_.-])")
FILLERS = re.compile(r"请问|麻烦|帮我|给我|为我|查询|帮忙|看一下|我想看|看看|是多少|有多少|怎么样|就行|全部授权公司|我能看的公司|按我的范围|出个|生成|出具|制作|执行|运行|一份|汇总|合计|总计|月报|统计|报告|请|的|呢|[，。！？,?!、\s]")
ACCOUNTING_PERIOD = r"今年以来|本年累计|截至最近结[账算]月|最近一个已结[账算]月|最近结[账算]月"


class Clarification(HTTPException):
    def __init__(self, kind, reason, *, term="", choices=(), last_closed=None):
        super().__init__(422, reason)
        self.card = dict(kind=kind)
        if term:
            self.card.update(term=term, choices=list(choices)[:3], more=len(choices) > 3)
        if last_closed:
            self.card["last_closed"] = last_closed


def month(ym):
    return f"{ym // 100:04d}-{ym % 100:02d}"


def ask(detail):
    raise HTTPException(422, detail)


def period_of(text, closed):
    text = re.sub(r"(?:19|20)\d{2}-\d{1,2}(?![\d-])", lambda m: m[0].replace("-", "年") + "月", text)
    text = re.sub(r"([一二三四五六七八九十]+)月", lambda m: str(MONTHS.index(m[1]) + 1) + "月" if m[1] in MONTHS else m[0], text)
    if requested := re.search(ACCOUNTING_PERIOD, text):
        if not closed:
            raise Clarification("period", "关账状态未知或没有完整的共同结账期间，请指定统计月份。", term=requested[0])
        ytd = "今年以来" in text or "本年累计" in text
        if ytd and closed[:4] != str(datetime.now(ZoneInfo("Asia/Shanghai")).year):
            raise Clarification("period", "本年度缺少共同已结账月份，请指定统计月份。", term=requested[0])
        target = (closed[:4] + "年1月至" + closed[5:] + "月") if ytd else closed.replace("-", "")
        text = re.sub(ACCOUNTING_PERIOD, target, text)
    try:
        data = periods.parse(text)
    except ValueError as exc:
        if str(exc) == "计算同比或环比需要指定统计期间":
            raise Clarification("period", str(exc), last_closed=closed) from exc
        ask(str(exc))
    if not data.start:
        raise Clarification("period", "请选择统计月份或补充连续区间。", last_closed=closed)
    if data.length > 12 or data.start < 190001 or data.end > 210001:
        ask("请选择 1900 至 2099 年间最多连续十二个月。")
    return data


def org_terms(organizations):
    # 只从授权目录提取名称和简称。存在歧义时保留全部编码，交由调用方提示确认。
    names = {}
    for u in organizations:
        for label in {u.name, re.sub(r"(股份有限公司|有限责任公司|有限公司|公司)$", "", u.name)}:
            if len(label) >= 2 and label not in ("本部", "总部"):
                names.setdefault(label, set()).add(u.code)
    return names


def ambiguous_organization(term, codes):
    return Clarification("organization", "公司名称不唯一，请选择已授权的公司编码。", term=term, choices=sorted(codes))


def _constraints(text, labels, organizations, unit):
    text = re.sub(r"^/studio-[\w-]+\s*", "", text.strip())
    if STOP.search(text):
        ask("已停止，未进行业务取数。")
    text = re.sub(r"\s+", " ", text)
    # 业务指标名只作为一个整体消费。示例问法不充当可忽略条件。
    for label in sorted(set(labels), key=len, reverse=True):
        if label and not re.search(r"\d{4}[-年]|公司[=＝]|排除|仅限|只看|不含", label):
            text = text.replace(re.sub(r"\s+", "", label), " ")
    if unit:
        # 仅允许明确要求输出资产原单位，单位换算必须使用独立审核的口径。
        text = re.sub("金额用" + re.escape(unit) + r"(?=$|[，。！,！？?\s])", " ", text)
    picked = set()
    allowed = {u.code for u in organizations or ()}

    def code(m):
        if organizations is not None and m[1] not in allowed:
            raise HTTPException(403, "所选组织不在可用范围，请重新确认。")
        picked.add(m[1])
        return " "

    # 不拼接相邻公司编码。显式编码与名称使用同一授权集合。
    text = CODE.sub(code, text)
    if "公司=" in text or "公司＝" in text:
        ask("请核对公司编码。")
    exclude = "排除" in text or ("除" in text and "之外" in text)
    if exclude:
        if picked or not allowed:
            ask("请按公司名称确认排除范围。")
        prefix, _, tail = text.partition("排除" if "排除" in text else "除")
        if any(label in prefix for u in organizations for label in [u.name, re.sub(r"(股份有限公司|有限责任公司|有限公司|公司)$", "", u.name)] if label) or re.search("排除|只看|不含|仅限", tail):
            ask("包含和排除条件需要分别确认。")
        text = prefix + " " + tail.replace("之外", "", 1)
    if organizations:
        names = org_terms(organizations)
        # 裸编码必须完整匹配且同时含字母与数字，避免吞掉月份、岗位编号或编码子串。
        for token in re.findall(r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]{2,64}(?![A-Za-z0-9_.-])", text):
            if token in allowed and re.search(r"[A-Za-z]", token) and re.search(r"\d", token):
                if exclude:
                    ask("排除范围请使用完整组织名称。")
                picked.add(token)
                text = re.sub(r"(?<![A-Za-z0-9_.-])" + re.escape(token) + r"(?![A-Za-z0-9_.-])", " ", text)
        for name in sorted(names, key=lambda value: (-len(value), value)):
            if name in text:
                if len(names[name]) != 1:
                    if exclude:
                        ask("排除范围含重名公司，请明确要查询的公司编码。")
                    raise ambiguous_organization(name, names[name])
                picked.update(names[name])
                text = text.replace(name, " ")
    if exclude:
        if not picked or not allowed - picked:
            ask("排除后没有可确认的组织，请重新指定范围。")
        picked = allowed - picked
    if picked:
        if len(picked) == 2:
            text = text.replace("两家公司", "").replace("两家", "")
        text = text.replace("只看", "")
        text = re.sub(r"(?<= )和(?= )", " ", text)
    return text.replace(" ", ""), sorted(picked)


def _trial(text, companies, closed, groups):
    info = period_of(text, closed)
    rest = info.rest
    for group in groups:
        if group:
            rest = re.sub("按" + re.escape(group) + "(?:分组|拆分)?", "", rest)
    if FILLERS.sub("", rest):
        ask("已识别期间 " + info.label + "，仍有未确认的人群、组织或筛选条件。请核对技能口径后重述，未扩大查询范围。")
    return Trial(month=month(info.start), end_month=month(periods.shift(info.end, -1)) if info.length > 1 else None, comparison=info.comparison, companies=companies)


def parameters(text, labels, *, organizations=None, closed=None, groups=(), unit=""):
    remaining, companies = _constraints(text, labels, organizations, unit)
    return _trial(remaining, companies, closed, groups)


async def preflight(uid, app, body, text, *, with_availability=False):
    from app.gateway.applications.metrics import Graph, terms

    from . import assets, availability
    from .access import policy, session

    async with session()() as db:
        access = await policy(db, uid, app)
        labels = [body.title]
        # 先解析授权组织，再编译指标。联合来源的完整授权集合可能不同，不能用全集代替选中的公司。
        _, picked = _constraints(text, labels, access[1], "")
        probe = Trial(month=assets.metadata_month(), companies=picked)
        plans, _ = await assets.prepare(db, uid, app, body.steps, probe)
        if len(plans) == 1:
            plan = plans[0]
            labels.append(plan.info["name"])
            if not plan.joint:
                graph = Graph(plan.row["published"]["metrics"])
                labels.extend(terms(graph.items[plan.plan.names[0]]))
        groups = {p.step.group for p in plans}
        groups = groups if len(groups) == 1 else ()
        unit = plans[0].info.get("unit", "") if len({p.info.get("unit") for p in plans}) == 1 else ""
        remaining, companies = _constraints(text, labels, access[1], unit)
        try:
            # 明确给定的统计期间一律保留。只有相对关账月或缺月份时才查找共同期间。
            trial = _trial(remaining, companies, None, groups)
        except Clarification as exc:
            if exc.card["kind"] != "period":
                raise
            if companies != picked:
                plans, _ = await assets.prepare(db, uid, app, body.steps, Trial(month=probe.month, companies=companies))
            comparison = next((mode for mode in ("同比", "环比") if mode in remaining), "")
            ytd = "今年以来" in remaining or "本年累计" in remaining
            dates = await availability.asset_closures(db, plans, comparison=comparison, year_to_date=ytd)
            trial = _trial(remaining, companies, dates[0] if dates else None, groups)
        status = await availability.inspect_trial(db, uid, app, body.steps, trial)
        if re.search(ACCOUNTING_PERIOD, remaining) and status.state != "closed":
            raise Clarification("period", "共同关账状态已变化，请重新确认统计月份。")
        return (trial, status) if with_availability else trial
