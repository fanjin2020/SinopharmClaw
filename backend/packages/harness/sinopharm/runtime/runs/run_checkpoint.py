"""运行快照、回滚和历史元数据。"""

from __future__ import annotations

import copy
import logging
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import empty_checkpoint
from langgraph.types import Command, Overwrite

from sinopharm.config.app_config import AppConfig
from sinopharm.runtime.checkpoint_state import (
    CheckpointStateAccessor,
    build_state_mutation_graph,
    graph_reducer_channels,
    graph_state_schema,
    graph_writable_channels,
)
from sinopharm.runtime.context_keys import (
    checkpoint_agent_binding_metadata,
)
from sinopharm.runtime.goal import (
    _call_checkpointer_method,
)
from sinopharm.runtime.keyed_lock import AsyncKeyedLockTable
from sinopharm.runtime.serialization import serialize
from sinopharm.runtime.stream_bridge import StreamBridge

from .manager import RunManager, RunRecord

logger = logging.getLogger("sinopharm.runtime.runs.worker")


_checkpoint_locks = AsyncKeyedLockTable[str]()


def _checkpoint_thread_lock(thread_id: str) -> AbstractAsyncContextManager[None]:
    """Serialize checkpoint mutations for one thread without blocking goal commands."""
    return _checkpoint_locks.hold(thread_id)


_DELIVERY_RECEIPT_RETRY_DELAYS_SECONDS = (0.1, 0.5)
_EXTENSION_TASK_NOTIFY_TIMEOUT_SECONDS = 3.0


def _checkpoint_id(checkpoint_tuple: Any) -> str | None:
    config = getattr(checkpoint_tuple, "config", {}) or {}
    configurable = config.get("configurable", {}) if isinstance(config, dict) else {}
    checkpoint_id = configurable.get("checkpoint_id") if isinstance(configurable, dict) else None
    if isinstance(checkpoint_id, str):
        return checkpoint_id
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    if isinstance(checkpoint, dict) and isinstance(checkpoint.get("id"), str):
        return checkpoint["id"]
    return None


def _is_edit_replay_run(record: RunRecord) -> bool:
    metadata = record.metadata or {}
    return metadata.get("replay_kind") == "edit"


async def _ensure_finalizing_before_edit_failure(run_manager: RunManager, record: RunRecord) -> None:
    if _is_edit_replay_run(record) and not record.finalizing:
        await run_manager.set_finalizing(record.run_id, True)


async def _publish_restored_checkpoint_values(
    *,
    bridge: StreamBridge,
    run_id: str,
    accessor: CheckpointStateAccessor | None,
    thread_id: str,
) -> None:
    if accessor is None:
        return
    snapshot = await accessor.aget({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    values = getattr(snapshot, "values", None)
    if isinstance(values, dict):
        await bridge.publish(run_id, "values", serialize(values, mode="values"))


@dataclass(frozen=True)
class RollbackPoint:
    """Materialized pre-run state used to restore the thread after cancellation.

    Raw checkpoint blobs cannot reconstruct Delta-channel messages (their
    checkpoints omit the materialized value), so rollback preserves those
    messages plus delta mode's materialized non-message state in addition to
    the raw pending writes.
    """

    config: dict[str, Any]
    state_values: dict[str, Any]
    messages: tuple[Any, ...]
    metadata: dict[str, Any]
    pending_writes: tuple[tuple[str, str, Any], ...]


async def _capture_rollback_point(
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
    read_config: dict[str, Any],
) -> RollbackPoint | None:
    """Materialize the pre-run checkpoint state and its raw pending writes.

    Returns ``None`` when the thread has no checkpoint yet; the caller keeps
    the existing delete/reset rollback contract for that case.
    """
    snapshot = await accessor.aget(read_config)
    snapshot_config = getattr(snapshot, "config", None) or {}
    configurable = snapshot_config.get("configurable") or {}
    if not configurable.get("checkpoint_id"):
        return None
    checkpoint_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", snapshot_config)
    raw_values = getattr(snapshot, "values", None) or {}
    messages = raw_values.get("messages") if isinstance(raw_values, dict) else None
    state_values = copy.deepcopy({key: value for key, value in raw_values.items() if key != "messages"}) if accessor.mode == "delta" and isinstance(raw_values, dict) else {}
    return RollbackPoint(
        config={
            "configurable": {
                "thread_id": configurable.get("thread_id"),
                "checkpoint_ns": configurable.get("checkpoint_ns") or "",
                "checkpoint_id": configurable.get("checkpoint_id"),
            }
        },
        state_values=state_values,
        messages=tuple(messages or ()),
        metadata=dict(getattr(snapshot, "metadata", None) or {}),
        pending_writes=tuple(getattr(checkpoint_tuple, "pending_writes", ()) or ()),
    )


def _complete_state_replacement_values(
    *,
    mutation_graph: Any,
    selected_values: dict[str, Any],
    current_values: dict[str, Any],
    run_id: str,
    operation: str,
) -> dict[str, Any]:
    """Build a whole-state replacement through the graph's effective schema."""
    writable_fields = graph_writable_channels(mutation_graph)
    reducer_fields = graph_reducer_channels(mutation_graph)
    if writable_fields is None or reducer_fields is None:
        raise RuntimeError(f"Run {run_id} could not inspect the state schema for {operation}")

    replacement_values: dict[str, Any] = {}
    for field_name in writable_fields:
        if field_name in selected_values:
            replacement = copy.deepcopy(selected_values[field_name])
        elif field_name in current_values:
            # LangGraph 没有公开的"未设置通道"更新。 新鲜通道在存在时会暴露其默认的策略(例如 [] / QQ);
            # 任择和无法构造的通道重设为 None.
            channel = mutation_graph.channels.get(field_name)
            replacement = copy.deepcopy(channel.get()) if channel is not None and channel.is_available() else None
        else:
            continue
        replacement_values[field_name] = Overwrite(replacement) if field_name in reducer_fields else replacement
    return replacement_values


def _is_resume_command_input(graph_input: Any) -> bool:
    """Identify requests that need to preserve interrupted execution position."""
    return isinstance(graph_input, Command) and graph_input.resume is not None


class CheckpointResumeRejected(RuntimeError):
    """Checkpoint preparation was rejected before any state write."""


async def _linearize_delta_checkpoint_resume(
    *,
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
    config: dict[str, Any],
    thread_id: str,
    run_id: str,
    resume_command: bool = False,
) -> list[Any] | None:
    """Replace a delta-mode checkpoint fork with an equivalent linear write.

    Resuming from an older checkpoint forks the lineage, and in ``delta`` mode
    the fork's state cannot be materialized correctly: the delta history walk
    collects **every** ``pending_writes`` entry stored on each on-path
    ancestor, but a shared parent also carries the writes of the sibling child
    that was abandoned. Those writes are replayed into the fork, so the run
    starts from a message list that still contains the answer it was supposed
    to replace — regenerating in a branched thread surfaced this as the old
    assistant message reappearing beside the new one after a reload (#4458).
    Reproduced on postgres, sqlite, and the in-memory saver; ``full`` mode is
    unaffected because its checkpoints carry complete ``channel_values`` and
    need no replay.

    The upstream contract (`BaseCheckpointSaver.get_delta_channel_history` and
    the savers overriding it) is where write-to-child ownership belongs, so
    this does not reimplement it. Instead the fork is expressed as what it
    means: materialize the requested checkpoint's state and write it with
    replace semantics on the **current head**, which has no other children,
    then run linearly. Every materialized channel is restored; channels that
    exist only on the newer head are reset to their schema default (or
    ``None`` when the channel has no constructible default). The abandoned
    turn stays in checkpoint history as the rewritten head's ancestry.

    The owner's current goal and continuation budget survive replay; the old
    achievement record cannot certify the new answer. Full mode applies that
    policy through the run input after scheduled-goal preflight instead.

    Returns the materialized messages when the resume was linearized, or
    ``None`` when there was nothing to do (full mode, no checkpoint selector,
    a non-root namespace, or a selector that already names the head). Failures
    propagate: silently falling back to the fork would persist the corrupted
    history this exists to prevent. The worker call site holds
    ``_checkpoint_thread_lock`` across rollback capture and this rewrite; do
    not reacquire that non-reentrant lock inside this helper.
    """
    if checkpointer is None or accessor.mode != "delta":
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    checkpoint_id = configurable.get("checkpoint_id")
    if not isinstance(checkpoint_id, str) or not checkpoint_id:
        return None
    if configurable.get("checkpoint_ns"):
        # 子图名空间有自己的行系。 网关只选择
        # 根检查点，所以留下其他任何未被触及。
        return None

    head_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    head = await accessor.aget(head_config)
    if _checkpoint_id(head) == checkpoint_id:
        # 选择头部已经是线性的——还没有兄弟会存在。
        return None

    source_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": checkpoint_id}}
    snapshot = await accessor.aget(source_config)
    values = getattr(snapshot, "values", None) or {}
    messages = values.get("messages") if isinstance(values, dict) else None
    if not isinstance(messages, list):
        raise RuntimeError(f"Run {run_id} could not materialize resume checkpoint {checkpoint_id}")
    # 等待发送无法在仅重写状态时幸存到任何输入形状。
    # 恢复命令还需要保留分支触发执行位置;
    # 新的输入可能重新生成这些节点。 请检查所选
    # 状态和将覆盖的头部。 合成输入项没有工作。
    for location, checkpoint_config, inspected_snapshot in (("selected", source_config, snapshot), ("head", head.config, head)):
        inspected_id = checkpoint_config["configurable"]["checkpoint_id"]
        checkpoint_tuple = await accessor.aget_tuple(checkpoint_config)
        if checkpoint_tuple is None:
            raise CheckpointResumeRejected(f"Run {run_id} could not inspect pending execution for {location} checkpoint {inspected_id} while resuming checkpoint {checkpoint_id}")
        pending_nodes = tuple(sorted(node for node in (getattr(inspected_snapshot, "next", None) or ()) if node != "__start__")) if resume_command else ()
        if (checkpoint_tuple.checkpoint.get("channel_values") or {}).get("__pregel_tasks") or pending_nodes:
            pending_detail = f" for {pending_nodes}" if pending_nodes else ""
            raise CheckpointResumeRejected(
                f"Run {run_id} cannot resume an older delta checkpoint {checkpoint_id}: the {location} checkpoint {inspected_id} has pending execution{pending_detail}. "
                "Resume pending work from the latest checkpoint; to regenerate completed work, submit new input from the latest checkpoint."
            )
    head_config["metadata"] = checkpoint_agent_binding_metadata(getattr(snapshot, "metadata", None))

    # 通过会话的有效计划写入， 这样每个应用程序和
    # 中间软件通道都可以被恢复。 缩小通道需要覆盖，
    # 以取代它们已经合并的值， 而不是再次合并。
    mutation_graph = build_state_mutation_graph("checkpoint_resume", accessor.mode, graph_state_schema(getattr(accessor, "graph", None)))
    selected_values = dict(values)
    head_values = getattr(head, "values", None) or {}
    head_values = dict(head_values) if isinstance(head_values, dict) else {}
    selected_values["goal"] = head_values.get("goal")
    selected_values["goal_outcome"] = None
    replacement_values = _complete_state_replacement_values(
        mutation_graph=mutation_graph,
        selected_values=selected_values,
        current_values=head_values,
        run_id=run_id,
        operation="checkpoint resume",
    )

    mutation_accessor = CheckpointStateAccessor.bind(mutation_graph, checkpointer, mode=accessor.mode)
    await mutation_accessor.aupdate(head_config, replacement_values, as_node="checkpoint_resume")
    configurable.pop("checkpoint_id", None)
    configurable.pop("checkpoint_map", None)
    logger.info("Run %s linearized a delta-mode resume of checkpoint %s onto thread %s", run_id, checkpoint_id, thread_id)
    return list(messages)


async def _rollback_to_pre_run_checkpoint(
    *,
    accessor: CheckpointStateAccessor | None,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    rollback_point: RollbackPoint | None,
    snapshot_capture_failed: bool,
) -> bool:
    """Restore the complete pre-run state and report whether it completed.

    Full mode forks the captured pre-run checkpoint and overwrites messages;
    all other channels inherit from that parent. Delta mode cannot safely fork
    once the cancelled path has attached writes to the same parent, so it
    replaces every captured channel on the current head instead. Both writes
    use a state-only mutation graph whose synthetic ``rollback_restore`` node
    finishes immediately and schedules no agent work.
    """
    if checkpointer is None:
        logger.info("Run %s rollback requested but no checkpointer is configured", run_id)
        return False

    if snapshot_capture_failed:
        logger.warning("Run %s rollback skipped: pre-run checkpoint capture failed", run_id)
        return False

    if rollback_point is None:
        await _call_checkpointer_method(checkpointer, "adelete_thread", "delete_thread", thread_id)
        logger.info("Run %s rollback reset thread %s to empty state", run_id, thread_id)
        return True

    configurable = rollback_point.config.get("configurable", {})
    if not configurable.get("checkpoint_id"):
        logger.warning("Run %s rollback skipped: pre-run checkpoint has no checkpoint id", run_id)
        return False

    if accessor is None:
        # 实际无法达到:一个回滚点只能通过绑
        # 定的接取器来捕捉。 保持故障关闭。
        logger.warning("Run %s rollback skipped: agent accessor unavailable", run_id)
        return False

    # 编译会话有效的计划，使中间由软件分解的通道能够生存
    # (基数 ThreadState 回退将静静地下降)
    # them).
    mutation_graph = build_state_mutation_graph("rollback_restore", accessor.mode, graph_state_schema(getattr(accessor, "graph", None)))
    mutation_accessor = CheckpointStateAccessor.bind(mutation_graph, checkpointer, mode=accessor.mode)
    if accessor.mode == "delta":
        # 增量回滚叉与检查点恢复一样有写自有问题: 被捕获的父方现在从被取消的兄弟姐妹那里携带写自。 将当前头部的线性恢复到此位置。
        restore_config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        current = await accessor.aget(restore_config)
        raw_current_values = getattr(current, "values", None) or {}
        current_values = dict(raw_current_values) if isinstance(raw_current_values, dict) else {}
        selected_values = copy.deepcopy(rollback_point.state_values)
        selected_values["messages"] = list(rollback_point.messages)
        replacement_values = _complete_state_replacement_values(
            mutation_graph=mutation_graph,
            selected_values=selected_values,
            current_values=current_values,
            run_id=run_id,
            operation="rollback",
        )
    else:
        restore_config = {
            **rollback_point.config,
            "configurable": dict(rollback_point.config.get("configurable", {})),
        }
        replacement_values = {"messages": Overwrite(list(rollback_point.messages))}

    restore_config["metadata"] = checkpoint_agent_binding_metadata(rollback_point.metadata)

    restored_config = await mutation_accessor.aupdate(
        restore_config,
        replacement_values,
        as_node="rollback_restore",
    )
    if not isinstance(restored_config, dict):
        raise RuntimeError(f"Run {run_id} rollback restore returned invalid config: expected dict")
    restored_configurable = restored_config.get("configurable", {})
    if not isinstance(restored_configurable, dict):
        raise RuntimeError(f"Run {run_id} rollback restore returned invalid config payload")
    restored_checkpoint_id = restored_configurable.get("checkpoint_id")
    if not restored_checkpoint_id:
        raise RuntimeError(f"Run {run_id} rollback restore did not return checkpoint_id")

    pending_writes = rollback_point.pending_writes
    if not pending_writes:
        return True

    writes_by_task: dict[str, list[tuple[str, Any]]] = {}
    for item in pending_writes:
        if not isinstance(item, (tuple, list)) or len(item) != 3:
            raise RuntimeError(f"Run {run_id} rollback failed: pending_write is not a 3-tuple: {item!r}")
        task_id, channel, value = item
        if not isinstance(channel, str):
            raise RuntimeError(f"Run {run_id} rollback failed: pending_write has non-string channel: task_id={task_id!r}, channel={channel!r}")
        writes_by_task.setdefault(str(task_id), []).append((channel, value))

    for task_id, writes in writes_by_task.items():
        await _call_checkpointer_method(
            checkpointer,
            "aput_writes",
            "put_writes",
            restored_config,
            writes,
            task_id=task_id,
        )
    return True


def _new_checkpoint_marker() -> dict[str, str]:
    marker = empty_checkpoint()
    return {"id": marker["id"], "ts": marker["ts"]}


def _bump_channel_version(checkpointer: Any, current_version: Any) -> Any:
    """Return a strictly-different next version for a checkpoint channel.

    DB-backed LangGraph savers (PostgresSaver / v4 SqliteSaver blob layout)
    persist channel blobs keyed by ``channel_versions[<channel>]``, so the
    new value MUST differ from the prior value. We delegate to the
    checkpointer's ``get_next_version`` when available — that is the canonical
    versioning scheme each saver picks (int, monotonic float, or
    UUID-shaped string). When the checkpointer doesn't expose it (or it
    returns ``None``/an unchanged value), fall back to a defensive bump that
    still guarantees inequality.
    """
    get_next_version = getattr(checkpointer, "get_next_version", None)
    if callable(get_next_version):
        try:
            next_version = get_next_version(current_version, None)
        except Exception:
            next_version = None
        if next_version is not None and next_version != current_version:
            return next_version
        # 掉到防守的起伏处

    if isinstance(current_version, bool):
        # ``bool`` 是 ``int`` 的子类。将
        # True/False 当作1/0,而不是加入布尔本身，它
        # 无论如何都会产生一整分，但通过一条让读者惊讶的路径。
        return int(current_version) + 1
    if isinstance(current_version, int):
        return current_version + 1
    if isinstance(current_version, float):
        # 匹配 LangGraph默认浮点数版本( monotonic grace)。
        return current_version + 1.0
    if isinstance(current_version, str):
        try:
            return str(int(current_version) + 1)
        except ValueError:
            return f"{current_version}.1"
    return 1


def _checkpoint_identity(ckpt_tuple: Any | None, checkpoint: dict[str, Any]) -> str | None:
    tuple_config = getattr(ckpt_tuple, "config", {}) or {}
    tuple_configurable = tuple_config.get("configurable", {}) if isinstance(tuple_config, dict) else {}
    if isinstance(tuple_configurable, dict):
        checkpoint_id = tuple_configurable.get("checkpoint_id")
        if isinstance(checkpoint_id, str) and checkpoint_id:
            return checkpoint_id
    checkpoint_id = checkpoint.get("id")
    return checkpoint_id if isinstance(checkpoint_id, str) and checkpoint_id else None


def _checkpoint_namespace(ckpt_tuple: Any | None) -> str:
    tuple_config = getattr(ckpt_tuple, "config", {}) or {}
    tuple_configurable = tuple_config.get("configurable", {}) if isinstance(tuple_config, dict) else {}
    checkpoint_ns = tuple_configurable.get("checkpoint_ns", "") if isinstance(tuple_configurable, dict) else ""
    return checkpoint_ns if isinstance(checkpoint_ns, str) else ""


def _graph_input_messages(graph_input: Any | None) -> list[Any]:
    if not isinstance(graph_input, dict):
        return []
    messages = graph_input.get("messages")
    if isinstance(messages, list):
        return messages
    if isinstance(messages, tuple):
        return list(messages)
    return []


def _title_generation_state(channel_values: dict[str, Any], graph_input: Any | None) -> dict[str, Any]:
    state = dict(channel_values)
    messages = state.get("messages")
    if not messages:
        fallback_messages = _graph_input_messages(graph_input)
        if fallback_messages:
            state["messages"] = fallback_messages
    return state


def valid_duration_entry(run_id: Any, duration_seconds: Any) -> bool:
    """Check that (run_id, duration_seconds) is a well-formed duration entry."""
    return isinstance(run_id, str) and bool(run_id) and isinstance(duration_seconds, int) and not isinstance(duration_seconds, bool)


RUN_MESSAGE_IDS_METADATA_KEY = "run_message_ids"


def valid_run_message_id_entry(message_id: Any, run_id: Any) -> bool:
    """Check that a persisted legacy message-to-run attribution is well formed."""
    return isinstance(message_id, str) and bool(message_id) and isinstance(run_id, str) and bool(run_id)


async def persist_run_history_metadata(
    *,
    checkpointer: Any,
    thread_id: str,
    durations: dict[str, int] | None = None,
    message_run_ids: dict[str, str] | None = None,
) -> bool:
    """Merge validated run history indexes into a metadata-only checkpoint.

    Durations accumulate so the history fast path can serve every known turn
    from the latest checkpoint. Legacy AI-message attributions are persisted
    alongside them for every audited AI ID, including boundary fallbacks whose
    event lookup was exhaustively empty. The full mapping is deliberate: it is
    both the exact-attribution cache and the negative-result coverage proof.
    While the materialized message set at the head remains unchanged, later
    reads query only uncached IDs. This metadata-only merge retains existing
    entries, so compaction timing or historical migration may leave stale IDs;
    reads ignore them because they only consult IDs in the materialized history.
    """
    duration_updates = {run_id: max(0, duration_seconds) for run_id, duration_seconds in (durations or {}).items() if valid_duration_entry(run_id, duration_seconds)}
    message_run_id_updates = {message_id: run_id for message_id, run_id in (message_run_ids or {}).items() if valid_run_message_id_entry(message_id, run_id)}
    if not duration_updates and not message_run_id_updates:
        return False

    ckpt_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    async with _checkpoint_thread_lock(thread_id):
        for _attempt in range(3):
            ckpt_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
            if ckpt_tuple is None:
                return False

            checkpoint = dict(getattr(ckpt_tuple, "checkpoint", {}) or {})
            metadata = dict(getattr(ckpt_tuple, "metadata", {}) or {})
            raw_run_durations = metadata.get("run_durations")
            run_durations = {key: value for key, value in raw_run_durations.items() if valid_duration_entry(key, value)} if isinstance(raw_run_durations, dict) else {}
            raw_message_run_ids = metadata.get(RUN_MESSAGE_IDS_METADATA_KEY)
            run_message_ids = {message_id: run_id for message_id, run_id in raw_message_run_ids.items() if valid_run_message_id_entry(message_id, run_id)} if isinstance(raw_message_run_ids, dict) else {}
            changed_durations = {run_id: duration for run_id, duration in duration_updates.items() if run_durations.get(run_id) != duration}
            changed_message_run_ids = {message_id: run_id for message_id, run_id in message_run_id_updates.items() if run_message_ids.get(message_id) != run_id}
            if not changed_durations and not changed_message_run_ids:
                return False

            run_durations.update(changed_durations)
            run_message_ids.update(changed_message_run_ids)
            parent_checkpoint_id = _checkpoint_identity(ckpt_tuple, checkpoint)
            latest_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
            latest_checkpoint = dict(getattr(latest_tuple, "checkpoint", {}) or {}) if latest_tuple is not None else {}
            if _checkpoint_identity(latest_tuple, latest_checkpoint) != parent_checkpoint_id:
                continue

            checkpoint.update(_new_checkpoint_marker())
            metadata["source"] = "update"
            prev_step = metadata.get("step")
            metadata["step"] = (prev_step + 1) if isinstance(prev_step, int) else 1
            metadata["run_durations"] = run_durations
            if run_message_ids:
                metadata[RUN_MESSAGE_IDS_METADATA_KEY] = run_message_ids
            else:
                metadata.pop(RUN_MESSAGE_IDS_METADATA_KEY, None)
            metadata["writes"] = {
                "runtime_run_duration": {
                    "run_ids": sorted(changed_durations),
                    "message_ids": sorted(changed_message_run_ids),
                }
            }

            checkpoint_ns = _checkpoint_namespace(ckpt_tuple)
            write_config = {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": parent_checkpoint_id,
                }
            }
            await _call_checkpointer_method(
                checkpointer,
                "aput",
                "put",
                write_config,
                checkpoint,
                metadata,
                {},
            )
            return True
    return False


async def persist_run_durations(
    *,
    checkpointer: Any,
    thread_id: str,
    durations: dict[str, int],
) -> bool:
    """Merge validated run durations into a metadata-only checkpoint."""
    return await persist_run_history_metadata(
        checkpointer=checkpointer,
        thread_id=thread_id,
        durations=durations,
    )


async def _persist_run_duration(
    *,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    duration_seconds: int,
) -> None:
    """Persist one completed run duration in the thread checkpoint metadata."""
    await persist_run_durations(
        checkpointer=checkpointer,
        thread_id=thread_id,
        durations={run_id: duration_seconds},
    )


async def _ensure_interrupted_title(*, checkpointer: Any, thread_id: str, app_config: AppConfig | None, graph_input: Any | None = None) -> str | None:
    """Persist a local fallback title for interrupted first-turn runs.

    Returns the title that is now persisted (existing or newly written), or
    ``None`` when no checkpoint is available or no title text can be derived.
    Idempotent: re-invoking against a checkpoint that already carries a title
    short-circuits without writing a new checkpoint.
    """
    from sinopharm.agents.middlewares.title_middleware import TitleMiddleware

    middleware = TitleMiddleware(app_config=app_config) if app_config is not None else TitleMiddleware()
    ckpt_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    for _attempt in range(3):
        ckpt_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
        checkpoint = copy.deepcopy(getattr(ckpt_tuple, "checkpoint", {}) or {}) if ckpt_tuple is not None else empty_checkpoint()
        channel_values = dict(checkpoint.get("channel_values", {}) or {})
        existing_title = channel_values.get("title")
        if existing_title:
            return existing_title

        result = middleware._generate_title_result(_title_generation_state(channel_values, graph_input), allow_partial_exchange=True)
        title = result.get("title") if isinstance(result, dict) else None
        if not title:
            return None

        # ``empty_checkpoint()`` 每次都会创造出新鲜的id;只有真
        # 正的tuple携带一个足够稳定的身份来进行 Stale-snapshot 比较。
        base_identity = _checkpoint_identity(ckpt_tuple, checkpoint) if ckpt_tuple is not None else None
        latest_tuple = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", ckpt_config)
        latest_checkpoint = copy.deepcopy(getattr(latest_tuple, "checkpoint", {}) or {}) if latest_tuple is not None else empty_checkpoint()
        latest_identity = _checkpoint_identity(latest_tuple, latest_checkpoint) if latest_tuple is not None else None
        if base_identity is None:
            if latest_identity is not None:
                continue
        elif latest_identity != base_identity:
            continue

        checkpoint = latest_checkpoint
        channel_values = dict(checkpoint.get("channel_values", {}) or {})
        existing_title = channel_values.get("title")
        if existing_title:
            return existing_title

        channel_values["title"] = title
        marker = _new_checkpoint_marker()
        checkpoint.update({"id": marker["id"], "ts": marker["ts"], "channel_values": channel_values})

        # 弹出 ``channel_versions["title"]`` 并宣布这个凸起 ``new_versions`` 这么说 DB- 后援储蓄者(SqliteSaver v4 /
        # PostgresSaver)实际上坚持新的blob——那些被保护者所包围的地道 ``channel_values`` 从 ``put`` 并只为列表中的通道写入 blobs
        # ``new_versions``。 遗留的单表 sqlite 保护程序忽略了 ``new_versions`` 并插入
        # 快照使该路径适用两种存储布局。逻辑与同一文件的
        # _rollback_to_pre_run_checkpoint 对应。
        channel_versions = dict(checkpoint.get("channel_versions", {}) or {})
        next_title_version = _bump_channel_version(checkpointer, channel_versions.get("title"))
        channel_versions["title"] = next_title_version
        checkpoint["channel_versions"] = channel_versions

        metadata = dict(getattr(latest_tuple, "metadata", {}) or {})
        metadata["source"] = "update"
        prev_step = metadata.get("step")
        metadata["step"] = (prev_step + 1) if isinstance(prev_step, int) else 1
        metadata["writes"] = {"runtime_interrupt_title": {"title": title}}

        checkpoint_ns = _checkpoint_namespace(latest_tuple)
        # 父为检查点，此作由-无父为生的活字会断绝德尔塔-通道回放祖先(并截断全模历史行走).
        write_config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": checkpoint_ns, "checkpoint_id": latest_identity}}
        await _call_checkpointer_method(
            checkpointer,
            "aput",
            "put",
            write_config,
            checkpoint,
            metadata,
            {"title": next_title_version},
        )
        return title

    return None
