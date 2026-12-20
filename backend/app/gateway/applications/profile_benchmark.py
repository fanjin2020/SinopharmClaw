"""画像性能基准。计划模式只构造 SQL。实测沿用来源审批和版本检查，禁止把基准结果写进学习快照。"""

import math
from itertools import batched
from time import perf_counter

import sqlalchemy as sa
from pydantic import Field

from . import profile_policy, profiling

ENGINES = ("postgresql", "mysql", "oracle", "dameng", "vastbase")


class Benchmark(profiling.Profile):
    repeats: int = Field(default=3, ge=1, le=10)


def summarize(elapsed, failed):
    if failed < 0 or any(not math.isfinite(t) or t < 0 for t in elapsed):
        raise ValueError("耗时和失败次数必须有效")
    total = len(elapsed) + failed
    return dict(success=len(elapsed), failed=failed, failure_rate=failed / total if total else None, p95_ms=sorted(elapsed)[math.ceil(0.95 * len(elapsed)) - 1] if elapsed else None)


def statement(table, key, numeric, engine, policy, parent=None):
    if engine == "postgresql" and policy.mode == "full":
        return profiling.query(table, key, numeric, parent)
    return profile_policy.bounded_query(table, key, numeric, engine, policy.target, parent)


def plan(scales, widths):
    from sqlalchemy.dialects import mysql, oracle, postgresql

    if not scales or not widths or any(not 1 <= n <= 10_000_000 for n in scales) or any(not 1 <= n <= 24 for n in widths):
        raise ValueError("测试范围为 1 至 1000 万行，每批 1 至 24 列。")
    cases = []
    for db in ENGINES:
        dialect = {"oracle": oracle, "dameng": oracle, "mysql": mysql}.get(db, postgresql).dialect()
        for size in scales:
            for width in widths:
                table = sa.table("sc_profile_fixture", *(sa.column("c" + str(i), sa.Integer) for i in range(width)))
                budget = profile_policy.budget(size, width)
                for batch in batched(table.c.keys(), 8):
                    stmt = profile_policy.batched_query(table, dict.fromkeys(batch, True), db, budget.target)
                    stmt.compile(dialect=dialect)
                cases.append(dict(engine=db, compile_as=dialect.name, rows=size, columns=width, method=budget.mode, target=budget.target, executed=False, observed_rows=None, scan_rows=None, p95_ms=None, failure_rate=None))
    return cases


async def measure(aid, sid, body):
    """只读管理接口。先验证来源，再串行计时。中止或失败均不会伪造成功耗时。"""
    results = []
    values = []
    # 先校验所选表、列、版本和只读权限，错误沿用正式接口的处理。
    for i in range(body.repeats):
        begin = perf_counter()
        try:
            result = await profiling.run(aid, sid, body, record=False)
        except (ValueError, TimeoutError):
            if not i:
                raise
            results.append(dict(status="failed"))
            break
        elapsed = round((perf_counter() - begin) * 1000, 3)
        visible = [entry["sample_size"] for entry in result["fields"].values() if not entry.get("restricted") and "sample_size" in entry]
        complete = not result["incomplete"] and len(visible) == len(body.columns)
        if complete:
            values.append(elapsed)
        results.append(dict(status="ok" if complete else "incomplete", ms=elapsed, engine=result["engine"], method=result["method"], target=result["target"], observed_rows=min(visible) if visible else None, estimate=result["estimate"]))
        if not complete:
            break
    return dict(requested=body.repeats, executed=len(results), columns=len(body.columns), skipped=body.repeats - len(results), runs=results, scan_rows=None, **summarize(values, len(results) - len(values)))
