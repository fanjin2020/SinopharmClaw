"""Regression anchor: JsonlRunEventStore async API must not block the loop.

``JsonlRunEventStore`` is the ``run_events.backend == "jsonl"`` implementation.
Its ``async def`` methods perform synchronous filesystem IO (``Path.glob``,
``read_text``, ``open``, ``unlink``) that must be offloaded with
``asyncio.to_thread`` (fixed in #3084). ``put`` runs on every emitted run event,
so any blocking IO here stalls the event loop on the hot path.

#3084 added a mock-based offload assertion in
``tests/test_jsonl_event_store_async_io.py`` that covers ``put`` only. This
anchor complements it by driving the **full** async surface (``put``,
``put_batch``, ``list_messages``, ``list_events``, ``list_messages_by_run``,
``get_last_visible_ai_seq_by_run``, ``count_messages``, ``delete_by_run``,
``delete_by_thread``) under the strict
Blockbuster runtime gate, so any blocking IO reintroduced on the event loop in
any of these methods — not just removal of a specific ``to_thread`` call —
fails CI.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.asyncio


async def test_jsonl_run_event_store_async_api_does_not_block_event_loop(tmp_path: Path) -> None:
    from deerflow.runtime.events.store.jsonl import JsonlRunEventStore

    store = JsonlRunEventStore(base_dir=str(tmp_path))

    # 种子一个已存在的运行文件， 如此 put( ) 的后加载 globs
    # + 读取， 读取/ 删除路径有文件可以扫描。 测试侧 IO
    # 无法隐蔽于门上( 此模块不在 scanned_modules )。
    thread_dir = tmp_path / "threads" / "t1" / "runs"
    thread_dir.mkdir(parents=True, exist_ok=True)
    (thread_dir / "r0.jsonl").write_text('{"seq": 1, "category": "message", "run_id": "r0"}\n', encoding="utf-8")

    # 写出: 将 + put_batch + 幂等单通插入
    record = await store.put(thread_id="t1", run_id="r1", event_type="message", category="message", content="hi")
    assert record["seq"] >= 2
    batch = await store.put_batch(
        [
            {"thread_id": "t1", "run_id": "r2", "event_type": "message", "category": "message", "content": "a"},
            {"thread_id": "t1", "run_id": "r2", "event_type": "trace", "category": "trace", "content": "b"},
        ]
    )
    assert len(batch) == 2
    singleton, created = await store.put_if_absent(
        thread_id="t1",
        run_id="r1",
        event_type="run.delivery",
        category="outputs",
        content={"presented": 0, "paths": [], "by_tool": {}},
    )
    duplicate, duplicate_created = await store.put_if_absent(
        thread_id="t1",
        run_id="r1",
        event_type="run.delivery",
        category="outputs",
        content={"presented": 99},
    )
    assert created is True
    assert duplicate_created is False
    assert duplicate == singleton

    # 原文为: list_messages / list_events / list_messages_by_run / count_messages.
    # list_events 既无，也无 event_types 过滤器， 这样
    # 过滤分支会运行到后面 _read_run_events' 文件系统 IO.
    assert isinstance(await store.list_messages("t1"), list)
    assert isinstance(await store.list_events("t1", "r1"), list)
    assert isinstance(await store.list_events("t1", "r1", event_types=["message"]), list)
    assert isinstance(await store.list_messages_by_run("t1", "r2"), list)
    assert isinstance(await store.get_last_visible_ai_seq_by_run("t1", {"r1", "r2"}, user_id="user-1"), dict)
    assert await store.count_messages("t1") >= 1

    # 删除: delete_by_run (单一文件)然后 delete_by_thread (保留)
    assert await store.delete_by_run("t1", "r2") >= 1
    assert await store.delete_by_thread("t1") >= 1
