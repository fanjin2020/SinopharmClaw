"""只读核验当前账号可用的技能期间。关账证据与实际取数、独立对账分开。"""

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from app.gateway.applications import closing, periods

from . import access, assets, release, workflow
from .compute import windows
from .contracts import Blueprint, Key, Month, Step, Strict, Trial
from .slots import month

State = Literal["closed", "pending", "unknown"]


class AvailabilityRequest(Strict):
    trial: Trial
    skill_id: Key | None = None
    agent_id: Key | None = None
    revision: int | None = Field(default=None, strict=True, ge=1)
    steps: list[Step] | None = Field(default=None, min_length=1, max_length=6)

    @model_validator(mode="after")
    def check_target(self):
        if self.steps is not None:
            if self.skill_id or self.agent_id or self.revision:
                raise ValueError("未保存的步骤不能与已保存技能混用。")
            if len({s.asset_id for s in self.steps}) != len(self.steps):
                raise ValueError("同一资产只能选择一个口径与分组。")
        elif not self.skill_id or not (self.agent_id or self.revision):
            raise ValueError("请选择已发布技能或指定本人的草稿版本。")
        return self


class MetricStatus(Strict):
    name: str
    state: State


class PeriodStatus(Strict):
    month: Month
    baseline: bool
    state: State
    metrics: list[MetricStatus]


class Availability(Strict):
    state: State
    latest_closed: Month | None
    periods: list[PeriodStatus]


def _combined(states) -> State:
    values = set(states)
    if not values or "unknown" in values:
        return "unknown"
    return "pending" if "pending" in values else "closed"


@dataclass
class _Coverage:
    epochs: dict
    through: str | None
    confirmed: set[int] | None

    def latest(self, comparison, length, *, year_to_date=False):
        # 静态截止月表示连续区间。动态记录可能断月，不能只对各自最新月份取最小值。
        if self.confirmed is None:
            candidates = [int(self.through.replace("-", ""))] if self.through else []
        else:
            candidates = sorted(self.confirmed, reverse=True)
        for end in candidates:
            if not 190001 <= end <= 209912 or not 1 <= end % 100 <= 12 or self.through and month(end) > self.through:
                continue
            start = periods.shift(end, 1 - (end % 100 if year_to_date else length))
            if start < 190001 or comparison and start < 190101:
                continue
            trial = Trial(month=month(start), end_month=month(end), comparison=comparison)
            current, prior = windows(trial)
            if self.confirmed is None or all(int(key.replace("-", "")) in self.confirmed for key in [*current, *prior.values()]):
                return trial.end_month
        return None


async def _coverage(db, plans):
    epochs = await closing.studio_epochs(db, {row["id"] for plan in plans for row in plan.sources})
    limits = []
    confirmed = None
    seen = set()
    for plan in plans:
        limit = plan.info.get("closed_through")
        if limit:
            limits.append(limit)
        for source in plan.sources:
            sid = source["id"]
            if sid not in epochs and limit:
                continue
            # 缺证据或已过期时，不能用其他来源、静态资产或日历日期代替。
            if sid not in epochs or not epochs[sid][2]:
                return _Coverage(epochs, None, set())
            scope = frozenset(plan.scope.values())
            if (sid, scope) in seen:
                continue
            seen.add((sid, scope))
            available = await closing.studio_confirmed_months(db, sid, scope)
            confirmed = available if confirmed is None else confirmed.intersection(available)
    return _Coverage(epochs, min(limits, default=None), confirmed)


async def asset_closures(db, plans, *, comparison="", length=1, year_to_date=False):
    """聊天与订阅复用区间核验，返回完整区间的末月。显式请求的月份由调用方保留。"""
    coverage = await _coverage(db, plans)
    latest = coverage.latest(comparison, length, year_to_date=year_to_date)
    return [latest] if latest else []


async def _metric_state(db, plan, key, epochs, cache) -> State:
    limit = plan.info.get("closed_through")
    if limit and key > limit:
        return "pending"
    scope = frozenset(plan.scope.values())
    states = []
    for row in plan.sources:
        sid = row["id"]
        if sid not in epochs:
            states.append("closed" if limit else "unknown")
        elif not epochs[sid][2]:
            states.append("unknown")
        else:
            # 同一来源可能被多个指标或联合公式引用，水位仅在当前请求的同一公司集合内复用。
            identity = sid, scope, key
            if identity not in cache:
                ym = int(key.replace("-", ""))
                evidence = await closing.read_watermark(db, row, scope, ym, ym)
                if evidence["complete"]:
                    cache[identity] = "closed"
                elif evidence.get("status") in {"待确认", "已到数", "开放期", "重开"}:
                    cache[identity] = "pending"
                else:
                    cache[identity] = "unknown"
            states.append(cache[identity])
    return _combined(states)


async def inspect_trial(db, uid, app, steps, trial) -> Availability:
    plans, _ = await assets.prepare(db, uid, app, steps, trial)
    return await inspect_plans(db, plans, trial)


async def inspect_plans(db, plans, trial) -> Availability:
    current, prior = windows(trial)
    coverage = await _coverage(db, plans)
    results = []
    cache = {}
    for baseline, keys in ((False, current), (True, prior.values())):
        for key in keys:
            metrics = [MetricStatus(name=plan.info["name"], state=await _metric_state(db, plan, key, coverage.epochs, cache)) for plan in plans]
            results.append(PeriodStatus(month=key, baseline=baseline, state=_combined(item.state for item in metrics), metrics=metrics))
    if coverage.confirmed is not None:
        # 逐月复核可能发现刚刚重开的账期。推荐区间和基期也必须排除这些月份。
        coverage.confirmed = coverage.confirmed.difference(int(item.month.replace("-", "")) for item in results if item.state != "closed")
    if coverage.epochs and await closing.studio_epochs(db, set(coverage.epochs)) != coverage.epochs:
        raise HTTPException(409, "关账状态已变化，请刷新后重新核验。")
    latest = coverage.latest(trial.comparison, len(current))
    return Availability(state=_combined(item.state for item in results), latest_closed=latest, periods=results)


async def check(uid, app, body: AvailabilityRequest, *, admin=False) -> Availability:
    async with access.session()() as db:
        if body.agent_id:
            item = await release.resolve(db, uid, app, body.agent_id, body.skill_id)
            if body.revision is not None and body.revision != item["revision"]:
                raise HTTPException(409, "发布版本已变化，请刷新后重新核验。")
            steps = Blueprint.model_validate(item["body"]).steps
        else:
            await access.require(db, uid, app, "author", admin)
            if body.steps is not None:
                steps = body.steps
            else:
                item = await workflow.owned(db, uid, app, body.skill_id, body.revision)
                steps = Blueprint.model_validate(item["body"]).steps
        return await inspect_trial(db, uid, app, steps, body.trial)
