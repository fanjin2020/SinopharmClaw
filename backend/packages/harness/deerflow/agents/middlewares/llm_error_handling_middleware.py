"""LLM error handling middleware with retry/backoff and user-facing fallbacks."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import (
    ModelCallResult,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage
from langgraph.errors import GraphBubbleUp

from deerflow.agents.middlewares.model_response import append_visible_text, finish_reason, has_tool_call_intent, has_visible_content, last_ai_message
from deerflow.config.app_config import AppConfig
from deerflow.models.request_admission import AdmissionError
from deerflow.utils.custom_events import aemit_custom_event, emit_custom_event
from deerflow.utils.retry_after import bounded_retry_after_ms, parse_retry_after_date_ms

logger = logging.getLogger(__name__)

_EMPTY_RESPONSE_RETRY_CONTEXT_KEY = "__empty_response_retry_consumed"
_EMPTY_RESPONSE_RETRY_CONSUMED = object()
_NON_CIRCUIT_FAILURE_REASONS = {"burst_rate", "empty_response"}


@dataclass(slots=True)
class _CircuitAdmission:
    generation: int = -1


class EmptyModelResponseError(RuntimeError):
    """The model completed normally without producing persistent content."""

    code = "EMPTY_RESPONSE"

    def __init__(
        self,
        message: str = "Model returned a completed response with no content",
        *,
        response_message: AIMessage | None = None,
    ) -> None:
        super().__init__(message)
        self.response_message = response_message


def _raise_for_empty_response(response: ModelCallResult) -> None:
    """在响应写入图状态前把零内容 stop 转换为可重试错误。"""
    message = last_ai_message(response)
    if message is None:
        raise EmptyModelResponseError()
    if has_visible_content(message) or has_tool_call_intent(message):
        return
    reason = finish_reason(message)
    if reason in (None, "", "stop", "end_turn"):
        raise EmptyModelResponseError(response_message=message)


def _consume_empty_response_retry(request: ModelRequest) -> bool:
    """Consume the one empty-response retry budget stored in run context."""
    runtime = getattr(request, "runtime", None)
    context = getattr(runtime, "context", None)
    if not isinstance(context, dict):
        # 直接的中间软件呼叫不包含运行时上下文，保留每通呼叫一次重试。
        return True
    if context.get(_EMPTY_RESPONSE_RETRY_CONTEXT_KEY) is _EMPTY_RESPONSE_RETRY_CONSUMED:
        return False
    context[_EMPTY_RESPONSE_RETRY_CONTEXT_KEY] = _EMPTY_RESPONSE_RETRY_CONSUMED
    return True


_RETRIABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_BUSY_PATTERNS = (
    "server busy",
    "temporarily unavailable",
    "try again later",
    "please retry",
    "please try again",
    "overloaded",
    "high demand",
    "rate limit",
    "负载较高",
    "服务繁忙",
    "稍后重试",
    "请稍后重试",
)
_QUOTA_PATTERNS = (
    "insufficient_quota",
    "quota",
    "billing",
    "credit",
    "payment",
    "余额不足",
    "超出限额",
    "额度不足",
    "欠费",
)
_AUTH_PATTERNS = (
    "authentication",
    "unauthorized",
    "invalid api key",
    "invalid_api_key",
    "permission",
    "forbidden",
    "access denied",
    "无权",
    "未授权",
)

# 提供方快爆速 ``limit_burst_rate`` 信号。这是*
# 变化率* 的限制，而不是配额限制:提供方节流管在请求时会过陡地 RPM
# 上坡 e.g. 08:30 早晨高峰在0 - > 满限流秒后会升起)。
# 与错误消息和错误 ``code`` / ``type`` 相匹配。
_BURST_PATTERNS = (
    "limit_burst_rate",
    "rate increased too quickly",
    "burst rate",
    "请求速率增长过快",
    "突发速率",
)

# 例外重试预算的超额。
#
# 一些瞬间错误原则上是可以弥补的，但在默认预算下重试费用却很高。
# StreamChunkTimeoutError 特别是上游提供方已经
# 停滞了 `stream_chunk_timeout` 秒(通常为
# 120-240s) 的火灾。 因此，一个完整的3-尝试环路可以在向
# 用户显示失败之前堆放6-12分钟的死气。我们保存着一个完全的状态。
# 重试(廉价重接，可捕获真瞬态 TCP 个blips)
# 并迅速失败——同样缓冲请求数据的同样原因在
# 上游提供方)时，绝大多数情况下都可能再次失败。
#
# 键是例外类 * names * (不是类), 所以我们不
# 会在 Langchain- openai 等可选依赖性上
# 引入导入时耦合。 值是绝对最大尝试计数， NOT 附加重
# 试 —— 因此值为 2 表示“ 1 第一次尝试 + 1
# 重试 ” CR - 请求“ 保持一次重试 ” 行为 )。
_RETRY_BUDGET_OVERRIDES: dict[str, int] = {
    "EmptyModelResponseError": 2,
    "StreamChunkTimeoutError": 2,
    "ReadTimeout": 2,
}

# 理性重试预算的超常，除了上面的每个例外的超常外适用。最
# 紧的束缚胜出(因此两者都不放松),用户配置
# ``retry_max_attempts`` 仍然封顶了一切。
#
# 冲出率 ``limit_burst_rate`` 429 得到的预算是专为:
# 重入爆破增加了需求，导致请求率坡被扭动，因此我们最多只能进
# 行一次重试(反弹时间更长),然后卸下负荷而不是敲打提供方。
# 钥匙是 ``_classify_error`` 理由。
_REASON_RETRY_BUDGETS: dict[str, int] = {
    "burst_rate": 2,
}

# 下案发信件 ``ValueError`` langchain_core
# 当流式传输反应时会提高( )HTTP 200)完全不产生出出出一代分量。
_EMPTY_STREAM_MARKER = "no generations found in stream"

# 写入一个没有状态的错误文本的 HTTP 状态:
# ``[504]`` - 但不是诸如 ``messages[502]`` 这样的指数，括号内的表型外观拒
# 绝。 ``HTTP 502``, ``(HTTP 502)``, ``HTTP/1.1 502`` 等;
# ``status 503``, ``status: 503``, ``status_code=503``,
# ``"status": 503``。关键词需要，必须与数字相分离 - 按空格或标签排列，然后
# ``HTTP``,以及 ``:`` 或减减 ``=`` 之后 ``status`` - 所以一个空的
# 号码(``130504 tokens``),下行的一通或一通跑入关键词(.``status503``)
# 永远不算数。数字是 ASCII 仅限: ``\d`` 财务报告和已审计财务报表 ``int()``
# 并接受其他脚本的位数。 ``:``/``=``
# 属于单独的运行，它保持了消息长度的线性匹配。
_IN_BAND_STATUS_RE = re.compile(r"(?<![\w\]])\[([0-9]{3})\]|\bhttp(?:/[0-9](?:\.[0-9])?)?[ \t]+([0-9]{3})\b|\bstatus(?:[ _]?code)?(?:[\"']?[ \t]*[:=][ \t]*|[\"']?[ \t]+)([0-9]{3})\b")

# 运行情况 ``_``, ``-`` 和白空格。一个无状态错误的忙碌检查会将每个运行读取为一个空格，所以 ``rate-limit``
# 财务报告和已审计财务报表 ``RATE_LIMIT_...`` 匹配( I) ``rate limit``.
_SEPARATOR_RUN_RE = re.compile(r"[\s_\-]+")

# 显示由于模型在飞行中停顿而被发射上游的流
# -cunk监听的例外类名称，这些名称比通用
# 的"暂时无法"副本更值得使用更具体的用户信
# 息，因为典型的根源是工具调用串行会延后上
# 游流——以及我们能够给用户的最可行的建议。
# 是要“请求更短的 / 分块输出”, 而不是“ 等待和重试 ”。
# 通用接通滴(httpx RemoteProtocolError
# / ReadError )被故意排除:它们经常用正常的
# 有效载荷向瞬态网络泡点射击，其中"分解活性"的指针会误导人。
_STREAM_DROP_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "StreamChunkTimeoutError",
    }
)


# 进程-全球 LLM 调用并发盖子。 ONE 限制器在每架
# ``LLMErrorHandlingMiddleware`` 实例和每个呼叫路径: 线
# 索智能体 (主事件循环), 子智能体 (子剂中孤立的持久性循环
# /executor.py), ``asyncio.run`` 测试和同步图路径。
# 提供方暴发率( 微弱)``limit_burst_rate``限制火灾
# 请求率的 * slope *,所以封顶必须绑定整个飞行中
# 的总和呼叫——每起起落的封顶(即 asyncio.Semaphore
# 在第二个回旋上被击败子智能体扇出后被击败。
#
# 以下设计保留了正确性变化:
#   * 无损失的服务员交接:向服务员发放的许可证是 " 保留
#     ",用于在节奏时向服务员发放(第1段)。
#     ``granted=True``如果服务员在醒来前被取消， 保留
#     许可会被重新交给下一个服务员( 或释放) - 所以在后
#     退/ 预复窗口中取消， 绝不让下一个服务员闲置能力。
#   * 启动后只加盖: 盖被解 ONCE, 位于第一个中间件构造
#     ``_apply_configured_cap``, 并在之后
#     被冻结。 后来 ``__init__``, 呼叫时绝不触碰
#     盖子 — 无论是新发还是更老 ``AppConfig`` 的
#     快照。 这完全消除了伪生成路径: 没有盖突变， 位于运行时。
#     可以在排队服务员中手持多余的许可证(保持 ``in_flight``,
#     在旧的盖子上接通),在更新后构造出一个有条理的
#     配置可以恢复更高的盖子的构造顺序竞赛。普通呼叫员只能获得
#     /释放。改变盖子需要重启网关(见
#     ``LlmCallConfig.max_concurrent_calls`` )。


class _AsyncWaiter:
    """A parked async caller awaiting a transferred permit.

    ``granted`` is flipped to ``True`` (under the limiter lock) at the exact
    moment a permit is reserved for this waiter - by ``release`` handing off a
    returning permit, or by another cancelling waiter handing off its reserved
    permit. The reservation is atomic with the dequeue, so the invariant
    ``granted is True  <=>  not in _async_waiters`` always holds: once granted,
    the permit is already counted in ``_in_flight`` and the waiter need only
    wake and return. A cancelled waiter therefore knows from ``granted``
    whether it owes a handoff (granted) or is merely unregistering (not yet
    granted).
    """

    __slots__ = ("loop", "event", "granted")

    def __init__(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
        self.loop = loop
        self.event = event
        self.granted = False


class _ProcessWideLimiter:
    """In-flight call limiter shared across event loops and sync/async wrappers.

    ``asyncio.Semaphore`` binds to the first event loop that uses it and raises
    if acquired from another, so it cannot cap lead-agent and subagent calls
    together (they run on different loops), nor the sync graph path. This
    limiter is built on ``threading`` primitives (not loop-bound): every call
    path shares one in-flight counter and one cap.

    The cap is **immutable**: it is set once at construction (by
    ``_apply_configured_cap`` on the first middleware ``__init__``) and never
    mutated afterwards. Because the cap never changes at runtime there is no
    downscale race (a lowered cap could otherwise keep admitting queued
    waiters until ``in_flight`` drains) and no config-freshness race (a stale
    snapshot constructed later could otherwise restore a higher cap). Per-
    attempt callers (``acquire_sync``/``acquire_async``/``release``) never
    touch the cap. Permits are released in a ``finally`` and an async waiter
    that is cancelled after its permit was reserved hands the reservation to
    the next waiter, so capacity never leaks and a cancellation never strands
    a later waiter.
    """

    def __init__(self, limit: int) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._in_flight = 0
        self._limit = max(0, limit)
        # FIFO 等待容量的ASync呼叫者。每个服务员都住在其呼叫
        # 者的回路。发布/手接通过 call_soon_threadsafe
        # 的回路会唤醒一个回路，所以唤醒在正确的回路上运行。
        self._async_waiters: deque[_AsyncWaiter] = deque()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def in_flight(self) -> int:
        return self._in_flight

    def acquire_sync(self) -> None:
        """Block the calling thread until a permit is available, then take one."""
        with self._cond:
            while not self._try_acquire_locked():
                self._cond.wait()

    def release(self) -> None:
        """Return one permit, handing it to a waiter if one is queued.

        If an async waiter is queued, the returning permit *transfers* to it
        (ownership moves; ``_in_flight`` is unchanged) and its event is set so
        it wakes already owning a permit. Otherwise the permit returns to the
        free pool (``_in_flight -= 1``) and one sync waiter is notified to grab
        it on its next ``_try_acquire_locked`` re-check.
        """
        with self._cond:
            if self._async_waiters:
                waiter = self._async_waiters.popleft()
                waiter.granted = True
                if not self._wake_locked(waiter):
                    # 关闭所有者环路:转让的许可证被搁浅;
                    # 交给下一个服务员，或者放走它。
                    self._handoff_granted_permit_locked()
                return
            if self._in_flight > 0:
                self._in_flight -= 1
            self._cond.notify()

    async def acquire_async(self) -> None:
        """Acquire a permit without blocking the event loop.

        Free capacity -> take one immediately. Otherwise park on an
        ``asyncio.Event``; ``release`` / a cap-raise transfers a permit to us
        (``granted=True``) and sets the event. On cancellation, if a permit was
        already reserved for us, hand it to the next waiter (or free it) so the
        reservation is never lost; if we were still queued (not yet granted),
        just unregister - no permit was reserved for us, so there is nothing to
        release.
        """
        loop = asyncio.get_running_loop()
        while True:
            waiter = _AsyncWaiter(loop=loop, event=asyncio.Event())
            with self._cond:
                if self._try_acquire_locked():
                    return
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug(
                        "LLM call parking on process-wide limiter (in_flight=%d, limit=%d, queued=%d)",
                        self._in_flight,
                        self._limit,
                        len(self._async_waiters) + 1,
                    )
                self._async_waiters.append(waiter)
            try:
                await waiter.event.wait()
            except asyncio.CancelledError:
                with self._cond:
                    if waiter.granted:
                        # 已经给我们保留了许可，但是我们还没
                        # 醒就取消，把预定的交给下一个服务
                        # 员(或释放),这样它就不会被困住。
                        self._handoff_granted_permit_locked()
                    else:
                        # 仍入队出场，永不批准(只被设定为去队
                        # 列后出场，被锁下出场):只是未注册。
                        self._async_waiters.remove(waiter)
                raise
            return  # 已经获得许可(已使用_in_flight)

    def _try_acquire_locked(self) -> bool:
        if self._in_flight < self._limit:
            self._in_flight += 1
            return True
        return False

    def _handoff_granted_permit_locked(self) -> None:
        """Transfer an already-reserved permit to the next queued waiter, or free it.

        Used when a waiter that had a permit reserved cancels before waking, or
        when a reservation target's loop is dead. The permit is already counted
        in ``_in_flight``; transferring keeps it counted (ownership moves to the
        next waiter), freeing returns it to the pool. Either way ``_in_flight``
        stays correct and the reservation is never lost.
        """
        while self._async_waiters:
            waiter = self._async_waiters.popleft()
            waiter.granted = True
            if self._wake_locked(waiter):
                return  # 所有权已转移。 _in_flight 不变的
            # 死循环。 尝试下一位服务员 No async
        # 服务员把它带走: 释放许可并唤醒同步服务员。
        if self._in_flight > 0:
            self._in_flight -= 1
        self._cond.notify()

    def _wake_locked(self, waiter: _AsyncWaiter) -> bool:
        """Schedule ``event.set`` on the waiter's loop. False if the loop is dead."""
        try:
            waiter.loop.call_soon_threadsafe(waiter.event.set)
            return True
        except RuntimeError:
            return False  # 关闭所有者循环: 醒目无法降落


_LIMITER_LOCK = threading.Lock()
_PROCESS_LIMITER: _ProcessWideLimiter | None = None

# 是否解决了全过程的上限。 上限是仅启动 :
# 第一次 ``LLMErrorHandlingMiddleware``
# ``__init__`` 解决了它(为正顶而设置了限制器，或为已失效的
# 顶盖而留下了限制器 ``None`` ),随后的每次 ``__init__``
# 都是不开放的——不管其 ``AppConfig`` 快照是新
# 快活还是比第一次长活。这是顶盖的单一所有人。空心呼叫者只能获得/释放。
_CAP_RESOLVED: bool = False


def _get_process_limiter() -> _ProcessWideLimiter | None:
    """Return the process-wide LLM-call limiter, or ``None`` when the cap is
    disabled (or before the first middleware construction resolves it).

    Per-attempt callers use this to acquire/release only - it never changes the
    cap. ``limiter is None`` is the sole gate for "cap disabled": a per-call
    short-circuit on the instance's configured value would let a later
    (reloaded) instance with ``max_concurrent_calls=0`` silently drop the cap
    mid-process, which is exactly the hot-reload churn the startup-only design
    removes.
    """
    return _PROCESS_LIMITER


def _apply_configured_cap(limit: int) -> None:
    """Resolve the process-wide cap from the first middleware ``__init__``.

    Startup-only: the very first call wins and freezes the cap. A positive
    ``limit`` creates the limiter at that cap; ``limit <= 0`` resolves the cap
    as disabled (limiter stays ``None``, callers short-circuit on
    ``limiter is None``). Every later call - whether it carries a newer or an
    older ``AppConfig`` snapshot, and whether it would raise or lower the cap -
    is ignored, so the cap can never be mutated at runtime. Changing it requires
    a gateway restart.
    """
    global _PROCESS_LIMITER, _CAP_RESOLVED
    if _CAP_RESOLVED:
        return  # 首建时已冻结了上限。 此实例为无
    with _LIMITER_LOCK:
        if _CAP_RESOLVED:
            return
        _CAP_RESOLVED = True
        if limit > 0:
            _PROCESS_LIMITER = _ProcessWideLimiter(limit)


class LLMErrorHandlingMiddleware(AgentMiddleware[AgentState]):
    """Retry transient LLM errors and surface graceful assistant messages."""

    retry_max_attempts: int = 3
    retry_base_delay_ms: int = 1000
    retry_cap_delay_ms: int = 8000
    # 更长时间的后退基只用于爆速 limit_burst_rate
    # )429s,因此单起爆的重试地在限流出窗后被倒下。
    burst_retry_base_delay_ms: int = 5000
    # 飞行中同时加盖全过程上限 LLM 调用。 0 禁用上限( 默
    # 认), 因此现有部署不会看到行为变化。 设置为正整数到约束集
    # 合并发和光滑的， 提供方暴发率( E)limit_burst_rate
    # 钉子，看 _get_process_limiter.
    max_concurrent_llm_calls: int = 0

    def __init__(self, *, app_config: AppConfig, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        self.circuit_failure_threshold = app_config.circuit_breaker.failure_threshold
        self.circuit_recovery_timeout_sec = app_config.circuit_breaker.recovery_timeout_sec

        # 重试 / backoff / 并发 knobs 全部通过
        # config.yaml ``llm_call`` 的区段配置。
        # 它们覆盖上面的类默认， 这样操作员可以不修改代码而调取它们。
        llm_call = app_config.llm_call
        self.retry_max_attempts = llm_call.retry_max_attempts
        self.retry_base_delay_ms = llm_call.retry_base_delay_ms
        self.retry_cap_delay_ms = llm_call.retry_cap_delay_ms
        self.burst_retry_base_delay_ms = llm_call.burst_retry_base_delay_ms
        self.max_concurrent_llm_calls = llm_call.max_concurrent_calls

        # 解决全过程的上限(仅启动:进程的第一个 ``__init__``
        # 胜出并被冻结。后起的例子-更新或更老的配置
        # -是无操作的). per-applected callers
        # 只获得/释放，因此上限在运行时时永远不能被突变，并
        # 且没有下限或配置-新鲜的比赛来让服务员在活封上方进入。
        _apply_configured_cap(self.max_concurrent_llm_calls)

        # 断路器状态
        self._circuit_lock = threading.Lock()
        self._circuit_failure_count = 0
        # 恢复时间使用单调时钟，而非墙上时间: ``_circuit_open_until``
        # 是*期限*最后期限(现在+ recovery_timeout_sec
        # ),以及墙上时钟后退 NTP 纠正， VM 恢
        # 复，手动改变),而电路开通时会让快故障窗口在所配置的超时时时开出——
        # 每拨 LLM 来一次电话直到钟被赶上——同时一个时间会一直持续到9:
        # 跳出会提前结束它。 ``time.monotonic``
        # 绝不向后移动， 并匹配其余的跳出/ 死线
        # 常规。 引用为实例控取， 因此测试可以注入定时钟。
        # ``0.0`` 低于任何单调读取，因此
        # 初始的闭合状态从不读取为待发开出窗口。
        self._circuit_clock = time.monotonic
        self._circuit_open_until = 0.0
        self._circuit_state = "closed"
        self._circuit_generation = 0
        self._circuit_probe_in_flight = False
        self._circuit_probe_token: object | None = None

    def release_policy_parameters(self) -> dict[str, object]:
        return {
            "empty_response_retry_limit": 1,
            "empty_response_retry_scope": "run",
        }

    def _max_attempts_for(self, exc: BaseException, reason: str = "transient") -> int:
        """Return the effective max attempt count for this exception.

        The user-configured ``retry_max_attempts`` is the ceiling; per-exception
        (``_RETRY_BUDGET_OVERRIDES``, keyed by class name) and per-reason
        (``_REASON_RETRY_BUDGETS``, keyed by ``_classify_error`` reason)
        overrides can only *tighten* it. The tightest bound wins, so a burst-rate
        429 never gets more attempts than its dedicated budget even if the
        operator raised the global cap.
        """
        candidates = [self.retry_max_attempts]
        class_override = _RETRY_BUDGET_OVERRIDES.get(type(exc).__name__)
        if class_override is not None:
            candidates.append(class_override)
        reason_override = _REASON_RETRY_BUDGETS.get(reason)
        if reason_override is not None:
            candidates.append(reason_override)
        return min(candidates)

    def _check_circuit(self, *, probe_token: object | None = None) -> bool:
        """Returns True if circuit is OPEN (fast fail), False otherwise."""
        with self._circuit_lock:
            now = self._circuit_clock()

            if self._circuit_state == "open":
                if now < self._circuit_open_until:
                    return True
                self._circuit_generation += 1
                self._circuit_state = "half_open"
                self._circuit_probe_in_flight = False
                self._circuit_probe_token = None

            if self._circuit_state == "half_open":
                if self._circuit_probe_in_flight:
                    return True
                self._circuit_probe_in_flight = True
                self._circuit_probe_token = probe_token
                if isinstance(probe_token, _CircuitAdmission):
                    probe_token.generation = self._circuit_generation
                return False

            if isinstance(probe_token, _CircuitAdmission):
                probe_token.generation = self._circuit_generation
            return False

    def _owns_current_circuit_generation(self, admission: _CircuitAdmission | None) -> bool:
        if admission is None:
            return True
        if admission.generation != self._circuit_generation:
            return False
        if self._circuit_state == "half_open":
            return self._circuit_probe_token is admission
        return self._circuit_state == "closed"

    def _record_success(self, *, admission: _CircuitAdmission | None = None) -> None:
        with self._circuit_lock:
            if not self._owns_current_circuit_generation(admission):
                return
            if self._circuit_state != "closed" or self._circuit_failure_count > 0:
                logger.info("Circuit breaker reset (Closed). LLM service recovered.")
            if self._circuit_state == "half_open":
                self._circuit_generation += 1
            self._circuit_failure_count = 0
            self._circuit_open_until = 0.0
            self._circuit_state = "closed"
            self._circuit_probe_in_flight = False
            self._circuit_probe_token = None

    def _record_failure(self, *, admission: _CircuitAdmission | None = None) -> None:
        with self._circuit_lock:
            if not self._owns_current_circuit_generation(admission):
                return
            if self._circuit_state == "half_open":
                self._circuit_open_until = self._circuit_clock() + self.circuit_recovery_timeout_sec
                self._circuit_generation += 1
                self._circuit_state = "open"
                self._circuit_probe_in_flight = False
                self._circuit_probe_token = None
                logger.error(
                    "Circuit breaker probe failed (Open). Will probe again after %ds.",
                    self.circuit_recovery_timeout_sec,
                )
                return

            self._circuit_failure_count += 1
            if self._circuit_failure_count >= self.circuit_failure_threshold:
                self._circuit_open_until = self._circuit_clock() + self.circuit_recovery_timeout_sec
                if self._circuit_state != "open":
                    self._circuit_generation += 1
                    self._circuit_state = "open"
                    self._circuit_probe_in_flight = False
                    self._circuit_probe_token = None
                    logger.error(
                        "Circuit breaker tripped (Open). Threshold reached (%d). Will probe after %ds.",
                        self.circuit_failure_threshold,
                        self.circuit_recovery_timeout_sec,
                    )

    def _release_half_open_probe(self, *, admission: _CircuitAdmission | None = None) -> None:
        """Release the in-flight half-open probe without recording a failure.

        Used when something other than a classified success/failure consumes the probe (a
        GraphBubbleUp control-flow signal, or a non-retriable error), so the circuit can admit
        the next probe instead of fast-failing forever. The admission identity prevents an
        older call from releasing a different call's probe.
        """
        with self._circuit_lock:
            if not self._owns_current_circuit_generation(admission):
                return
            if self._circuit_state == "half_open":
                self._circuit_generation += 1
                self._circuit_probe_in_flight = False
                self._circuit_probe_token = None

    def _classify_error(self, exc: BaseException) -> tuple[bool, str]:
        if isinstance(exc, AdmissionError):
            return False, "admission"
        detail = _extract_error_detail(exc)
        lowered = detail.lower()
        error_code = _extract_error_code(exc)
        status_code = _extract_status_code(exc)
        # 已经回答过 ``200`` 的A提供方报告后来在溪流内部出现故障;
        # Openai SDK 将其提升为赤裸裸 ``APIError``,没有
        # 状态代码，也没有回应。 只有这种无状态的错误才会从自己的字段和文本
        # ``_extract_in_band_status`` 中获取状态。
        # 与中流 ``ReadError`` 一样,
        # 已流出的失败尝试不收回。
        status_less = status_code is None

        if isinstance(exc, EmptyModelResponseError):
            return True, "empty_response"
        if _matches_any(lowered, _QUOTA_PATTERNS) or _matches_any(str(error_code).lower(), _QUOTA_PATTERNS):
            return False, "quota"
        if _matches_any(lowered, _AUTH_PATTERNS):
            return False, "auth"
        # 血压率(limit_burst_rate)429是可收回
        # 的，但需要自己的政策:严格重审预算和较长的后退基地(见
        # _REASON_RETRY_BUDGETS /
        # _build_retry_delay_ms)),在通用429->
        # 活性映射之前被检测出，所以它不会被混入普通活性瞬间误差。
        if _matches_any(lowered, _BURST_PATTERNS) or _matches_any(str(error_code).lower(), _BURST_PATTERNS):
            return True, "burst_rate"

        exc_name = exc.__class__.__name__
        if exc_name in {
            "APITimeoutError",
            "APIConnectionError",
            "InternalServerError",
            "ReadTimeout",
            "ConnectTimeout",
            "WriteTimeout",
            "PoolTimeout",
            "TimeoutException",
            "ReadError",  # httpx.ReadError: 中游连接下降
            "RemoteProtocolError",  # httpx: 服务器意外关闭连接
            "StreamChunkTimeoutError",  # 朗链-开非:块差距已超过 stream_chunk_timeout
        }:
            return True, "transient"
        # 上游有时会以空 ``generations`` 列表(被
        # 观察与沃尔斯"编码"相对抗)返回 ``200 OK``.
        # ark.cn-beijing.volces.com). ``langchain_core.language_models.
        # chat_models.ainvoke `` then crashes with ``
        # IndexError:列表索引出行范围
        # `` at `` llm_result. geners [0][0]
        # .message's. 这其实不是一个客户端错误——是一个瞬间上行负荷的
        # 故障——所以我们通过与其他瞬间相同的重试/后行路径来进行路径的引导。
        # 提供方失败了而不是整个运行失败。
        if isinstance(exc, IndexError):
            return True, "transient"
        # 上方空- ``generations`` 相接的流线:
        # ``langchain_core.language_models.chat_models.generate_from_stream``
        # 当提供方回答 ``200 OK`` 时， 提高
        # ``ValueError("No generations found in stream.")``, 但溪流完全没有块。
        # 相同的上游负载故障， 相同的重试/后退路径。
        if isinstance(exc, ValueError) and _EMPTY_STREAM_MARKER in lowered:
            return True, "transient"
        if status_less:
            status_code = _extract_in_band_status(exc)
            if status_code is not None and 500 <= status_code <= 599:
                return True, "transient"
        if status_code in _RETRIABLE_STATUS_CODES:
            return True, "transient"
        if _matches_any(lowered, _BUSY_PATTERNS):
            return True, "busy"
        if status_code is None and (_matches_any(_normalize_separators(detail), _BUSY_PATTERNS) or _matches_any(_normalize_separators(str(error_code)), _BUSY_PATTERNS)):
            return True, "busy"

        return False, "generic"

    def _bounded_model_call_sync(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        """Run one sync model attempt under the process-global concurrency cap.

        The limiter wraps a *single* attempt only (not the retry loop), so
        backoff sleeps release the slot for other callers. ``limiter is None``
        (cap disabled at startup) is a direct passthrough; a non-``None``
        limiter is always consulted - the cap is frozen at the first
        ``__init__``, so a later instance whose ``max_concurrent_llm_calls`` is
        0 cannot silently drop it. Permits release on any exit (return or
        raise) via ``finally`` so a raised handler never leaks a slot.
        """
        limiter = _get_process_limiter()
        if limiter is None:
            return handler(request)
        limiter.acquire_sync()
        try:
            return handler(request)
        finally:
            limiter.release()

    async def _bounded_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Run one async model attempt under the process-global concurrency cap.

        The limiter wraps a *single* attempt only (not the retry loop), so
        backoff sleeps release the slot for other callers - we bound in-flight
        requests, not waiting ones. ``limiter is None`` (cap disabled at
        startup) is a direct passthrough; a non-``None`` limiter is always
        consulted (cap frozen at first ``__init__``). Permits release on any
        exit (return, raise, or cancellation) via ``finally``;
        ``acquire_async`` separately cleans up if cancelled while waiting, so
        capacity never leaks.
        """
        limiter = _get_process_limiter()
        if limiter is None:
            return await handler(request)
        await limiter.acquire_async()
        try:
            return await handler(request)
        finally:
            limiter.release()

    def _build_retry_delay_ms(self, prev_delay_ms: int | None, exc: BaseException, reason: str = "transient") -> int:
        """Compute the next retry delay (ms) using decorrelated jitter.

        A finite ``Retry-After`` up to 24 hours is honored as-is (no
        jitter) - the server told us exactly when to come back, and for a
        burst-rate 429 this is strongly preferred over any computed delay.
        Otherwise AWS-style "decorrelated jitter" is applied:
        ``delay = random(base, min(cap, max(base, seed * 3)))`` where ``seed``
        is the previous delay, or the reason-specific base on the first retry
        (``prev_delay_ms is None``). The window is clamped to the cap *before*
        drawing (not after) so the distribution stays uniform up to the cap
        rather than piling up at it. ``reason="burst_rate"`` swaps in
        ``burst_retry_base_delay_ms`` (longer than the normal base) so the
        single burst retry lands after the throttle window subsides.

        Seeding the first retry from the *reason-specific* base (not always the
        normal base) is what keeps the first-and-only burst retry
        non-degenerate: with the normal base (1000ms) the burst window would
        collapse to ``randint(5000, max(5000, 1000*3)) = randint(5000, 5000)``
        and every concurrent burst failure would realign on the same 5s tick.
        Seeding from 5000ms gives ``randint(5000, min(8000, 15000)) =
        randint(5000, 8000)`` with defaults, so a fleet that failed together
        spreads out across the whole window.

        Deterministic exponential backoff (``base * 2^(attempt-1)``) makes
        every concurrent retryer realign on the same backoff ticks; when a
        whole fleet fails at once (e.g. a provider burst-rate limit at the
        morning peak) that synchronized retry storm re-triggers the very limit
        we are backing off from. Decorrelated jitter spreads those retries
        across a random window so they don't re-peak in lockstep.
        """
        retry_after = _extract_retry_after_ms(exc)
        if retry_after is not None:
            return retry_after
        base = self.burst_retry_base_delay_ms if reason == "burst_rate" else self.retry_base_delay_ms
        cap = self.retry_cap_delay_ms
        seed = base if prev_delay_ms is None else prev_delay_ms
        # 将窗口粘贴到盖 * 之前， 画出, 使焦点统一横穿 [基，
        # 分( 盖， 种子 *3)] 而不是集中在盖上: 默认为种子
        # *3( = 1500) + 盖 ( = 8000), 画出
        # randint( 基， 种子 *3), 然后将 min(
        # 延迟， 盖) 放置 ~70% 重新组装一个紧张的舰队以示扩散
        high = min(cap, max(base, seed * 3))
        if high < base:
            return cap  # 基准超过上限( 错位): 上限获胜
        return random.randint(base, high)

    def _build_retry_message(
        self,
        attempt: int,
        wait_ms: int,
        reason: str,
        *,
        max_attempts: int,
    ) -> str:
        seconds = max(1, round(wait_ms / 1000))
        reason_text = {
            "busy": "provider is busy",
            "burst_rate": "provider is throttling request burst rate",
            "empty_response": "provider returned an empty response",
        }.get(reason, "provider request failed temporarily")
        # ``max_attempts`` 是这个电话的*有效*预算(来自
        # ``_max_attempts_for`` ),而不是配置的上限:一
        # 个突起率的呼叫被封顶到两次尝试，所以它的信息必须读作 ``1/2``
        # 而不是 ``1/3``,即使 ``retry_max_attempts``
        # 是默认的3——否则 UI 承诺进行永远不会发生的重试。
        return f"LLM request retry {attempt}/{max_attempts}: {reason_text}. Retrying in {seconds}s."

    def _build_circuit_breaker_message(self) -> str:
        return "The configured LLM provider is currently unavailable due to continuous failures. Circuit breaker is engaged to protect the system. Please wait a moment before trying again."

    def _build_error_fallback_message(
        self,
        content: str,
        *,
        error_type: str,
        reason: str,
        detail: str,
        response_message: AIMessage | None = None,
    ) -> AIMessage:
        additional_kwargs = dict(response_message.additional_kwargs or {}) if response_message is not None else {}
        additional_kwargs.update(
            {
                "deerflow_error_fallback": True,
                "error_type": error_type,
                "error_reason": reason,
                "error_detail": detail,
            }
        )
        if response_message is not None:
            return response_message.model_copy(
                update={
                    "content": append_visible_text(response_message, content),
                    "additional_kwargs": additional_kwargs,
                }
            )
        return AIMessage(content=content, additional_kwargs=additional_kwargs)

    def _build_user_message(self, exc: BaseException, reason: str) -> str:
        detail = _extract_error_detail(exc)
        if reason == "quota":
            return "The configured LLM provider rejected the request because the account is out of quota, billing is unavailable, or usage is restricted. Please fix the provider account and try again."
        if reason == "auth":
            return "The configured LLM provider rejected the request because authentication or access is invalid. Please check the provider credentials and try again."
        if reason == "burst_rate":
            return "The configured LLM provider is temporarily throttling requests because the request rate increased too quickly (burst-rate limit). Please wait a moment and try again."
        if reason == "empty_response":
            return "The configured LLM provider returned an empty response after one automatic retry. Please continue the conversation or use a different model."
        if reason in {"busy", "transient"}:
            # 流中断、分块间隔超时、对端断开或底层读取失
            # 败，通常与单次工具调用的数据过大有关。模型
            # 序列化 JSON 参数耗时过长，导致提供方缓
            # 冲，分块间隔超过 stream_chunk_timeout。
            # 单独呈现该原因便于定位。
            # cause 允许用户拆分或缩短其下
            # 一个请求，而不是无助地重试同一提示。
            if type(exc).__name__ in _STREAM_DROP_EXCEPTIONS:
                return (
                    "The model's streaming response was interrupted before it could "
                    "finish. This usually happens when a single response or tool call "
                    "is very large — please ask the assistant to split the work into "
                    "smaller steps, or shorten the requested output, and try again."
                )
            return "The configured LLM provider is temporarily unavailable after multiple retries. Please wait a moment and continue the conversation."
        return f"LLM request failed: {detail}"

    def _build_user_fallback_message(self, exc: BaseException, reason: str) -> AIMessage:
        return self._build_error_fallback_message(
            self._build_user_message(exc, reason),
            error_type=type(exc).__name__,
            reason=reason,
            detail=_extract_error_detail(exc),
            response_message=exc.response_message if isinstance(exc, EmptyModelResponseError) else None,
        )

    def _build_retry_event(
        self,
        attempt: int,
        wait_ms: int,
        reason: str,
        *,
        max_attempts: int,
    ) -> dict[str, Any]:
        return {
            "type": "llm_retry",
            "attempt": attempt,
            # 有效的预算用于这个呼叫(burst-rate ==
            # 2),而不是配置的上限——前端使这个和下面的
            # ``message``,所以两者都必须描述运行的回路。
            "max_attempts": max_attempts,
            "wait_ms": wait_ms,
            "reason": reason,
            "message": self._build_retry_message(attempt, wait_ms, reason, max_attempts=max_attempts),
        }

    def _emit_retry_event(
        self,
        attempt: int,
        wait_ms: int,
        reason: str,
        *,
        max_attempts: int,
    ) -> None:
        try:
            from langgraph.config import get_stream_writer

            writer = get_stream_writer()
            emit_custom_event(
                self._build_retry_event(attempt, wait_ms, reason, max_attempts=max_attempts),
                writer=writer,
            )
        except GraphBubbleUp:
            raise
        except Exception:
            logger.debug("Failed to emit llm_retry event", exc_info=True)

    async def _aemit_retry_event(
        self,
        attempt: int,
        wait_ms: int,
        reason: str,
        *,
        max_attempts: int,
    ) -> None:
        try:
            from langgraph.config import get_stream_writer

            writer = get_stream_writer()
            await aemit_custom_event(
                self._build_retry_event(attempt, wait_ms, reason, max_attempts=max_attempts),
                writer=writer,
            )
        except GraphBubbleUp:
            raise
        except Exception:
            logger.debug("Failed to emit async llm_retry event", exc_info=True)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        admission = _CircuitAdmission()
        if self._check_circuit(probe_token=admission):
            return self._build_error_fallback_message(
                self._build_circuit_breaker_message(),
                error_type="CircuitBreakerOpen",
                reason="circuit_open",
                detail="LLM circuit breaker is open",
            )

        attempt = 1
        prev_delay_ms: int | None = None
        while True:
            try:
                response = self._bounded_model_call_sync(request, handler)
                _raise_for_empty_response(response)
                self._record_success(admission=admission)
                return response
            except GraphBubbleUp:
                # 保存 LangGraph 控制-流信号(中断/暂停/再接).
                self._release_half_open_probe(admission=admission)
                raise
            except Exception as exc:
                retriable, reason = self._classify_error(exc)
                max_attempts = self._max_attempts_for(exc, reason)
                should_retry = retriable and attempt < max_attempts
                if should_retry and reason == "empty_response":
                    should_retry = _consume_empty_response_retry(request)
                if should_retry:
                    wait_ms = self._build_retry_delay_ms(prev_delay_ms, exc, reason)
                    prev_delay_ms = wait_ms
                    logger.warning(
                        "Transient LLM error on attempt %d/%d; retrying in %dms: %s",
                        attempt,
                        max_attempts,
                        wait_ms,
                        _extract_error_detail(exc),
                    )
                    try:
                        self._emit_retry_event(attempt, wait_ms, reason, max_attempts=max_attempts)
                    except GraphBubbleUp:
                        self._release_half_open_probe(admission=admission)
                        raise
                    time.sleep(wait_ms / 1000)
                    attempt += 1
                    continue
                logger.warning(
                    "LLM call failed after %d attempt(s): %s",
                    attempt,
                    _extract_error_detail(exc),
                    exc_info=exc,
                )
                if retriable and reason not in _NON_CIRCUIT_FAILURE_REASONS:
                    self._record_failure(admission=admission)
                else:
                    # 这些结果并未表明，基本上无法获得提供方这一数额。
                    self._release_half_open_probe(admission=admission)
                return self._build_user_fallback_message(exc, reason)

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        admission = _CircuitAdmission()
        if self._check_circuit(probe_token=admission):
            return self._build_error_fallback_message(
                self._build_circuit_breaker_message(),
                error_type="CircuitBreakerOpen",
                reason="circuit_open",
                detail="LLM circuit breaker is open",
            )

        attempt = 1
        prev_delay_ms: int | None = None
        try:
            while True:
                try:
                    response = await self._bounded_model_call(request, handler)
                    _raise_for_empty_response(response)
                    self._record_success(admission=admission)
                    return response
                except GraphBubbleUp:
                    # 保存 LangGraph 控制-流信号(中断/暂停/再接).
                    self._release_half_open_probe(admission=admission)
                    raise
                except Exception as exc:
                    retriable, reason = self._classify_error(exc)
                    max_attempts = self._max_attempts_for(exc, reason)
                    should_retry = retriable and attempt < max_attempts
                    if should_retry and reason == "empty_response":
                        should_retry = _consume_empty_response_retry(request)
                    if should_retry:
                        wait_ms = self._build_retry_delay_ms(prev_delay_ms, exc, reason)
                        prev_delay_ms = wait_ms
                        logger.warning(
                            "Transient LLM error on attempt %d/%d; retrying in %dms: %s",
                            attempt,
                            max_attempts,
                            wait_ms,
                            _extract_error_detail(exc),
                        )
                        try:
                            await self._aemit_retry_event(attempt, wait_ms, reason, max_attempts=max_attempts)
                        except GraphBubbleUp:
                            self._release_half_open_probe(admission=admission)
                            raise
                        await asyncio.sleep(wait_ms / 1000)
                        attempt += 1
                        continue
                    logger.warning(
                        "LLM call failed after %d attempt(s): %s",
                        attempt,
                        _extract_error_detail(exc),
                        exc_info=exc,
                    )
                    if retriable and reason not in _NON_CIRCUIT_FAILURE_REASONS:
                        self._record_failure(admission=admission)
                    else:
                        # 这些结果并未表明，基本上无法获得提供方这一数额。
                        self._release_half_open_probe(admission=admission)
                    return self._build_user_fallback_message(exc, reason)
        except asyncio.CancelledError:
            # 取消可以在录取期间到达， 即提供方呼叫、
            # 重试事件交付或退后。 这不是提供方失败。
            self._release_half_open_probe(admission=admission)
            raise


def _matches_any(detail: str, patterns: tuple[str, ...]) -> bool:
    return any(pattern in detail for pattern in patterns)


def _extract_error_code(exc: BaseException) -> Any:
    for attr in ("code", "error_code"):
        value = getattr(exc, attr, None)
        if value not in (None, ""):
            return value

    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            for key in ("code", "type"):
                value = error.get(key)
                if value not in (None, ""):
                    return value
    return None


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _extract_in_band_status(exc: BaseException) -> int | None:
    """Return the HTTP status that a status-less error carries in its contents.

    Three sources, in order; the first that yields a status decides:
    a numeric ``code`` on the error, or a numeric ``code``/``status``/
    ``status_code`` in its body or the body's ``error`` object; an explicit
    status in the message (``_IN_BAND_STATUS_RE``, leftmost match in 400-599);
    and ``type == "server_error"``, which OpenAI-compatible APIs use for 5xx
    failures (500).
    """
    body = getattr(exc, "body", None)
    body = body if isinstance(body, dict) else {}
    error = body.get("error")
    error = error if isinstance(error, dict) else {}
    for value in (
        getattr(exc, "code", None),
        body.get("code"),
        error.get("code"),
        body.get("status"),
        body.get("status_code"),
        error.get("status"),
        error.get("status_code"),
    ):
        status = _as_http_status(value)
        if status is not None:
            return status
    for match in _IN_BAND_STATUS_RE.finditer(_extract_error_detail(exc).lower()):
        status = int(next(group for group in match.groups() if group))
        if 400 <= status <= 599:
            return status
    for value in (getattr(exc, "type", None), body.get("type"), error.get("type")):
        if isinstance(value, str) and value.strip().lower() == "server_error":
            return 500
    return None


def _as_http_status(value: Any) -> int | None:
    """Return ``value`` as an HTTP status if it is an int or a three-digit string in 400-599."""
    if isinstance(value, str):
        text = value.strip()
        value = int(text) if len(text) == 3 and text.isascii() and text.isdigit() else None
    if isinstance(value, int) and not isinstance(value, bool) and 400 <= value <= 599:
        return value
    return None


def _normalize_separators(text: str) -> str:
    """Lower-case ``text`` and replace each run of ``_``, ``-`` and whitespace with one space."""
    return _SEPARATOR_RUN_RE.sub(" ", text.lower())


def _extract_retry_after_ms(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None

    raw = None
    header_name = ""
    for key in ("retry-after-ms", "Retry-After-Ms", "retry-after", "Retry-After"):
        header_name = key
        if hasattr(headers, "get"):
            raw = headers.get(key)
        if raw:
            break
    if not raw:
        return None

    try:
        multiplier = 1 if "ms" in header_name.lower() else 1000
        return bounded_retry_after_ms(float(raw) * multiplier)
    except (TypeError, ValueError, OverflowError):
        return parse_retry_after_date_ms(str(raw), now=time.time())


def _extract_error_detail(exc: BaseException) -> str:
    detail = str(exc).strip()
    if detail:
        return detail
    message = getattr(exc, "message", None)
    if isinstance(message, str) and message.strip():
        return message.strip()
    return exc.__class__.__name__
