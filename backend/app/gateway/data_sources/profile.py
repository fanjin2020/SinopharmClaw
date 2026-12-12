"""在网关内按授权快照分批汇总，身份标识和个人日期不会进入图表结果。"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date

from sqlalchemy import case, func, select

GROUP_FIELDS = (
    "finorgname",
    "un2name",
    "deptname",
    "postname",
    "ismainjob",
    "effstatus",
    "trnsevent",
    "reasonname",
    "statename",
    "isjw",
    "jobname",
    "jobadress",
    "sex",
    "political",
    "nationality",
    "degree",
    "education",
    "school",
    "major",
    "origin",
)
LABELS = {"trnsevent": {"1": "入职", "2": "转正", "3": "调动", "4": "离职"}, "isjw": {"0": "境内", "1": "境外"}}
BANDS = {
    "age": ((25, 35, 45, 55), ("25 岁以下", "25–34 岁", "35–44 岁", "45–54 岁", "55 岁及以上")),
    "years": ((1, 5, 10, 20), ("不足 1 年", "1–4 年", "5–9 年", "10–19 年", "20 年及以上")),
    "start": ((1, 3, 5, 10), ("不足 1 年", "1–2 年", "3–4 年", "5–9 年", "10 年及以上")),
}


def age_band(key: str, when: date | None, cutoff: date) -> str:
    """按完整周年计算，空日期及未来日期单独计数。"""
    if not when or when > cutoff:
        return "日期待核"
    years = cutoff.year - when.year - ((cutoff.month, cutoff.day) < (when.month, when.day))
    edges, labels = BANDS[key]
    for i, limit in enumerate(edges):
        if years < limit:
            return labels[i]
    return labels[-1]


def compact(counts: dict[str, int], limit: int | None = 8) -> list[list]:
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    if limit and len(ordered) > limit:
        ordered = ordered[:limit] + [("其余类别合计", sum(value for _, value in ordered[limit:]))]
    return [[name, n] for name, n in ordered]


class PersonnelProfile:
    """分批处理同一条查询，跨批次只保留计数和用于组织去重的标识集合。"""

    def __init__(self, cutoff: date):
        self.cutoff = cutoff
        self.groups = {key: Counter() for key in GROUP_FIELDS}
        self.dates = {key: Counter() for key in BANDS}
        self.companies = Counter()
        self.departments = Counter()
        self.total = self.names = self.end_dated = 0

    def add(self, rows):
        if not rows:
            return
        self.total += len(rows)
        columns = list(zip(*rows, strict=True))
        for key, col in zip(GROUP_FIELDS, columns[:-7], strict=True):
            self.groups[key].update(col)
        birth, join, start, companies, departments, names, ends = columns[-7:]
        for key, column in zip(BANDS, (birth, join, start), strict=True):
            self.dates[key].update(column)
        self.companies.update(companies)
        self.departments.update(departments)
        self.names += sum(names)
        self.end_dated += sum(ends)

    def finish(self) -> dict:
        groups = {}
        distinct = {}
        for key, items in self.groups.items():
            counts = Counter()
            for raw, number in items.items():
                name = str(raw).strip() if raw is not None else ""
                counts[LABELS.get(key, {}).get(name, name or "未填报")] += number
            distinct[key] = len(counts)
            # 所有二级公司逐项展示，其他高基数维度保留前八类及其余合计。
            groups[key] = compact(counts, limit=None if key == "un2name" else 8)
        for key, items in self.dates.items():
            bands = Counter()
            for value, n in items.items():
                bands[age_band(key, value, self.cutoff)] += n
            groups[key] = [[label, bands[label]] for label in (*BANDS[key][1], "日期待核") if bands[label]]
        return dict(
            as_of=self.cutoff.isoformat(),
            total=self.total,
            companies=len(self.companies),
            departments=len(self.departments),
            names=self.names,
            end_dated=self.end_dated,
            groups=groups,
            distinct=distinct,
            sizes=[[min(c.values(), default=0), max(c.values(), default=0)] for c in (self.companies, self.departments)],
        )


async def personnel_profile(connection, records, cutoff: date) -> dict:
    """records 已在数据库内完成主职去重、有效性、公司、部门及用户条件筛选。"""
    c = records.c
    statement = select(
        *(c[key] for key in GROUP_FIELDS),
        c.birthdate,
        c.joinworkdate,
        c.begindate,
        c.company_unit_id,
        c.department_unit_id,
        case((func.length(func.trim(c.psnname)) > 0, 1), else_=0),
        case((c.enddate.is_not(None), 1), else_=0),
    )
    stats = PersonnelProfile(cutoff)
    async with connection.stream(statement.execution_options(yield_per=4096)) as result:
        async for rows in result.partitions(4096):
            await asyncio.to_thread(stats.add, rows)
    profile = await asyncio.to_thread(stats.finish)
    return {"profile": profile, "summary": {"headcount": stats.total}, "as_of": cutoff.isoformat(), "population": "统计日有效主职。变动原因和事件仅描述当前记录，期间入离职请另查 movement。"}
