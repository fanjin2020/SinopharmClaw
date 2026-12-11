"""Persistent record of Buzz chat events that were fully processed.

Why this exists
---------------
The Buzz connector's resubscribe filter deliberately replays rather than skips:
``since`` is the created_at of the last processed event and NIP-01 ``since`` is
inclusive, so every reconnect redelivers at least that event (see
``BuzzChannel._chat_filter``). The manager's inbound dedupe absorbs those
redeliveries — but its default store is in-process with a 10-minute TTL, so a
reconnect more than 10 minutes after the last message (or any gateway restart)
re-runs the agent on an already-answered message.

This store closes that gap at the connector: the ids of fully processed events
are persisted per channel, and a redelivered id is dropped before it reaches the
bus. Dedupe is by exact event id only — never by timestamp — so a genuinely new
event (which always has a fresh id, whatever its author-chosen created_at) can
never be skipped, preserving the connector's fail-toward-replay invariant.

Failure policy is fail-open in both directions: an unreadable file loads as
empty (costing at most one replayed answer, the pre-existing behavior) and a
failed write is logged and retried on the next flush (costing replay, never a
skip). The id lists are bounded per channel and the channel map is bounded like
the connector's other remote-fed maps. That per-channel bound also bounds the
restart protection itself: after a gateway restart ``_seen_created_at`` is
empty, the resubscribe REQ carries no ``since``, and the relay's default
backlog replays — only the newest ``MAX_IDS_PER_CHANNEL`` processed ids per
channel are dropped, so a relay backlog deeper than that would re-answer the
tail. If a relay ever serves a deeper default backlog, raise
``MAX_IDS_PER_CHANNEL`` here.

Writes are coalesced: ``arecord()`` marks the store dirty and schedules one
flush per ``FLUSH_DELAY_SECONDS`` on the running event loop, so a reconnect
backlog burst pays one O(store) file write instead of one per event. The timer
captures an immutable payload on the event loop and writes it through
``asyncio.to_thread``; a generation counter keeps records that arrive during
that write dirty for the next flush. ``aseen()`` likewise offloads the initial
file load, and ``BuzzChannel.stop()`` awaits ``aflush()`` so clean shutdown is
durable before it returns. That final flush is bounded: it waits for an existing
write and attempts at most one newer snapshot, leaving any still-moving
generation dirty for fail-open replay rather than hanging shutdown. The
in-flight worker write is shielded and retained if Gateway cancellation
interrupts shutdown, so a retried stop awaits it instead of racing it with a
second snapshot; every final attempt also removes its coalescing timer before
returning. ``BuzzChannel`` quiesces automatic scheduling before stop and resumes
it after start, so a timed-out relay task that records after the stop boundary
leaves data dirty for fail-open replay without creating detached file work. The
synchronous ``seen()`` / ``record()`` / ``flush()`` methods remain for tests and
tooling that run outside an event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import threading
from collections import OrderedDict, deque
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

# 共享窗口用于持续存储。 崩溃中丢失此窗口的
# 记录只花费重放( 失败打开), 绝不跳过。
FLUSH_DELAY_SECONDS = 1.0

# 每个频道保留了 Ids。 重联重放通常是单个水印
# 事件。 深层的大小写是光标被删除的频道， 它重
# 放中继器默认的积压窗口。 两者都远远低于此约束。
MAX_IDS_PER_CHANNEL = 512
# 通道-映射盖，镜像连接器的其他远程取材地圖
# (通道ID以远程 ``h`` 标记来到达).
MAX_CHANNELS = 512


class BuzzSeenEventStore:
    """Bounded, JSON-persisted map of channel id -> recently processed event ids.

    Gateway event-loop callers must use ``aseen()``, ``arecord()``, and
    ``aflush()`` so filesystem access stays on a worker thread.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        # ``path=None`` 只指内存:
        # 没有读取或写入文件，这恰恰是先前存在的(
        # 非可持久)行为。 信道服务为真实部署电
        # 线了持续路径。 直接构建一个信道(测试，
        # 工具) 绝不能作为副作用创建目录或文件。
        self._path = Path(path) if path is not None else None
        self._ids: OrderedDict[str, deque[str]] = OrderedDict()
        self._sets: dict[str, set[str]] = {}
        self._loaded = False
        self._load_lock = threading.Lock()
        self._dirty = False
        self._generation = 0
        self._quiesced = False
        self._flush_handle: asyncio.TimerHandle | None = None
        self._flush_task: asyncio.Task[bool] | None = None
        # 等待的手柄的回路被安排在上。 TimerHandle 没有公开的
        # get_loop (),所以在这里跟踪它以检测一个被扭曲的手柄。
        self._flush_loop: asyncio.AbstractEventLoop | None = None

    # --坚持----------------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        with self._load_lock:
            if self._loaded:
                return
            try:
                if self._path is None:
                    return
                try:
                    if not self._path.exists():
                        return
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                except Exception:
                    logger.warning("[buzz] unreadable seen-event store, starting fresh (costs at most one replayed reply)", exc_info=True)
                    return
                if not isinstance(raw, dict):
                    return
                for channel_id, ids in raw.items():
                    if not isinstance(ids, list):
                        continue
                    clean = deque((str(i) for i in ids if i), maxlen=MAX_IDS_PER_CHANNEL)
                    self._ids[str(channel_id)] = clean
                    self._sets[str(channel_id)] = set(clean)
                self._enforce_channel_cap()
            finally:
                # 仅在每个已装入的条目可见后发布。 Async 热路
                # 可读取此旗帜而不取 ``_load_lock``.
                self._loaded = True

    def _snapshot(self) -> dict[str, list[str]]:
        return {channel: list(ids) for channel, ids in self._ids.items()}

    def _write_snapshot(self, payload: dict[str, list[str]]) -> bool:
        if self._path is None:
            return True
        fh = None
        try:
            path = self._path
            path.parent.mkdir(parents=True, exist_ok=True)
            # 原子同源指令替换，匹配 ChannelStore._save:
            # 崩溃中写出的内容绝不能将商店切换
            # (一个切换的商店会在下一个开始时失败时允许访问
            # 重新播放，这是可以恢复的——但甚至没有理由接受。
            fh = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, suffix=".tmp", delete=False)
            json.dump(payload, fh)
            fh.close()
            Path(fh.name).replace(path)
            return True
        except BaseException as exc:
            # 每个清理步骤及其诊断都是独立的。
            # 持续失败和肮脏的快照可以重新检验。
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    with suppress(Exception):
                        logger.warning("Failed to close temporary Buzz seen-event store file %s", fh.name, exc_info=True)
                try:
                    Path(fh.name).unlink(missing_ok=True)
                except OSError:
                    with suppress(Exception):
                        logger.warning("Failed to remove temporary Buzz seen-event store file %s", fh.name, exc_info=True)
            if not isinstance(exc, Exception):
                raise
            with suppress(Exception):
                logger.warning("[buzz] failed to persist seen-event store (will retry on next flush)", exc_info=True)
            return False

    def _save(self) -> None:
        if self._write_snapshot(self._snapshot()):
            self._dirty = False

    async def _flush_once(self) -> bool:
        if not self._dirty:
            return True
        generation = self._generation
        saved = await asyncio.to_thread(self._write_snapshot, self._snapshot())
        if saved and generation == self._generation:
            self._dirty = False
        return saved

    def _request_flush(self) -> None:
        """Coalesce persistence: at most one write per FLUSH_DELAY_SECONDS.

        With no running event loop (tests, tooling) the write happens
        synchronously, preserving the immediate-durability semantics direct
        callers had before coalescing existed.
        """
        self._dirty = True
        if self._quiesced:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.flush()
            return
        # 固定在自闭环上的一个待决手柄，否则会永远地阻
        # 断排程，静静地停止持续，直到一个明确的冲出
        # ((只有呼叫者跨越环行时才能到达， e.g.
        if self._flush_handle is None or self._flush_loop is not loop:
            if self._flush_handle is not None:
                self._flush_handle.cancel()
            self._flush_loop = loop
            self._flush_handle = loop.call_later(FLUSH_DELAY_SECONDS, self._flush_scheduled)

    def quiesce(self) -> None:
        """Disable automatic persistence while retaining late records as dirty."""
        self._quiesced = True
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

    def resume(self) -> None:
        """Resume automatic persistence and schedule any retained dirty state."""
        if not self._quiesced:
            return
        self._quiesced = False
        if self._dirty:
            self._request_flush()

    def _flush_task_on_current_loop(self) -> asyncio.Task[bool] | None:
        """Return the pending flush only when it belongs to the running loop."""
        pending = self._flush_task
        if pending is not None and pending.get_loop() is not asyncio.get_running_loop():
            self._flush_task = None
            return None
        return pending

    def _flush_scheduled(self) -> None:
        self._flush_handle = None
        if not self._dirty:
            return
        pending = self._flush_task_on_current_loop()
        if pending is not None and not pending.done():
            return
        self._flush_task = asyncio.create_task(self._flush_once())
        self._flush_task.add_done_callback(self._flush_finished)

    def _flush_finished(self, task: asyncio.Task[bool]) -> None:
        if self._flush_task is task:
            self._flush_task = None
        try:
            saved = task.result()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.warning("[buzz] unexpected seen-event flush failure", exc_info=True)
            return
        # 当工人线程写下另一起事件时，一个成功的快照
        # 可能会被打乱。 将这个更新一代的系统排入下
        # 一个连接窗口。 失败的写法会刻意等待下一
        # 段记录或明确的冲出， 保留商店的倒闭重试策
        # 略， 而不是每秒在被损坏的文件系统中旋转。
        if saved and self._dirty:
            self._request_flush()

    def _final_flush_finished(self, task: asyncio.Task[bool]) -> None:
        """Retire a stop-owned write without scheduling work after stop."""
        if self._flush_task is task:
            self._flush_task = None
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.warning("[buzz] unexpected final seen-event flush failure", exc_info=True)

    async def aflush(self) -> None:
        """Make one bounded final persist without blocking the event loop."""
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

        try:
            pending = self._flush_task_on_current_loop()
            if pending is not None and pending is not asyncio.current_task():
                if not pending.cancelled():
                    # 这份预定的写法现在属于频道拆分。
                    # 它的正常回调会在快照被扭曲时解除另
                    # 一个定时器， 可能是在取消的
                    # alush() 已经运行定时器清理后。
                    pending.remove_done_callback(self._flush_finished)
                    pending.remove_done_callback(self._final_flush_finished)
                    pending.add_done_callback(self._final_flush_finished)
                    try:
                        # 取消频道停止不能取消工人的写作:
                        # 不管怎样会话继续运行，经过重
                        # 审的停止必须等待同样的写作，而
                        # 不是同时开始一个被扭曲的快照。
                        await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        current = asyncio.current_task()
                        if current is not None and current.cancelling():
                            raise
                        logger.warning("[buzz] in-flight seen-event flush was cancelled during final persist; retrying")
                    except Exception:
                        logger.warning("[buzz] in-flight seen-event flush failed during final persist; retrying", exc_info=True)
                if self._flush_task is pending and pending.done():
                    self._flush_task = None

            # 最后一张快照仍然会关闭， 即使一个废弃的
            # 接力任务仍在录制。 跟踪并屏蔽它如此。
            # 网关超时留下一个可重试的写作，而不是一
            # 个没有跟踪的工人线程就能赢得下一站的比赛
            if self._dirty:
                final = asyncio.create_task(self._flush_once())
                self._flush_task = final
                final.add_done_callback(self._final_flush_finished)
                try:
                    await asyncio.shield(final)
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    logger.warning("[buzz] final seen-event flush was cancelled; leaving store dirty")
                except Exception:
                    logger.warning("[buzz] final seen-event flush failed; leaving store dirty", exc_info=True)
                if self._flush_task is final and final.done():
                    self._flush_task = None
        finally:
            # ``aflush`` 是停止频道的边界:永远不要离开
            # 一个停止频道拥有的计时器。 记录显示， 最终的快照仍
            # 然脏兮兮的， 这样经过反复检查的停站就可以持续下去。
            if self._flush_handle is not None:
                self._flush_handle.cancel()
                self._flush_handle = None

    def flush(self) -> None:
        """Persist pending records now (no-op when nothing is dirty).

        Called on channel stop so a clean shutdown never loses records to the
        coalescing window; a crash inside the window only costs replay.
        """
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if self._dirty:
            self._save()

    def _enforce_channel_cap(self) -> None:
        while len(self._ids) > MAX_CHANNELS:
            evicted, _ = self._ids.popitem(last=False)
            self._sets.pop(evicted, None)

    # ——阿庇 -- ----- -- - - -- - - -- -- -- - -- - —— -- -- —— —— - --

    def seen(self, channel_id: str, event_id: str) -> bool:
        """True if *event_id* was already fully processed in *channel_id*."""
        if not event_id:
            return False
        self._ensure_loaded()
        return event_id in self._sets.get(channel_id, ())

    async def aseen(self, channel_id: str, event_id: str) -> bool:
        """Async counterpart of :meth:`seen` for Gateway event-loop callers."""
        if not event_id:
            return False
        if not self._loaded:
            await asyncio.to_thread(self._ensure_loaded)
        return event_id in self._sets.get(channel_id, ())

    def record(self, channel_id: str, event_id: str) -> None:
        """Record a fully processed event and schedule a coalesced persist."""
        if not channel_id or not event_id:
            return
        self._ensure_loaded()
        self._record_loaded(channel_id, event_id)

    async def arecord(self, channel_id: str, event_id: str) -> None:
        """Record an event without performing file IO on the event loop."""
        if not channel_id or not event_id:
            return
        if not self._loaded:
            await asyncio.to_thread(self._ensure_loaded)
        self._record_loaded(channel_id, event_id)

    def _record_loaded(self, channel_id: str, event_id: str) -> None:
        ids = self._ids.get(channel_id)
        if ids is None:
            ids = deque(maxlen=MAX_IDS_PER_CHANNEL)
            self._ids[channel_id] = ids
            self._sets[channel_id] = set()
        id_set = self._sets[channel_id]
        if event_id in id_set:
            return
        if len(ids) == ids.maxlen:
            id_set.discard(ids[0])
        ids.append(event_id)
        id_set.add(event_id)
        # 将频道移到后方，以便频道头部拆迁 LRU- 说吧
        self._ids.move_to_end(channel_id)
        self._enforce_channel_cap()
        self._generation += 1
        self._request_flush()
