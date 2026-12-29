"""只在本轮授权目录里解释指标和编辑要求。确认的版本不接受同名替换。"""

import re
from collections import defaultdict
from dataclasses import dataclass

from .authoring_model import rank_candidates, selectable_names
from .contracts import Step
from .interview_ranking import parse_ranking

_CHARTS = (("趋势", "trend"), ("折线", "trend"), ("堆叠", "stacked"), ("双轴", "dual"), ("正负", "diverging"), ("柱", "bar"), ("饼", "pie"), ("表格", "table"))
_DISABLE = ("关闭", "取消", "不要", "去掉", "不做", "不需要")
_FACTOR = re.compile(r"量价分解|对数平均|LMDI|对称分解", re.I)
_GROUP = re.compile(r"按\s*(?!\s|月|年|季|期|照|时|需|规|制度|要求|约定|指标|排名|前|后)([^\s，。、,；;]{1,16})")
_PERIOD = re.compile(r"(?:(?:19|20)\d{2}\s*(?:年|[-/.])\s*(?:1[0-2]|0?[1-9])\s*月?|(?:1[0-2]|0?[1-9])月份?|上月|本月|去年同期|上季度|本季度|近[一二三四五六七八九十\d]+个月)")


class Clarify(ValueError):
    def __init__(self, message, candidates=(), *, missing=False):
        super().__init__(message)
        self.candidates = candidates
        self.missing = missing


def trial_restrictions(message):
    # 访谈不决定试跑期间和公司，未应用的限制必须逐项列明。
    pending = []
    periods = list(dict.fromkeys(period.strip() for period in _PERIOD.findall(message)))
    if periods:
        pending.append(f"尚未设置统计期间（{'、'.join(periods)}），请在试跑中确认月份和基期。")
    if re.search("公司|部门|组织", re.sub(r"按照?\s*(?:公司|部门|组织)", "", message)):
        pending.append("尚未设置公司或组织筛选，请先在试跑中确认授权范围。")
    return pending


@dataclass
class Intent:
    comparison: str | None
    rank: tuple[str, int] | None
    chart: str | None
    distribution: bool | None
    diagnostics: bool | None
    decompose: bool

    def changes_steps(self, message):
        return self.decompose or any(v is not None for v in (self.rank, self.chart, self.distribution, self.diagnostics)) or bool(_GROUP.search(message))


def _toggle(message, pattern):
    match = re.search(r"(?:关闭|取消|去掉|不要|不做|不需要)?(?:" + pattern + ")", message)
    return not match[0].startswith(_DISABLE) if match else None


def parse_intent(message):
    if re.search(r"(?:引用|关联|绑定).{0,10}制度|制度.{0,10}(?:阈值|红线)", message):
        raise ValueError("请在制度依据中确认已审核的版本、适用月份和条款。")
    # 否定原比较口径与指定新口径可以在同一句中进行。
    text = re.sub(r"(?:同比|环比)\s*(?=改成|改为|换成|换为)", "", message)
    positive = re.sub(r"(?:关闭|取消|不要|去掉|不做|不需要|不再|不)\s*(?:对比|比较|同比|环比)", "", text)
    compare = set(re.findall("同比|环比", positive))
    if len(compare) > 1:
        raise ValueError("请确认本轮选择同比还是环比。")
    comparison = next(iter(compare), "" if text != positive else None)
    return Intent(
        comparison,
        parse_ranking(message),
        next((chart for word, chart in _CHARTS if word in message), None),
        _toggle(message, "结构占比|累计占比|帕累托"),
        _toggle(message, "统计偏离|异常诊断|异常检测"),
        bool(_FACTOR.search(message)),
    )


def verify_locks(current, selections, allowed):
    pinned = {}
    chosen = []
    for step in [*(current.steps if current else []), *selections]:
        key = (step.asset_id, step.version)
        item = allowed.get(key)
        if not item or getattr(step, "group", "") not in ("", *item["groups"]):
            raise Clarify("已选指标版本或分组当前不可用，请刷新目录后重新选择，不会自动更换版本。")
        if pinned.setdefault(step.asset_id, step.version) != step.version:
            raise Clarify("已选指标的版本与草稿不一致，请先在编辑器中确认更换版本。")
    for ref in selections:
        item = allowed[(ref.asset_id, ref.version)]
        if any(allowed[k, v]["name"] == item["name"] and k != ref.asset_id for k, v in pinned.items()):
            raise Clarify("已选口径与草稿中的同名指标不一致，请确认要保留的版本。")
        chosen.append(item)
    return set(pinned.items()), chosen


def _fuzzy_candidates(msg, options, limit=4):
    # 排序只用于找候选。用足够多的相邻词组交叉验证，弱相关、同名和并列结果均须作者确认。
    candidates = rank_candidates(msg, options, limit=limit)
    grams = set(re.findall(r"(?=([一-鿿]{2}))", msg)) - {"分析", "报告", "数据", "指标", "公司", "部门", "同比", "环比", "排名", "展示", "情况", "月度"}
    result = []
    for item in candidates:
        description = " ".join([*selectable_names(item), item.get("meaning") or ""])
        result.append((sum(token in description for token in grams), item))
    return sorted(result, key=lambda row: -row[0])


def _additional_terms(text):
    # 精确命中的名称已折叠为标记；并列项可能出现在首个精确命中之前。
    parts = re.split(r"再?增加|再?添加|新增|加上|加入|补充|再加|^加|以及|和|与|及|、|比较|对比|查看|看看|看", text)[1:]
    if first := re.match(r"^(?:请|帮我)?([\w]{2,40}?)(?:以及|和|与|及|、)", text):
        parts.insert(0, first[1])
    for part in parts:
        term = re.split(r"[\s，,。；;？?]|(?:的)?(?:同比|环比|月度|变化|走势|趋势|排名|分析|对比|比较|情况|指标|报表|报告|分组|数据|展示|改成|改为)", part.strip(), maxsplit=1)[0]
        term = re.sub(r"^(?:一个|一下|一项)", "", term)
        if not re.fullmatch(r"[\w]{2,40}", term) or term.endswith(("公司", "部门", "组织")):
            continue
        if re.search(r"^(?:上月|本月|去年|今年|最近|前|后|倒数|top|bottom|按|做|改|用|也|不|只|数量|差异|差额|柱状|折线|表格|饼图|分解|累计占比|结构占比|异常|统计偏离|帕累托|[0-9])", term, re.I):
            continue
        yield term


def resolve_targets(msg, current, options, allowed, selections=()):
    pinned, chosen = verify_locks(current, selections, allowed)
    by_name = defaultdict(list)
    for item in options:
        for label in dict.fromkeys(label.casefold() for label in selectable_names(item)):
            by_name[label].append(item)
    pattern = re.compile("|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True)) or r"(?!)")
    names = {}
    msg = msg.casefold()
    for label in dict.fromkeys(pattern.findall(msg)):
        matches = by_name[label]
        active = [a for a in matches if (a["id"], a["version"]) in pinned]
        if len(active or matches) != 1:
            raise Clarify("有多个同名指标或版本，请确认具体口径。", active or matches)
        names[label] = (active or matches)[0]
    for item in chosen:
        names.setdefault(item["name"].casefold(), item)

    # 不允许同一编号的新旧口径在按编号整理步骤时互相覆盖。
    identities = {(a["id"], a["version"]) for a in names.values()}
    if len(identities) > len({key for key, _ in identities}):
        raise Clarify("同一个指标只能保留一个版本，请选择所需口径。")
    versions = {int(v) for v in re.findall(r"(?<![a-z])(?:v|版本)\s*(\d+)", msg)}
    if versions and (len(identities) != 1 or versions != {v for _, v in identities}):
        raise Clarify("文字指定的版本与可用口径不一致，请在目录中选择准确版本。")

    missing = []
    for term in _additional_terms(pattern.sub("@", msg)):
        if not chosen or not rank_candidates(term, chosen):
            missing.append(term)
    if missing and (names or current and current.steps or len(missing) > 1):
        matches = rank_candidates(missing[0], options, limit=6)
        if matches:
            raise Clarify(f"请确认“{missing[0]}”采用哪个已审核口径。", matches)
        if not names:
            raise Clarify(f"当前可用目录未找到“{missing[0]}”口径。请保留草稿，或申请补充指标。", missing=True)
    if not names and not (current and current.steps):
        fuzzy = _fuzzy_candidates(msg, options)
        if fuzzy and fuzzy[0][0] >= 3 and (len(fuzzy) == 1 or fuzzy[0][0] >= fuzzy[1][0] + 2):
            winner = fuzzy[0][1]
            variants = [a for a in options if a["name"] == winner["name"]]
            if len(variants) == 1:
                names[winner["name"]] = winner
        if not names:
            if missing and not fuzzy:
                raise Clarify(f"当前可用目录未找到“{missing[0]}”口径。请保留草稿，或申请补充指标。", missing=True)
            raise Clarify("希望报告统计什么指标？请确认目录中的具体口径。", [a for _, a in fuzzy], missing=not fuzzy)
        missing.clear()
    return names, [f"当前可用目录未找到“{term}”口径。可先保留其余指标，或申请补充。" for term in dict.fromkeys(missing)]


def adjust_steps(msg, intent, current, allowed, names):
    steps = {s.asset_id: s for s in current.steps} if current else {}
    named_pattern = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True)) or r"(?!)"
    removals = re.findall(r"(去掉|移除|删除|不要看?|不看|不统计|不需要|排除)\s*(?:指标\s*)?(" + named_pattern + ")", msg.casefold())
    removed = {names[name]["id"] for _, name in removals}
    if any(action in ("移除", "删除", "去掉") and names[name]["id"] not in steps for action, name in removals):
        raise ValueError("要移除的指标不在当前草稿里，请确认后再修改。")
    for key in removed:
        steps.pop(key, None)
    selected = {a["id"]: a for a in names.values() if a["id"] not in removed}
    if not selected:
        selected = {s.asset_id: allowed[s.asset_id, s.version] for s in steps.values()}
    if not 1 <= len(steps.keys() | selected.keys()) <= 6:
        raise ValueError("请保留一到六个不同的指标。")

    factor = None
    grouping_text = msg
    if intent.decompose:
        factor_mentions = re.compile(r"(?:使用|采用|用|以|按)\s*(" + named_pattern + ")")
        candidates = {names[name]["id"] for name in factor_mentions.findall(msg.casefold())}
        if len(selected) != 2 or len(candidates) != 1:
            raise ValueError("请先写明金额指标，再用‘使用 + 数量指标名称’指定分解因子。")
        factor = candidates.pop()
        grouping_text = factor_mentions.sub(" ", msg.casefold())

    for key, item in selected.items():
        previous = steps.get(key)
        if previous and previous.version != item["version"]:
            raise ValueError("已锁定的指标版本不可自动替换，请在编辑器中确认。")
        groups = [v for v in item["groups"] if re.search(r"按\s*" + re.escape(v), grouping_text)]
        if len(groups) > 1 or _GROUP.search(grouping_text) and not groups:
            raise ValueError("请确认这个指标的分组方式，可选项为" + ("、".join(item["groups"]) or "仅汇总") + "。")
        group = groups[0] if groups else previous.group if previous else ""
        params = previous.model_dump() if previous else {}
        if intent.rank is not None:
            ranking, limit = intent.rank
            if ranking and not group:
                raise ValueError("请先选择分组，再指定前后 1 到 80 名。")
            params.update(ranking=ranking, limit=limit)
        if intent.distribution is not None:
            params.update(distribution=intent.distribution)
        if intent.diagnostics is not None:
            params.update(diagnostics=intent.diagnostics)
        if factor and key != factor:
            params.update(factor_asset=factor, method="lmdi" if re.search(r"对数平均|LMDI", msg, re.I) else "midpoint")
        params.update(asset_id=key, version=item["version"], group=group, chart=intent.chart or (previous.chart if previous else "table"))
        steps[key] = Step.model_validate(params)
    return list(steps.values())
