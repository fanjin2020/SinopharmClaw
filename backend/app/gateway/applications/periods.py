"""将年、季度和月份统一成左闭右开的月份区间，日期与年月编码共用同一边界。"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def shift(ym, months):
    y, m = divmod(ym // 100 * 12 + ym % 100 - 1 + months, 12)
    return y * 100 + m + 1


def first(ym):
    return date(ym // 100, ym % 100, 1)


@dataclass(frozen=True)
class Period:
    start: int = 0
    end: int = 0
    comparison: str = ""
    rest: str = ""
    token: str = ""
    mode: str = ""
    closed_only: bool = False
    calendar: tuple[int, int] | None = None

    @property
    def length(self):
        return (self.end // 100 - self.start // 100) * 12 + self.end % 100 - self.start % 100

    def baseline(self):
        delta = -12 if self.comparison == "同比" else -self.length
        return Period(shift(self.start, delta), shift(self.end, delta))

    @property
    def last(self):
        return first(self.end) - timedelta(days=1)

    @property
    def label(self):
        if not self.start:
            return "未限定期间"
        return str(self.start) if self.length == 1 else f"{self.start}—{shift(self.end, -1)}"

    def months(self):
        return [Period(shift(self.start, n), shift(self.start, n + 1), self.comparison) for n in range(self.length)]


PATTERN = re.compile(
    r"(?<!\d)(?:(?P<year>(?:19|20|21)\d{2})年|(?P<relative>今年|去年|上年|本年))?(?P<part>\d{1,2}月(?:[至到~—-](?:\d{4}年)?\d{1,2}月)?|第?[一二三四1-4]季度|上半年|下半年)|(?<!\d)(?P<compact>(?:19|20|21)\d{4})(?!\d)|(?P<annual>(?:19|20|21)\d{2}年|今年|去年|上年|本年)|(?P<other>上个月|上月|本月|本季度|上季度|近\d{1,2}个月)"
)


def parse(text, today=None):
    today = today or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    modes = [v for v in ("同比", "环比") if v in text]
    if len(modes) > 1:
        raise ValueError("请分别查询同比和环比")
    comparison = modes[0] if modes else ""
    raw = text.replace(comparison, "") if comparison else text
    matches = list(PATTERN.finditer(raw))
    rest = PATTERN.sub(" ", raw)
    if len(matches) > 1 or re.search(r"上周|本周|前天|昨天|昨日|今天|今日|明年|前年|季度|半年|\d+[年月日号]|近\d", rest):
        raise ValueError("请明确一个年度、季度或连续月份区间")
    if not matches:
        if comparison:
            raise ValueError("计算同比或环比需要指定统计期间")
        return Period(rest=rest)
    match = matches[0]
    part = match["part"]
    year = match["year"] or match["annual"] or match["relative"] or ""
    y = int(year[:4]) if year[:4].isdigit() else today.year - int(year in ("去年", "上年"))
    start, end = y * 100 + 1, (y + 1) * 100 + 1
    current = today.year * 100 + today.month
    if match["compact"]:
        start = int(match["compact"])
        end = shift(start, 1)
    elif part and "季度" in part:
        q = part.removeprefix("第")[0]
        start += 3 * (int(q) - 1 if q.isdigit() else "一二三四".index(q))
        end = shift(start, 3)
    elif part and "半年" in part:
        start += 6 if part == "下半年" else 0
        end = shift(start, 6)
    elif part:
        nums = list(map(int, re.findall(r"\d+", part)))
        start = y * 100 + nums[0]
        last = (nums[1] if len(nums) == 3 else y) * 100 + nums[-1]
        if not 1 <= nums[0] <= 12 or not 1 <= nums[-1] <= 12:
            raise ValueError("月份应在 1 到 12 之间")
        end = shift(last, 1)
    elif other := match["other"]:
        if other.startswith("近"):
            end = shift(current, 1)
            start = shift(end, -int(other[1:-2]))
        elif "季度" in other:
            start = shift(current, -((today.month - 1) % 3))
            start = shift(start, -3 if other == "上季度" else 0)
            end = shift(start, 3)
        else:
            start = shift(current, -int(other != "本月"))
            end = shift(start, 1)
    result = Period(start, end, comparison, rest, match[0])
    if not 1 <= start % 100 <= 12 or not 1 <= result.length <= 60:
        raise ValueError("期间起止不正确或超过 60 个月")
    return result


def cumulative(mode, through, calendars, *, comparison="", rest="", closed_only=False):
    """财历生效月发生变更时停止合并，仅接受经发布的统一业务期间。"""
    if not 1 <= through % 100 <= 12:
        raise ValueError("截止年月有误")
    active = next((entry for entry in reversed(calendars) if entry["effective_month"] <= through), None)
    if not active:
        raise ValueError("截止月份缺少已生效的应用财历")
    start_month = active["start_month"]
    year_offset = (through % 100 - start_month) % 12
    offsets = {"财年累计": year_offset, "QTD": year_offset % 3, "LTM": 11}
    token = f"{through}{mode}" + ("仅已关账" if closed_only else "")
    result = Period(shift(through, -offsets[mode]), shift(through, 1), comparison, rest, token, mode, closed_only, (active["effective_month"], start_month))
    if result.start < active["effective_month"] or comparison and result.baseline().start < active["effective_month"]:
        raise ValueError("当前或比较区间跨越财历版本，请分别查询对应期间")
    return result
