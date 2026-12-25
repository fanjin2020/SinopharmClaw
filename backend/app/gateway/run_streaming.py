"""运行流式输出（SSE）与非流式等待（/wait）生命周期辅助模块。

集中封装 SSE 帧格式化、终态流缺失检测、孤儿恢复与跨进程生产者租约校验、
客户端断开取消语义（on_disconnect）以及 /wait 状态序列化逻辑。
`app.gateway.services` 保持对本模块公开符号的兼容重导出。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any

from fastapi import Request

from app.gateway.utils import sanitize_log_param
from sinopharm.runtime import (
    END_SENTINEL,
    HEARTBEAT_SENTINEL,
    ORPHAN_RECOVERY_STOP_REASON,
    DisconnectMode,
    RunManager,
    RunRecord,
    RunStatus,
    StreamBridge,
    StreamGap,
    StreamProducerLeaseState,
)
from sinopharm.utils.file_io import await_drained

logger = logging.getLogger(__name__)

_MISSING_BRIDGE_METHOD = object()
_TERMINAL_RUN_STATUSES = {
    RunStatus.success,
    RunStatus.error,
    RunStatus.timeout,
    RunStatus.interrupted,
}
_TERMINAL_STREAM_RECOVERED = "recovered"
_TERMINAL_STREAM_PRODUCER_EXPIRED = "producer_expired"


def _declared_bridge_method(bridge: Any, name: str) -> Any | None:
    """获取桥接对象显式声明的真实方法，避免触发动态 Mock 属性。"""
    if inspect.getattr_static(bridge, name, _MISSING_BRIDGE_METHOD) is _MISSING_BRIDGE_METHOD:
        return None
    method = getattr(bridge, name, None)
    return method if callable(method) else None


def format_sse(event: str, data: Any, *, event_id: str | None = None) -> str:
    """按 LangGraph Platform 协议格式化单帧 SSE（event -> data -> id -> 空行）。"""
    payload = json.dumps(data, default=str, ensure_ascii=False)
    parts = [f"event: {event}", f"data: {payload}"]
    if event_id:
        parts.append(f"id: {event_id}")
    parts.append("")
    parts.append("")
    return "\n".join(parts)


def _run_is_terminal(record: RunRecord) -> bool:
    return record.status in _TERMINAL_RUN_STATUSES


async def _stream_producer_lease_state(
    bridge: StreamBridge,
    run_id: str,
) -> StreamProducerLeaseState | None:
    producer_lease_state = getattr(bridge, "producer_lease_state", None)
    if producer_lease_state is None:
        return StreamProducerLeaseState.untracked
    try:
        state = await producer_lease_state(run_id)
        return StreamProducerLeaseState(state)
    except (TypeError, ValueError):
        return StreamProducerLeaseState.untracked
    except Exception:
        logger.debug(
            "Failed to inspect stream producer lease for run %s",
            sanitize_log_param(run_id),
            exc_info=True,
        )
        return None


async def _cleanup_expired_stream_producer(
    bridge: StreamBridge,
    run_id: str,
) -> bool:
    cleanup = _declared_bridge_method(bridge, "cleanup_expired_producer")
    if cleanup is None:
        return True
    try:
        return bool(await cleanup(run_id))
    except Exception:
        logger.warning(
            "Failed to clean expired stream producer marker for run %s",
            sanitize_log_param(run_id),
            exc_info=True,
        )
        return False


async def _terminal_record_stream_missing(bridge: StreamBridge, record: RunRecord) -> bool:
    """当终态运行在支持存在性探测的桥上已无残留流时返回 True。"""
    if not _run_is_terminal(record):
        return False
    if not getattr(record, "terminal_status_persisted", True):
        return False
    stream_exists = getattr(bridge, "stream_exists", None)
    if stream_exists is None:
        return False
    try:
        missing = not bool(await stream_exists(record.run_id))
    except Exception:
        logger.debug(
            "Failed to probe stream existence for terminal run %s",
            sanitize_log_param(record.run_id),
            exc_info=True,
        )
        return False
    if not missing:
        return False
    if getattr(bridge, "producer_lease_recovery_enabled", False) is not True:
        return True
    state = await _stream_producer_lease_state(bridge, record.run_id)
    if state == StreamProducerLeaseState.untracked:
        return True
    if state != StreamProducerLeaseState.expired:
        return False
    try:
        # 生产者可能在首次探测后补齐尾帧并释放租约；确认过期后再复核一次。
        still_missing = not bool(await stream_exists(record.run_id))
    except Exception:
        logger.debug(
            "Failed to recheck stream existence for terminal run %s",
            sanitize_log_param(record.run_id),
            exc_info=True,
        )
        return False
    if not still_missing:
        return False
    return await _cleanup_expired_stream_producer(bridge, record.run_id)


async def _orphan_recovery_observed_after_heartbeat(
    record: RunRecord,
    run_mgr: RunManager,
    bridge: StreamBridge,
) -> str | None:
    """判断持久化状态是否已证明流生产者不存在（孤儿恢复或跨进程租约过期）。"""
    refreshed = await run_mgr.get(record.run_id, user_id=record.user_id)
    if refreshed is None or not _run_is_terminal(refreshed):
        return None
    if refreshed.stop_reason in (
        ORPHAN_RECOVERY_STOP_REASON,
        "scheduled_task_orphan_recovered",
    ):
        if getattr(bridge, "producer_lease_recovery_enabled", False) is True:
            state = await _stream_producer_lease_state(bridge, record.run_id)
            if state in (None, StreamProducerLeaseState.active):
                return None
            if state == StreamProducerLeaseState.expired:
                return _TERMINAL_STREAM_PRODUCER_EXPIRED
        return _TERMINAL_STREAM_RECOVERED
    if not getattr(refreshed, "terminal_status_persisted", True):
        return None
    if getattr(bridge, "producer_lease_recovery_enabled", False) is not True:
        return None
    state = await _stream_producer_lease_state(bridge, record.run_id)
    if state == StreamProducerLeaseState.expired:
        return _TERMINAL_STREAM_PRODUCER_EXPIRED
    return None


async def sse_consumer(
    bridge: StreamBridge,
    record: RunRecord,
    request: Request,
    run_mgr: RunManager,
    *,
    apply_on_disconnect: bool = True,
    emit_gap_on_missing_stream: bool = False,
):
    """消费 StreamBridge 事件并产出 SSE 帧，仅在创建方流上执行 on_disconnect 策略。"""
    last_event_id = request.headers.get("Last-Event-ID")
    if await _terminal_record_stream_missing(bridge, record):
        if emit_gap_on_missing_stream:
            # 创建端重试若直接发 end 会误导为无结果运行，需引导客户端回查持久化状态。
            yield format_sse(
                "gap",
                {
                    "code": "stream_replay_gap",
                    "run_id": record.run_id,
                    "requested_event_id": last_event_id,
                    "earliest_available_event_id": None,
                    "latest_available_event_id": None,
                    "recovery": "reload_durable_state",
                },
            )
            return
        yield format_sse("end", None)
        return

    gap_emitted = False
    terminal_emitted = False
    disconnect_observed = False
    expired_heartbeat_seen = False
    try:
        async for entry in bridge.subscribe(record.run_id, last_event_id=last_event_id):
            if await request.is_disconnected():
                disconnect_observed = True
                break

            if isinstance(entry, StreamGap):
                gap_emitted = True
                yield format_sse(
                    "gap",
                    {
                        "code": "stream_replay_gap",
                        "run_id": record.run_id,
                        "requested_event_id": entry.requested_event_id,
                        "earliest_available_event_id": entry.earliest_available_event_id,
                        "latest_available_event_id": entry.latest_available_event_id,
                        "recovery": "reload_durable_state",
                    },
                )
                return

            if entry is HEARTBEAT_SENTINEL:
                completion_reason = await _orphan_recovery_observed_after_heartbeat(
                    record,
                    run_mgr,
                    bridge,
                )
                if completion_reason == _TERMINAL_STREAM_RECOVERED or (
                    completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and expired_heartbeat_seen
                ):
                    if completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and not await _cleanup_expired_stream_producer(
                        bridge,
                        record.run_id,
                    ):
                        expired_heartbeat_seen = False
                        yield ": heartbeat\n\n"
                        continue
                    terminal_emitted = True
                    yield format_sse("end", None)
                    return
                expired_heartbeat_seen = completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED
                yield ": heartbeat\n\n"
                continue

            expired_heartbeat_seen = False
            if entry is END_SENTINEL:
                terminal_emitted = True
                yield format_sse("end", None, event_id=entry.id or None)
                return

            yield format_sse(entry.event, entry.data, event_id=entry.id or None)

        if not disconnect_observed:
            raise RuntimeError("stream bridge subscription ended before a terminal event")
    except (GeneratorExit, asyncio.CancelledError):
        # Starlette 在客户端断开时会关闭响应生成器或取消任务，视为断开信号。
        disconnect_observed = True
        raise
    finally:
        # store_only 属于跨 worker 观测记录，纯断连不应触发新的取消请求。
        if (
            disconnect_observed
            and apply_on_disconnect
            and not gap_emitted
            and not terminal_emitted
            and not record.store_only
            and record.status in (RunStatus.pending, RunStatus.running)
        ):
            if record.on_disconnect == DisconnectMode.cancel:
                await await_drained(run_mgr.cancel(record.run_id))


def serialize_wait_run_status(record: RunRecord) -> dict[str, Any]:
    """返回持久化运行状态及 SDK 可识别的错误信封。"""
    result: dict[str, Any] = {"status": record.status.value, "error": record.error}
    if record.status == RunStatus.error:
        # 触达步数上限时保留 GraphRecursionError，便于调用方展示准确提示。
        name = "GraphRecursionError" if getattr(record, "stop_reason", None) == "recursion_capped" else "RunError"
        result["__error__"] = {"error": name, "message": record.error or "Run failed."}
    return result


async def wait_for_run_completion(
    bridge: StreamBridge,
    record: RunRecord,
    request: Request,
    run_mgr: RunManager,
) -> bool:
    """阻塞等待运行发布 END_SENTINEL，并在创建方断开时遵循 on_disconnect 策略。"""
    completed = False
    disconnect_observed = False
    if await _terminal_record_stream_missing(bridge, record):
        return True

    resume_from_event_id: str | None = None
    expired_heartbeat_seen = False
    try:
        while True:
            gap_seen = False
            async for entry in bridge.subscribe(record.run_id, last_event_id=resume_from_event_id):
                # 观察到 END_SENTINEL 说明运行已到达终态，即便此时客户端刚断开也应返回 True。
                if entry is END_SENTINEL:
                    completed = True
                    return True
                if isinstance(entry, StreamGap):
                    # /wait 仅关注终态完成，从最新可用事件续订而非误判为客户端断开。
                    if entry.latest_available_event_id is None:
                        current = await run_mgr.get(record.run_id, user_id=record.user_id) if record.store_only else record
                        if current is not None and await _terminal_record_stream_missing(bridge, current):
                            completed = True
                            return True
                    resume_from_event_id = entry.latest_available_event_id
                    gap_seen = True
                    break
                if entry is HEARTBEAT_SENTINEL:
                    completion_reason = await _orphan_recovery_observed_after_heartbeat(
                        record,
                        run_mgr,
                        bridge,
                    )
                    if completion_reason == _TERMINAL_STREAM_RECOVERED or (
                        completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and expired_heartbeat_seen
                    ):
                        if completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED and not await _cleanup_expired_stream_producer(
                            bridge,
                            record.run_id,
                        ):
                            expired_heartbeat_seen = False
                            continue
                        completed = True
                        return True
                    expired_heartbeat_seen = completion_reason == _TERMINAL_STREAM_PRODUCER_EXPIRED
                else:
                    expired_heartbeat_seen = False
                if await request.is_disconnected():
                    disconnect_observed = True
                    return False
            if not gap_seen:
                raise RuntimeError("stream bridge subscription ended before a terminal event")
    except asyncio.CancelledError:
        disconnect_observed = True
        raise
    finally:
        if disconnect_observed and not completed and record.status in (RunStatus.pending, RunStatus.running):
            if record.on_disconnect == DisconnectMode.cancel:
                await await_drained(run_mgr.cancel(record.run_id))
