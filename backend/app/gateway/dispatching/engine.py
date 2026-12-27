"""中文字符特征、质心、轻量网络和实时目录联合调度。推断只依赖标准库。"""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import blake2b, sha256
from unicodedata import normalize

from app.gateway.dispatching import network
from app.gateway.dispatching.starter import EXAMPLES
from sinopharm.tools import dispatch_intent as turns

# 这些表达只用于补充已绑定技能的检索词，不用于判断数据权限或替代数据库口径。
SKILL_HINTS = {
    "payroll-report": "工资 薪酬 薪资 发薪 总收入 年终奖 工资总额 津补贴 人工成本 实发收入 五险二金 薪酬报告",
    "hr-organization-personnel-report": "员工 人数 人员结构 人力资源 人力报告 人员报告 人员分析 人员分布 在职 人效 入职 离职率 年龄 性别 学历 男女比例 组织架构",
    "ppt-generation": "幻灯片 演示文稿 制作PPT",
    "chart-visualization": "绘图 柱状图 画饼图 折线图 可视化",
    "image-generation": "生成图片 画一张图",
    "academic-paper-review": "学术论文审稿 论文评审",
    "deep-research": "深度研究 调研报告",
    "data-analysis": "数据分析 描述统计 相关性",
}
PERIOD = re.compile(r"(?:20\d{2}年|今年|去年|本年|上年)(?:[上下]半年|第?[一二三四1-4]季度|(?:1[0-2]|0?[1-9])月)?|20\d{2}(?:0[1-9]|1[0-2])|(?:上|本|这)个?(?:月|季度)")
FOLLOW = re.compile(r"^(?:那|再|还|继续|上面|其中|他们|这些|分别|按|换成|改成|也看|对比)|(?:呢|怎么样|同比|环比)[？?。]*$")
IGNORE = re.compile(r"^(?:你好[啊呀]?|在吗|谢谢|好的?|你是谁|我是谁|介绍你自己|早上好|再见)[!！？?。]*$")
NOISE = re.compile(r"请问|请帮我|帮我|麻烦|请|生成一份|给我|一份|一下|看看|查询|统计一下|有多少|是多少|怎么样|能否|能不能|分析一下")
GENERIC = {"报告", "分析", "统计", "查询", "系统", "应用", "公司", "部门", "数据", "生成", "智能", "服务", "助手", "情况", "详细", "集团", "管理", "可以", "问题", "推荐", "怎么", "信息", "专业", "年度", "月份", "汇总"}


@dataclass(frozen=True)
class Agent:
    id: str
    app: str
    name: str
    description: str
    skills: dict[str, str]
    reference: str = ""
    follow: bool = True
    sources: dict[str, list[str]] = field(default_factory=dict)
    joints: dict[str, list[str]] = field(default_factory=dict)
    source_names: dict[str, str] = field(default_factory=dict)
    source_kinds: dict[str, str] = field(default_factory=dict)
    signatures: dict[str, str] = field(default_factory=dict)
    joint_blocked: bool = False
    asset_views: dict[str, str] = field(default_factory=dict)


@dataclass
class Choice:
    agent: str = ""
    skill: str = ""
    score: float = 0
    state: str = "unmatched"
    period: str = ""
    reference: str = ""
    candidates: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    source_names: list[str] = field(default_factory=list)
    inherited: bool = False
    version: str = ""
    thread: str = ""
    user: str = ""
    app: str = ""
    company: str = ""
    intent: str = ""
    group: str = ""
    depth: int = 0
    operation: str = "normal"
    sequential: bool = False
    parts: list[str] = field(default_factory=list, repr=False)
    compose: bool = False
    tracked: bool = False
    tasks: list = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    elapsed_ms: float = 0
    exact: bool = False
    # 仅说明候选分类器参与了排序，不代表命中或批准执行。
    classifier_ranked: bool = False
    plan_json: dict | None = None
    routing_tier: str = "stage1"
    l0_retries: int = 0
    sample_id: str = ""
    sample_revision: int = 0
    shadow: object | None = field(default=None, repr=False)
    shadow_version: str = ""
    gap: float = 0
    options: list[str] = field(default_factory=list, repr=False)
    signal_stamp: str = field(default="", repr=False)
    invalid_plan: bool = False
    signatures: dict = field(default_factory=dict)
    continuation: tuple | None = field(default=None, repr=False)

    def context(self):
        return {k: getattr(self, k) for k in ("agent", "skill", "period", "company", "app", "group", "depth")}


def family(name):
    return re.sub(r"-v\d+$", "", name)


def hints(name):
    return SKILL_HINTS.get(family(name), "")


@lru_cache(maxsize=1)
def initial_model():
    """首次提问时在本机训练一次。进程内只缓存固定示例的向量，不缓存用户授权。"""
    return fit([dict(agent_id=label, question=q) for label, questions in EXAMPLES.items() for q in questions])


def clean(text):
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", normalize("NFKC", text).casefold()).strip("_")


def terms(text):
    return {word for part in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.casefold()) for width in (2, 3, 4) for i in range(len(part) - width + 1) if (word := part[i : i + width]) not in GENERIC and not word.isdigit()}


def features(text):
    words = terms(NOISE.sub("", PERIOD.sub(" ", text))[:300])
    words.update(re.findall(r"(?<![a-z0-9])[a-z]{2,8}[-_]\d{1,4}(?!\d)", text.casefold()[:300]))
    return {blake2b(k.encode(), digest_size=8).hexdigest(): len(k) / 2 for k in sorted(words)}


def unit(v):
    length = math.sqrt(sum(x * x for x in v.values())) or 1
    return {k: round(x / length, 6) for k, x in v.items()}


def fit(examples):
    """按智能体和技能分别拟合质心。只保存散列特征与权重，不序列化可执行对象。"""
    vectors = [(e, features(e["question"])) for e in examples]
    freq = Counter(k for _, v in vectors for k in v)
    idf = {k: round(1 + math.log((1 + len(vectors)) / (1 + n)), 5) for k, n in freq.items()}
    groups = defaultdict(Counter)
    exemplars = defaultdict(list)
    exact = {}
    for e, v in vectors:
        if not v:
            continue
        vec = unit({k: w * idf[k] for k, w in v.items()})
        # 带技能标签的样本只训练联合类别。技能解绑后，它的专有词也不能继续给智能体加分。
        label = label_of(e)
        exact[sha256(clean(e["question"]).encode()).hexdigest()] = label
        groups[label].update(vec)
        exemplars[label].append(vec)
    # 每类保留少量代表问法，避免少数同义问法被大量其他样本稀释。
    return dict(schema=1, idf=idf, exact=exact, classes={k: [unit(v), *exemplars[k][-16:]] for k, v in groups.items()})


def label_of(e):
    return e["agent_id"] + ("/" + e["skill"] if e.get("skill") else "")


def train(rows, hard_negatives=None):
    base = fit(rows)
    inputs = [(label_of(e), NOISE.sub("", PERIOD.sub(" ", e["question"]))) for e in rows if label_of(e) in base["classes"]]
    return {**base, "schema": 2, "network": network.train(inputs, hard_negatives), "apps": {e["agent_id"]: e["app_id"] for e in rows}}


def _restricted(model, agents):
    if not model:
        return None
    apps = model.get("apps", {})
    live = {name for a in agents if apps.get(a.id, a.app) == a.app for name in (a.id, *(a.id + "/" + s for s in a.skills))}
    return {**model, "classes": {k: v for k, v in model["classes"].items() if k in live}}


def learned(model, text):
    if not model:
        return {}
    v = unit({k: w * model["idf"].get(k, 1) for k, w in features(text).items()})
    return {label: max(sum(x * c.get(k, 0) for k, x in v.items()) for c in centers) for label, centers in model["classes"].items()}


def lexical(words, text):
    if not words:
        return 0
    normalized = normalize("NFKC", text[:1200]).casefold()
    hits = [w for w in words if w in normalized]
    if not hits:
        return 0
    # 短问句至少需要一处有业务意义的连续命中，通用动词不单独触发技能。
    strongest = max(map(len, hits))
    return min(0.98, 0.43 + 0.11 * (strongest - 2) + 0.4 * len(hits) / len(words))


# 只把省略了主语的短追问当成延续。完整的新业务问题即使以“呢”结尾也要独立评分。
ELLIPSIS = re.compile(
    r"(?:那|再|也|还|请|想|继续|看看|看|换成|换|改成|改为|其中|分别|对比|比较|按各|按|分|的|跟|和|各|公司编码[A-Za-z0-9_-]{2,30}|[一二三四五六七八九十]级公司|"
    r"公司|部门|岗位|学历|性别|年龄|地区|月度|季度|年度|同比|环比|趋势|排名|分布|明细|总计|汇总|统计|呢|吗|多少|如何|怎么样|一下|上半年|下半年|[一二三四]季度|[0-9]{1,2}月|[，,。?!？\s])"
)
SPLIT = re.compile(r"(?:[，,。;；、\n]+|并且|同时|然后|随后|接着|另外|以及|还有|和|与|并(?=查|分析|统计|生成))")


def route(text, agents, *, model=None, threshold=0.44, margin=0.07, previous=None, locked="", inherit=True):
    original = normalize("NFKC", text).strip()[:3000]
    op = turns.classify(original)
    if op.kind != "correction" and re.search(r"先别查|不要查|不用查|^(?:请|帮我)?取消(?!比较)|取消(?:查询|执行)|禁止查询|不要取数", original):
        return Choice(state="cancelled", operation="cancel", reasons=["已停止业务查询"])
    if re.search(r"关闭.*(?:弹窗|对话框)|按钮在哪|只解释|只讲概念|怎么(?:使用|操作|下载)|不要生成文件", original):
        return Choice(state="general", operation="general", reasons=["界面帮助或概念解释，不调用业务工具"])
    text = op.text
    allowed = [a for a in agents if not locked or a.id == locked]
    prev = next((a for a in allowed if inherit and previous and a.follow and a.id == previous.get("agent") and a.app == previous.get("app") and (not previous.get("skill") or previous["skill"] in a.skills)), None)
    if op.kind == "reset" or not prev:
        previous = None
    if op.kind in {"cancel", "general"}:
        return Choice(state="cancelled" if op.kind == "cancel" else "general", operation=op.kind, reasons=["本轮不调用业务工具"])
    # 人工审核的否定、澄清和通用样本只会收窄权限，不会创建业务目标。
    stop = control_match(original, model)
    if stop and not (previous and stop == "clarify"):
        return Choice(state=stop, operation="control", reasons=["已审核的控制意图"], exact=True)
    if turns.needs_previous(text, PERIOD.sub(" ", text)):
        if not previous:
            return Choice(state="clarify", operation="missing", reasons=["缺少可用的上文或上轮权限已变化"])
        return continuation(prev, previous, text)
    raw_key = sha256(clean(original).encode()).hexdigest()
    if op.kind == "correction" and (model or {}).get("exact", {}).get(raw_key):
        text = original
    joint = [(a, k) for a in allowed for k in a.joints if k in text]
    if joint:
        apps = {a.app for a, _ in joint}
        allowed = [a for a in allowed if a.app in apps]
    if model:
        known = model.get("exact", {}).get(sha256(clean(text).encode()).hexdigest())
        if known and not locked and known in model["classes"] and known not in _restricted(model, allowed)["classes"]:
            return Choice(state="clarify", operation="revoked", reasons=["原目标不在当前授权范围内"])
    model = _restricted(model, allowed)
    args = dict(model=model, threshold=threshold, margin=margin, locked=locked)
    result = _single(text, allowed, previous=previous, inherit=inherit, **args)
    result.operation = op.kind
    if previous and op.kind in {"correction", "add"} and result.agent == prev.id and result.app == prev.app:
        carry_scope(result, previous, text)
    if op.kind == "correction" and not result.agent:
        return Choice(state="clarify", operation="correction", reasons=["更正后的目标不明确"])
    # 人工审核的整句和已由应用层核验的联合指标优先，不能按连接词拆开。
    if joint:
        if len({a.app for a, _ in joint}) > 1:
            return Choice(state="ambiguous", reasons=["多个应用存在匹配的联合指标"])
        result.sources = list(dict.fromkeys(sid for a, k in joint for sid in a.joints[k]))
        result.reasons.append("已授权联合指标")
        return result
    if result.exact or not allowed or op.kind == "correction":
        return result
    if op.kind == "add" and previous and previous.get("skill") and result.skill and (result.agent, result.skill) != (prev.id, previous["skill"]):
        first = continuation(prev, previous, "")
        return combined([first, result], ["", text], False, first)
    if not SPLIT.search(text):
        return result
    tasks = {}
    missed = False
    for part in SPLIT.split(text, maxsplit=12):
        part = part.strip()
        if len(part) < 2:
            continue
        sub = _single(part, allowed, inherit=False, **args)
        if sub.state in {"agent", "skill"} and sub.score >= threshold:
            tasks[(sub.agent, sub.skill)] = (sub, part)
        elif not turns.needs_previous(part, PERIOD.sub(" ", part)):
            missed = True
    for key, skill in list(tasks):
        if skill:
            tasks.pop((key, ""), None)
    if missed and re.search(r"同时|分别|然后|并且|接着|另外", text):
        return Choice(state="clarify", reasons=["部分任务未匹配到授权目标"])
    if len(tasks) > 6:
        return Choice(state="clarify", reasons=["任务超出六步限制"])
    if len(tasks) > 1:
        choices, parts = zip(*tasks.values(), strict=True)
        return combined(choices, parts, turns.sequential(text), result)
    return result


def control_match(text, model):
    if not model or not model.get("controls"):
        return ""
    controls = model["controls"]
    label = controls["exact"].get(sha256(clean(text).encode()).hexdigest())
    if label:
        return label
    scores = sorted(((score, k) for k, score in learned(controls, text).items()), reverse=True)
    # 不把不确定的负样本扩展成业务授权或覆盖独立审核的正样本。
    if scores and scores[0][0] >= 0.93 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.08) and sha256(clean(text).encode()).hexdigest() not in model["exact"]:
        return scores[0][1]
    return ""


def carry_scope(result, previous, text):
    result.inherited = True
    result.depth = previous.get("depth", 0) + 1
    result.period = "至".join(PERIOD.findall(text)[:2]) or previous.get("period", "")
    match = re.search(r"公司(?:编码|代码)\s*[A-Za-z0-9_-]{2,30}", text)
    result.company = match[0] if match else previous.get("company", "")
    result.group = turns.group(text) or previous.get("group", "")


def continuation(agent, previous, text):
    skill = previous.get("skill", "")
    result = Choice(agent=agent.id, app=agent.app, reference=agent.reference, skill=skill, state="skill" if skill else "agent", operation="follow", score=1.0, reasons=["沿用已复核的上轮目标和条件"])
    carry_scope(result, previous, text)
    return result


def combined(choices, parts, sequential, scope):
    tasks = [dict(agent=sub.agent, skill=sub.skill, app=sub.app, sources=sub.sources) for sub in choices]
    return Choice(
        state="multi_task",
        tasks=tasks,
        parts=list(parts),
        sequential=sequential,
        classifier_ranked=all(sub.classifier_ranked for sub in choices),
        score=min(sub.score for sub in choices),
        group=scope.group,
        period=scope.period,
        company=scope.company,
        inherited=scope.inherited,
        depth=scope.depth,
        reasons=["按依赖顺序处理" if sequential else "并行处理不同业务目标"],
    )


def _single(text, agents, *, model=None, threshold=0.44, margin=0.07, previous=None, locked="", inherit=True):
    text = normalize("NFKC", text).strip()[:2000]
    if IGNORE.fullmatch(text) or not text:
        return Choice(state="general")
    prev = previous or {}
    elliptical = not ELLIPSIS.sub("", PERIOD.sub(" ", text))
    follow = bool(inherit and prev and (elliptical or FOLLOW.search(text)) and not re.search("新话题|换个话题|不沿用|天气|写诗|讲个笑话", text))
    # 管理员已审核的同一问法优先于词面匹配。旧版本已经失效的标签不能复活，也不能覆盖手动入口。
    known = (model or {}).get("exact", {}).get(sha256(clean(text).encode()).hexdigest(), "")
    key, _, skill = known.partition("/")
    exact = bool(known and known in model["classes"] and (not locked or key == locked))
    exact = exact and any(a.id == key and (not skill or skill in a.skills) for a in agents)
    query = NOISE.sub("", PERIOD.sub(" ", text))
    words = terms(query)
    fitted = learned(model, text)
    neural = network.predict((model or {}).get("network"), query, (model or {}).get("classes", {}))
    combined = {k: max(v, neural.get(k, 0)) for k, v in fitted.items()}
    if (model or {}).get("semantic"):
        from app.enterprise.router_v3.embedder import scores

        for target_key, semantic in scores(text, agents).items():
            combined[target_key] = max(combined.get(target_key, 0), semantic)
    baseline = learned(initial_model(), text)
    ranked = []
    app_counts = Counter(a.app for a in agents)
    folded = text.casefold()
    for a in agents:
        if (locked and locked != a.id) or (exact and key != a.id):
            continue
        carry = follow and a.follow and prev.get("agent") == a.id and prev.get("app") == a.app and (not prev.get("skill") or prev["skill"] in a.skills)
        sources = [sid for sid, tags in a.sources.items() if any(len(t) > 1 and t.casefold() in folded for t in tags)]
        joint = any(name in text for name in a.joints)
        skills = []
        for name, desc in a.skills.items():
            score = max(lexical(words, hints(name)), lexical(words, name + " " + desc) * 0.88, baseline.get(family(name), 0) * 0.95, combined.get(a.id + "/" + name, 0))
            if carry and elliptical and prev.get("skill") == name:
                score = max(score, 0.65)
            skills.append((score, name))
        skills.sort(reverse=True)
        if exact:
            skills = [(1.0, skill)] if skill else []
        # 同应用的来源词由所有智能体共享，应先定位应用，再让各自的技能与问法拉开分差。
        source_score = 0.92 if joint else 0.78 if sources else 0
        if app_counts[a.app] > 1 and source_score:
            source_score = min(threshold, source_score)
        score = max(combined.get(a.id, 0), lexical(words, a.name), lexical(words, a.description) * 0.86, source_score, skills[0][0] if skills else 0)
        if exact or (len(a.name) >= 2 and a.name.casefold() in text.casefold()):
            score = 1.0
        if carry and elliptical:
            score = max(score, 0.56)
        ranked.append((round(score, 4), a, skills, sources))
    ranked.sort(key=lambda r: -r[0])
    if not ranked:
        return Choice()
    score, a, skills, sources = ranked[0]
    picked = Choice(score=score, candidates=[dict(id=x.id, name=x.name, score=s) for s, x, _, _ in ranked[:3] if s > 0])
    picked.classifier_ranked = bool(fitted) and not exact and not any(k in text for a in agents for k in a.joints)
    picked.gap = score - (ranked[1][0] if len(ranked) > 1 else 0)
    if len(skills) > 1:
        picked.gap = min(picked.gap, skills[0][0] - skills[1][0])
    if not locked:
        if score < threshold:
            return picked
        if len(ranked) > 1 and score - ranked[1][0] < margin:
            picked.state = "ambiguous"
            return picked
    picked.agent, picked.reference, picked.app = a.id, a.reference, a.app
    picked.sources = sources[:4]
    picked.state = "agent"
    if skills and skills[0][0] >= threshold:
        if len(skills) > 1 and skills[0][0] - skills[1][0] < margin:
            picked.state = "skill_ambiguous"
        else:
            picked.skill = skills[0][1]
            picked.state = "skill"
    target = a.id + ("/" + picked.skill if picked.skill else "")
    if exact:
        picked.exact = True
        picked.reasons.append("已审核整句")
    elif neural.get(target, 0) >= threshold and neural[target] >= fitted.get(target, 0):
        picked.reasons.append("本地神经网络")
    elif fitted.get(target, 0) >= threshold:
        picked.reasons.append("训练问法相似")
    if sources:
        picked.reasons.append("授权数据源或指标")
    picked.inherited = bool(follow and a.follow and a.id == prev.get("agent") and a.app == prev.get("app") and (not prev.get("skill") or prev["skill"] in a.skills))
    if picked.inherited:
        picked.reasons.append("沿用上一轮条件")
    if not picked.reasons:
        picked.reasons.append("目录或内置问法")
    data = prev if picked.inherited else {}
    picked.period = "至".join(PERIOD.findall(text)[:2]) or data.get("period", "")
    company = re.search(r"(?:公司编码|公司代码)\s*([A-Za-z0-9_-]{2,30})|([一二三四五六七八九十]级公司)", text)
    # “按二级公司”是分组维度，“按部门统计公司编码…”仍有明确的公司过滤条件。
    picked.company = company[0] if company and (company[1] or company[2] != turns.group(text)) else data.get("company", "")
    picked.group = turns.group(text) or data.get("group", "")
    picked.depth = data.get("depth", 0) + 1 if data else 0
    picked.intent = "报告" if "报告" in text else "比较" if re.search("同比|环比|比较|对比", text) else "统计" if re.search("多少|人数|分布|总额|统计", text) else "业务问答"
    return picked
