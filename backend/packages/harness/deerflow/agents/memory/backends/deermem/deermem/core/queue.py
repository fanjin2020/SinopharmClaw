"""Memory update queue with debounce mechanism.

The queue collects normal conversation contexts and processes them after a
per-key debounce period; multiple normal contexts for the same
``(thread_id, user_id, agent_name)`` key are coalesced into one update. A
monotonic deadline caps debounce deferral at ``max_wait_seconds`` from the
first pending arrival. One timer wakes for the earliest deadline; the single
consumer processes only eligible items unless explicitly flushed. Emergency
pre-compaction snapshots stay separate and are immediately eligible.

The queue is a process-local in-memory list plus a debounce
:class:`~threading.Timer`. Items still pending at process exit are lost
(best-effort :meth:`MemoryUpdateQueue.flush_sync` drain softens this for
graceful shutdown). Memory updates are best-effort: a failed or lost normal update
is re-fed on the next conversation turn (the middleware passes the full
conversation each cycle, and the updater's watermark does not advance on
failure), so an in-memory queue covers the realistic graceful-deploy case
without a persistence layer. Emergency snapshots cannot rely on that retry
because compaction removes their messages; they are still in-memory only and
can be lost on process exit or extraction failure.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..config import DeerMemConfig

if TYPE_CHECKING:
    from .updater import MemoryUpdater

logger = logging.getLogger(__name__)

_EMERGENCY_BACKLOG_WARNING_DEPTH = 32


class QueueFull(Exception):
    """Raised when a non-signal update is rejected under backpressure.

    Signal-bearing updates (any detected signal) are always admitted so that
    important memories are never shed; only non-signal updates are rejected
    once ``queue_max_depth`` is reached. Callers may catch this to degrade
    (e.g. fall back to a synchronous write on the emergency path).
    """


def queue_key(
    thread_id: str,
    user_id: str | None,
    agent_name: str | None,
) -> tuple[str, str | None, str | None]:
    """Return the debounce identity for a memory update target."""
    return (thread_id, user_id, agent_name)


@dataclass
class ConversationContext:
    """Context for a conversation to be processed for memory update."""

    thread_id: str
    messages: list[Any]
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    agent_name: str | None = None
    user_id: str | None = None
    trace_id: str | None = None
    signals: frozenset[str] = field(default_factory=frozenset)
    # 紧急( 摘要) 冲出更新器的索引水印 :
    # 子集是一发“ 删除前的摘录”快照，它自己的长度
    # 会反转对话水印。每个快照将与其他紧急快照分开，
    # 并在同一密钥上进行待发的正常更新，所以没有替
    # 换密接分区或未取出正常尾巴。见
    # ``_enqueue_locked`` 的匹配键+背压处理。
    bypass_watermark: bool = False
    # 时间戳仍然是一站一站一站元数据。
    first_at: float = field(default_factory=time.monotonic)
    due_at: float = 0.0


class MemoryUpdateQueue:
    """Queue for memory updates with debounce mechanism.

    This queue collects conversation contexts and processes them after
    a per-conversation debounce period. Conversations whose deadlines have
    elapsed are batched together; unrelated arrivals cannot postpone them.
    """

    def __init__(self, config: DeerMemConfig, updater: MemoryUpdater):
        """Initialize the memory update queue with injected config + updater."""
        self._config = config
        self._updater = updater
        self._items: list[ConversationContext] = []
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._timer_due_at: float | None = None
        self._processing = False
        # 会话目前运行 ``_process_queue`` (闲置时为
        # None. ``flush_sync`` 加入飞行中工人，而不是报
        # 告一个虚假的阳性"完成",而已经从队列中取出的背景仍在处理中(并且
        # 会在出场时丢失). 见 ``flush_sync`` 第(1)步。
        self._processing_thread: threading.Thread | None = None
        self._reprocess_pending = False

    def add(
        self,
        thread_id: str,
        messages: list[Any],
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
        signals: frozenset[str] | None = None,
    ) -> None:
        """Add a conversation to the update queue.

        Args:
            thread_id: The thread ID.
            messages: The conversation messages.
            agent_name: If provided, memory is stored per-agent. If None, uses global memory.
            user_id: The user ID captured at enqueue time. Stored in ConversationContext so it
                survives the threading.Timer boundary (ContextVar does not propagate across
                raw threads).
            trace_id: Request trace id captured at enqueue time so the
                later Timer thread can attach it to memory LLM tracing metadata.
            signals: Signal classes detected in the conversation (correction /
                reinforcement / preference / ...), used as extraction hints. Any
                signal is admitted under backpressure.
        """
        with self._lock:
            self._enqueue_locked(
                thread_id=thread_id,
                messages=messages,
                agent_name=agent_name,
                user_id=user_id,
                trace_id=trace_id,
                signals=frozenset(signals) if signals else frozenset(),
                bypass_watermark=False,
            )
            self._rearm_timer_locked()

        logger.info("Memory update queued for thread %s, queue size: %d", thread_id, len(self._items))

    def add_nowait(
        self,
        thread_id: str,
        messages: list[Any],
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
        signals: frozenset[str] | None = None,
    ) -> None:
        """Add a conversation and start processing immediately in the background."""
        with self._lock:
            self._enqueue_locked(
                thread_id=thread_id,
                messages=messages,
                agent_name=agent_name,
                user_id=user_id,
                trace_id=trace_id,
                signals=frozenset(signals) if signals else frozenset(),
                bypass_watermark=True,
            )
            self._schedule_timer(0)

        logger.info("Memory update queued for immediate processing on thread %s, queue size: %d", thread_id, len(self._items))

    def _enqueue_locked(
        self,
        *,
        thread_id: str,
        messages: list[Any],
        agent_name: str | None,
        user_id: str | None,
        trace_id: str | None,
        signals: frozenset[str],
        bypass_watermark: bool = False,
    ) -> ConversationContext:
        key = queue_key(thread_id, user_id, agent_name)
        # 只有普通更新会带累积历史，并且可以替换
        # 一个更古老的普通更新。每个紧急快照都包
        # 含着即将被一个压缩去取的信息:一个后
        # 期快照可能不相干，不能替换。按照到达顺
        # 序，将紧急快照与此密钥的正则更新分开。
        existing = None
        if not bypass_watermark:
            existing = next(
                (c for c in self._items if queue_key(c.thread_id, c.user_id, c.agent_name) == key and not c.bypass_watermark),
                None,
            )
        # 背压:一旦深度达到上限，拒绝 NEW 非信号
        # 正常项目。同键普通更新合并(不增大深度);
        # 信号有项和紧急(旁接)冲出总是被允许的。信号
        # 捕捉到重要的记忆，紧急路径捕捉到即将被汇总
        # 删除的信息——也不能在下个回合重新提供，所以
        # 把它们压在负荷下会失去数据，而不是仅仅推迟。
        max_depth = self._config.queue_max_depth
        if max_depth > 0 and not bypass_watermark and not signals and existing is None and len(self._items) >= max_depth:
            raise QueueFull(f"memory update queue is full (depth {len(self._items)} >= {max_depth}); non-signal update for thread {thread_id} rejected")

        # 合并通过信号联盟:在任何更新中看到的关于此密钥停留的信号。
        merged_signals = signals | (existing.signals if existing is not None else frozenset())
        now = time.monotonic()
        first_at = existing.first_at if existing is not None else now
        due_at = now if bypass_watermark else min(now + self._config.debounce_seconds, first_at + self._config.max_wait_seconds)
        # 强制冲浪的最后期限必须度过同一键的结合。
        if existing is not None and existing.due_at <= now:
            due_at = existing.due_at
        context = ConversationContext(
            thread_id=thread_id,
            messages=messages,
            agent_name=agent_name,
            user_id=user_id,
            trace_id=trace_id,
            signals=merged_signals,
            bypass_watermark=bypass_watermark,
            first_at=first_at,
            due_at=due_at,
        )
        if existing is not None:
            self._items = [c for c in self._items if not (queue_key(c.thread_id, c.user_id, c.agent_name) == key and c.bypass_watermark == bypass_watermark)]
        self._items.append(context)
        if bypass_watermark and len(self._items) >= _EMERGENCY_BACKLOG_WARNING_DEPTH:
            emergency_depth = sum(c.bypass_watermark and queue_key(c.thread_id, c.user_id, c.agent_name) == key for c in self._items)
            # 警告时间为32, 64, 128, ... 等待此键
            # 的快照。 排水/ 取消后， 将待取物品的深度自然地重
            # 新确定， 而不保留每一次到达时的每键警告状态或警告。
            if emergency_depth >= _EMERGENCY_BACKLOG_WARNING_DEPTH and emergency_depth & (emergency_depth - 1) == 0:
                logger.warning(
                    "Memory extraction backlog: %d pending emergency snapshots for thread %r (user_id=%r, agent_name=%r); retaining all snapshots in memory. Check extraction latency; pending snapshots can be lost on process exit.",
                    emergency_depth,
                    thread_id,
                    user_id,
                    agent_name,
                )
        return context

    def _rearm_timer_locked(self) -> None:
        """Wake for the earliest deadline. Caller must hold ``_lock``."""
        if not self._items:
            return
        if self._processing:
            self._reprocess_pending = True
            return
        now = time.monotonic()
        due_at = min(c.due_at for c in self._items)
        # 早点醒来，每次到达都会在交通
        # 频繁的情况下将它重新制造出来
        if self._timer is not None and self._timer_due_at is not None and self._timer_due_at <= due_at:
            return
        self._schedule_timer(max(0.05, due_at - now))

    def _schedule_timer(self, delay_seconds: float) -> None:
        """Schedule queue processing after the provided delay."""
        # 取消已有的计时器( 如果有的话)
        if self._timer is not None:
            self._timer.cancel()

        self._timer = threading.Timer(
            delay_seconds,
            self._process_queue,
        )
        # 追踪逻辑的最后期限，而不是圆形的醒悟时间。
        # 否则在50米后方地板上抵达的人可以继续重启。
        self._timer_due_at = min((c.due_at for c in self._items), default=time.monotonic() + delay_seconds)
        self._timer.daemon = True
        self._timer.start()

    def _process_queue(self, *, skip_inter_item_delay: bool = False, due_only: bool = True) -> None:
        """Process due contexts, or all pending contexts for an explicit flush.

        Args:
            due_only: Select only eligible contexts. Explicit flushes set
                this to False to drain even contexts still debouncing.
            skip_inter_item_delay: When set, skip the inter-item rate-limit
                ``time.sleep``. Intended for the shutdown-drain path
                (:meth:`flush_sync`), which races a bounded timeout and should
                not waste budget sleeping between items.
        """
        with self._lock:
            # 取消的回拨可能已经等待锁定。 在选择/
            # 重新解除最后期限前取消当前武装的提醒。
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
                self._timer_due_at = None
            if self._processing:
                # 另一工人已经在排出排队。 与其在繁忙
                # 时重新排出一个紧凑的定时器旋转(重复重
                # 排一个0-延迟定时器会话),不如推迟
                # 一次重排:当工作还在时，积极工人将这一
                # 旗帜在最后的块中检查并重新安排一次。
                self._reprocess_pending = True
                return

            if not self._items:
                return

            now = time.monotonic()
            contexts_to_process = [c for c in self._items if not due_only or c.due_at <= now]
            if not contexts_to_process:
                self._rearm_timer_locked()
                return
            self._processing = True
            self._processing_thread = threading.current_thread()
            self._items = [c for c in self._items if due_only and c.due_at > now]

        logger.info("Processing %d queued memory updates", len(contexts_to_process))

        succeeded = 0
        failed = 0
        try:
            for context in contexts_to_process:
                try:
                    logger.info("Updating memory for thread %s (trace_id=%s)", context.thread_id, context.trace_id)
                    success = self._updater.update_memory(
                        messages=context.messages,
                        thread_id=context.thread_id,
                        agent_name=context.agent_name,
                        signals=context.signals,
                        user_id=context.user_id,
                        trace_id=context.trace_id,
                        bypass_watermark=context.bypass_watermark,
                        # 关闭排水管从不预设屏(设计 L7:
                        # 其预算属于持久性，法官的请求将
                        # 花在限定的关闭窗口中的一部分时间进
                        # 行成本优化，而不是节省排队工作。
                        judge=not skip_inter_item_delay,
                    )
                    if success:
                        succeeded += 1
                        logger.info("Memory updated successfully for thread %s (trace_id=%s)", context.thread_id, context.trace_id)
                    else:
                        failed += 1
                        logger.warning("Memory update skipped/failed for thread %s (trace_id=%s)", context.thread_id, context.trace_id)
                except Exception as e:
                    failed += 1
                    logger.error("Error updating memory for thread %s (trace_id=%s): %s", context.thread_id, context.trace_id, e)

                # 更新之间稍有延迟，以避免费率限制。
                # 跳过停机-排水道，这与限时超时
                # 赛跑，应该将预算花在 LLM
                # 电话上，而不是在项目间睡觉上。
                if not skip_inter_item_delay and len(contexts_to_process) > 1:
                    time.sleep(0.5)
        finally:
            # 总结计数将"被"(排出)从"被"(所取出的每一条都坚
            # 持):每个项目 ``update_memory`` 的
            # 失败被上方吞噬，因此如果没有这个操作员去调试缺失的记
            # 忆，只看到快乐-路径"Processing N"一行。
            if succeeded or failed:
                logger.info("Memory update batch done: %d succeeded, %d failed", succeeded, failed)
            with self._lock:
                self._processing = False
                self._processing_thread = None
                # 锁内重排: ``_schedule_timer`` 读-cancels-
                # 重排 ``self._timer`` 非原子化，并发
                # ``add`` 's ``_rearm_timer_locked``
                # (也位于锁下)会触碰同一字段。 持有锁使重排原子 w.r.t.
                # ``add``. ``_schedule_timer`` 只呼叫
                # ``Timer.start()`` (没有同步的锁取用),所以这不能陷入僵局。
                self._reprocess_pending = False
                self._rearm_timer_locked()

    def flush(self, *, skip_inter_item_delay: bool = False) -> None:
        """Force immediate processing of the queue.

        This is useful for testing or graceful shutdown.

        Args:
            skip_inter_item_delay: Forwarded to :meth:`_process_queue`; skip the
                inter-item rate-limit sleep. Intended for the shutdown-drain
                path (:meth:`flush_sync`).
        """
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
                self._timer_due_at = None
            # 如果另一个工人很忙，尽管普通的最后期限是
            # 将来，但后续措施仍必须满足这一明确要求。
            now = time.monotonic()
            for context in self._items:
                context.due_at = min(context.due_at, now)

        self._process_queue(skip_inter_item_delay=skip_inter_item_delay, due_only=False)

    def flush_sync(self, timeout: float) -> bool:
        """Best-effort synchronous flush bounded by ``timeout`` seconds.

        Unlike :meth:`flush_nowait` (which only schedules a daemon timer that
        is killed on process exit), this runs :meth:`flush` on a daemon thread
        and waits up to ``timeout`` seconds for it to finish. Intended for
        graceful shutdown: without it, any updates enqueued since the last
        timer fire are lost on restart / rolling deploy / SIGTERM, because the
        queue is pure in-memory and the debounce Timer is a daemon thread.

        The drain accounts for two races a naive ``flush()`` would miss:

        - **In-flight worker.** If the debounce Timer already fired, an
          ``_process_queue`` worker is mid-LLM-call holding contexts it already
          pulled out of the queue (``_processing=True``, queue empty). ``flush``
          alone would see ``_processing=True``, no-op, and report success while
          that worker is still running and likely killed on exit. So we join
          the in-flight worker first (bounded by the remaining budget).
        - **Failed flush.** ``flush`` makes a synchronous LLM call that can
          raise; success is tracked on the happy path only, so the return value
          matches the docstring's "completed".

        Note: steps (1) and (3) share the same ``deadline`` budget. A slow
        in-flight worker can consume most/all of it, leaving step (3) to no-op;
        ``timeout`` must therefore cover both a slow in-flight worker *and* the
        remaining queue (best-effort: any tail not drained in budget is dropped,
        same failure direction as no flush, scoped to the tail).

        Returns ``True`` only if the drain genuinely finished (queue empty, no
        worker still running, flush did not raise) within ``timeout``.
        """
        deadline = time.monotonic() + timeout

        # (1) 等待飞行中 _process_queue 首先
        # ( 绑定)。 否则会看到 _processing=True,
        # 不，我们将会报告成功当工人仍然在中...LLM-
        # 呼叫守护进程线程退出会毁灭 - 失去它已经拉出的背景。
        with self._lock:
            in_flight = self._processing_thread
        if in_flight is not None:
            in_flight.join(timeout=max(0.0, deadline - time.monotonic()))

        # (2)真正闲活:没有待处理的，也没有工人仍在跑。
        if self.pending_count == 0 and not self.is_processing:
            return True

        # (3)将队列排入守护进程线程上，所以超时是真正的硬站:
        # 冲 () 使同步 LLM 呼叫无法中断，所以我们等待
        # Event.wait,而不是 Thread.join.
        success = False
        done = threading.Event()

        def _run() -> None:
            nonlocal success
            try:
                self.flush(skip_inter_item_delay=True)
                success = True
            except Exception:
                logger.exception("Memory queue flush failed during shutdown drain")
            finally:
                done.set()

        worker = threading.Thread(target=_run, name="memory-shutdown-flush", daemon=True)
        worker.start()
        finished = done.wait(timeout=max(0.0, deadline - time.monotonic()))
        if not finished:
            return False
        # shrow()返回。 只有在没有工人竞相返回的情况下报告成功。
        return bool(success) and not self.is_processing and self.pending_count == 0

    def flush_nowait(self) -> None:
        """Start queue processing immediately in a background thread."""
        with self._lock:
            now = time.monotonic()
            for context in self._items:
                context.due_at = min(context.due_at, now)
            # 守护进程线程: 如果进程在之前退出， 队列中的消息可能会丢失
            # _process_queue 完成。 可接受为最佳效果记忆更新。
            self._schedule_timer(0)

    def cancel_by_agent(
        self,
        agent_name: str | None = None,
        *,
        user_id: str | None = None,
        all_agents: bool = False,
    ) -> int:
        """Drop pending contexts for a scope without processing them.

        Matches ``(agent_name, user_id)`` against items still sitting in
        ``_items``. Contexts already pulled out by an in-flight
        :meth:`_process_queue` worker are deliberately left alone -- interrupting
        mid-LLM-call belongs to a durable outbox, not this in-memory debounce
        queue.

        Args:
            agent_name: Canonical agent bucket to cancel. Ignored when
                ``all_agents`` is True.
            user_id: When set, only that user's pending contexts are eligible.
                When omitted, only the legacy ``user_id is None`` root is
                cancelled (mirrors storage), whether ``all_agents`` is set or not.
            all_agents: When True, ignore ``agent_name`` and cancel every agent
                bucket in the matched user scope (used by ``clear_memory`` with
                ``agent_name=None``).

        Returns:
            Number of pending contexts removed.
        """
        with self._lock:
            before = len(self._items)

            def _keep(context: ConversationContext) -> bool:
                # 范围匹配存储 : user_id=None 仅是遗留的无用
                # 户根( Q)None == None),从不"每个用户".
                if not all_agents and context.agent_name != agent_name:
                    return True
                return context.user_id != user_id

            self._items = [context for context in self._items if _keep(context)]
            removed = before - len(self._items)
            if removed and not self._items and self._timer is not None:
                self._timer.cancel()
                self._timer = None
            return removed

    def clear(self) -> None:
        """Clear the queue without processing.

        This is useful for testing.
        """
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._items = []
            self._processing = False
            self._processing_thread = None
            self._reprocess_pending = False

    @property
    def pending_count(self) -> int:
        """Get the number of pending updates."""
        with self._lock:
            return len(self._items)

    @property
    def is_processing(self) -> bool:
        """Check if the queue is currently being processed."""
        with self._lock:
            return self._processing
