"""中文字符特征、监督式最近质心分类和目录匹配。推断只依赖标准库。"""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import blake2b, sha256
from unicodedata import normalize

from app.gateway.dispatching.starter import EXAMPLES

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
    inherited: bool = False
    version: str = ""
    thread: str = ""
    user: str = ""
    app: str = ""
    company: str = ""
    intent: str = ""
    tracked: bool = False

    def context(self):
        return {k: getattr(self, k) for k in ("agent", "skill", "period", "company", "app")}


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
    return {blake2b(k.encode(), digest_size=8).hexdigest(): len(k) / 2 for k in words}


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
        key = e["agent_id"]
        # 带技能标签的样本只训练联合类别。技能解绑后，它的专有词也不能继续给智能体加分。
        label = key + "/" + e["skill"] if e.get("skill") else key
        exact[sha256(clean(e["question"]).encode()).hexdigest()] = label
        groups[label].update(vec)
        exemplars[label].append(vec)
    # 每类保留少量代表问法，避免少数同义问法被大量其他样本稀释。
    return dict(schema=1, idf=idf, exact=exact, classes={k: [unit(v), *exemplars[k][-16:]] for k, v in groups.items()})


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


def route(text, agents, *, model=None, threshold=0.44, margin=0.07, previous=None, locked="", inherit=True):
    text = normalize("NFKC", text).strip()[:2000]
    if IGNORE.fullmatch(text) or not text:
        return Choice(state="general")
    prev = previous or {}
    follow = bool(inherit and prev and FOLLOW.search(text) and not re.search("新话题|换个话题|不沿用|天气|写诗|讲个笑话", text))
    # 管理员已审核的同一问法优先于词面匹配。旧版本已经失效的标签不能复活，也不能覆盖手动入口。
    known = (model or {}).get("exact", {}).get(sha256(clean(text).encode()).hexdigest(), "")
    key, _, skill = known.partition("/")
    exact = bool(known and known in model["classes"] and (not locked or key == locked))
    exact = exact and any(a.id == key and (not skill or skill in a.skills) for a in agents)
    query = NOISE.sub("", PERIOD.sub(" ", text))
    words = terms(query)
    fitted = learned(model, text)
    baseline = learned(initial_model(), text)
    ranked = []
    for a in agents:
        if (locked and locked != a.id) or (exact and key != a.id):
            continue
        carry = follow and a.follow and prev.get("agent") == a.id
        sources = [sid for sid, tags in a.sources.items() if any(len(t) > 1 and t in text for t in tags)]
        skills = []
        for name, desc in a.skills.items():
            score = max(lexical(words, hints(name)), lexical(words, name + " " + desc) * 0.88, baseline.get(family(name), 0) * 0.95, fitted.get(a.id + "/" + name, 0))
            if carry and prev.get("skill") == name:
                score = max(score, 0.51 if score == 0 else min(1, score + 0.05))
            skills.append((score, name))
        skills.sort(reverse=True)
        if exact:
            skills = [(1.0, skill)] if skill else []
        score = max(fitted.get(a.id, 0), lexical(words, a.name), lexical(words, a.description) * 0.86, 0.86 if sources else 0, skills[0][0] if skills else 0)
        if exact or (len(a.name) >= 2 and a.name.casefold() in text.casefold()):
            score = 1.0
        if carry:
            score = max(score, 0.48)
        ranked.append((round(score, 4), a, skills, sources))
    ranked.sort(key=lambda r: -r[0])
    if not ranked:
        return Choice()
    score, a, skills, sources = ranked[0]
    picked = Choice(score=score, candidates=[dict(id=x.id, name=x.name, score=s) for s, x, _, _ in ranked[:3] if s > 0])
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
    picked.inherited = bool(follow and a.follow and a.id == prev.get("agent") and a.app == prev.get("app"))
    data = prev if picked.inherited else {}
    picked.period = "至".join(PERIOD.findall(text)[:2]) or data.get("period", "")
    company = re.search(r"(?:公司编码|公司代码)\s*([A-Za-z0-9_-]{2,30})|([一二三四五六七八九十]级公司)", text)
    picked.company = company[0] if company else data.get("company", "")
    picked.intent = "报告" if "报告" in text else "比较" if re.search("同比|环比|比较|对比", text) else "统计" if re.search("多少|人数|分布|总额|统计", text) else "业务问答"
    return picked
