"""Fail-open notification helpers for extension runtime hooks."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import Any

from deerflow_extension_api import (
    EXTENSION_TASK_STORE_KEY,
    CompactionEvent,
    ExtensionData,
    SystemModelRequest,
    SystemModelResult,
    SystemOperationKind,
    TaskInfo,
    TaskOutcome,
)

from deerflow.extensions.registry import LoadedExtensions
from deerflow.utils.file_io import await_drained

logger = logging.getLogger(__name__)


def lead_task_id(run_id: str) -> str:
    """Return the stable task id for a lead run, including continuations."""
    return run_id


def lead_task_outcome(*, aborted: bool, succeeded: bool) -> TaskOutcome:
    """Classify a lead run conservatively from its terminal state."""
    if aborted:
        return TaskOutcome.ABORTED
    if succeeded:
        return TaskOutcome.COMPLETED
    return TaskOutcome.FAILED


def subagent_task_outcome(*, cancelled: bool, succeeded: bool) -> TaskOutcome:
    """Classify a subagent execution conservatively from its terminal state."""
    if cancelled:
        return TaskOutcome.ABORTED
    if succeeded:
        return TaskOutcome.COMPLETED
    return TaskOutcome.FAILED


def _host_is_cancelling() -> bool:
    """Whether the host task itself is being cancelled.

    Fail-open has to be decided by the *origin* of a failure, not by its base
    class. ``CancelledError`` reaches a contributor's ``except`` for two very
    different reasons: the host task was cancelled (must propagate), or the
    contributor raised it on its own — an extension implementing an internal
    timeout with cancellation, for instance (must stay contained). Only the
    first increments the task's cancellation counter, so it is what tells the
    two apart.
    """
    try:
        task = asyncio.current_task()
    except RuntimeError:
        # 同步钩站点智能体装配可以运行，完全没有
        # 回路,"无回路"表示没有被取消主机任务。
        return False
    return task is not None and task.cancelling() > 0


def notify_agent_assembled(descriptor: object, extensions: object | None = None) -> None:
    """Fan a completed assembly out to observers, in registration order.

    Synchronous: agent construction is synchronous and there is no loop to
    dispatch onto. Failures are contained per observer — a broken observer must
    not prevent an agent from being built.
    """
    resolved = extensions
    if resolved is None:
        from deerflow.extensions import get_agent_build_extensions

        resolved = get_agent_build_extensions()
    observers = getattr(resolved, "agent_assembly_observers", ())
    if not observers:
        return
    app_store = getattr(resolved, "app_store", None)
    for source, observer in observers:
        try:
            observer.on_agent_assembled(app_store, descriptor)
        except asyncio.CancelledError:
            if _host_is_cancelling():
                raise
            # 与等待的钩子一样的规则:一个观察
            # 员独自抚养它，决不能跳过它的后继者，
            # 决不能把图建变成被推迟的中断。
            logger.exception(
                "Extension %s: on_agent_assembled raised CancelledError for %s",
                source,
                type(descriptor).__name__,
            )
        except Exception:
            logger.exception(
                "Extension %s: on_agent_assembled failed for %s",
                source,
                type(descriptor).__name__,
            )


async def _notify_each(
    contributors: tuple[tuple[str, Any], ...],
    hook: str,
    invoke: Callable[[Any], Any],
    task_id: str,
    timeout: float | None,
) -> None:
    """Invoke contributors in order, fail-open, within one shared budget."""
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    # ``budget_spent`` 一旦共享预算用完，跳转决定就永远不取决于第二个时钟的
    # 读取。循环运行一个预定的超时，最多为 ``clock_resolution`` * 早
    # * ``BaseEventLoop._run_once``, 将每个手柄的 ``_when``
    # 相较于 ``now + clock_resolution``, 因此在一个粗
    # 时钟上 — Windows' ~15.6 ms 与预算相比， 其长度为20 ms 等。
    # ``loop.time()`` 还能坐得更严格一点
    # ``deadline`` 预算事实上已经到期。这既
    # 包括日志分类，也包括以后的缴款人跳过(#6453).
    budget_spent = False
    for source, contributor in contributors:
        timeout_scope: asyncio.Timeout | None = None
        try:
            call = invoke(contributor)
            if deadline is None:
                await call
                continue

            remaining = 0.0 if budget_spent else deadline - loop.time()
            if remaining <= 0:
                budget_spent = True
                close = getattr(call, "close", None)
                if callable(close):
                    close()
                logger.warning(
                    "Extension %s: %s skipped for task %s; the %.1fs notification budget was spent",
                    source,
                    hook,
                    task_id,
                    timeout,
                )
                continue
            # ``asyncio.timeout`` 记录了*it *是
            # 否过期，所以下面的操作者从不重读时钟，从捐款者自己筹集的
            # ``TimeoutError`` 一个用完的预算中分辨出来。
            timeout_scope = asyncio.timeout(remaining)
            async with timeout_scope:
                await call
        except TimeoutError:
            if timeout_scope is not None and timeout_scope.expired():
                budget_spent = True
                # 预算耗尽中关与上行跳出相同的预期运行条
                # 件，因此它保持了警告而不是钩式故障，带
                # 有Ayncio-Internal回溯。
                logger.warning(
                    "Extension %s: %s timed out for task %s; the %.1fs notification budget was spent",
                    source,
                    hook,
                    task_id,
                    timeout,
                )
            else:
                # 贡献者自己筹集的A TimeoutError
                # 是钩子故障，与其他任何一种一样。
                logger.exception(
                    "Extension %s: %s failed for task %s",
                    source,
                    hook,
                    task_id,
                )
        except asyncio.CancelledError:
            if _host_is_cancelling():
                raise
            # 撰稿人提出，因此封存它，避免了一个中断
            # 的分机，以免其继任者跳过——在任务停止站
            # 站点，避免把跑道清理变成被推迟的中断。
            logger.exception(
                "Extension %s: %s raised CancelledError for task %s",
                source,
                hook,
                task_id,
            )
        except Exception:
            logger.exception(
                "Extension %s: %s failed for task %s",
                source,
                hook,
                task_id,
            )


# 网关在这里注册它的服务循环。 子智
# 能体可以在孤立的事件循环上运行，但扩
# 展资源必须总是被接入启动的循环上。
_notify_loop: asyncio.AbstractEventLoop | None = None
_pending_dispatches: set[concurrent.futures.Future[None]] = set()
_warned_no_loop = False
_system_observations_enabled = True
# 以停机和快照的方式进行隔离式发送式接收序列化。
_dispatch_state_lock = threading.Lock()


def set_extension_notify_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Bind extension notifications to the loop that owns extension resources."""
    global _notify_loop, _system_observations_enabled, _warned_no_loop
    with _dispatch_state_lock:
        _notify_loop = loop
        _system_observations_enabled = True
        _warned_no_loop = False


async def drain_extension_notify_dispatches(*, timeout: float = 5.0) -> None:
    """Boundedly drain already-submitted fire-and-forget observations.

    New detached observations are suspended before the snapshot so shutdown
    cannot open a submit-after-snapshot window. The bounded wait keeps a wedged
    extension observer from holding Gateway teardown forever.
    """
    suspend_extension_system_observations()
    # 一旦中止与调度接收拥有同一种锁，则无法注
    # 册新的未来。完成的期货仍可通过调回来去取。
    with _dispatch_state_lock:
        pending = tuple(_pending_dispatches)
    if not pending:
        return

    async def _wait() -> None:
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(
                    *(asyncio.wrap_future(future) for future in pending),
                    return_exceptions=True,
                )
        except TimeoutError:
            logger.warning(
                "Timed out after %.1fs draining %d pending extension observation(s)",
                timeout,
                len(pending),
            )

    await await_drained(_wait())


def reset_extension_notify_loop() -> None:
    """Remove the process-wide loop binding during host shutdown or tests."""
    global _notify_loop, _system_observations_enabled, _warned_no_loop
    with _dispatch_state_lock:
        _notify_loop = None
        _system_observations_enabled = True
        _warned_no_loop = False
        _pending_dispatches.clear()


def suspend_extension_system_observations() -> None:
    """Drop new fire-and-forget observations while awaited hooks still drain."""
    global _system_observations_enabled
    with _dispatch_state_lock:
        if _notify_loop is not None:
            _system_observations_enabled = False


async def _notify_each_on_extension_loop(
    contributors: tuple[tuple[str, Any], ...],
    hook: str,
    invoke: Callable[[Any], Any],
    task_id: str,
    timeout: float | None,
) -> None:
    loop = _notify_loop
    current_loop = asyncio.get_running_loop()
    if loop is None or loop is current_loop:
        await _notify_each(contributors, hook, invoke, task_id, timeout)
        return
    if not loop.is_running():
        logger.warning(
            "No running loop registered for awaited extension hook; %s for %s was dropped",
            hook,
            task_id,
        )
        return

    notification = _notify_each(contributors, hook, invoke, task_id, timeout)
    try:
        future = asyncio.run_coroutine_threadsafe(notification, loop)
    except Exception:
        notification.close()
        logger.exception(
            "Could not dispatch extension %s for task %s to the registered loop",
            hook,
            task_id,
        )
        return

    try:
        wrapped = asyncio.wrap_future(future)
        if timeout is None:
            await wrapped
        else:
            await asyncio.wait_for(wrapped, timeout)
    except TimeoutError:
        future.cancel()
        logger.warning(
            "Extension %s dispatch timed out for task %s after %.1fs",
            hook,
            task_id,
            timeout,
        )
    except asyncio.CancelledError:
        future.cancel()
        raise
    except Exception:
        logger.exception(
            "Extension %s dispatch failed for task %s",
            hook,
            task_id,
        )


async def notify_task_start(
    extensions: LoadedExtensions,
    task_store: ExtensionData,
    info: TaskInfo,
    *,
    timeout: float | None = None,
) -> None:
    await _notify_each_on_extension_loop(
        extensions.task_lifecycle,
        "on_task_start",
        lambda contributor: contributor.on_task_start(
            extensions.app_store,
            task_store,
            info,
        ),
        info.task_id,
        timeout,
    )


async def notify_task_stop(
    extensions: LoadedExtensions,
    task_store: ExtensionData,
    info: TaskInfo,
    outcome: TaskOutcome,
    *,
    timeout: float | None = None,
) -> None:
    await _notify_each_on_extension_loop(
        extensions.task_lifecycle,
        "on_task_stop",
        lambda contributor: contributor.on_task_stop(
            extensions.app_store,
            task_store,
            info,
            outcome,
        ),
        info.task_id,
        timeout,
    )


async def notify_system_model_call(
    extensions: LoadedExtensions,
    task_store: ExtensionData | None,
    kind: SystemOperationKind,
    request: SystemModelRequest,
    result: SystemModelResult,
    *,
    timeout: float | None = None,
) -> None:
    """Notify the observers from one immutable extension snapshot."""
    if not extensions.system_model_observers:
        return
    store = task_store if task_store is not None else ExtensionData("detached")
    await _notify_each_on_extension_loop(
        extensions.system_model_observers,
        "on_system_model_call",
        lambda observer: observer.on_system_model_call(
            extensions.app_store,
            store,
            kind,
            request,
            result,
        ),
        f"{store.scope_id} ({kind.value})",
        timeout,
    )


def task_store_for_system_call(invoke_config: object) -> ExtensionData | None:
    """Recover the live task store from a legacy top-level runtime context."""
    if not isinstance(invoke_config, Mapping):
        return None
    context = invoke_config.get("context")
    if not isinstance(context, Mapping):
        return None
    store = context.get(EXTENSION_TASK_STORE_KEY)
    return store if isinstance(store, ExtensionData) else None


async def observe_system_model_call(
    extensions: LoadedExtensions,
    kind: SystemOperationKind,
    *,
    messages: Any,
    model_name: str | None,
    invoke_config: Any,
    invoke: Callable[[], Awaitable[Any]],
    task_store: ExtensionData | None = None,
    timeout: float | None = None,
) -> Any:
    """Invoke a system-owned model call and report either terminal path."""
    if not extensions.has_system_model_observers:
        return await invoke()

    store = task_store if task_store is not None else task_store_for_system_call(invoke_config)
    request = SystemModelRequest(
        messages=messages,
        model_name=model_name,
        invoke_config=(invoke_config if isinstance(invoke_config, Mapping) else None),
    )
    started = time.monotonic()
    try:
        response = await invoke()
    except asyncio.CancelledError as exc:
        # 取消也是一条终端路径:中断/回滚承认和关闭都
        # 取消了运行的任务，因此，一个用户发送后续中跑
        # 会在这里例行结束一个目标或总称呼叫，已经花费了
        # 提供方个令牌。等待观察者是不可靠的——重复取
        # 消中断，等待其中任何一个命令运行之前——所以
        # 报告通过同样的非屏蔽提交记
        # 忆使用桥接，然后宣传取消没
        # 有被改变。没有注册通知的部
        # 署会像该桥一样，将其丢出。
        dispatch_system_model_observation(
            notify_system_model_call(
                extensions,
                store,
                kind,
                request,
                SystemModelResult(
                    error=exc,
                    duration_ms=(time.monotonic() - started) * 1000,
                ),
            ),
            kind.value,
        )
        raise
    except Exception as exc:
        await notify_system_model_call(
            extensions,
            store,
            kind,
            request,
            SystemModelResult(
                error=exc,
                duration_ms=(time.monotonic() - started) * 1000,
            ),
            timeout=timeout,
        )
        raise
    await notify_system_model_call(
        extensions,
        store,
        kind,
        request,
        SystemModelResult(
            response=response,
            duration_ms=(time.monotonic() - started) * 1000,
        ),
        timeout=timeout,
    )
    return response


def _discard_pending_dispatch(future: concurrent.futures.Future[None]) -> None:
    with _dispatch_state_lock:
        _pending_dispatches.discard(future)


def dispatch_system_model_observation(
    coro: Coroutine[Any, Any, None],
    what: str,
) -> bool:
    """Submit a synchronous call site's observation to the registered loop."""
    global _warned_no_loop

    submitted = False
    try:
        with _dispatch_state_lock:
            if not _system_observations_enabled:
                return False
            loop = _notify_loop
            if loop is None or not loop.is_running():
                if not _warned_no_loop:
                    _warned_no_loop = True
                    logger.warning(
                        "No running loop registered for extension observations; %s and later ones are dropped",
                        what,
                    )
                return False
            try:
                future = asyncio.run_coroutine_threadsafe(coro, loop)
            except Exception:
                logger.debug(
                    "Could not dispatch %s to the extension notify loop",
                    what,
                    exc_info=True,
                )
                return False
            # 注册是承认的一部分:关闭不能中止，
            # 在允许的检查和插入之间进行快照。
            _pending_dispatches.add(future)
            submitted = True
        # 锁外注册是因为 add_done_callback
        # 可能为已经完成的未来运行内线。回调获得同锁。
        future.add_done_callback(_discard_pending_dispatch)
        return True
    finally:
        if not submitted:
            coro.close()


def notify_context_compacted(event: CompactionEvent, extensions: LoadedExtensions | None = None) -> None:
    """Fan a completed compaction out to observers, fire-and-forget.

    The compaction seam sits in the summarization middleware's ``before_model`` /
    ``abefore_model`` hooks; the sync half has no loop to await onto, and the async
    half must not block the model-call turn on observer latency. Both therefore call
    this synchronous entry point, which dispatches to the registered extension-notify
    loop the same non-blocking way a synchronous system-model-call cancellation does,
    reusing the same fail-open cancellation containment inside ``_notify_each``.

    There is no live task for this hook to attach observers to (unlike lifecycle or
    system-model-call notification, which run from an awaited call site holding the
    real task store), so observers receive a detached store — the same fallback
    ``notify_system_model_call`` uses when its caller has none.
    """
    resolved = extensions
    if resolved is None:
        from deerflow.extensions import get_agent_build_extensions

        resolved = get_agent_build_extensions()
    observers = resolved.context_compaction_observers
    if not observers:
        return
    app_store = resolved.app_store
    task_store = ExtensionData("detached")
    what = f"compaction ({event.transform_kind})"
    dispatch_system_model_observation(
        _notify_each(
            observers,
            "on_context_compacted",
            lambda observer: observer.on_context_compacted(app_store, task_store, event),
            what,
            None,
        ),
        what,
    )
