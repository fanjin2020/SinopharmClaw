"""识别对上一轮任务的控制操作。这里只识别话轮关系，不解释业务字段或生成答案。"""

import re
from dataclasses import dataclass
from unicodedata import normalize

_STOP = re.compile(
    r"^(?:请|麻烦|这次|先|现在|那|就|暂时)*(?:算了|不用了|先停一下|停止|取消|撤销|终止|暂停|别查了|不查了|不要了)(?:(?:刚才的?|上一次的?|这个|本次|当前|所有|之前的?)?(?:任务|请求|操作|调度|查询|统计|取数|执行|分析|生成|报告|导出))?(?:吧|了)?[!！。,.，\s]*$"
)
_NEGATE = re.compile(
    r"(?:不要|不用|不必|不需要|无需|不再|禁止|切勿|先别|别再|不想|暂不|不允许|不准|停止|取消|撤销|暂停|(?<![区分个差类性])别|不)(?:再|继续|帮我|给我|去|重新|直接|自动|做|进行|任何|执行|\s)*(?:查|读取|取数|访问|连[接库]|调[用度]|执行|统计|计算|分析|生成|输出|导出|展示|显示|提供|列出|运行|获取|搜索)"
)
_REPLACE = re.compile(r"(?:不是|不要|别查|不查|取消|说错了|改错了|不要再|不用).{0,150}?(?:而是|改为|改成|改查|换成|只查|只看|应该是|[,，。]\s*是)(.+)$")
_NEW = re.compile(r"^(?:请)?(?:换(?:个|一个)话题|不沿用(?:之前|上次|前面)?(?:的)?(?:条件|设置|结果)?|新话题|新问题|重新开始|另一个问题|忘掉上面|清空上下文)[,，。:：\s]*")
_ADD = re.compile(r"^(?:请|帮我|然后)*(?:再加上?|加上|还要|同时再看|另外再加|再补充|再增加|再加入|再加一项)")
_SEQUENCE = re.compile(r"(?:然后|再用|接着|之后再|随后|基于(?:上述|以上|前一步|结果))")
# 只删除固定的省略表达。若仍有具体业务词，交还给目录匹配。
_REF = re.compile(
    r"公司编码[0-9A-Za-z_-]{2,30}|[一二三四五六七八九十0-9]+级公司|第?[一二三四1-4]季度|[0-9]{1,2}月|"
    r"请|麻烦|帮我|再算一[次遍]|重新[算查做]一[次遍]|重算|再来一遍|重复|前一?个|上一?个|第一个|刚才|同样|相同|口径|条件|"
    r"前者|后者|那|其中|它们|这批|这些|他们|男[性的]?|女[性的]?|各个?|年龄段?|学历|性别|地区|部门|岗位|职级|单位|公司|"
    r"年度|季度|月度|同比|环比|按[年月日周]|换成|改成|改为|统计|继续|只看|仅看|如何|多少|展示|显示|看|拆开|分组|拆分|分布|一下|"
    r"分别|然后|还有|重新|结果|再查一[次遍]|[按分算的人有是呢吧吗再还,。?!\s]"
)
_SHORT = re.compile(
    r"^(?:那|请按|按|再算|重新算|再查|再做|重算|重复|继续|还是|再来|上个|上一个|前个|前一个|第一个|请再|请重新|刚才|其中|他们|这些|这批|分别|请把刚才|改成|换成|它们|同样|同比|环比|前者|后者|只看|仅看)|(?:呢|同比|环比)[?？。]*$"
)
_GROUP = re.compile(r"(?:按|分)(?:各个?)?([一二三四五六七八九十0-9]+级公司|公司|单位|部门|岗位|职级|学历|性别|地区|年龄段|省份|年龄|年度|季度|月度|周|年|月|日)")
_CORRECTION = re.compile(r"^(?:请|还是|那|刚才说错了[,，]?)*(?:改成|改为|换成|换为|改查|更正为|纠正为)(.+)$")


@dataclass(frozen=True)
class Operation:
    kind: str
    text: str


def classify(text: str) -> Operation:
    text = normalize("NFKC", text).strip()[:3000]
    changed = _NEW.sub("", text)
    replace = _REPLACE.search(changed) or _CORRECTION.match(changed)
    if replace:
        changed = replace.group(1).strip(" ,，。")
    # 取消优先于任何历史计划和模型。包含明确新目标的纠正只在新目标上重新检索。
    if _STOP.fullmatch(changed) or _NEGATE.search(changed):
        if re.search(r"说明|解释|含义|概念|方法|模板|翻译|改写|润色|原理|如何|为什么|什么是", changed):
            return Operation("general", changed)
        return Operation("cancel", changed)
    if replace:
        return Operation("correction", changed)
    if changed != text:
        return Operation("reset", changed)
    if _ADD.match(text):
        return Operation("add", _ADD.sub("", text))
    return Operation("normal", text)


def needs_previous(text: str, stripped_period: str) -> bool:
    compact = stripped_period.strip(" ，,。.！!?？")
    if not compact:
        return True
    return bool(len(compact) <= 60 and _SHORT.search(text) and not _REF.sub("", compact))


def group(text):
    match = _GROUP.search(text)
    return match[1] if match else ""


def sequential(text):
    return bool(_SEQUENCE.search(text))
