"""运行入口须保持稳定接口，状态应由单次执行独占。"""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("path", "entry", "owner"),
    [
        ("packages/harness/sinopharm/runtime/runs/worker.py", "run_agent", "_RunExecution"),
        ("app/gateway/services.py", "start_run", "_RunAdmission"),
    ],
)
def test_run_lifecycle_stages_have_explicit_boundaries(path, entry, owner):
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    public = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == entry)
    # 阻止把初始化、业务执行、错误处理和资源回收重新堆回单个入口。
    assert public.end_lineno - public.lineno < 100
    stages = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner)
    for method in stages.body:
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert method.end_lineno - method.lineno <= 130, method.name
    assert not any(isinstance(n, ast.Nonlocal) for n in ast.walk(stages))


@pytest.mark.asyncio
async def test_early_return_does_not_skip_finalization():
    """未获得执行权也要清理已取得的租约，禁止继续装配智能体。"""
    from unittest.mock import AsyncMock

    from sinopharm.runtime.runs.worker import _RunExecution

    run = object.__new__(_RunExecution)
    run.started = False
    run._admit = AsyncMock()
    run._begin_task = AsyncMock()
    run._drain_finalizer = AsyncMock()
    await run.execute()
    run._admit.assert_awaited_once()
    run._begin_task.assert_not_awaited()
    run._drain_finalizer.assert_awaited_once()


@pytest.mark.asyncio
async def test_finalization_failure_still_releases_resources():
    from unittest.mock import AsyncMock

    from sinopharm.runtime.runs.worker import _RunExecution

    run = object.__new__(_RunExecution)
    run._flush_progress = AsyncMock(side_effect=RuntimeError("标记失败"))
    run._release_resources = AsyncMock()
    with pytest.raises(RuntimeError, match="标记失败"):
        await run._finalize()
    run._release_resources.assert_awaited_once()


@pytest.mark.parametrize(
    ("path", "entry"),
    [
        ("packages/harness/sinopharm/runtime/runs/worker.py", "_prepare_goal_continuation_input"),
        ("app/gateway/services.py", "_start_after_metadata"),
    ],
)
def test_goal_and_metadata_transitions_are_separate(path, entry):
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    method = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == entry)
    assert method.end_lineno - method.lineno < 100
