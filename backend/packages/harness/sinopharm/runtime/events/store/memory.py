"""In-memory RunEventStore. Used when run_events.backend=memory (default) and in tests.

Thread-safe for single-process async usage (no threading locks needed
since all mutations happen within the same event loop).
"""

from __future__ import annotations

import asyncio
import bisect
import weakref
from copy import deepcopy
from datetime import UTC, datetime

from sinopharm.runtime.events.message_identity import message_identity
from sinopharm.runtime.events.store.base import RunEventLifecycleRejected, RunEventStore
from sinopharm.runtime.user_context import AUTO, _AutoSentinel


class MemoryRunEventStore(RunEventStore):
    def __init__(self) -> None:
        self._events: dict[str, list[dict]] = {}  # thread_id - > 下等事件列表仅以信件为对象的投
        # 影 ``_events`` (相同的dict对象，没有复
        # 制件),按下等顺序保存，因此消息页化是通过双节(log m
        # + page),而不是对每次请求中的每一事件进行再扫描。
        self._messages: dict[str, list[dict]] = {}  # thread_id - > 下等信件列表以上两个列表的按键预测( 相同的
        # dict 对象， 无副本), 按下等顺序保存。 运行时读取成本 O(
        # events- in- run) 而不是 O( event- in-
        # trade): 没有这些， ``list_events`` 和
        # ``list_messages_by_run`` 重新扫描了全部会话的事件日志。
        # 请求，即使一次运行只包含少数事件。这是全线
        # ``_messages`` 投影的每个运行模拟。
        self._events_by_run: dict[str, dict[str, list[dict]]] = {}  # thread_id -> run_id - > 后续事件
        self._messages_by_run: dict[str, dict[str, list[dict]]] = {}  # thread_id -> run_id - > 下等信息
        self._seq_counters: dict[str, int] = {}  # thread_id - > 最后一个指定下几个
        # 后继的被守护的单通写作可能会等待生命周期回调，所
        # 以删除需要明确的栅栏，而不是依赖不等待原子学。
        self._mutation_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def _get_mutation_lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._mutation_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._mutation_locks[thread_id] = lock
        return lock

    def _next_seq(self, thread_id: str) -> int:
        current = self._seq_counters.get(thread_id, 0)
        next_val = current + 1
        self._seq_counters[thread_id] = next_val
        return next_val

    def _put_one(
        self,
        *,
        thread_id: str,
        run_id: str,
        event_type: str,
        category: str,
        content: str | dict = "",
        metadata: dict | None = None,
        created_at: str | None = None,
    ) -> dict:
        seq = self._next_seq(thread_id)
        record = {
            "thread_id": thread_id,
            "run_id": run_id,
            "event_type": event_type,
            "category": category,
            "content": deepcopy(content),
            "metadata": deepcopy(metadata) if metadata is not None else {},
            "seq": seq,
            "created_at": created_at or datetime.now(UTC).isoformat(),
        }
        self._events.setdefault(thread_id, []).append(record)
        self._events_by_run.setdefault(thread_id, {}).setdefault(run_id, []).append(record)
        if category == "message":
            self._messages.setdefault(thread_id, []).append(record)
            self._messages_by_run.setdefault(thread_id, {}).setdefault(run_id, []).append(record)
        return record

    async def put(
        self,
        *,
        thread_id,
        run_id,
        event_type,
        category,
        content="",
        metadata=None,
        created_at=None,
    ):
        return deepcopy(
            self._put_one(
                thread_id=thread_id,
                run_id=run_id,
                event_type=event_type,
                category=category,
                content=content,
                metadata=metadata,
                created_at=created_at,
            )
        )

    async def put_batch(self, events):
        results = []
        for ev in events:
            record = self._put_one(**ev)
            results.append(deepcopy(record))
        return results

    async def put_if_absent(
        self,
        *,
        thread_id,
        run_id,
        event_type,
        category,
        content="",
        metadata=None,
        created_at=None,
        user_id: str | None | _AutoSentinel = AUTO,
        lifecycle_guard=None,
    ):
        async with self._get_mutation_lock(thread_id):
            if lifecycle_guard is not None and not await lifecycle_guard():
                raise RunEventLifecycleRejected(f"Run lifecycle no longer admits terminal evidence for {thread_id}/{run_id}")
            for event in self._events_by_run.get(thread_id, {}).get(run_id, []):
                if event["event_type"] == event_type:
                    return deepcopy(event), False
            return (
                deepcopy(
                    self._put_one(
                        thread_id=thread_id,
                        run_id=run_id,
                        event_type=event_type,
                        category=category,
                        content=content,
                        metadata=metadata,
                        created_at=created_at,
                    )
                ),
                True,
            )

    async def list_messages(self, thread_id, *, limit=50, before_seq=None, after_seq=None, user_id: str | None | _AutoSentinel = AUTO):
        # ``messages`` 是只发和后发的相通信息，所以下发窗口是一个相
        # 接的片段，位于有双节(O(log m))的地方，而不是一个完整的扫描。
        messages = self._messages.get(thread_id, [])

        if after_seq is not None:
            # 页面在两个专属界限内转发，
            # 在应用限制前不复制整个窗口。
            lo = bisect.bisect_right(messages, after_seq, key=lambda e: e["seq"])
            hi = len(messages) if before_seq is None else bisect.bisect_left(messages, before_seq, key=lambda e: e["seq"])
            return deepcopy(messages[lo : min(hi, lo + limit)])
        elif before_seq is not None:
            # 记录有以下内容: < before_seq,然后是其中最后一个 `limit`。
            hi = bisect.bisect_left(messages, before_seq, key=lambda e: e["seq"])
            return deepcopy(messages[max(0, hi - limit) : hi])
        else:
            # 归还最新记录 `limit`,上调。
            return deepcopy(messages[-limit:])

    async def list_events(
        self,
        thread_id,
        run_id,
        *,
        event_types=None,
        task_id=None,
        limit=500,
        after_seq=None,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        # 已经将 ``_events_by_run`` 范围限定为这一跑步
        # 和以下顺序，因此我们只触及这一跑行的事件，而不是扫描整个跑步会话。
        run_events = self._events_by_run.get(thread_id, {}).get(run_id, [])
        if event_types is not None:
            run_events = [e for e in run_events if e["event_type"] in event_types]
        if task_id is not None:
            run_events = [e for e in run_events if (e.get("metadata") or {}).get("task_id") == task_id]
        if after_seq is not None:
            run_events = [e for e in run_events if e.get("seq", 0) > after_seq]
        return deepcopy(run_events[:limit])

    async def list_messages_by_run(self, thread_id, run_id, *, limit=50, before_seq=None, after_seq=None, user_id: str | None | _AutoSentinel = AUTO):
        # 由每个运行，只发送消息，然后按下排序: 下方窗口是一
        # 个相接的切片，位于仅此运行消息上方的双节(O(log
        # m_run )),而不是重新扫描整个会话的事件日志。
        messages = self._messages_by_run.get(thread_id, {}).get(run_id, [])
        lo = 0 if after_seq is None else bisect.bisect_right(messages, after_seq, key=lambda e: e["seq"])
        hi = len(messages) if before_seq is None else bisect.bisect_left(messages, before_seq, key=lambda e: e["seq"])
        window = messages[lo:hi]
        # 向前 ``after_seq`` 光标页(第一 ``limit``
        # );否则返回后 ``limit`` (最新一页，或结束在
        # ``before_seq`` 之前的一页). 匹配前一个基于过滤器的语义。
        if after_seq is not None:
            return deepcopy(window[:limit])
        return deepcopy(window[-limit:])

    async def get_last_visible_ai_seq_by_run(self, thread_id, run_ids, *, user_id: str | None | _AutoSentinel = AUTO):
        result: dict[str, int] = {}
        messages_by_run = self._messages_by_run.get(thread_id, {})
        for run_id in run_ids:
            for event in reversed(messages_by_run.get(run_id, [])):
                caller = str((event.get("metadata") or {}).get("caller", ""))
                if event.get("category") == "message" and event.get("event_type") in {"llm.ai.response", "ai_message"} and not caller.startswith("middleware:"):
                    result[run_id] = event["seq"]
                    break
        return result

    async def count_messages(self, thread_id):
        return len(self._messages.get(thread_id, []))

    async def get_message_seqs(self, thread_id, identities, *, user_id: str | None | _AutoSentinel = AUTO):
        wanted = set(identities)
        if not wanted:
            return {}
        found: dict[str, int] = {}
        for record in self._messages.get(thread_id, []):
            content = record.get("content")
            if not isinstance(content, dict):
                continue
            identity = message_identity(content)
            # 厄利斯特后继获胜:一个消息在同名会话中被后
            # 继所取代，保持了它在饲料中最初占据的位置。
            if identity in wanted and identity not in found:
                found[identity] = record["seq"]
                # 后行只能被重覆已失去"断接"的拷贝，
                # 因此扫描以最后被通缉的后行结束。
                if len(found) == len(wanted):
                    break
        return found

    async def delete_by_thread(self, thread_id, *, user_id: str | None | _AutoSentinel = AUTO):
        """Delete every event of a thread.

        Events live in process memory without an owner column, so ``user_id`` is
        accepted for interface parity with the user-scoped backends and ignored
        — the same convention as this store's read methods.
        """
        async with self._get_mutation_lock(thread_id):
            events = self._events.pop(thread_id, [])
            self._messages.pop(thread_id, None)
            self._events_by_run.pop(thread_id, None)
            self._messages_by_run.pop(thread_id, None)
            self._seq_counters.pop(thread_id, None)
            return len(events)

    async def delete_by_run(self, thread_id, run_id, *, user_id: str | None | _AutoSentinel = AUTO):
        """Delete one run's events; ``user_id`` is accepted for parity only."""
        async with self._get_mutation_lock(thread_id):
            all_events = self._events.get(thread_id, [])
            if not all_events:
                return 0
            remaining = [e for e in all_events if e["run_id"] != run_id]
            removed = len(all_events) - len(remaining)
            self._events[thread_id] = remaining
            # 将消息投影保留在锁步( 和幸存的 dict 对象相同)。
            self._messages[thread_id] = [e for e in remaining if e["category"] == "message"]
            # 将已删除的运行从已运行的预测中丢弃。
            self._events_by_run.get(thread_id, {}).pop(run_id, None)
            self._messages_by_run.get(thread_id, {}).pop(run_id, None)
            return removed
