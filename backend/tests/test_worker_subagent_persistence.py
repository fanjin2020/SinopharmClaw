"""Worker-side persistence of subagent step events (issue #3779).

The worker streams ``task_*`` custom events to the SSE bridge for live display.
``_SubagentEventBuffer`` additionally writes them to the RunEventStore so the
subtask card's full step history survives a reload. This module tests that glue:
recognized events are buffered and flushed via ``put_batch`` (not per-event
``put``, which the store documents as a low-frequency path), unknown chunks are
skipped, a missing store is a no-op, terminal events flush eagerly, and store
failures never bubble into the stream loop.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from deerflow.runtime.runs.worker import _SubagentEventBuffer


def test_worker_imports_first_without_circular_import():
    """Gateway startup imports worker early; importing it first must not trigger
    a circular import through deerflow.subagents (regression for the #3779 fix).

    pytest preloads many modules, so the cycle only reproduces when worker is the
    first deerflow import — hence a clean subprocess.
    """
    repo_backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": repo_backend}
    result = subprocess.run(
        [sys.executable, "-c", "import deerflow.runtime.runs.worker"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr


class _FakeStore:
    def __init__(self):
        self.puts: list[dict] = []
        self.batches: list[list[dict]] = []

    async def put(self, **kwargs):
        self.puts.append(kwargs)
        return kwargs

    async def put_batch(self, events):
        # 复制到后期缓冲再利用不能改变我们记录的
        self.batches.append([dict(e) for e in events])
        return list(events)


class _BoomStore:
    async def put_batch(self, events):
        raise RuntimeError("db down")


def _running_step(task_id="call_1", message_index=1):
    return {
        "type": "task_running",
        "task_id": task_id,
        "message": {"type": "tool", "name": "web_search", "content": "results"},
        "message_index": message_index,
    }


@pytest.mark.asyncio
async def test_steps_are_buffered_not_put_per_event():
    # 步骤不能击中低频( ) 路径。 它们会累积到冲出。
    store = _FakeStore()
    buffer = _SubagentEventBuffer(store, "thread_1", "run_1")

    await buffer.add(_running_step(message_index=1))
    await buffer.add(_running_step(message_index=2))

    assert store.puts == []  # 永远不要使用每个事件设置路径
    assert store.batches == []  # 还没冲出

    await buffer.flush()

    assert len(store.batches) == 1
    batch = store.batches[0]
    assert [e["metadata"]["message_index"] for e in batch] == [1, 2]
    assert all(e["thread_id"] == "thread_1" and e["run_id"] == "run_1" for e in batch)
    assert all(e["event_type"] == "subagent.step" and e["category"] == "subagent" for e in batch)


@pytest.mark.asyncio
async def test_flush_is_idempotent_when_empty():
    store = _FakeStore()
    buffer = _SubagentEventBuffer(store, "t", "r")

    await buffer.flush()  # 无缓冲
    await buffer.flush()

    assert store.batches == []


@pytest.mark.asyncio
async def test_terminal_event_flushes_eagerly():
    # 完成的子智能体步骤应该能迅速持久，
    # 在跑道全程结束之前不要被卡入缓冲。
    store = _FakeStore()
    buffer = _SubagentEventBuffer(store, "thread_1", "run_1")

    await buffer.add(_running_step(message_index=1))
    await buffer.add({"type": "task_completed", "task_id": "call_1", "result": "done"})

    assert len(store.batches) == 1
    batch = store.batches[0]
    assert [e["event_type"] for e in batch] == ["subagent.step", "subagent.end"]


@pytest.mark.asyncio
async def test_size_threshold_triggers_flush():
    store = _FakeStore()
    buffer = _SubagentEventBuffer(store, "thread_1", "run_1")

    for i in range(_SubagentEventBuffer.FLUSH_THRESHOLD):
        await buffer.add(_running_step(message_index=i + 1))

    # 到达极限冲出，而不等待跑道结束。
    assert len(store.batches) == 1
    assert len(store.batches[0]) == _SubagentEventBuffer.FLUSH_THRESHOLD


@pytest.mark.asyncio
async def test_skips_non_task_chunk():
    store = _FakeStore()
    buffer = _SubagentEventBuffer(store, "t", "r")

    await buffer.add({"type": "messages"})
    await buffer.flush()

    assert store.batches == []


@pytest.mark.asyncio
async def test_missing_store_is_noop():
    # 不得在未配置 run_events 时加高。
    buffer = _SubagentEventBuffer(None, "t", "r")
    await buffer.add({"type": "task_started", "task_id": "c1"})
    await buffer.flush()


@pytest.mark.asyncio
async def test_store_errors_do_not_propagate():
    # 持续失败绝不能打破活流循环。
    buffer = _SubagentEventBuffer(_BoomStore(), "t", "r")
    await buffer.add(_running_step())
    await buffer.flush()  # BoomStore 内生。必须吞下


@pytest.mark.asyncio
async def test_flush_rebuffers_batch_on_store_failure():
    # 一个失败 put_batch 必须重起事件而不是丢弃，
    # 因此一个瞬态存储错误不会默默地丢失子智能体阶行历史。
    buffer = _SubagentEventBuffer(_BoomStore(), "thread_1", "run_1")
    await buffer.add(_running_step(message_index=1))
    await buffer.add(_running_step(message_index=2))

    await buffer.flush()  # BoomStore 提。批量必须保留，而不能丢弃

    assert [e["metadata"]["message_index"] for e in buffer._pending] == [1, 2]


class _FailOnceStore:
    """Raises on the first put_batch, then records subsequent batches."""

    def __init__(self):
        self.calls = 0
        self.batches: list[list[dict]] = []

    async def put_batch(self, events):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("transient db error")
        self.batches.append([dict(e) for e in events])
        return list(events)


@pytest.mark.asyncio
async def test_rebuffered_batch_is_prepended_ahead_of_new_events():
    # 冲洗失败后，保留批次准备就绪，因此一旦商店
    # 恢复了原有的顺序，事件就持续到后来到达之前。
    store = _FailOnceStore()
    buffer = _SubagentEventBuffer(store, "thread_1", "run_1")

    await buffer.add(_running_step(message_index=1))
    await buffer.flush()  # 失败 - > 重装机 [1]

    await buffer.add(_running_step(message_index=2))  # 失败后到达
    await buffer.flush()  # succeeds

    assert len(store.batches) == 1
    assert [e["metadata"]["message_index"] for e in store.batches[0]] == [1, 2]
    assert buffer._pending == []


@pytest.mark.asyncio
async def test_roundtrip_step_is_listable_but_not_in_message_feed():
    # 端到端对正的内存店:一串坚持子智能体步骤可取回通过 list_events
    # (fetch-on-expansed),但从未被漏入会话消息
    # 活塞 list_messages,该消息活塞过滤出分类为:"消息".
    from deerflow.runtime.events.store.memory import MemoryRunEventStore

    store = MemoryRunEventStore()
    buffer = _SubagentEventBuffer(store, "thread_1", "run_1")

    await buffer.add(_running_step(message_index=1))
    await buffer.flush()

    events = await store.list_events("thread_1", "run_1", event_types=["subagent.step"])
    assert len(events) == 1
    assert events[0]["metadata"]["task_id"] == "call_1"

    messages = await store.list_messages("thread_1")
    assert messages == []
