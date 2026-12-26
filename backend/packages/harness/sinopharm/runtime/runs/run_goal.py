"""运行目标的安装、回收和持久化。"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sinopharm.agents.goal_state import GoalEvaluation, GoalState
from sinopharm.runtime.checkpoint_state import (
    CheckpointStateAccessor,
)
from sinopharm.runtime.goal import (
    DEFAULT_MAX_GOAL_CONTINUATIONS,
    DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS,
    GoalWriteConflict,
    _call_checkpointer_method,
    _is_visible_message,
    _message_type,
    attach_goal_evaluation,
    build_goal_outcome,
    build_goal_state,
    goal_thread_lock,
    latest_visible_assistant_message_id,
    read_thread_goal,
    visible_conversation_signature,
    write_thread_goal,
)
from sinopharm.runtime.serialization import serialize
from sinopharm.runtime.stream_bridge import StreamBridge
from sinopharm.utils.messages import message_to_text

from .manager import ConflictError, RunManager, RunRecord
from .run_checkpoint import _checkpoint_id, _checkpoint_thread_lock
from .schemas import RunStatus, ThreadOperationKind
from .store.base import canonical_run_created_at

logger = logging.getLogger("sinopharm.runtime.runs.worker")


@dataclass(frozen=True)
class _GoalCompletionCandidate:
    goal: GoalState
    conversation_signature: str
    evaluation: GoalEvaluation


def _scheduled_goal_objective(record: RunRecord, scheduled_runtime: Mapping[str, Any] | None) -> str | None:
    if scheduled_runtime is None or scheduled_runtime.get("goal_objective") is None:
        return None
    metadata = record.metadata or {}
    if not record.user_id or scheduled_runtime.get("user_id") != record.user_id or scheduled_runtime.get("task_id") != metadata.get("scheduled_task_id") or scheduled_runtime.get("occurrence_id") != metadata.get("scheduled_task_run_id"):
        raise ValueError("Scheduled goal authority does not match the admitted occurrence")
    objective = metadata.get("scheduled_goal_objective")
    if not isinstance(objective, str) or objective != scheduled_runtime.get("goal_objective"):
        raise ValueError("Scheduled goal snapshot does not match the admitted objective")
    return objective


async def _install_scheduled_goal(*, checkpointer: Any, accessor: CheckpointStateAccessor, thread_id: str, goal: GoalState) -> None:
    if checkpointer is None:
        raise RuntimeError("Scheduled goals require a checkpointer")
    async with goal_thread_lock(thread_id), _checkpoint_thread_lock(thread_id):
        checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
        if checkpoint is not None:
            if _read_checkpoint_goal(checkpoint) is not None or any(_is_visible_message(message) for message in await _materialized_checkpoint_messages(accessor, thread_id)):
                raise GoalWriteConflict("A scheduled goal requires a fresh conversation")
        await write_thread_goal(checkpointer, thread_id, goal, as_node="scheduled_goal", create_if_missing=True, expected_checkpoint_id=_checkpoint_id(checkpoint))


async def _clear_scheduled_goal(*, goal: GoalState, record: RunRecord, run_manager: RunManager, bridge: StreamBridge | None, checkpointer: Any, owned_admission: bool = False) -> None:
    """Release only this occurrence's goal under a real run/checkpoint slot."""
    try:
        reservation = _checkpoint_thread_lock(record.thread_id) if owned_admission else run_manager.reserve_thread_operation(record.thread_id, kind=ThreadOperationKind.checkpoint_write, user_id=record.user_id)
        async with goal_thread_lock(record.thread_id), reservation:
            if owned_admission and not await run_manager.owns_active_admission(record):
                return
            checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}})
            if checkpoint is None or not _goal_instance_matches(goal, _read_checkpoint_goal(checkpoint)) or record.ownership_lost:
                return
            values = await write_thread_goal(checkpointer, record.thread_id, None, as_node="scheduled_goal", expected_checkpoint_id=_checkpoint_id(checkpoint))
            if bridge is not None:
                await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
    except (GoalWriteConflict, ConflictError):
        return


async def clear_recovered_scheduled_goal(record: RunRecord, *, run_manager: RunManager, checkpointer: Any) -> None:
    """Clean an idle recovered occurrence; an admitted new run wins safely.

    Verify durable owner/thread/timestamp/objective identity before acquiring
    the existing checkpoint reservation. Busy threads defer to worker preflight.
    No ORM writer transaction spans a checkpointer write.
    """
    metadata = record.metadata or {}
    objective = metadata.get("scheduled_goal_objective")
    if checkpointer is None or not record.user_id or not isinstance(objective, str):
        return
    try:
        timestamp = canonical_run_created_at(record.created_at)
        expected = build_goal_state(objective, now=timestamp)
        source = await run_manager.scheduled_goal_source(record.thread_id, user_id=record.user_id, created_at=timestamp, objective=expected["objective"])
        if source is None or source.run_id != record.run_id:
            return
        await _clear_scheduled_goal(goal=expected, record=record, run_manager=run_manager, bridge=None, checkpointer=checkpointer)
    except Exception:
        logger.warning("Unable to remove recovered scheduled goal for run %s; preserving it for guarded worker preflight", record.run_id, exc_info=True)


async def _clear_stale_scheduled_goal(*, record: RunRecord, run_manager: RunManager, bridge: StreamBridge, checkpointer: Any) -> None:
    """Before a new turn, remove a provably terminal predecessor's goal only."""
    if checkpointer is None or not record.user_id:
        return
    async with goal_thread_lock(record.thread_id), _checkpoint_thread_lock(record.thread_id):
        checkpoint = await _call_checkpointer_method(checkpointer, "aget_tuple", "get_tuple", {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}})
        current = _read_checkpoint_goal(checkpoint) if checkpoint is not None else None
        if current is None:
            return
        try:
            created_at = canonical_run_created_at(current.get("created_at", ""))
        except (TypeError, ValueError):
            return
        if current.get("created_at") != created_at:
            # 只有这种犬科代表由预定安装器发
            # 射。等效的用户时间戳不是出处。
            return
        try:
            source = await run_manager.scheduled_goal_source(record.thread_id, user_id=record.user_id, created_at=created_at, objective=current["objective"])
        except Exception as exc:
            # 闲置恢复可以推迟清理，但新运行不能继承一个
            # 未经验证的目标。 保留取消和检查点保持完整。
            raise RuntimeError("Scheduled goal recovery could not verify the existing goal's ownership. Agent execution did not start; the goal was preserved.") from exc
        if source is None or not await run_manager.owns_active_admission(record):
            return
        try:
            values = await write_thread_goal(checkpointer, record.thread_id, None, as_node="scheduled_goal_recovery", expected_checkpoint_id=_checkpoint_id(checkpoint))
            await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
        except GoalWriteConflict:
            return


async def _clear_completed_goal(
    *,
    candidate: _GoalCompletionCandidate,
    record: RunRecord,
    run_manager: RunManager,
    bridge: StreamBridge,
    accessor: CheckpointStateAccessor,
    checkpointer: Any,
) -> None:
    """Clear only the evaluated goal after the run has successfully finalized."""
    try:
        # 终端状态已释放了运行的允许。 使用与其他运行外的作者检查点相同的持久保留。 已经受理新运行的对等方获胜， 即使它还没有写出任何检查点。
        async with (
            goal_thread_lock(record.thread_id),
            run_manager.reserve_thread_operation(record.thread_id, kind=ThreadOperationKind.checkpoint_write, user_id=record.user_id),
        ):
            checkpoint_tuple = await _call_checkpointer_method(
                checkpointer,
                "aget_tuple",
                "get_tuple",
                {"configurable": {"thread_id": record.thread_id, "checkpoint_ns": ""}},
            )
            if checkpoint_tuple is None:
                logger.debug("Skipping goal completion for run %s: checkpoint is unavailable", record.run_id)
                return
            # 完全平等是有意的:即使相同目标更新也必须赢得清理。
            if _read_checkpoint_goal(checkpoint_tuple) != candidate.goal:
                logger.debug("Skipping goal completion for run %s: goal snapshot changed", record.run_id)
                return
            messages = await _materialized_checkpoint_messages(accessor, record.thread_id)
            if visible_conversation_signature(messages) != candidate.conversation_signature:
                logger.debug("Skipping goal completion for run %s: visible conversation changed", record.run_id)
                return
            if record.status != RunStatus.success or record.abort_event.is_set() or record.ownership_lost:
                logger.debug(
                    "Skipping goal completion for run %s: status=%s, aborted=%s, ownership_lost=%s",
                    record.run_id,
                    record.status.value,
                    record.abort_event.is_set(),
                    record.ownership_lost,
                )
                return
            # 时间簿记可在评估后提前检查点。
            # 比较上面的入球/对话，然后警惕被打得呆呆地写作。
            # 所录入地同检查点为相分明，或有不相分。
            values = await write_thread_goal(
                checkpointer,
                record.thread_id,
                None,
                as_node="goal_evaluator",
                expected_checkpoint_id=_checkpoint_id(checkpoint_tuple),
                outcome=build_goal_outcome(candidate.goal, candidate.evaluation, reply_message_id=latest_visible_assistant_message_id(messages)),
            )
            await bridge.publish(record.run_id, "values", serialize(values, mode="values"))
    except GoalWriteConflict:
        logger.debug("Skipping goal completion for run %s: checkpoint changed before the goal write", record.run_id)
        return
    except ConflictError:
        return


def _goal_instance_matches(left: GoalState | None, right: GoalState | None) -> bool:
    if not left or not right:
        return False
    same_status = left.get("status") == right.get("status") == "active"
    same_objective = left.get("objective") == right.get("objective")
    same_created_at = left.get("created_at") == right.get("created_at")
    return same_status and same_objective and same_created_at


async def _materialized_checkpoint_messages(accessor: CheckpointStateAccessor, thread_id: str) -> list[Any]:
    """Read ``messages`` through the mode-matched accessor.

    Raw ``channel_values`` reads see a sentinel in delta mode; only a
    materialized read reconstructs the list.  Raw checkpoint tuples remain
    valid for tuple-level metadata (checkpoint id, ``pending_writes``).
    """
    snapshot = await accessor.aget({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    values = getattr(snapshot, "values", None) or {}
    messages = values.get("messages") if isinstance(values, dict) else None
    return list(messages) if isinstance(messages, list) else []


def _read_checkpoint_goal(checkpoint_tuple: Any) -> GoalState | None:
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    channel_values = checkpoint.get("channel_values", {}) if isinstance(checkpoint, dict) else {}
    raw_goal = channel_values.get("goal") if isinstance(channel_values, dict) else None
    return copy.deepcopy(raw_goal) if isinstance(raw_goal, dict) else None


def _has_durable_goal_turn_receipt(checkpoint_tuple: Any, messages: list[Any]) -> bool:
    """Return true when a completed visible assistant turn is safely checkpointed.

    ``pending_writes`` is the durability signal: a ``CheckpointTuple`` carries no
    ``tasks`` field (those live on a ``StateSnapshot``), so the presence of any
    queued writes is what tells us the turn is still in flight.
    """
    if _checkpoint_id(checkpoint_tuple) is None:
        return False
    if getattr(checkpoint_tuple, "pending_writes", None):
        return False
    visible_messages = []
    for message in messages:
        if _is_visible_message(message) and message_to_text(message).strip():
            visible_messages.append(message)
    if not visible_messages:
        return False
    return _message_type(visible_messages[-1]) == "ai"


def _ends_on_human_input_request(messages: list[Any]) -> bool:
    """Return true when the turn ended on a Human Input Card the user has not answered.

    ``ask_clarification`` and the sandbox network prompt put the request in a
    ToolMessage artifact and end the graph there, so it sits in the trailing run of
    tool results. Continuing would tell the agent to keep going while the question is
    still open, so the evaluator is not asked.
    """
    for message in reversed(messages):
        if _message_type(message) != "tool":
            return False
        artifact = message.get("artifact") if isinstance(message, dict) else getattr(message, "artifact", None)
        human_input = artifact.get("human_input") if isinstance(artifact, Mapping) else None
        if isinstance(human_input, Mapping) and human_input.get("kind") == "human_input_request":
            return True
    return False


def _stand_down_reason(goal: GoalState, evaluation: GoalEvaluation, no_progress_count: int) -> str | None:
    if evaluation["satisfied"]:
        return None
    if evaluation["blocker"] != "goal_not_met_yet":
        return f"blocked:{evaluation['blocker']}"
    # 默认的盖子镜像 should_continue_goal
    # 因此两个出入口功能就一个没有这些字段的入球令达成一致。
    if int(goal.get("continuation_count", 0)) >= int(goal.get("max_continuations", DEFAULT_MAX_GOAL_CONTINUATIONS)):
        return "max_continuations_reached"
    if no_progress_count >= int(goal.get("max_no_progress_continuations", DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS)):
        return "no_progress_detected"
    return None


async def _persist_goal_evaluation(
    *,
    bridge: StreamBridge,
    checkpointer: Any,
    thread_id: str,
    run_id: str,
    goal: GoalState,
    evaluation: GoalEvaluation,
    no_progress_count: int,
    continuation_count: int | None = None,
    stand_down_reason: str | None = None,
    evidence_signature: str = "",
    operation_progress: dict[str, Any] | None = None,
) -> GoalState | None:
    try:
        async with goal_thread_lock(thread_id):
            checkpoint_tuple = await _call_checkpointer_method(
                checkpointer,
                "aget_tuple",
                "get_tuple",
                {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            )
            if checkpoint_tuple is None:
                return None
            current_goal = _read_checkpoint_goal(checkpoint_tuple)
            if current_goal is None or not _goal_instance_matches(goal, current_goal):
                return None
            # 防御: 从锁内新鲜的 current_goal 计算出 continuation_count。调用方从可能悬空的球门快照中计算出来。 赛车续作可能已经撞倒了计数。
            if continuation_count is not None:
                current_count = int(current_goal.get("continuation_count", 0))
                continuation_count = max(continuation_count, current_count + 1)
            expected_checkpoint_id = _checkpoint_id(checkpoint_tuple)
            updated_goal = attach_goal_evaluation(
                current_goal,
                evaluation,
                run_id=run_id,
                continuation_count=continuation_count,
                no_progress_count=no_progress_count,
                stand_down_reason=stand_down_reason,
                evidence_signature=evidence_signature,
                operation_progress=operation_progress,
            )
            values = await write_thread_goal(
                checkpointer,
                thread_id,
                updated_goal,
                as_node="goal_evaluator",
                expected_checkpoint_id=expected_checkpoint_id,
            )
        await bridge.publish(run_id, "values", serialize(values, mode="values"))
        return updated_goal
    except GoalWriteConflict:
        return None
    except Exception:
        logger.warning("Could not persist goal evaluation for thread %s", thread_id, exc_info=True)
        return None


async def _reread_goal_and_checkpoint(checkpointer: Any, thread_id: str) -> tuple[GoalState | None, Any]:
    """Re-read the goal and latest checkpoint together for a concurrency re-check."""
    goal = await read_thread_goal(checkpointer, thread_id)
    checkpoint_tuple = await _call_checkpointer_method(
        checkpointer,
        "aget_tuple",
        "get_tuple",
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
    )
    return goal, checkpoint_tuple
