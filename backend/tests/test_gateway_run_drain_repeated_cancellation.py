"""Repeated-cancellation regressions for Gateway run draining on shutdown."""

from __future__ import annotations

import asyncio

import pytest


@pytest.mark.asyncio
async def test_run_drain_waits_for_shutdown_across_repeated_cancellation():
    """A second cancellation cannot let checkpointer teardown outrun the drain."""
    from app.gateway import deps

    shutdown_started = asyncio.Event()
    allow_shutdown_finish = asyncio.Event()
    shutdown_finished = asyncio.Event()

    class _RunManager:
        async def shutdown(self, *, timeout: float) -> None:
            assert timeout == deps._RUN_DRAIN_TIMEOUT_SECONDS
            shutdown_started.set()
            await allow_shutdown_finish.wait()
            shutdown_finished.set()

    drain_task = asyncio.create_task(deps._drain_inflight_runs(_RunManager()))
    await asyncio.wait_for(shutdown_started.wait(), timeout=1.0)

    drain_task.cancel("first shutdown cancellation")
    # 让帮助者观察并记住第一次取消，然后在被仍然封锁
    # RunManager.shutdown()任务还活着时再次暂停。
    await asyncio.sleep(0)
    assert not drain_task.done()

    # 第二次 SIGINT /优雅地被取消，而帮助
    # 者在第一次取消之后已经排水。它必须保持自己在等
    # 待，这样周围 AsyncExitStack
    # 就不能关闭仍在运行的运行任务检查点存储器之下。
    drain_task.cancel("second shutdown cancellation")
    await asyncio.sleep(0)
    escaped_before_shutdown_finished = drain_task.done()

    allow_shutdown_finish.set()
    with pytest.raises(asyncio.CancelledError) as exc_info:
        await drain_task

    assert not escaped_before_shutdown_finished
    assert shutdown_finished.is_set()
    assert exc_info.value.args == ("first shutdown cancellation",)


@pytest.mark.asyncio
async def test_run_drain_logs_failure_and_returns_without_cancellation(caplog):
    """A drain failure alone keeps the helper's existing best-effort contract."""
    from app.gateway import deps

    class _RunManager:
        async def shutdown(self, *, timeout: float) -> None:
            assert timeout == deps._RUN_DRAIN_TIMEOUT_SECONDS
            raise RuntimeError("drain failed")

    await deps._drain_inflight_runs(_RunManager())

    assert "Failed to drain in-flight runs during shutdown" in caplog.text
    assert "drain failed" in caplog.text


@pytest.mark.asyncio
async def test_run_drain_failure_preserves_remembered_cancellation(caplog):
    """A later drain error cannot replace cancellation already requested."""
    from app.gateway import deps

    shutdown_started = asyncio.Event()
    allow_shutdown_failure = asyncio.Event()

    class _RunManager:
        async def shutdown(self, *, timeout: float) -> None:
            assert timeout == deps._RUN_DRAIN_TIMEOUT_SECONDS
            shutdown_started.set()
            await allow_shutdown_failure.wait()
            raise RuntimeError("drain failed after cancellation")

    drain_task = asyncio.create_task(deps._drain_inflight_runs(_RunManager()))
    await asyncio.wait_for(shutdown_started.wait(), timeout=1.0)

    drain_task.cancel("shutdown requested")
    await asyncio.sleep(0)
    assert not drain_task.done()

    allow_shutdown_failure.set()
    with pytest.raises(asyncio.CancelledError) as exc_info:
        await drain_task

    assert exc_info.value.args == ("shutdown requested",)
    assert "In-flight run drain failed after shutdown cancellation" in caplog.text
    assert "drain failed after cancellation" in caplog.text
