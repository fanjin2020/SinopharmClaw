"""按拓扑层调用服务端提供的只读技能适配器。只返回分区结果，禁止模型提供回调。"""

import asyncio
from dataclasses import dataclass, field

from .schemas import EXTERNAL, Plan, targets, validate


@dataclass
class Result:
    outcome: str
    l0_retries: int = 0
    internal_data_blocks: list = field(default_factory=list)
    external_ref_blocks: list = field(default_factory=list)
    plan: Plan | None = None


async def execute(plan, catalog, invoke, *, replan=None, max_depth=2, timeout=8):
    """拒绝、过期和异常均丢弃整轮结果。修复只允许调整原授权集合内的依赖关系。"""
    retries = 0
    original = None
    cached = {}

    async def check(current):
        agents = await catalog()
        validate(current, agents, executable=True)
        allowed = targets(agents)
        return {(s.target, s.source_kind, s.source_id, tuple(sorted(allowed[s.target][0].signatures.items()))) for s in current.steps}

    try:
        async with asyncio.timeout(timeout):
            while True:
                current = Plan.model_validate(plan.model_dump())
                if not current.steps:
                    return Result("condition", retries)
                live = await check(current)
                if original is None:
                    original = live
                if live != original:
                    return Result("denied", retries)
                blocks = {}

                async def call(item):
                    if await check(current) != original:
                        return {"outcome": "denied"}
                    parents = {k: blocks[k] for k in item.depends_on}
                    # 独立节点已成功时避免在兄弟节点重试时重复取数。依赖节点需要重新校验输入。
                    key = (item.step_id, item.target, item.source_kind, item.source_id)
                    if not parents and key in cached:
                        return cached[key]
                    value = await invoke(item, parents)
                    if not parents and value.get("outcome") == "ok":
                        cached[key] = value
                    return value

                for layer in current.layers():
                    async with asyncio.TaskGroup() as group:
                        jobs = [(s, group.create_task(call(s))) for s in layer]
                    blocks.update({s.step_id: job.result() for s, job in jobs})
                    errors = {r.get("outcome", "error") for r in blocks.values()} - {"ok"}
                    if errors:
                        break
                if await check(current) != original:
                    return Result("denied", retries)
                if not errors:
                    result = Result("ok", retries, plan=current)
                    for s in current.steps:
                        block = result.external_ref_blocks if s.source_kind in EXTERNAL else result.internal_data_blocks
                        block.append({"step_id": s.step_id, "source_kind": s.source_kind, "source_id": s.source_id, "data": blocks[s.step_id].get("data")})
                    return result
                if "denied" in errors or errors - {"condition", "no_data", "empty", "miss", "timeout"}:
                    return Result("denied" if "denied" in errors else "error", retries)
                reason = sorted(errors)[0]
                if replan is None or retries >= min(2, max_depth):
                    return Result(reason, retries)
                retries += 1
                plan = await replan(current, reason)
    except TimeoutError:
        return Result("timeout", retries)
    except (ValueError, PermissionError):
        return Result("denied", retries)
    except ExceptionGroup as errors:
        # TaskGroup 会包裹子任务的撤权异常，不能误记为普通工具错误。
        denied = errors.subgroup((ValueError, PermissionError))
        return Result("denied" if denied else "error", retries)
    except Exception:
        # 适配器和并发子任务的原始异常可能包含数据源信息，不能进入调度结果。
        return Result("error", retries)
