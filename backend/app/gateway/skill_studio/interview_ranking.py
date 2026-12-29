"""访谈和手写文案共用的排名识别。单个步骤只能保留一个方向和数量。"""

import re
from collections.abc import Iterator

_DIGITS = "零一二三四五六七八九"
_SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORDS = "|".join([*_SMALL, *_TENS, "hundred", "thousand", "million"])
_COUNT = re.compile(rf"[\d零〇一二三四五六七八九十百千万亿两]+|(?:{_WORDS})(?:[\s-]+(?:{_WORDS}))*(?![a-z])")
_DIRECTION = re.compile(
    r"(?P<both>前\s*[、和及与或/]?\s*后|首尾)(?:\s*各)?|"
    r"(?P<bottom>倒数|(?<![之以])后|(?<![a-z])bottom(?![a-z]))|"
    r"(?P<top>(?<![目之以])前|(?<![a-z])top(?![a-z]))"
)
_PERIOD = re.compile(r"\s*个?(?:月|年|季|星期|周|天|日|小时|分钟|秒|期|财年)")
_PARTIAL = re.compile(r"\s*(?:[%％]|[,，]\d{3}(?!\d)|[.点到至~～—/-]\s*[\d零一二三四五六七八九十]|e[+-]?\d)")
_CANCEL = r"(?:(?:关闭|取消|去掉|移除|不要|不看|不再|不做|不需要|不限(?:制)?|不)\s*|(?<![a-z])(?:no|remove|cancel|disable)\s+)"
_DISABLE = re.compile(_CANCEL + r"(?:排名|排行|排序|rank(?:ing)?s?)|排名\s*不限")
_NEGATED = re.compile(_CANCEL + r"(?:(?:排名|排行|排序)\s*)?$")


def _quantity(token: str) -> int:
    # 只接受完整整数。零是无效值，交由访谈统一要求改选，不截短或向下取整。
    if token.isdecimal():
        return int(token) if len(token) <= 4 else 0
    if token in _SMALL:
        return _SMALL.index(token)
    words = token.replace("-", " ").split()
    if words[0] in _TENS:
        tens = (_TENS.index(words[0]) + 2) * 10
        if len(words) == 1:
            return tens
        if len(words) == 2 and words[1] in _SMALL[1:10]:
            return tens + _SMALL.index(words[1])
        return 0
    token = token.replace("两", "二")
    if len(token) == 1 and token in _DIGITS:
        return _DIGITS.index(token)
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", token):
        tens, ones = token.split("十")
        return _DIGITS.index(tens or "一") * 10 + _DIGITS.index(ones or "零")
    return 0


def _scan(text: str) -> Iterator[tuple[str, int]]:
    for head in _DIRECTION.finditer(text):
        tail = text[head.end() :]
        # “top-5”中的连字符紧随英文方向，“top -5”则给出了负数。
        if head[0] in ("top", "bottom"):
            tail = tail.removeprefix("-")
        tail = tail.lstrip()
        number = _COUNT.match(tail)
        if number is None and head[0] not in ("top", "bottom", "倒数") and not re.match(r"[-负][\d一二三四五六七八九十]", tail):
            continue
        suffix = tail[number.end() :] if number else ""
        # “前3个月”“后两年”是期间，不给步骤附加排名。
        if _PERIOD.match(suffix):
            continue
        if _NEGATED.search(text[: head.start()]):
            yield "", 10
            continue
        limit = _quantity(number[0]) if number and not _PARTIAL.match(suffix) else 0
        if head["both"]:
            yield "top", limit
            yield "bottom", limit
        else:
            yield "bottom" if head["bottom"] else "top", limit


def ranking_mentions(text: str) -> list[tuple[str, int]]:
    """仅提取肯定的排名，允许手写原文中有多处互相冲突的说明。"""
    return [(direction, limit) for direction, limit in _scan(text.lower()) if direction]


def parse_ranking(message: str) -> tuple[str, int] | None:
    text = message.lower()
    # 明确取消后，只有后续新要求可以重新启用排名。
    if cancellations := list(_DISABLE.finditer(text)):
        text = text[cancellations[-1].start() :]
    matches = list(_scan(text))
    ranks = {(direction, limit) for direction, limit in matches if direction}
    if len({direction for direction, _ in ranks}) > 1:
        raise ValueError("一次只能选择一个排名方向，请选择前几名或后几名。")
    if any(not 1 <= limit <= 80 for _, limit in ranks):
        raise ValueError("排名数量必须是 1 到 80 之间的整数，请重新选择。")
    if len(ranks) > 1:
        raise ValueError("出现了多个排名数量，请确认要保留几名。")
    if ranks:
        return ranks.pop()
    if matches or cancellations:
        return "", 10
    if re.search(r"排名|排行榜|\brankings?\b", text):
        raise ValueError("请确认排名方向和数量，选择前或后 1 到 80 名。")
    return None
