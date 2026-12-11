"""In-memory run registry with optional persistent RunStore backing."""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import socket
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError as SAIntegrityError

from deerflow.runtime.events.terminal import RecoveryTerminalPublisher
from deerflow.runtime.user_context import AUTO, _AutoSentinel, get_current_user, resolve_user_id
from deerflow.utils.time import is_lease_expired
from deerflow.utils.time import now_iso as _now_iso

from .schemas import EVIDENCE_ORIGINS, DisconnectMode, RunStatus, ThreadOperationKind
from .store.base import (
    EditReplayVisibility,
    RunIdempotencyConflict,
    RunStore,
    canonical_run_created_at,
    normalize_run_created_at_iso,
    run_is_before_cursor,
    run_sort_key,
)

if TYPE_CHECKING:
    from deerflow.config.run_ownership_config import RunOwnershipConfig
    from deerflow.runtime.events.store.base import RunEventStore

logger = logging.getLogger(__name__)

ORPHAN_RECOVERY_STOP_REASON = "orphan_recovered"
STARTUP_ORPHAN_RECOVERY_ERROR = "Gateway restarted before this run reached a durable final state."
LEASE_ORPHAN_RECOVERY_ERROR = "Run lease expired — owning worker is unreachable."

_RETRYABLE_SQLITE_MESSAGES = (
    "database is locked",
    "database table is locked",
    "database is busy",
)

_RETRYABLE_SQLITE_ERROR_CODES = {
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
}

# 驱动本地独有的有约束信号。 这些信号在驱动器和SQLAlchemy版本
# 之间是稳定的 —— 消息文本不是 SQLite 表示“ UNIQUE
# 约束失败 ”, Postgres说“ 重复密钥值违反独有的制约 ”。
_UNIQUE_PGCODE = "23505"
_SQLITE_UNIQUE_ERRORCODE = sqlite3.SQLITE_CONSTRAINT_UNIQUE


def _generate_worker_id() -> str:
    """Generate a unique worker identifier: ``hostname:hex_uuid``."""
    return f"{socket.gethostname()}:{uuid.uuid4().hex}"


def _resolve_record_user_id(user_id: str | None) -> str | None:
    """Fill an omitted run owner from the ambient user, as the SQL store does.

    The SQL store stamps ``user_id=None`` with the request user, so a local
    record left at ``None`` disagrees with its own durable row: owner-scoped
    reads skip it and idempotent reuse rejects it as another user's run.
    Resolving here gives every store the same owner. Without a user in context
    the owner stays ``None``.
    """
    if user_id is not None:
        return user_id
    user = get_current_user()
    return str(user.id) if user is not None else None


def _cursor_part(value: str | None) -> str | None:
    """Treat missing/blank cursor fields as absent so a one-sided empty string fails."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _is_unique_violation(exc: BaseException) -> bool:
    """Return True when *exc* (or its cause chain) is a unique-constraint violation.

    SQLAlchemy wraps the driver's IntegrityError; the wrapped driver exception is
    reachable via ``exc.orig`` (and ``__cause__`` / ``__context__``). Prefer
    driver-native signals — psycopg ``pgcode`` / ``sqlcode`` = "23505" and
    sqlite3 ``sqlite_errorcode`` = ``SQLITE_CONSTRAINT_UNIQUE`` — over message
    matching, then fall back to message substrings for cases where the driver
    exception isn't reachable through the chain.

    Message text drifts across drivers and locales (SQLite raises
    ``UNIQUE constraint failed: <table>.<index>``; Postgres raises
    ``duplicate key value violates unique constraint``), so the code/attribute
    checks are the load-bearing path.
    """
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))

        if getattr(current, "pgcode", None) == _UNIQUE_PGCODE:
            return True
        if getattr(current, "sqlcode", None) == _UNIQUE_PGCODE:
            return True
        if getattr(current, "sqlstate", None) == _UNIQUE_PGCODE:
            return True
        if getattr(current, "sqlite_errorcode", None) == _SQLITE_UNIQUE_ERRORCODE:
            return True

        # 消息倒置是给那些本地代码属性无法通过链路到达的驱动程序带
        # -并悬浮。 Gate on a IntegrityError
        # - typed node so 一种无关的应用例外，
        # 其 ``str()`` 恰好包含"重复键"/"独特"+
        # "violat"( CHECK ) 约束信息，验证错误,
        # 任意子系统字符串)不能被误认为是独特的违反，并
        # 默默地表面为 HTTP )409而不是500.
        if isinstance(current, (SAIntegrityError, sqlite3.IntegrityError)):
            message = str(current).lower()
            if "unique constraint failed" in message:
                return True
            if "unique" in message and "violat" in message:
                return True
            if "duplicate key" in message:
                return True

        for attr in ("orig", "__cause__", "__context__"):
            inner = getattr(current, attr, None)
            if isinstance(inner, BaseException):
                pending.append(inner)
    return False


def _is_retryable_persistence_error(exc: BaseException) -> bool:
    """Return True for transient SQLite persistence failures.

    SQLite lock contention normally surfaces through either sqlite3 exceptions
    or SQLAlchemy wrappers.  The short bounded retry here protects run status
    finalization from transient writer pressure without hiding permanent
    failures forever.
    """

    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))

        message = str(current).lower()
        if any(fragment in message for fragment in _RETRYABLE_SQLITE_MESSAGES):
            return True
        if isinstance(current, (sqlite3.OperationalError, sqlite3.DatabaseError)):
            error_code = getattr(current, "sqlite_errorcode", None)
            if error_code in _RETRYABLE_SQLITE_ERROR_CODES:
                return True
        for chained in (getattr(current, "orig", None), current.__cause__, current.__context__):
            if isinstance(chained, BaseException):
                pending.append(chained)
    return False


@dataclass(frozen=True)
class PersistenceRetryPolicy:
    """Bounded retry policy for short run-store writes."""

    max_attempts: int = 5
    initial_delay: float = 0.05
    max_delay: float = 1.0
    backoff_factor: float = 2.0


class RunIdempotencyUnsupported(RuntimeError):
    """The configured store cannot safely persist the requested idempotency fields."""


class RunIdempotencyKeyMismatch(RuntimeError):
    """The idempotency key belongs to a run of another thread or user: a different request."""


def _store_accepts_idempotency_parameter(store: RunStore, parameter_name: str) -> bool:
    """Require an explicit keyword parameter or an opt-in owned by the method."""
    callable_ = store.create_thread_operation_atomic
    if getattr(callable_, "__func__", None) is RunStore.create_thread_operation_atomic:
        return False
    try:
        parameters = inspect.signature(callable_).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(parameter_name)
    if parameter is not None and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
        return True
    if not any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return False
    implementation_owner = next(
        (candidate for candidate in type(store).__mro__ if "create_thread_operation_atomic" in candidate.__dict__),
        None,
    )
    return bool(implementation_owner and implementation_owner.__dict__.get("supports_idempotency_request_kwargs", False))


def _store_supports_terminal_completion(store: RunStore) -> bool:
    """Require explicit strict keywords or an opt-in on the method's owner."""
    callable_ = store.update_run_completion
    if getattr(callable_, "__func__", None) is RunStore.update_run_completion:
        return False
    try:
        parameters = inspect.signature(callable_).parameters
    except (TypeError, ValueError):
        return False
    required = [parameters.get(name) for name in ("require_terminal", "owner_worker_id")]
    if all(parameter is not None and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY) for parameter in required):
        return True
    if any(parameter is not None and parameter.kind is inspect.Parameter.POSITIONAL_ONLY for parameter in required):
        return False
    if not any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return False
    implementation_owner = next(
        (candidate for candidate in type(store).__mro__ if "update_run_completion" in candidate.__dict__),
        None,
    )
    return bool(implementation_owner and implementation_owner.__dict__.get("supports_terminal_completion_kwargs", False))


@dataclass(frozen=True)
class TerminalCommitProof:
    """Process-local proof of an acknowledged terminal transition."""

    status: RunStatus
    error: str | None
    stop_reason: str | None
    goal_verdict: dict[str, Any] | None


@dataclass
class RunRecord:
    """Mutable record for a single run."""

    run_id: str
    thread_id: str
    assistant_id: str | None
    status: RunStatus
    on_disconnect: DisconnectMode
    operation_kind: ThreadOperationKind = ThreadOperationKind.run
    multitask_strategy: str = "reject"
    metadata: dict = field(default_factory=dict)
    kwargs: dict = field(default_factory=dict)
    user_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    task: asyncio.Task | None = field(default=None, repr=False)
    # 如果一个被允许的运行曾经被传递到不止一条工人路径，则会进行序列化启动。
    start_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    abort_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    abort_action: str = "interrupt"
    error: str | None = None
    model_name: str | None = None
    store_only: bool = False
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    llm_call_count: int = 0
    lead_agent_tokens: int = 0
    subagent_tokens: int = 0
    middleware_tokens: int = 0
    # 按型号细分
    token_usage_by_model: dict[str, dict[str, int]] = field(default_factory=dict)
    message_count: int = 0
    last_ai_message: str | None = None
    first_human_message: str | None = None
    finalizing: bool = False
    owner_worker_id: str | None = None
    lease_expires_at: str | None = None
    # 工艺-局部围栏信号。一旦安装完毕，该工人不
    # 得进一步进行可持久运行/线程的确定，因为其
    # 租赁所有权已知已丧失，或无法在到期前确认。
    ownership_lost: bool = False
    stop_reason: str | None = None
    goal_verdict: dict[str, Any] | None = None
    human_input_request: dict[str, Any] | None = None
    terminal_status_persisted: bool = True
    # 工人们设定的预定目标的进程-地方最终目标障碍。
    scheduled_goal_cleanup_pending: bool = False
    # 工艺-局部更新障碍:工人在记忆阶段将其终点
    # 站地位升级，并在最后敲定时才承诺，因此，耐用
    # 行仍然活动，其租约必须持续续延，直至完成。
    terminal_commit_pending: bool = False
    # 中断 ACK 并不授权完成未完成的回滚。
    rollback_finalization_pending: bool = False
    terminal_commit_proof: TerminalCommitProof | None = field(default=None, repr=False)
    terminal_status_revision: int = field(default=0, repr=False)
    idempotency_key: str | None = None
    idempotency_request: dict[str, Any] | None = None
    # True 仅收复现有幂等入院的来电者;
    # 电话员不能把第二个工人拖到持久运行。
    idempotency_reused: bool = False
    evidence_origin: str = "unknown"
    evidence_agent_id: str | None = None


class RunStartOutcome(StrEnum):
    """Result of the pending-to-running startup barrier."""

    started = "started"
    cancelled = "cancelled"


class RunStartupError(RuntimeError):
    """Raised when durable startup cannot be resolved safely."""


OrphanRecoveryCallback = Callable[[list[RunRecord]], Awaitable[None]]


class RunManager:
    """In-memory run registry with optional persistent RunStore backing.

    All mutations are protected by an asyncio lock. When a ``store`` is
    provided, serializable metadata is also persisted to the store so
    that run history survives process restarts.
    """

    def __init__(
        self,
        store: RunStore | None = None,
        *,
        persistence_retry_policy: PersistenceRetryPolicy | None = None,
        worker_id: str | None = None,
        run_ownership_config: RunOwnershipConfig | None = None,
        event_store: RunEventStore | None = None,
        recovery_terminal_publisher: RecoveryTerminalPublisher | None = None,
        on_orphans_recovered: OrphanRecoveryCallback | None = None,
    ) -> None:
        self._runs: dict[str, RunRecord] = {}
        # 二级指数: thread_id - > 插入顺序 run_id 套
        # (用一个命令作为命令集),与 ``_runs`` 保持锁起，因此每行
        # 查询避免O(总的内出行)全扫描，同时保留 ``_runs`` 重排
        # 顺序(见 ``_thread_records_locked`` ).
        self._runs_by_thread: dict[str, dict[str, None]] = {}
        self._lock = asyncio.Lock()
        self._store = store
        self._persistence_retry_policy = persistence_retry_policy or PersistenceRetryPolicy()
        self._worker_id = worker_id or _generate_worker_id()
        self._run_ownership_config = run_ownership_config
        self._event_store = event_store
        self._recovery_terminal_publisher = recovery_terminal_publisher
        if self._recovery_terminal_publisher is None and event_store is not None and store is not None:
            self._recovery_terminal_publisher = RecoveryTerminalPublisher(event_store, store)
        self._on_orphans_recovered = on_orphans_recovered
        self._heartbeat_task: asyncio.Task | None = None
        self._heartbeat_stop: asyncio.Event | None = None
        self._orphan_recovery_task: asyncio.Task[None] | None = None
        self._terminal_attempts: dict[str, set[asyncio.Future[bool]]] = {}
        self._lease_checks: dict[str, asyncio.Task[None]] = {}
        self._lease_operations: dict[str, asyncio.Task] = {}
        self._lease_deadlines: dict[str, asyncio.TimerHandle] = {}

    def _index_run_locked(self, record: RunRecord) -> None:
        """Register *record* in the thread index. Caller must hold ``self._lock``."""
        self._runs_by_thread.setdefault(record.thread_id, {})[record.run_id] = None

    def _unindex_run_locked(self, run_id: str, thread_id: str) -> None:
        """Drop *run_id* from the thread index. Caller must hold ``self._lock``."""
        self._clear_lease_deadline(run_id)
        bucket = self._runs_by_thread.get(thread_id)
        if bucket is not None:
            bucket.pop(run_id, None)
            if not bucket:
                self._runs_by_thread.pop(thread_id, None)

    def _thread_records_locked(self, thread_id: str) -> list[RunRecord]:
        """Return live in-memory records for *thread_id*. Caller must hold ``self._lock``.

        Uses the ``_runs_by_thread`` index for O(runs-in-thread) lookup instead of
        scanning every in-memory run. Correctness rests on the index and ``_runs``
        being mutated in lockstep under ``self._lock`` (no ``await`` between the two
        writes), so any holder of the lock sees them agree. The ``self._runs.get``
        filter is defense-in-depth, not reconciliation: it drops a stale id still in
        the index but already gone from ``_runs``, yet it cannot recover a run that is
        in ``_runs`` but missing from the index (such a run would be silently
        omitted). It guards only that one direction, should a future refactor ever
        break the lockstep invariant.
        """
        run_ids = self._runs_by_thread.get(thread_id)
        if not run_ids:
            return []
        return [record for run_id in run_ids if (record := self._runs.get(run_id)) is not None]

    @staticmethod
    def _store_put_payload(record: RunRecord, *, error: str | None = None, stop_reason: str | None = None) -> dict[str, Any]:
        payload = {
            "thread_id": record.thread_id,
            "assistant_id": record.assistant_id,
            "status": record.status.value,
            "operation_kind": record.operation_kind.value,
            "multitask_strategy": record.multitask_strategy,
            "metadata": record.metadata or {},
            "kwargs": record.kwargs or {},
            "error": error if error is not None else record.error,
            "created_at": record.created_at,
            "model_name": record.model_name,
            "owner_worker_id": record.owner_worker_id,
            "lease_expires_at": record.lease_expires_at,
            "idempotency_key": record.idempotency_key,
            "goal_verdict": record.goal_verdict,
        }
        if record.evidence_origin != "unknown":
            payload["evidence_origin"] = record.evidence_origin
        if record.evidence_agent_id is not None:
            payload["evidence_agent_id"] = record.evidence_agent_id
        if record.idempotency_request is not None:
            payload["idempotency_request"] = record.idempotency_request
        if record.user_id is not None:
            payload["user_id"] = record.user_id
        if record.stop_reason is not None:
            payload["stop_reason"] = record.stop_reason
        return payload

    @staticmethod
    def _terminal_row_matches_payload(
        row: dict[str, Any],
        payload: dict[str, Any],
    ) -> bool:
        return all(
            row.get(key) == payload.get(key)
            for key in (
                "thread_id",
                "user_id",
                "owner_worker_id",
                "status",
                "error",
                "stop_reason",
                "goal_verdict",
            )
        )

    async def _call_store_with_retry(
        self,
        operation_name: str,
        run_id: str,
        operation: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Run a short store operation with bounded retries for SQLite pressure."""
        policy = self._persistence_retry_policy
        attempt = 1
        delay = policy.initial_delay
        while True:
            try:
                return await operation()
            except Exception as exc:
                retryable = _is_retryable_persistence_error(exc)
                if attempt >= policy.max_attempts or not retryable:
                    raise
                logger.warning(
                    "Transient persistence failure during %s for run %s (attempt %d/%d); retrying",
                    operation_name,
                    run_id,
                    attempt,
                    policy.max_attempts,
                    exc_info=True,
                )
                if delay > 0:
                    await asyncio.sleep(delay)
                delay = min(policy.max_delay, delay * policy.backoff_factor if delay else policy.initial_delay)
                attempt += 1

    async def _persist_snapshot_to_store(self, run_id: str, payload: dict[str, Any]) -> bool:
        """Best-effort persist a previously captured run snapshot."""
        if self._store is None:
            return True
        try:
            await self._call_store_with_retry(
                "put",
                run_id,
                lambda: self._store.put(run_id, **payload),
            )
            return True
        except Exception:
            logger.warning("Failed to persist run %s to store", run_id, exc_info=True)
            return False

    async def _persist_new_run_to_store(self, record: RunRecord) -> None:
        """Persist a newly created run record to the backing store.

        Initial run creation is part of the run visibility boundary: callers
        should not observe a run in memory unless its backing store row exists.
        Unlike follow-up status/model updates, failures are propagated so the
        caller can treat creation as failed. Rollback is the caller's
        responsibility after inserting the record into ``_runs``.
        """
        if self._store is None:
            return
        await self._call_store_with_retry(
            "put",
            record.run_id,
            lambda: self._store.put(record.run_id, **self._store_put_payload(record)),
        )

    async def _persist_to_store(self, record: RunRecord, *, error: str | None = None) -> bool:
        """Best-effort persist run record to backing store."""
        return await self._persist_snapshot_to_store(
            record.run_id,
            self._store_put_payload(record, error=error),
        )

    @staticmethod
    def _terminal_outcome(record: RunRecord, status: RunStatus | None = None, *, error: str | None = None, stop_reason: str | None = None, goal_verdict: dict[str, Any] | None = None) -> TerminalCommitProof:
        return TerminalCommitProof(
            status or record.status,
            error if error is not None else record.error,
            stop_reason if stop_reason is not None else record.stop_reason,
            copy.deepcopy(goal_verdict if goal_verdict is not None else record.goal_verdict),
        )

    def _has_terminal_ack(self, record: RunRecord, outcome: TerminalCommitProof | None = None) -> bool:
        return not record.ownership_lost and (outcome or self._terminal_outcome(record)) == record.terminal_commit_proof

    def _has_final_terminal_ack(self, record: RunRecord) -> bool:
        return not record.rollback_finalization_pending and self._has_terminal_ack(record)

    def terminal_event_status(self, record: RunRecord) -> str | None:
        """Return an attributable final outcome for this local worker only."""
        if self._runs.get(record.run_id) is not record or record.store_only or record.owner_worker_id != self._worker_id or record.status in (RunStatus.pending, RunStatus.running) or not self._has_final_terminal_ack(record):
            return None
        return record.status.value

    def can_release_terminal_barrier(self, record: RunRecord) -> bool:
        """Keep durable ownership barriers through rollback's final error ACK."""
        return not self.heartbeat_enabled or self._store is None or record.ownership_lost or self._has_final_terminal_ack(record)

    def _begin_terminal_attempt(self, record: RunRecord) -> asyncio.Future[bool]:
        future = asyncio.get_running_loop().create_future()
        self._terminal_attempts.setdefault(record.run_id, set()).add(future)
        record.terminal_commit_pending = True
        return future

    def _end_terminal_attempt(self, record: RunRecord, future: asyncio.Future[bool], committed: bool) -> None:
        future.set_result(committed)
        attempts = self._terminal_attempts[record.run_id]
        attempts.remove(future)
        if not attempts:
            self._terminal_attempts.pop(record.run_id)

    def _acknowledge_terminal(self, record: RunRecord, outcome: TerminalCommitProof, staged_revision: int) -> None:
        if self._runs.get(record.run_id) is not record or record.ownership_lost:
            return
        # 发布确认的结果时无需等待。 使用后置存储
        # 器， 旧的中断 ACK 无法取代新的错误。
        # 无存储过渡是同步的，并保留了局部可变性。
        previous = record.terminal_commit_proof
        if self._store is None or previous is None or previous.status == RunStatus.interrupted or outcome.status != RunStatus.interrupted:
            record.terminal_commit_proof = outcome
        authoritative = record.terminal_commit_proof
        if authoritative.status != RunStatus.interrupted or record.terminal_status_revision == staged_revision:
            record.status = authoritative.status
            record.error = authoritative.error
            record.stop_reason = authoritative.stop_reason
            record.goal_verdict = copy.deepcopy(authoritative.goal_verdict)
        if authoritative.status == RunStatus.error:
            record.rollback_finalization_pending = False
        record.terminal_status_persisted = self._has_final_terminal_ack(record)
        if record.terminal_status_persisted:
            record.terminal_commit_pending = False
            self._clear_lease_deadline(record.run_id)
        record.updated_at = _now_iso()

    async def _terminal_operation(self, record: RunRecord, outcome: TerminalCommitProof, operation: Callable[[], Awaitable[Any]], *, cas: bool = False) -> Any:
        future = self._begin_terminal_attempt(record)
        staged_revision = record.terminal_status_revision
        committed = False
        try:
            result = await operation()
            committed = result.finalized is True if cas else result is True
            if committed:
                self._acknowledge_terminal(record, outcome, staged_revision)
            return result
        finally:
            self._end_terminal_attempt(record, future, committed)

    async def _atomic_replacement(self, candidates: list[RunRecord], action: str, operation: Callable[[], Awaitable[Any]]) -> Any:
        """Attribute returned claims while the caller holds the admission lock."""
        attempts = [(r, r.terminal_commit_pending, self._begin_terminal_attempt(r), r.terminal_status_revision) for r in candidates]
        claimed: dict[str, dict] = {}
        try:
            result = await operation()
            claimed = {row["run_id"]: row for row in result[1]}
            for record, _, _, revision in attempts:
                row = claimed.get(record.run_id)
                if row is None or row.get("status") != "interrupted" or row.get("owner_worker_id") != self._worker_id or row.get("thread_id") != record.thread_id:
                    continue
                if record.ownership_lost:
                    continue
                # 错误写作者可能已经承认了，而这个旧的承
                # 认正在等待答复。 尽管这一说法也做出了承
                # 诺，但不要在最后结果之后重新开始取消。
                if record.terminal_commit_proof is not None and record.terminal_commit_proof.status != RunStatus.interrupted:
                    continue
                task_active = record.task is not None and not record.task.done()
                record.rollback_finalization_pending = action == "rollback" and task_active
                outcome = TerminalCommitProof(RunStatus.interrupted, row.get("error"), row.get("stop_reason"), copy.deepcopy(row.get("goal_verdict")))
                self._acknowledge_terminal(record, outcome, revision)
                record.abort_action = action
                record.abort_event.set()
                if task_active and not record.finalizing:
                    record.task.cancel()
                record.finalizing = task_active
            return result
        finally:
            for record, was_pending, future, revision in attempts:
                row = claimed.get(record.run_id)
                committed = row is not None and row.get("status") == "interrupted" and row.get("owner_worker_id") == self._worker_id and row.get("thread_id") == record.thread_id
                self._end_terminal_attempt(record, future, committed)
                if not committed and not self._terminal_attempts.get(record.run_id) and record.terminal_status_revision == revision and not record.ownership_lost:
                    record.terminal_commit_pending = was_pending

    async def _fence_unconfirmed_terminal(self, record: RunRecord) -> None:
        deadline = self._parse_lease_deadline(record.lease_expires_at)
        remaining = max(0.0, (deadline - datetime.now(UTC)).total_seconds()) if deadline else 0.0
        if await self._release_confirmed_terminal_barrier(record, timeout=remaining):
            return
        await self._mark_ownership_lost(record, reason="This worker's terminal write was rejected or could not be confirmed.", require_active=False)

    async def _persist_status(self, record: RunRecord, status: RunStatus, *, error: str | None = None, stop_reason: str | None = None) -> bool:
        """Best-effort persist a status transition to the backing store."""
        if record.ownership_lost:
            logger.warning(
                "Skipped status update to %s for run %s after lease ownership was lost",
                status.value,
                record.run_id,
            )
            return False
        terminal = status not in (RunStatus.pending, RunStatus.running)
        outcome = self._terminal_outcome(record, status, error=error, stop_reason=stop_reason)
        staged_revision = record.terminal_status_revision
        if self._store is None:
            if terminal and not record.store_only:
                self._acknowledge_terminal(record, outcome, staged_revision)
            return True
        if self.heartbeat_enabled and not record.store_only:
            if terminal and self._has_terminal_ack(record, outcome):
                return True

            async def operation():
                return await self._call_store_with_retry(
                    "update_status",
                    record.run_id,
                    lambda: self._store.update_status(
                        record.run_id,
                        status.value,
                        error=outcome.error,
                        stop_reason=outcome.stop_reason,
                        owner_worker_id=self._worker_id,
                        **({"goal_verdict": copy.deepcopy(outcome.goal_verdict)} if outcome.goal_verdict is not None else {}),
                    ),
                )

            try:
                updated = await self._terminal_operation(record, outcome, operation) if terminal else await operation()
                if updated is True and not record.ownership_lost:
                    return True
            except asyncio.CancelledError:
                if terminal:
                    await self._fence_unconfirmed_terminal(record)
                raise
            except Exception:
                logger.warning("Unable to confirm owned status write for run %s", record.run_id, exc_info=True)
            if terminal:
                await self._fence_unconfirmed_terminal(record)
            return False
        row_recovery_payload = self._store_put_payload(record, error=error, stop_reason=stop_reason)
        row_recovery_payload["status"] = status.value
        try:
            updated = await self._call_store_with_retry(
                "update_status",
                record.run_id,
                lambda: self._store.update_status(record.run_id, status.value, error=error, stop_reason=stop_reason, **({"goal_verdict": record.goal_verdict} if record.goal_verdict is not None else {})),
            )
            # 保存下面的遗留的单个工人恢复，但只有明确
            # 的写法才能授权新的终端事件。匹配行或遗留
            # 的 None 返回不会将承诺归罪于我们。
            if terminal and updated is True and not record.store_only:
                self._acknowledge_terminal(record, outcome, staged_revision)
            if updated is False:
                # ``update_status`` 现在由 ``status IN ('pending','running')`` 守护。
                # False 可以指: 或
                #   (a) 该行从未被坚持(最初 ``put()`` 失败) ——再生。
                #   (b) 行为终端——或同级接管 ``error``,
                #       或当地取消/完成比赛 ``interrupted``
                #       / ``success``,其对数严重性分支。
                existing = await self._store.get(record.run_id, user_id=record.user_id)
                if existing is not None:
                    existing_status = existing.get("status")
                    if existing_status == status.value and self._terminal_row_matches_payload(
                        existing,
                        row_recovery_payload,
                    ):
                        logger.info(
                            "Run %s status update to %s was already persisted",
                            record.run_id,
                            status.value,
                        )
                        return True
                    if existing_status == "error":
                        logger.warning(
                            "Run %s status update to %s skipped: store row already at error (peer takeover)",
                            record.run_id,
                            status.value,
                        )
                        if self.heartbeat_enabled and not record.store_only:
                            await self._mark_ownership_lost(
                                record,
                                reason="A peer terminalized the run before this worker could persist its outcome.",
                                require_active=False,
                            )
                    else:
                        logger.info(
                            "Run %s status update to %s skipped: store row already at %s (local cancel/completion race)",
                            record.run_id,
                            status.value,
                            existing_status,
                        )
                    return False
                return await self._persist_snapshot_to_store(record.run_id, row_recovery_payload)
            return True
        except Exception:
            logger.warning("Failed to persist status update for run %s", record.run_id, exc_info=True)
            return False

    @staticmethod
    def _record_from_store(row: dict[str, Any]) -> RunRecord:
        """Build a read-only runtime record from a serialized store row.

        The result is a detached ``store_only`` snapshot. Never register it in
        ``_runs``: only the owning worker's task lifecycle updates and removes
        local records, so a registered snapshot would never leave.

        NULL status/on_disconnect columns (e.g. from rows written before those
        columns were added) default to ``pending`` and ``cancel`` respectively.
        """
        return RunRecord(
            run_id=row["run_id"],
            thread_id=row["thread_id"],
            assistant_id=row.get("assistant_id"),
            status=RunStatus(row.get("status") or RunStatus.pending.value),
            on_disconnect=DisconnectMode(row.get("on_disconnect") or DisconnectMode.cancel.value),
            operation_kind=ThreadOperationKind(row.get("operation_kind") or ThreadOperationKind.run.value),
            multitask_strategy=row.get("multitask_strategy") or "reject",
            metadata=row.get("metadata") or {},
            kwargs=row.get("kwargs") or {},
            created_at=row.get("created_at") or "",
            updated_at=row.get("updated_at") or "",
            user_id=row.get("user_id"),
            error=row.get("error"),
            model_name=row.get("model_name"),
            store_only=True,
            total_input_tokens=row.get("total_input_tokens") or 0,
            total_output_tokens=row.get("total_output_tokens") or 0,
            total_tokens=row.get("total_tokens") or 0,
            llm_call_count=row.get("llm_call_count") or 0,
            lead_agent_tokens=row.get("lead_agent_tokens") or 0,
            subagent_tokens=row.get("subagent_tokens") or 0,
            middleware_tokens=row.get("middleware_tokens") or 0,
            token_usage_by_model=row.get("token_usage_by_model") or {},
            message_count=row.get("message_count") or 0,
            last_ai_message=row.get("last_ai_message"),
            first_human_message=row.get("first_human_message"),
            owner_worker_id=row.get("owner_worker_id"),
            evidence_origin=row.get("evidence_origin") or "unknown",
            evidence_agent_id=row.get("evidence_agent_id"),
            lease_expires_at=row.get("lease_expires_at"),
            stop_reason=row.get("stop_reason"),
            goal_verdict=row.get("goal_verdict"),
            idempotency_key=row.get("idempotency_key"),
            idempotency_request=row.get("idempotency_request"),
        )

    async def update_run_completion(self, run_id: str, **kwargs) -> None:
        """Persist token usage and completion data to the backing store."""
        row_recovery_payload: dict[str, Any] | None = None
        record: RunRecord | None = None
        async with self._lock:
            record = self._runs.get(run_id)
            if record is not None and record.ownership_lost:
                logger.warning("Skipped completion persistence for run %s after lease ownership was lost", run_id)
                return
            if self.heartbeat_enabled and self._store is not None:
                if record is None or record.store_only or not self._has_final_terminal_ack(record) or kwargs.get("status") != record.status.value:
                    logger.warning("Skipped completion data without an attributable terminal ack for run %s", run_id)
                    return
                if any(kwargs.get(key) is not None and kwargs[key] != getattr(record, key) for key in ("error", "stop_reason", "goal_verdict")):
                    logger.warning("Skipped completion data that changes the acknowledged outcome for run %s", run_id)
                    return
            if record is not None:
                if record.goal_verdict is not None:
                    # 这回退可以是在瞬态状态存储失败后
                    # 的第一个成功的终端写入。 在同一更
                    # 新中背负判决而不是留下成功缺口。
                    kwargs.setdefault("goal_verdict", copy.deepcopy(record.goal_verdict))
                for key, value in kwargs.items():
                    if key == "status":
                        continue
                    if hasattr(record, key) and value is not None:
                        setattr(record, key, value)
                record.updated_at = _now_iso()
                row_recovery_payload = self._store_put_payload(record, error=kwargs.get("error"))
        if self._store is None:
            return
        if self.heartbeat_enabled:
            if record is None or record.store_only or not self._has_final_terminal_ack(record) or kwargs.get("status") != record.status.value:
                logger.warning("Skipped completion data without an attributable terminal ack for run %s", run_id)
                return
            if not _store_supports_terminal_completion(self._store):
                logger.warning(
                    "Skipped terminal completion metadata for run %s: Store %s must explicitly support require_terminal and owner_worker_id or declare supports_terminal_completion_kwargs on the class defining update_run_completion",
                    run_id,
                    type(self._store).__name__,
                )
                return
            try:
                updated = await self._call_store_with_retry(
                    "update_run_completion",
                    run_id,
                    lambda: self._store.update_run_completion(run_id, require_terminal=True, owner_worker_id=self._worker_id, **kwargs),
                )
                if updated is not True:
                    logger.warning("Terminal completion metadata was not updated for run %s", run_id)
            except Exception:
                logger.warning("Failed to persist terminal completion metadata for run %s", run_id, exc_info=True)
            return
        try:
            updated = await self._call_store_with_retry(
                "update_run_completion",
                run_id,
                lambda: self._store.update_run_completion(run_id, **kwargs),
            )
            if updated is False:
                existing = await self._store.get(run_id)
                requested_status = kwargs.get("status")
                if existing is not None and existing.get("status") == requested_status:
                    if record is not None and requested_status == record.status.value:
                        record.terminal_status_persisted = True
                if existing is not None and existing.get("status") != requested_status:
                    existing_status = existing.get("status")
                    logger.warning(
                        "Run completion update for %s skipped because store row is already at %s",
                        run_id,
                        existing_status,
                    )
                    if existing_status == "error" and record is not None and self.heartbeat_enabled:
                        await self._mark_ownership_lost(
                            record,
                            reason="A peer terminalized the run before completion data was persisted.",
                            require_active=False,
                        )
                    return
                if row_recovery_payload is None:
                    logger.warning("Failed to recreate missing run %s for completion persistence", run_id)
                    return
                if not await self._persist_snapshot_to_store(run_id, row_recovery_payload):
                    return
                recovered = await self._call_store_with_retry(
                    "update_run_completion",
                    run_id,
                    lambda: self._store.update_run_completion(run_id, **kwargs),
                )
                if recovered is False:
                    logger.warning("Run completion update for %s affected no rows after row recreation", run_id)
                    return
            if record is not None and kwargs.get("status") in (None, record.status.value):
                record.terminal_status_persisted = True
        except Exception:
            logger.warning("Failed to persist run completion for %s", run_id, exc_info=True)

    async def update_run_progress(self, run_id: str, **kwargs) -> None:
        """Persist a running token/message snapshot without changing status."""
        should_persist = True
        async with self._lock:
            record = self._runs.get(run_id)
            if record is not None:
                should_persist = record.status == RunStatus.running and not record.ownership_lost
            if record is not None and should_persist:
                for key, value in kwargs.items():
                    if hasattr(record, key) and value is not None:
                        setattr(record, key, value)
                record.updated_at = _now_iso()
        if should_persist and self._store is not None:
            try:
                await self._store.update_run_progress(run_id, **kwargs)
            except Exception:
                logger.warning("Failed to persist run progress for %s", run_id, exc_info=True)

    async def update_finalizing_progress(self, run_id: str, **kwargs) -> None:
        """Persist final fields while the durable row is deliberately active."""
        should_persist = False
        async with self._lock:
            record = self._runs.get(run_id)
            if record is not None and not record.ownership_lost:
                should_persist = record.status not in (RunStatus.pending, RunStatus.running)
                if should_persist:
                    for key, value in kwargs.items():
                        if hasattr(record, key) and value is not None:
                            setattr(record, key, value)
                    record.updated_at = _now_iso()
        if should_persist and self._store is not None:
            try:
                # 本地地位已经被设定为终端，但商店
                # 行故意一直运行到检查点最终确定。
                await self._store.update_run_progress(run_id, **kwargs)
            except Exception:
                logger.warning("Failed to persist finalizing progress for %s", run_id, exc_info=True)

    @staticmethod
    def _validate_evidence_origin(origin: str) -> None:
        if origin not in EVIDENCE_ORIGINS:
            raise ValueError("invalid evidence origin")

    async def seal_completed_evidence(self, run_id: str, receipt) -> bool:
        """Best-effort evidence metadata is independent of business completion."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or record.ownership_lost:
                return False
            owner_worker_id = record.owner_worker_id
        seal = getattr(self._store, "seal_evidence", None)
        if seal is None or owner_worker_id is None:
            return False
        return await seal(run_id, owner_worker_id=owner_worker_id, receipt=receipt)

    async def mark_evidence_partial(self, run_id: str, *, error: str) -> bool:
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or record.ownership_lost:
                return False
            owner_worker_id = record.owner_worker_id
        mark_partial = getattr(self._store, "mark_evidence_partial", None)
        if mark_partial is None or owner_worker_id is None:
            return False
        return await mark_partial(run_id, owner_worker_id=owner_worker_id, error=error)

    async def create(
        self,
        thread_id: str,
        assistant_id: str | None = None,
        *,
        on_disconnect: DisconnectMode = DisconnectMode.cancel,
        metadata: dict | None = None,
        kwargs: dict | None = None,
        multitask_strategy: str = "reject",
        user_id: str | None = None,
        evidence_origin: str = "unknown",
        evidence_agent_id: str | None = None,
    ) -> RunRecord:
        """Create a new pending run and register it.

        Note: this method assumes no active run exists for the thread. It
        persists via ``store.put`` (upsert) rather than the atomic
        ``create_thread_operation_atomic`` primitive, so a concurrent insert for the
        same thread will hit the partial unique index and surface as a
        raw ``IntegrityError`` instead of a ``ConflictError``. Production
        callers should use :meth:`create_or_reject`.
        """
        from deerflow.runtime.assembly_evidence import EVIDENCE_KEY

        self._validate_evidence_origin(evidence_origin)
        run_id = str(uuid.uuid4())
        now = _now_iso()
        user_id = _resolve_record_user_id(user_id)
        lease_expires_at = self._compute_lease_expires_at()
        record = RunRecord(
            run_id=run_id,
            thread_id=thread_id,
            assistant_id=assistant_id,
            status=RunStatus.pending,
            on_disconnect=on_disconnect,
            multitask_strategy=multitask_strategy,
            metadata={key: value for key, value in (metadata or {}).items() if key != EVIDENCE_KEY},
            kwargs=kwargs or {},
            user_id=user_id,
            created_at=now,
            updated_at=now,
            owner_worker_id=self._worker_id,
            lease_expires_at=lease_expires_at,
            evidence_origin=evidence_origin,
            evidence_agent_id=evidence_agent_id,
        )
        async with self._lock:
            self._runs[run_id] = record
            self._index_run_locked(record)
            persisted = False
            try:
                await self._persist_new_run_to_store(record)
                persisted = True
            except Exception:
                logger.warning("Failed to persist run %s; rolled back in-memory record", run_id, exc_info=True)
                raise
            finally:
                # 也涵盖取消，绕道 ``except Exception``.
                if not persisted:
                    self._runs.pop(run_id, None)
                    self._unindex_run_locked(run_id, record.thread_id)
        logger.info("Run created: run_id=%s thread_id=%s", run_id, thread_id)
        return record

    async def get(
        self,
        run_id: str,
        *,
        user_id: str | None = None,
        raise_on_store_error: bool = False,
    ) -> RunRecord | None:
        """Return a run record by ID, or ``None``.

        Args:
            run_id: The run ID to look up.
            user_id: Optional user ID for permission filtering when hydrating from store.
            raise_on_store_error: Propagate store hydration/mapping failures so
                lifecycle callers can distinguish them from a missing run.
        """
        async with self._lock:
            record = self._runs.get(run_id)
        if record is not None:
            return record
        if self._store is None:
            return None
        try:
            row = await self._store.get(run_id, user_id=user_id)
        except Exception:
            if raise_on_store_error:
                raise
            logger.warning("Failed to hydrate run %s from store", run_id, exc_info=True)
            return None
        # 商店等待后重新检查: 当商店呼叫在飞行时，
        # 可能同时创建( ) 插入了记忆记录。
        async with self._lock:
            record = self._runs.get(run_id)
        if record is not None:
            return record
        if row is None:
            return None
        try:
            return self._record_from_store(row)
        except Exception:
            if raise_on_store_error:
                raise
            logger.warning("Failed to map store row for run %s", run_id, exc_info=True)
            return None

    async def aget(
        self,
        run_id: str,
        *,
        user_id: str | None = None,
        raise_on_store_error: bool = False,
    ) -> RunRecord | None:
        """Return a run record by ID, checking the persistent store as fallback.

        Alias for :meth:`get` for backward compatibility.
        """
        return await self.get(
            run_id,
            user_id=user_id,
            raise_on_store_error=raise_on_store_error,
        )

    async def list_by_thread(
        self,
        thread_id: str,
        *,
        user_id: str | None = None,
        limit: int = 100,
        before_created_at: str | None = None,
        before_run_id: str | None = None,
    ) -> list[RunRecord]:
        """Return runs for a given thread, newest first, at most ``limit`` records.

        In-memory runs take precedence only when the same ``run_id`` exists in both
        memory and the backing store. The merged result is then sorted newest-first
        by ``(created_at, run_id)`` and trimmed to ``limit`` (default 100).
        Optional ``before_created_at`` + ``before_run_id`` is a keyset cursor for
        walking older pages; both must be provided together.

        Args:
            thread_id: The thread ID to filter by.
            user_id: Optional user ID for permission filtering when hydrating from store.
            limit: Maximum number of runs to return.
            before_created_at: ISO timestamp of the last run on the previous page.
            before_run_id: Run id of the last run on the previous page.
        """
        before_created_at = _cursor_part(before_created_at)
        before_run_id = _cursor_part(before_run_id)
        if (before_created_at is None) != (before_run_id is None):
            raise ValueError("before_created_at and before_run_id must be provided together")
        if before_created_at is not None:
            try:
                before_created_at = normalize_run_created_at_iso(before_created_at)
                datetime.fromisoformat(before_created_at)
            except ValueError:
                raise ValueError("before_created_at must be an ISO-8601 timestamp") from None

        def _page(records: list[RunRecord]) -> list[RunRecord]:
            return sorted(records, key=lambda record: run_sort_key(record.created_at, record.run_id), reverse=True)[:limit]

        async with self._lock:
            memory_records = [
                record
                for record in self._thread_records_locked(thread_id)
                if record.operation_kind == ThreadOperationKind.run
                and run_is_before_cursor(
                    record.created_at,
                    record.run_id,
                    before_created_at=before_created_at,
                    before_run_id=before_run_id,
                )
            ]
        if self._store is None:
            return _page(memory_records)
        records_by_id = {record.run_id: record for record in memory_records}
        # 查询足够多的行， 既覆盖请求的页面， 也覆盖所有
        # 可能的内存/ 存储重复。 本地记录可能比恒定行长，
        # 因此从存储限制中减去它们就可以隐藏合并前的最
        # 新运行。 仅查询 ``limit`` 仍然会丢失
        # 一个单独的行， 当该页面被重复的本地记录占用时。
        store_limit = limit + len(memory_records)
        store_kwargs: dict[str, Any] = {"user_id": user_id, "limit": store_limit}
        if before_created_at is not None and before_run_id is not None:
            store_kwargs["before_created_at"] = before_created_at
            store_kwargs["before_run_id"] = before_run_id
        try:
            rows = await self._store.list_by_thread(thread_id, **store_kwargs)
        except Exception:
            logger.warning("Failed to hydrate runs for thread %s from store", thread_id, exc_info=True)
            return _page(memory_records)
        for row in rows:
            run_id = row.get("run_id")
            if run_id and run_id not in records_by_id:
                try:
                    records_by_id[run_id] = self._record_from_store(row)
                except Exception:
                    logger.warning("Failed to map store row for run %s", run_id, exc_info=True)
        return _page(list(records_by_id.values()))

    async def list_successful_regenerate_sources(
        self,
        thread_id: str,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ) -> set[str]:
        """Return all source runs superseded by successful regenerations.

        Unlike :meth:`list_by_thread`, this query is intentionally unbounded.
        Current-process records override matching persisted status: a latest
        in-memory failure must not inherit an older successful store snapshot.
        Store failures propagate because supersession filtering is required for
        correct pagination.
        """
        resolved_user_id = resolve_user_id(user_id, method_name="RunManager.list_successful_regenerate_sources")
        async with self._lock:
            memory_records = [record for record in self._thread_records_locked(thread_id) if record.operation_kind == ThreadOperationKind.run and (resolved_user_id is None or record.user_id == resolved_user_id)]

        sources = set(await self._store.list_successful_regenerate_sources(thread_id, user_id=resolved_user_id)) if self._store is not None else set()
        # _thread_records_locked
        # 保留了会话索引的插入顺序。如果应用最古老的到最新
        # 的记录，当多次尝试引用同一源运行时(例如成功后
        # 失败的重试),最近的内记忆再生尝试就具有权威性。
        for record in memory_records:
            source = record.metadata.get("regenerate_from_run_id")
            if not isinstance(source, str) or not source:
                continue
            sources.discard(source)
            if record.status == RunStatus.success:
                sources.add(source)
        return sources

    @staticmethod
    def _record_status_value(record: RunRecord) -> str:
        status = record.status
        return status.value if isinstance(status, RunStatus) else str(status)

    @staticmethod
    def _compute_edit_replay_visibility(records: list[RunRecord]) -> EditReplayVisibility:
        latest_attempt_by_source: dict[str, tuple[str, str]] = {}
        failed_attempts: set[str] = set()
        for record in sorted(records, key=lambda item: item.created_at):
            metadata = record.metadata or {}
            if metadata.get("replay_kind") != "edit":
                continue
            source = metadata.get("regenerate_from_run_id")
            if not isinstance(source, str) or not source:
                continue
            status = RunManager._record_status_value(record)
            latest_attempt_by_source[source] = (record.run_id, status)
            if status in {RunStatus.error.value, RunStatus.timeout.value, RunStatus.interrupted.value}:
                failed_attempts.add(record.run_id)

        hidden_sources: set[str] = set()
        for source, (_, status) in latest_attempt_by_source.items():
            if status in {RunStatus.pending.value, RunStatus.running.value, RunStatus.success.value}:
                hidden_sources.add(source)
        return EditReplayVisibility(
            hidden_source_run_ids=hidden_sources,
            hidden_attempt_run_ids=failed_attempts,
        )

    async def list_edit_replay_visibility(
        self,
        thread_id: str,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ) -> EditReplayVisibility:
        """Return run-id visibility rules for edit-and-rerun attempts.

        Store rows cover reload/multi-worker history. Current-process records
        override the same run ids because they may have newer terminal status
        than the persisted snapshot visible when this query started.
        """
        resolved_user_id = resolve_user_id(user_id, method_name="RunManager.list_edit_replay_visibility")
        records_by_id: dict[str, RunRecord] = {}
        if self._store is not None:
            rows = await self._store.list_edit_regenerate_runs(thread_id, user_id=resolved_user_id)
            for row in rows:
                try:
                    record = self._record_from_store(row)
                except Exception:
                    logger.warning("Failed to map edit replay run row for %s", row.get("run_id"), exc_info=True)
                    continue
                records_by_id[record.run_id] = record

        async with self._lock:
            memory_records = [record for record in self._thread_records_locked(thread_id) if resolved_user_id is None or record.user_id == resolved_user_id]
        for record in memory_records:
            records_by_id[record.run_id] = record

        return self._compute_edit_replay_visibility(list(records_by_id.values()))

    async def try_start(self, run_id: str) -> RunStartOutcome:
        """Transition an uncancelled pending run to running before building the agent."""
        async with self._lock:
            record = self._runs.get(run_id)
        if record is None:
            raise RunStartupError(f"Cannot start unknown run {run_id}")

        async with record.start_lock:
            async with self._lock:
                if record.abort_event.is_set() or record.status != RunStatus.pending:
                    return RunStartOutcome.cancelled

            if self._store is not None:
                try:
                    updated = await self._call_store_with_retry(
                        "start_run",
                        run_id,
                        lambda: self._store.start_run(run_id),
                    )
                except Exception as exc:
                    raise RunStartupError(f"Failed to start run {run_id}: {exc}") from exc
                if updated is False:
                    async with self._lock:
                        if record.status == RunStatus.pending:
                            record.status = RunStatus.interrupted
                            record.terminal_status_persisted = False
                            record.abort_event.set()
                            record.updated_at = _now_iso()
                    return RunStartOutcome.cancelled

            async with self._lock:
                if record.abort_event.is_set() or record.status != RunStatus.pending:
                    restore_status = record.status
                    restore_error = record.error
                    restore_stop_reason = record.stop_reason
                else:
                    record.status = RunStatus.running
                    record.updated_at = _now_iso()
                    logger.info("Run %s -> %s", run_id, RunStatus.running.value)
                    return RunStartOutcome.started

            if self._store is not None:
                await self._persist_status(
                    record,
                    restore_status,
                    error=restore_error,
                    stop_reason=restore_stop_reason,
                )
            return RunStartOutcome.cancelled

    async def fail_start_if_pending(self, run_id: str, *, error: str) -> bool:
        """Mark an admitted run as failed if its worker task could not be attached."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or record.status != RunStatus.pending:
                return False
            record.status = RunStatus.error
            record.terminal_status_persisted = self._store is None
            record.error = error
            record.abort_event.set()
            record.updated_at = _now_iso()

        persisted = await self._persist_status(
            record,
            RunStatus.error,
            error=error,
        )
        async with self._lock:
            if self._runs.get(run_id) is record:
                record.terminal_status_persisted = persisted
        return True

    async def get_many_by_thread(
        self,
        thread_id: str,
        run_ids: set[str],
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ) -> dict[str, RunRecord]:
        """Batch-load selected thread runs with in-memory records preferred."""
        if not run_ids:
            return {}
        resolved_user_id = resolve_user_id(user_id, method_name="RunManager.get_many_by_thread")
        async with self._lock:
            records_by_id = {
                record.run_id: record for record in self._thread_records_locked(thread_id) if record.operation_kind == ThreadOperationKind.run and record.run_id in run_ids and (resolved_user_id is None or record.user_id == resolved_user_id)
            }
        if self._store is None:
            return records_by_id

        remaining = run_ids - records_by_id.keys()
        if not remaining:
            return records_by_id
        try:
            rows = await self._store.get_many_by_thread(thread_id, set(remaining), user_id=resolved_user_id)
        except Exception:
            logger.warning("Failed to batch-hydrate runs for thread %s", thread_id, exc_info=True)
            return records_by_id
        for run_id, row in rows.items():
            if run_id in records_by_id:
                continue
            try:
                records_by_id[run_id] = self._record_from_store(row)
            except Exception:
                logger.warning("Failed to map store row for run %s", run_id, exc_info=True)
        return records_by_id

    async def set_status(
        self,
        run_id: str,
        status: RunStatus,
        *,
        error: str | None = None,
        stop_reason: str | None = None,
        goal_verdict: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> None:
        """Transition a run to a new status."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                logger.warning("set_status called for unknown run %s", run_id)
                return
            if record.ownership_lost:
                logger.warning(
                    "Skipped local status transition to %s for run %s after lease ownership was lost",
                    status.value,
                    run_id,
                )
                return
            proof = record.terminal_commit_proof
            if (
                self.heartbeat_enabled
                and self._store is not None
                and proof is not None
                and proof.status != RunStatus.interrupted
                and self._terminal_outcome(record, status, error=error, stop_reason=stop_reason, goal_verdict=goal_verdict) != proof
            ):
                logger.info("Skipped status change after acknowledged terminal outcome for run %s", run_id)
                return
            record.status = status
            record.updated_at = _now_iso()
            if status not in (RunStatus.pending, RunStatus.running):
                record.terminal_status_revision += 1
                record.terminal_status_persisted = self._store is None
            if error is not None:
                record.error = error
            if stop_reason is not None:
                record.stop_reason = stop_reason
            if goal_verdict is not None:
                record.goal_verdict = copy.deepcopy(goal_verdict)
        if persist:
            persisted = await self._persist_status(record, status, error=error, stop_reason=stop_reason)
            if status not in (RunStatus.pending, RunStatus.running):
                async with self._lock:
                    record.terminal_status_persisted = self._has_final_terminal_ack(record) if self.heartbeat_enabled and self._store is not None else persisted
            if not persisted and self.heartbeat_enabled and status == RunStatus.success and not record.ownership_lost:
                await self._mark_ownership_lost(
                    record,
                    reason="Successful completion could not be confirmed in the durable run store.",
                    require_active=False,
                )
        if record.ownership_lost:
            return
        logger.info("Run %s -> %s", run_id, status.value)

    async def persist_current_status(self, run_id: str) -> bool:
        """Persist the status already staged on the in-memory run record."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                logger.warning("persist_current_status called for unknown run %s", run_id)
                return False
            status = record.status
            error = record.error
            stop_reason = record.stop_reason
        persisted = await self._persist_status(record, status, error=error, stop_reason=stop_reason)
        if status not in (RunStatus.pending, RunStatus.running):
            async with self._lock:
                record.terminal_status_persisted = self._has_final_terminal_ack(record) if self.heartbeat_enabled and self._store is not None else persisted
        if not persisted and self.heartbeat_enabled and status == RunStatus.success and not record.ownership_lost:
            await self._mark_ownership_lost(
                record,
                reason="Successful completion could not be confirmed in the durable run store.",
                require_active=False,
            )
        return persisted

    async def set_status_if_not_cancelled(
        self,
        run_id: str,
        status: RunStatus,
        *,
        error: str | None = None,
        stop_reason: str | None = None,
        goal_verdict: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> str | None:
        """Set a terminal status unless a durable cancellation won first."""
        if not persist or not self.heartbeat_enabled or self._store is None:
            await self.set_status(
                run_id,
                status,
                error=error,
                stop_reason=stop_reason,
                goal_verdict=goal_verdict,
                persist=persist,
            )
            return None

        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or record.store_only or record.ownership_lost:
                return None
            outcome = self._terminal_outcome(record, status, error=error, stop_reason=stop_reason, goal_verdict=goal_verdict)
            if self._has_terminal_ack(record, outcome):
                return None
            if record.terminal_commit_proof is not None and record.terminal_commit_proof.status != RunStatus.interrupted:
                return None
        try:
            result = await self._terminal_operation(
                record,
                outcome,
                lambda: self._call_store_with_retry(
                    "finalize_if_not_cancelled",
                    run_id,
                    lambda: self._store.finalize_if_not_cancelled(
                        run_id,
                        status=status.value,
                        error=outcome.error,
                        stop_reason=outcome.stop_reason,
                        owner_worker_id=self._worker_id,
                        **({"goal_verdict": copy.deepcopy(outcome.goal_verdict)} if outcome.goal_verdict is not None else {}),
                    ),
                ),
                cas=True,
            )
        except asyncio.CancelledError:
            await self._fence_unconfirmed_terminal(record)
            raise
        except Exception as exc:
            logger.warning(
                "Unconfirmed terminal finalization for run %s (%s); heartbeat RunStore.finalize_if_not_cancelled must support owner_worker_id and atomically enforce a live owner lease",
                run_id,
                type(exc).__name__,
            )
            await self._fence_unconfirmed_terminal(record)
            return None
        if result.finalized is True:
            return None
        if result.cancel_action is not None:
            record.abort_action = result.cancel_action
            record.abort_event.set()
            return result.cancel_action
        # 被拒绝 CAS 的人从未通过较弱的地位/完成路径重新受审。
        await self._fence_unconfirmed_terminal(record)
        return None

    async def set_finalizing(self, run_id: str, finalizing: bool) -> None:
        """Mark whether a run is performing post-cancel cleanup."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                logger.warning("set_finalizing called for unknown run %s", run_id)
                return
            record.finalizing = finalizing
            record.updated_at = _now_iso()

    async def wait_for_prior_finalizing(
        self,
        thread_id: str,
        run_id: str,
        *,
        poll_interval: float = 0.01,
        abort_event: asyncio.Event | None = None,
    ) -> None:
        """Wait until older same-thread runs have finished post-cancel cleanup."""
        while True:
            async with self._lock:
                found_current = False
                prior_finalizing = False
                for record in self._thread_records_locked(thread_id):
                    if record.run_id == run_id:
                        found_current = True
                        break
                    if record.finalizing:
                        prior_finalizing = True

                if not found_current or not prior_finalizing:
                    return

            if abort_event is None:
                await asyncio.sleep(poll_interval)
                continue
            try:
                await asyncio.wait_for(abort_event.wait(), timeout=poll_interval)
            except TimeoutError:
                continue
            return

    async def has_later_run(self, thread_id: str, run_id: str) -> bool:
        """Return whether a newer in-memory run has been admitted for the thread."""
        async with self._lock:
            seen_current = False
            for record in self._thread_records_locked(thread_id):
                if record.run_id == run_id:
                    seen_current = True
                    continue
                if seen_current:
                    return True
        return False

    async def has_later_started_run(self, thread_id: str, run_id: str) -> bool:
        """Return whether a newer same-thread run may have already advanced state."""
        async with self._lock:
            seen_current = False
            for record in self._thread_records_locked(thread_id):
                if record.run_id == run_id:
                    seen_current = True
                    continue
                if seen_current and (record.status != RunStatus.pending or record.finalizing):
                    return True
        return False

    async def _persist_model_name(self, run_id: str, model_name: str | None) -> None:
        """Best-effort persist model_name update to the backing store."""
        if self._store is None:
            return
        try:
            await self._call_store_with_retry(
                "update_model_name",
                run_id,
                lambda: self._store.update_model_name(run_id, model_name),
            )
        except Exception:
            logger.warning("Failed to persist model_name update for run %s", run_id, exc_info=True)

    async def record_assembly_evidence(self, run_id: str, evidence: dict) -> None:
        """Publish only host assembly evidence, once, before execution."""
        from deerflow.runtime.assembly_evidence import EVIDENCE_KEY

        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or evidence.get("run_id") != run_id or evidence.get("thread_id") != record.thread_id:
                raise ValueError("Assembly/run binding mismatch")
            if EVIDENCE_KEY in record.metadata:
                if record.metadata[EVIDENCE_KEY] != evidence:
                    raise ValueError("Run assembly evidence is immutable")
                return
            record.metadata = {**record.metadata, EVIDENCE_KEY: copy.deepcopy(evidence)}
            if not await self._persist_to_store(record):
                record.metadata.pop(EVIDENCE_KEY, None)
                raise RuntimeError("Unable to persist assembly evidence")

    async def update_model_name(self, run_id: str, model_name: str | None) -> None:
        """Update the model name for a run."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                logger.warning("update_model_name called for unknown run %s", run_id)
                return
            record.model_name = model_name
            record.updated_at = _now_iso()
        await self._persist_model_name(run_id, model_name)
        logger.info("Run %s model_name=%s", run_id, model_name)

    async def _request_durable_cancel(
        self,
        run_id: str,
        *,
        action: str,
    ) -> tuple[CancelOutcome, str | None]:
        """Record cancellation and return the first action that won."""
        if self._store is None:
            return CancelOutcome.unknown, None
        try:
            winning_action = await self._call_store_with_retry(
                "request_cancel",
                run_id,
                lambda: self._store.request_cancel(run_id, action=action),
            )
        except NotImplementedError:
            # 保留在旧安全行为上持久取消之前的
            # 第三方商店，而不是假装业主被通知。
            logger.info(
                "Run store does not support cross-worker cancellation for run %s",
                run_id,
            )
            return CancelOutcome.lease_valid_elsewhere, None
        except Exception:
            logger.warning(
                "Failed to persist cancellation request for run %s",
                run_id,
                exc_info=True,
            )
            return CancelOutcome.unknown, None

        if winning_action is not None:
            logger.info(
                "Run %s cancellation requested (requested=%s,winner=%s)",
                run_id,
                action,
                winning_action,
            )
            return CancelOutcome.requested, winning_action

        # 完成可能赢得了呼叫者阅读和被守望取消
        # UPDATE 之间的比赛。 重读后 API 报
        # 告说，准确的终端结果而不是声称请求被接受。
        try:
            fresh = await self._store.get(run_id)
        except Exception:
            fresh = None
        if fresh is None:
            return CancelOutcome.unknown, None
        if fresh.get("status") not in ("pending", "running"):
            return CancelOutcome.not_cancellable, None
        # 遗产/部分存储执行可能会在主人还活着
        # 时拒绝请求。 保存以前的租赁冲突信号。
        return CancelOutcome.lease_valid_elsewhere, None

    async def _request_remote_cancel(
        self,
        run_id: str,
        *,
        action: str,
    ) -> CancelOutcome:
        """Record cancellation for a run whose task belongs to another worker."""
        outcome, _ = await self._request_durable_cancel(
            run_id,
            action=action,
        )
        return outcome

    async def _signal_local_cancel(
        self,
        run_id: str,
        *,
        action: str,
    ) -> None:
        """Set process-local abort state without status persistence or cleanup."""
        async with self._lock:
            record = self._runs.get(run_id)
            if record is None or (record.status not in (RunStatus.pending, RunStatus.running) and not self._awaits_terminal_commit(record)) or record.abort_event.is_set():
                return

            record.abort_action = action
            record.abort_event.set()
            task_active = record.task is not None and not record.task.done()
            record.finalizing = task_active
            record.rollback_finalization_pending = action == "rollback" and task_active
            if task_active and record.status == RunStatus.running:
                record.task.cancel()
        logger.info("Run %s cancellation signalled locally (action=%s)", run_id, action)

    async def request_fenced_cancel(self, run_id, *, execution_fence, user_id):
        """Persist cancellation under the extension epoch; the run owner consumes it."""
        import inspect

        if not self.heartbeat_enabled or self._store is None or "execution_fence" not in inspect.signature(self._store.request_cancel).parameters:
            raise RunIdempotencyUnsupported("The configured RunStore does not support fenced cancellation")
        record = await self.get(run_id, user_id=user_id)
        if record is None:
            raise ConflictError("Run unavailable")
        await self._store.request_cancel(run_id, action="interrupt", execution_fence=execution_fence, user_id=user_id)

    async def cancel(self, run_id: str, *, action: str = "interrupt") -> CancelOutcome:
        """Request cancellation of a run.

        When the call lands on the owning worker the run is cancelled
        locally as before (in-memory abort + status persisted to store).

        When the call lands on a non-owning worker in a multi-worker
        deployment with heartbeat enabled:

        - **Lease expired** — the run's lease has passed the grace
          threshold, so this worker takes ownership and marks it as
          ``error``.  The owning worker is assumed dead (its heartbeat
          stopped renewing).

        - **Lease still valid** — durably records the cancellation action.
          The owner observes it on its next heartbeat and performs the same
          local abort/finalization path as a directly-routed request.

        In single-worker mode (``heartbeat_enabled=False``) store-only
        hydrated runs that aren't in-memory return ``not_active_locally``,
        preserving the original 409 behaviour.

        Args:
            run_id: The run ID to cancel.
            action: ``"interrupt"`` keeps checkpoint, ``"rollback"``
                    reverts to pre-run state.

        Returns:
            A :class:`CancelOutcome` enum describing what happened.
        """
        # ------------------------------------------------------------------
        # 地方道——这个工人拥有"跑入记忆".
        # ------------------------------------------------------------------
        async with self._lock:
            record = self._runs.get(run_id)
            if record is not None:
                if record.status == RunStatus.interrupted:
                    return CancelOutcome.cancelled  # idempotent
                if record.status not in (RunStatus.pending, RunStatus.running) and not record.scheduled_goal_cleanup_pending and (not self.heartbeat_enabled or self._store is None):
                    return CancelOutcome.not_cancellable

        durable_cancel_won = False
        if record is not None and self.heartbeat_enabled and self._store is not None:
            outcome, winning_action = await self._request_durable_cancel(
                run_id,
                action=action,
            )
            if outcome == CancelOutcome.requested:
                action = winning_action or action
                durable_cancel_won = True
            elif outcome == CancelOutcome.unknown:
                logger.warning(
                    "Proceeding with local cancellation for run %s after durable cancel persistence failed",
                    run_id,
                )
            elif outcome != CancelOutcome.lease_valid_elsewhere:
                return outcome

        async with self._lock:
            record = self._runs.get(run_id)
            if record is not None:
                if record.status == RunStatus.interrupted or record.abort_event.is_set():
                    return CancelOutcome.cancelled
                if record.status not in (RunStatus.pending, RunStatus.running) and not record.scheduled_goal_cleanup_pending:
                    return CancelOutcome.cancelled if durable_cancel_won else CancelOutcome.not_cancellable
                record.abort_action = action
                record.abort_event.set()
                task_active = record.task is not None and not record.task.done()
                record.finalizing = task_active
                record.rollback_finalization_pending = action == "rollback" and task_active
                if task_active and record.status == RunStatus.running:
                    record.task.cancel()
                record.status = RunStatus.interrupted
                record.terminal_status_persisted = self._store is None
                record.updated_at = _now_iso()

        # 锁外坚持不懈所以店里电话不会阻止其他的变异
        if record is not None:
            if record.scheduled_goal_cleanup_pending:
                # 工人必须移除预定目标， 才能释放真正
                # 的持久槽。 中止/ 请求状态已经记录
                # 了取消。 普通运行会保持即时持久性。
                return CancelOutcome.cancelled
            persisted = await self._persist_status(record, RunStatus.interrupted)
            async with self._lock:
                if self._runs.get(run_id) is record:
                    record.terminal_status_persisted = self._has_final_terminal_ack(record) if self.heartbeat_enabled and self._store is not None else persisted
            if not persisted and self._store is not None:
                # ``_persist_status`` 已在内部取取取 ``existing``;
                # 重新检查商店， 看看是否同行收购将行翻到 ``error``,
                # 介于我们内部取消和被看守的 ``update_status``
                # 之间。 如果是的话， 表面
                # ``taken_over`` 客户端会看到一个与商店一致的状态。
                try:
                    existing = await self._store.get(run_id)
                except Exception:
                    existing = None
                if existing is not None and existing.get("status") == "error":
                    # 内膜 ``record.status`` 仍然是
                    # ``interrupted`` (上锁下放),
                    # 而店行是 ``error``. 这种瞬间地的沉
                    # 闷是无害的: ``_persist_status``
                    # 守将防止后期的收尾书写被覆盖，店是"店".
                    # 权威来源，供后续读取。
                    logger.info("Run %s local cancel superseded by peer takeover", run_id)
                    return CancelOutcome.taken_over
            logger.info("Run %s cancelled (action=%s)", run_id, action)
            return CancelOutcome.cancelled

        if durable_cancel_won:
            return CancelOutcome.cancelled

        # ------------------------------------------------------------------
        # 非本地路径——没有内存记录，必须查询商店。
        # ------------------------------------------------------------------

        if not self.heartbeat_enabled:
            return CancelOutcome.not_active_locally

        if self._store is None:
            return CancelOutcome.unknown

        try:
            row = await self._store.get(run_id)
        except Exception:
            logger.warning("Failed to fetch run %s from store during cancel", run_id, exc_info=True)
            return CancelOutcome.unknown

        if row is None:
            return CancelOutcome.unknown

        store_status = row.get("status")
        if store_status == "interrupted":
            return CancelOutcome.requested
        if store_status not in ("pending", "running"):
            return CancelOutcome.not_cancellable

        grace_seconds = self.grace_seconds
        lease_expires_at: str | None = row.get("lease_expires_at")

        if not is_lease_expired(lease_expires_at, grace_seconds=grace_seconds):
            return await self._request_remote_cancel(run_id, action=action)

        take_over_msg = f"Run reclaimed by worker {self._worker_id}: the owning worker ({row.get('owner_worker_id') or 'unknown'}) stopped renewing its lease and is presumed dead."
        try:
            taken = await self._call_store_with_retry(
                "claim_for_takeover",
                run_id,
                lambda: self._store.claim_for_takeover(
                    run_id,
                    grace_seconds=grace_seconds,
                    error=take_over_msg,
                    # 假设业主已经死亡，因此跨工人消费者唯一
                    # 的活性边缘是耐用行。 将收购标记为定期
                    # 孤儿康复。没有这个停止的理由 SSE
                    # / `wait` 用户在心跳上永远活
                    # 过崩溃的业主循环(他们的回退要求它).
                    stop_reason=ORPHAN_RECOVERY_STOP_REASON,
                ),
            )
        except Exception:
            logger.warning("Take-over claim for run %s failed with exception", run_id, exc_info=True)
            return CancelOutcome.unknown

        if taken:
            if self._recovery_terminal_publisher is not None:
                target = self._recovery_terminal_publisher.authorize_takeover(
                    claimed=taken,
                    thread_id=row["thread_id"],
                    run_id=run_id,
                    user_id=row.get("user_id"),
                    operation_kind=row.get("operation_kind", "run"),
                )
                if target is not None:
                    await self._recovery_terminal_publisher.publish(target)
            logger.warning("Run %s taken over by worker %s (action=%s)", run_id, self._worker_id, action)
            return CancelOutcome.taken_over

        # 条件 UPDATE 匹配 0行。有两个原因:
        #   (a) 业主续签租约继续提出取消申请。
        #   (b) 排到我们读到索赔之间(运行完成，或
        #       另一名工人已经接管) —— not_cancellable
        #       或 taken_over。
        # 复读以分相。
        try:
            fresh = await self._store.get(run_id)
        except Exception:
            fresh = None
        if fresh is None:
            return CancelOutcome.unknown
        fresh_status = fresh.get("status")
        if fresh_status not in ("pending", "running"):
            if fresh_status == "error":
                logger.info("Run %s takeover lost to another worker already at error", run_id)
                return CancelOutcome.taken_over
            return CancelOutcome.not_cancellable
        # 排行仍在活动——租借权人续租，同时收购竞相进
        # 行。 通知该地主，而不是暴露出路由为409.
        return await self._request_remote_cancel(run_id, action=action)

    def _compute_lease_expires_at(self) -> str | None:
        """Return the lease expiry ISO timestamp for a freshly created run.

        Returns ``None`` when heartbeat is disabled (single-worker mode) so
        reconciliation treats crashed runs as orphans (NULL lease) and
        reclaims them immediately, preserving pre-ownership behaviour.
        Multi-worker deployments enable heartbeat, which opts in to leases.
        """
        if self._run_ownership_config is None:
            return None
        if not self._run_ownership_config.heartbeat_enabled:
            return None
        lease_seconds = self._run_ownership_config.lease_seconds
        return (datetime.now(UTC) + timedelta(seconds=lease_seconds)).isoformat()

    async def create_or_reject(
        self,
        thread_id: str,
        assistant_id: str | None = None,
        *,
        on_disconnect: DisconnectMode = DisconnectMode.cancel,
        metadata: dict | None = None,
        kwargs: dict | None = None,
        multitask_strategy: str = "reject",
        model_name: str | None = None,
        user_id: str | None = None,
        idempotency_key: str | None = None,
        evidence_origin: str = "unknown",
        evidence_agent_id: str | None = None,
        idempotency_request: dict[str, Any] | None = None,
        run_id: str | None = None,
        execution_fence=None,
    ) -> RunRecord:
        """Atomically admit a normal agent run for a thread."""
        return await self._admit_thread_operation(
            thread_id,
            assistant_id,
            operation_kind=ThreadOperationKind.run,
            on_disconnect=on_disconnect,
            metadata=metadata,
            kwargs=kwargs,
            multitask_strategy=multitask_strategy,
            model_name=model_name,
            user_id=user_id,
            idempotency_key=idempotency_key,
            evidence_origin=evidence_origin,
            evidence_agent_id=evidence_agent_id,
            idempotency_request=idempotency_request,
            run_id=run_id,
            execution_fence=execution_fence,
        )

    async def _close_cancelled_admission(self, record: RunRecord) -> None:
        """Terminalize an unseen replacement and confirm its durable state."""
        await self.cancel(record.run_id)
        if self._store is None or (self.heartbeat_enabled and record.ownership_lost):
            return

        stored = await self._call_store_with_retry(
            "verify cancelled admission",
            record.run_id,
            lambda: self._store.get(record.run_id, user_id=record.user_id),
        )
        active_statuses = (RunStatus.pending.value, RunStatus.running.value)
        if stored is not None and stored.get("status") in active_statuses:
            # `_persist_status` 是刻意地最好
            # 的。这一补偿路径需要严格的第二次尝试 CAS,因
            # 为打听者从未收到记录，而且返回后工人也不能附加。
            # 端口过渡胜出 CAS,保留在下。
            if self.heartbeat_enabled:
                await self._persist_status(record, RunStatus.interrupted)
                if record.ownership_lost:
                    return
            else:
                await self._call_store_with_retry(
                    "terminalize cancelled admission",
                    record.run_id,
                    lambda: self._store.update_status(record.run_id, RunStatus.interrupted.value),
                )
            stored = await self._call_store_with_retry(
                "verify terminal cancelled admission",
                record.run_id,
                lambda: self._store.get(record.run_id, user_id=record.user_id),
            )
            if stored is not None and stored.get("status") in active_statuses:
                raise RuntimeError(f"Cancelled admission {record.run_id} remains active in the run store")

        if stored is None:
            async with self._lock:
                if self._runs.get(record.run_id) is record:
                    self._runs.pop(record.run_id, None)
                    self._unindex_run_locked(record.run_id, record.thread_id)
            return

        stored_status = RunStatus(stored.get("status") or RunStatus.pending.value)
        async with self._lock:
            if self._runs.get(record.run_id) is record:
                record.status = stored_status
                record.terminal_status_persisted = stored_status not in (
                    RunStatus.pending,
                    RunStatus.running,
                )
                record.error = stored.get("error")
                record.stop_reason = stored.get("stop_reason")
                record.updated_at = _now_iso()

    async def _admit_thread_operation(
        self,
        thread_id: str,
        assistant_id: str | None = None,
        *,
        operation_kind: ThreadOperationKind,
        on_disconnect: DisconnectMode = DisconnectMode.cancel,
        metadata: dict | None = None,
        kwargs: dict | None = None,
        multitask_strategy: str = "reject",
        model_name: str | None = None,
        user_id: str | None = None,
        idempotency_key: str | None = None,
        evidence_origin: str = "unknown",
        evidence_agent_id: str | None = None,
        idempotency_request: dict[str, Any] | None = None,
        run_id: str | None = None,
        execution_fence=None,
    ) -> RunRecord:
        """Atomically check for inflight runs and create a new one.

        For ``reject`` strategy, raises ``ConflictError`` if thread
        already has a pending/running run.  For ``interrupt``/``rollback``,
        cancels inflight runs before creating.

        Lock ordering invariant: the local ``self._lock`` is held across
        the local check, the store insert, and the local register, so the
        store insert can never succeed while a same-worker ConflictError
        is about to fire (which would leak a pending row in the store).
        Cross-process contention is resolved at the store level via a
        partial unique index on ``(thread_id) WHERE status IN
        ('pending','running')``.
        """
        from deerflow.runtime.assembly_evidence import EVIDENCE_KEY

        self._validate_evidence_origin(evidence_origin)
        run_id = run_id or str(uuid.uuid4())
        now = _now_iso()
        # 在下面的幂等性检查之前，先解决它与所储存的行的比较。
        user_id = _resolve_record_user_id(user_id)

        _supported_strategies = ("reject", "interrupt", "rollback")
        if multitask_strategy not in _supported_strategies:
            raise UnsupportedStrategyError(f"Multitask strategy '{multitask_strategy}' is not yet supported. Supported strategies: {', '.join(_supported_strategies)}")

        lease_expires_at = self._compute_lease_expires_at()
        grace_seconds = self._run_ownership_config.grace_seconds if self._run_ownership_config else 10

        if execution_fence is not None and (self._store is None or not _store_accepts_idempotency_parameter(self._store, "execution_fence") or multitask_strategy != "reject"):
            raise RunIdempotencyUnsupported("The configured RunStore does not support execution fencing")

        interrupted_records: list[RunRecord] = []
        record = RunRecord(
            run_id=run_id,
            thread_id=thread_id,
            assistant_id=assistant_id,
            status=RunStatus.pending,
            on_disconnect=on_disconnect,
            operation_kind=operation_kind,
            multitask_strategy=multitask_strategy,
            metadata={key: value for key, value in (metadata or {}).items() if key != EVIDENCE_KEY},
            kwargs=kwargs or {},
            user_id=user_id,
            created_at=now,
            updated_at=now,
            model_name=model_name,
            owner_worker_id=self._worker_id,
            lease_expires_at=lease_expires_at,
            idempotency_key=idempotency_key,
            evidence_origin=evidence_origin,
            evidence_agent_id=evidence_agent_id,
            idempotency_request=idempotency_request,
        )

        async with self._lock:
            if idempotency_key is not None and execution_fence is None:
                for existing in self._runs.values():
                    if existing.idempotency_key != idempotency_key:
                        continue
                    if existing.thread_id != thread_id or existing.user_id != user_id:
                        raise RunIdempotencyKeyMismatch("Run idempotency key resolved to a different thread or user")
                    existing.idempotency_reused = True
                    return existing

            def reuse_idempotent_run(conflict: RunIdempotencyConflict) -> RunRecord:
                # 本地保存的这把钥匙的记录已经返回上面，
                # 所以相冲突的行属于同行或该工人清理过的
                # 跑步。 返回只存储的控件而不登记: 这里
                # 没有任何记录可以最终完成或清理， 因此
                # 注册的复制件会保持其录入时间状态， 拒绝
                # 后期的会话录取，并阴影持久行为得
                # 到(),取消(),以及孤儿调节。
                existing = self._record_from_store(conflict.existing)
                if existing.thread_id != thread_id or existing.user_id != user_id:
                    raise RunIdempotencyKeyMismatch("Run idempotency key resolved to a different thread or user") from conflict
                existing.idempotency_reused = True
                return existing

            # 1) 本地飞行检查(同工卫。跨工
            #    是下方商店的部分独特指数).
            local_inflight = [r for r in self._thread_records_locked(thread_id) if r.status in (RunStatus.pending, RunStatus.running) or r.finalizing or r.scheduled_goal_cleanup_pending]

            if any(r.scheduled_goal_cleanup_pending for r in local_inflight):
                raise ConflictError(f"Thread {thread_id} has a scheduled goal awaiting finalization")

            if multitask_strategy in ("interrupt", "rollback") and any(record.operation_kind != ThreadOperationKind.run for record in local_inflight):
                raise ConflictError(f"Thread {thread_id} has an active checkpoint write")

            if multitask_strategy == "reject" and local_inflight:
                raise ConflictError(f"Thread {thread_id} already has an active run")

            if multitask_strategy in ("interrupt", "rollback") and local_inflight:
                logger.info(
                    "Preparing to cancel %d inflight run(s) on thread %s (strategy=%s)",
                    len(local_inflight),
                    thread_id,
                    multitask_strategy,
                )

            # 2) 坚持在仍然持有本地锁时存储，
            #    该商店是跨进程原子化的真理源。
            if self._store is not None:
                if idempotency_request is not None and not _store_accepts_idempotency_parameter(self._store, "idempotency_request"):
                    raise RunIdempotencyUnsupported("The configured RunStore does not support keyed resume idempotency")
                if idempotency_key is not None and not _store_accepts_idempotency_parameter(self._store, "idempotency_key"):
                    raise RunIdempotencyUnsupported("The configured RunStore does not support keyed run idempotency")
                if multitask_strategy == "reject":
                    create_kwargs = {
                        "run_id": run_id,
                        "thread_id": thread_id,
                        "owner_worker_id": self._worker_id,
                        "lease_expires_at": lease_expires_at,
                        "operation_kind": operation_kind.value,
                        "multitask_strategy": "reject",
                        "assistant_id": assistant_id,
                        "user_id": user_id,
                        "model_name": model_name,
                        "metadata": metadata,
                        "kwargs": kwargs,
                        "created_at": now,
                        "grace_seconds": grace_seconds,
                    }
                    if execution_fence is not None:
                        create_kwargs["execution_fence"] = execution_fence
                    if idempotency_key is not None:
                        create_kwargs["idempotency_key"] = idempotency_key
                    if evidence_origin != "unknown":
                        create_kwargs["evidence_origin"] = evidence_origin
                    if evidence_agent_id is not None:
                        create_kwargs["evidence_agent_id"] = evidence_agent_id
                    if idempotency_request is not None:
                        create_kwargs["idempotency_request"] = idempotency_request
                    try:
                        await self._call_store_with_retry(
                            "create_thread_operation_atomic",
                            run_id,
                            lambda: self._store.create_thread_operation_atomic(**create_kwargs),
                        )
                    except RunIdempotencyConflict as exc:
                        return reuse_idempotent_run(exc)
                    except ConflictError:
                        raise
                    except Exception as exc:
                        if _is_unique_violation(exc):
                            raise ConflictError(f"Thread {thread_id} already has an active run") from exc
                        raise
                else:
                    create_kwargs = {
                        "run_id": run_id,
                        "thread_id": thread_id,
                        "owner_worker_id": self._worker_id,
                        "lease_expires_at": lease_expires_at,
                        "operation_kind": operation_kind.value,
                        "multitask_strategy": multitask_strategy,
                        "assistant_id": assistant_id,
                        "user_id": user_id,
                        "model_name": model_name,
                        "metadata": metadata,
                        "kwargs": kwargs,
                        "created_at": now,
                        "grace_seconds": grace_seconds,
                    }
                    if idempotency_key is not None:
                        create_kwargs["idempotency_key"] = idempotency_key
                    if evidence_origin != "unknown":
                        create_kwargs["evidence_origin"] = evidence_origin
                    if evidence_agent_id is not None:
                        create_kwargs["evidence_agent_id"] = evidence_agent_id
                    if idempotency_request is not None:
                        create_kwargs["idempotency_request"] = idempotency_request
                    # 中断/倒转:在一事务中插入储存方索赔+。如果另一个工人在我
                    # 们 SELECT FOR UPDATE 和 INSERT 之
                    # 间与我们竞争，则在 IntegrityError 上重试。
                    max_retries = 3
                    for attempt in range(max_retries):
                        try:
                            await self._atomic_replacement(
                                local_inflight,
                                multitask_strategy,
                                lambda: self._call_store_with_retry(
                                    "create_thread_operation_atomic",
                                    run_id,
                                    lambda: self._store.create_thread_operation_atomic(**create_kwargs),
                                ),
                            )
                            break
                        except RunIdempotencyConflict as exc:
                            return reuse_idempotent_run(exc)
                        except Exception as exc:
                            is_unique = _is_unique_violation(exc)
                            if is_unique and attempt + 1 < max_retries:
                                continue
                            if is_unique:
                                # 重复了独特的违法行为——表面为
                                # ConflictError,以与拒绝分支的合
                                # 同相匹配(409,不是500),同样的根
                                # 本原因:另一个工人为此赢得了比赛会话。
                                raise ConflictError(f"Thread {thread_id} already has an active run") from exc
                            raise
                    # ``create_thread_operation_atomic``
                    # 已经标记了任何声称的商店
                    # 行被中断在同一行事务。它们不需要额外的商店作文。

            # 3) 现在才安全地在当地注册——存储插入成功。
            self._runs[run_id] = record
            self._index_run_locked(record)
            self._arm_lease_deadline(record)

            # 4) 取消本地的内存飞行( 中断/ 倒转)。
            #    存储端对应器已经在步骤 2 中被取消。
            if self._store is None and multitask_strategy in ("interrupt", "rollback"):
                for r in local_inflight:
                    if r.finalizing:
                        continue
                    r.abort_action = multitask_strategy
                    r.abort_event.set()
                    task_active = r.task is not None and not r.task.done()
                    r.finalizing = task_active
                    if task_active:
                        r.task.cancel()
                    r.status = RunStatus.interrupted
                    r.terminal_status_persisted = self._store is None
                    r.updated_at = now
                    interrupted_records.append(r)

        # 锁外: 本地取消运行时持续中断状
        # 态。 存储侧请求行已经定稿。 此
        # 时取消发生在替换被允许后， 关闭
        # 到向呼叫者传播取消之前的新运行。
        try:
            # 保留录取取消边界，而不重复
            # 原子已经承认的终端写法事务。
            await asyncio.sleep(0)
            for interrupted_record in interrupted_records:
                persisted = await self._persist_status(
                    interrupted_record,
                    RunStatus.interrupted,
                )
                async with self._lock:
                    if self._runs.get(interrupted_record.run_id) is interrupted_record:
                        interrupted_record.terminal_status_persisted = persisted
        except asyncio.CancelledError:
            cleanup = asyncio.create_task(self._close_cancelled_admission(record))
            cleanup.set_name(f"deerflow-close-cancelled-admission-{record.run_id}")
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    pass
                except Exception:
                    break
            try:
                cleanup.result()
            except asyncio.CancelledError:
                logger.error("Cancelled admission cleanup task was itself cancelled for run %s", record.run_id)
            except Exception:
                logger.exception("Failed to close run %s after admission was cancelled", record.run_id)
            raise

        logger.info("Run created: run_id=%s thread_id=%s", run_id, thread_id)
        return record

    @asynccontextmanager
    async def reserve_thread_operation(
        self,
        thread_id: str,
        *,
        kind: ThreadOperationKind,
        user_id: str | None = None,
    ) -> AsyncIterator[None]:
        """Hold exclusive durable admission for a non-run thread operation.

        The reservation is a short-lived pending row, so the same durable
        uniqueness constraint used by ``create_or_reject`` closes both sides of
        the race across Gateway workers.
        """
        if kind == ThreadOperationKind.run:
            raise ValueError("Normal runs must be admitted with create_or_reject()")
        record = await self._admit_thread_operation(
            thread_id,
            operation_kind=kind,
            multitask_strategy="reject",
            user_id=user_id,
        )
        try:
            reservation_task = asyncio.current_task()
            if reservation_task is None:
                raise RuntimeError("Thread operation reservation requires an active asyncio task")
            lease_lost = True
            async with self._lock:
                if self._runs.get(record.run_id) is record:
                    record.task = reservation_task
                    lease_lost = record.abort_event.is_set()
            if lease_lost:
                raise asyncio.CancelledError()
            yield
        except asyncio.CancelledError:
            if record.abort_event.is_set():
                raise ConflictError(f"Thread {thread_id} reservation lease was lost") from None
            raise
        finally:
            try:
                if self._store is not None:
                    try:
                        await self._call_store_with_retry(
                            "release thread operation",
                            record.run_id,
                            lambda: self._store.delete_thread_operation(record.run_id, user_id=record.user_id),
                        )
                    except Exception:
                        logger.warning(
                            "Failed to release persisted thread operation %s; leaving it for orphan reconciliation",
                            record.run_id,
                            exc_info=True,
                        )
            finally:
                async with self._lock:
                    removed = self._runs.pop(record.run_id, None)
                    if removed is not None:
                        self._unindex_run_locked(record.run_id, removed.thread_id)

    async def reconcile_orphaned_inflight_runs(
        self,
        *,
        error: str,
        before: str | None = None,
        stop_reason: str | None = None,
    ) -> list[RunRecord]:
        """Mark persisted active runs as failed when their lease has expired.

        In multi-worker deployments (Postgres), a run owned by Worker A that
        still shows ``pending`` / ``running`` after its lease expired means
        Worker A crashed or was partitioned. This worker (B) can safely claim
        and error it out because the lease was not renewed.

        Rows with a still-valid lease are skipped — they belong to another live
        worker. Rows with a NULL lease (pre-ownership data) are reclaimed as
        well, matching the original single-worker recovery behaviour. The
        candidate scan is only an optimization: each row is claimed with a
        lease-aware conditional update so a heartbeat renewal after the scan
        always wins over reconciliation.
        """
        if self._store is None:
            return []
        grace_seconds = self._run_ownership_config.grace_seconds if self._run_ownership_config else 10
        recover_evidence = getattr(self._store, "recover_unsealed_evidence", None)
        if callable(recover_evidence):
            try:
                evidence_before = before or _now_iso()
                while True:
                    async with self._lock:
                        local_finalizing = tuple(r.run_id for r in self._runs.values() if not r.ownership_lost and (r.finalizing or (r.task is not None and not r.task.done())))
                    recovered_count = await self._call_store_with_retry(
                        "recover_unsealed_evidence",
                        "*",
                        lambda: recover_evidence(before=evidence_before, grace_seconds=grace_seconds, exclude_run_ids=local_finalizing),
                    )
                    # 启动时也排出:单工模式没有心跳。
                    if not recovered_count:
                        break
            except Exception:
                # 证据的提供不得妨碍正常运行的恢复。
                logger.warning("Failed to recover orphaned completed-run evidence", exc_info=True)
        try:
            rows = await self._call_store_with_retry(
                "list_inflight_with_expired_lease",
                "*",
                lambda: self._store.list_inflight_with_expired_lease(before=before, grace_seconds=grace_seconds),
            )
        except Exception:
            logger.warning("Failed to list orphaned inflight runs for reconciliation", exc_info=True)
            return []

        recovered: list[RunRecord] = []
        now = _now_iso()
        for row in rows:
            try:
                record = self._record_from_store(row)
            except Exception:
                logger.warning("Failed to map orphaned run row during reconciliation", exc_info=True)
                continue

            async with self._lock:
                live_record = self._runs.get(record.run_id)
                if live_record is not None and live_record.status in (RunStatus.pending, RunStatus.running):
                    # 仍然为本地任务所拥有——跳过
                    continue

            try:
                claimed = await self._call_store_with_retry(
                    "claim_for_takeover",
                    record.run_id,
                    lambda: self._store.claim_for_takeover(
                        record.run_id,
                        grace_seconds=grace_seconds,
                        error=error,
                        stop_reason=stop_reason,
                    ),
                )
            except Exception:
                logger.warning("Failed to claim orphaned run %s for reconciliation", record.run_id, exc_info=True)
                continue
            if not claimed:
                logger.info(
                    "Skipped orphaned run %s recovery because the takeover claim no longer matched",
                    record.run_id,
                )
                continue
            record.status = RunStatus.error
            record.terminal_status_persisted = True
            record.error = error
            record.stop_reason = stop_reason
            record.updated_at = now
            if record.operation_kind == ThreadOperationKind.run:
                publisher = self._recovery_terminal_publisher
                if publisher is not None:
                    target = publisher.authorize_takeover(
                        claimed=claimed,
                        thread_id=record.thread_id,
                        run_id=record.run_id,
                        user_id=record.user_id,
                        operation_kind=record.operation_kind.value,
                    )
                    if target is not None:
                        await publisher.publish(target)
                recovered.append(record)

        if recovered:
            logger.warning("Recovered %d orphaned inflight run(s) as error", len(recovered))
        return recovered

    async def has_inflight(self, thread_id: str) -> bool:
        """Return ``True`` if *thread_id* has a pending or running run."""
        async with self._lock:
            return any(r.operation_kind == ThreadOperationKind.run and (r.status in (RunStatus.pending, RunStatus.running) or r.finalizing) for r in self._thread_records_locked(thread_id))

    async def cleanup(self, run_id: str, *, delay: float = 300) -> None:
        """Remove a run record after an optional delay.

        Eviction is only safe when a ``RunStore`` backs this manager: history
        then stays readable through the store fallback in ``get()`` /
        ``list_by_thread()``. Without one, dropping the record would erase the
        run's history entirely, so a store-less manager keeps the previous
        retain-forever behaviour and this returns immediately.
        """
        if self._store is None:
            return
        if delay > 0:
            await asyncio.sleep(delay)
        async with self._lock:
            record = self._runs.pop(run_id, None)
            if record is not None:
                self._unindex_run_locked(run_id, record.thread_id)
        logger.debug("Run record %s cleaned up", run_id)

    # ------------------------------------------------------------------
    # 租赁心跳
    # ------------------------------------------------------------------

    @property
    def worker_id(self) -> str:
        """Return this worker's unique identifier."""
        return self._worker_id

    async def owns_active_admission(self, record: RunRecord) -> bool:
        """Confirm the existing run slot without holding a SQL writer transaction."""
        async with self._lock:
            if self._runs.get(record.run_id) is not record or record.ownership_lost:
                return False
        if self._store is None:
            return True
        row = await self._store.get(record.run_id, user_id=record.user_id)
        if row is None or row.get("thread_id") != record.thread_id or row.get("user_id") != record.user_id or row.get("status") not in ("pending", "running") or row.get("owner_worker_id") != record.owner_worker_id:
            return False
        if self.heartbeat_enabled:
            deadline = self._parse_lease_deadline(row.get("lease_expires_at"))
            if deadline is None or deadline <= datetime.now(UTC):
                await self._mark_ownership_lost(record, reason="Scheduled goal cleanup lost its active run lease.", require_active=False)
                return False
        return not record.ownership_lost

    async def scheduled_goal_source(self, thread_id: str, *, user_id: str, created_at: str, objective: str) -> RunRecord | None:
        """Resolve an exact durable scheduled-goal instance, never a history page."""
        from deerflow.runtime.goal import normalize_goal_objective

        if self._store is None:
            return None
        rows = await self._store.list_by_thread_created_at(thread_id, user_id=user_id, created_at=created_at)
        matches = []
        for row in rows:
            if row.get("thread_id") != thread_id or row.get("user_id") != user_id or canonical_run_created_at(row.get("created_at", "")) != canonical_run_created_at(created_at):
                continue
            metadata = row.get("metadata") or {}
            candidate = metadata.get("scheduled_goal_objective")
            if (
                row.get("status") not in {"success", "error", "timeout", "interrupted"}
                or row.get("operation_kind", "run") != "run"
                or not isinstance(metadata.get("scheduled_task_id"), str)
                or not metadata["scheduled_task_id"]
                or not isinstance(metadata.get("scheduled_task_run_id"), str)
                or not metadata["scheduled_task_run_id"]
                or not isinstance(candidate, str)
            ):
                continue
            if normalize_goal_objective(candidate) == objective:
                matches.append(row)
        if len(matches) > 1:
            raise RuntimeError("Scheduled goal source identity is ambiguous")
        return self._record_from_store(matches[0]) if matches else None

    @property
    def heartbeat_enabled(self) -> bool:
        """Return ``True`` when the heartbeat background task should run."""
        if self._run_ownership_config is None:
            return False
        return self._run_ownership_config.heartbeat_enabled

    @property
    def grace_seconds(self) -> int:
        """Return the configured grace seconds.

        All current callers are downstream of ``heartbeat_enabled``, which
        is False whenever ``_run_ownership_config`` is None.  The fallback
        matches the Pydantic model default and is defensive against future
        callers that might reach this property without that guard.
        """
        return self._run_ownership_config.grace_seconds if self._run_ownership_config else 10

    @staticmethod
    def _parse_lease_deadline(lease_expires_at: str | None) -> datetime | None:
        """Parse the last durably confirmed lease expiry.

        Missing or malformed deadlines are unsafe in heartbeat mode: the local
        worker has no bounded interval during which it can prove ownership.
        """
        if lease_expires_at is None:
            return None
        try:
            deadline = datetime.fromisoformat(lease_expires_at)
        except (TypeError, ValueError):
            return None
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return deadline

    async def _mark_ownership_lost(
        self,
        record: RunRecord,
        *,
        reason: str,
        require_active: bool = True,
    ) -> bool:
        """Fence one local run and cancel its execution task.

        No store write is attempted here: once the last confirmed lease has
        expired, this worker is no longer authorized to publish a terminal
        outcome. A peer reconciler owns durable terminalization.
        """
        return self._fence_local_record(record, reason=reason, require_active=require_active)

    def _fence_local_record(self, record: RunRecord, *, reason: str, require_active: bool = False) -> bool:
        # 事件-地方性国家过渡，没有等待。这尤其不
        # 能等到I/O店的入场时间_lock结束。
        task_to_cancel: asyncio.Task | None = None
        current = self._runs.get(record.run_id)
        if current is not record:
            return False
        if require_active:
            if record.status not in (RunStatus.pending, RunStatus.running):
                return False
            if record.task is not None and record.task.done():
                return False
        if record.ownership_lost:
            return True
        if self._has_final_terminal_ack(record):
            record.terminal_commit_pending = False
            return False
        self._clear_lease_deadline(record.run_id)
        record.ownership_lost = True
        record.terminal_status_persisted = False
        # 被围的工人不得让同级可恢复的行活。
        record.terminal_commit_pending = False
        record.abort_event.set()
        record.status = RunStatus.error
        record.error = reason
        record.updated_at = _now_iso()
        if record.task is not None and not record.task.done() and record.task is not asyncio.current_task():
            task_to_cancel = record.task

        if task_to_cancel is not None:
            task_to_cancel.cancel()
        logger.error("Run %s lost lease ownership; local execution was fenced: %s", record.run_id, reason)
        return True

    async def start_heartbeat(self) -> None:
        """Start the background lease-renewal task.

        No-op when ``heartbeat_enabled`` is ``False`` or the task is already running.
        """
        if not self.heartbeat_enabled:
            return
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return
        self._heartbeat_stop = asyncio.Event()
        task = asyncio.create_task(self._heartbeat_loop())
        task.set_name("deerflow-run-lease-heartbeat")
        self._heartbeat_task = task
        logger.info("Run lease heartbeat started for worker %s", self._worker_id)

    async def stop_heartbeat(self, *, timeout: float = 5.0) -> None:
        """Stop scheduling and boundedly drain owned lease checks and Store I/O."""
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        if self._heartbeat_stop is not None:
            self._heartbeat_stop.set()

        def owned_tasks() -> set[asyncio.Task]:
            tasks = set(self._lease_checks.values()) | set(self._lease_operations.values())
            if self._heartbeat_task is not None:
                tasks.add(self._heartbeat_task)
            return {task for task in tasks if not task.done()}

        tasks = owned_tasks()
        while tasks and asyncio.get_running_loop().time() < deadline:
            await asyncio.wait(tasks, timeout=max(0.0, deadline - asyncio.get_running_loop().time()))
            # 检查/心跳在进行中， 可以在第一次快照后登
            # 记儿童一等/ o。 将它纳入同样的排水预算。
            tasks = owned_tasks()
        if tasks:
            for task in tasks:
                task.cancel()
            # 一次排出会取消合作，而不会等待
            # 一个商店在排出期限之后予以压制。
            await asyncio.sleep(0)
            unfinished = sum(not task.done() for task in tasks)
            if unfinished:
                logger.warning("Heartbeat stopped with %d lease task(s) still draining", unfinished)
        self._heartbeat_task = None
        self._heartbeat_stop = None
        logger.info("Run lease heartbeat stopped for worker %s", self._worker_id)

    async def _heartbeat_loop(self) -> None:
        """Periodically renew leases and reclaim orphaned runs from dead peers.

        Lease renewal runs every ``lease_seconds / 3``. Reconciliation
        (sweeping for expired leases owned by dead workers) runs every
        ``lease_seconds`` (every 3rd cycle) so orphaned runs are recovered
        without waiting for a pod restart.

        Both operations are guarded so a transient failure cannot take the
        heartbeat task down — a dead heartbeat means no lease is renewed
        again, and every active run eventually looks orphaned to peers.
        """
        if self._run_ownership_config is None or self._heartbeat_stop is None:
            return
        lease_seconds = self._run_ownership_config.lease_seconds
        interval = max(1, lease_seconds // 3)
        stop = self._heartbeat_stop
        cycle = 0

        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                break  # 已设定停止事件
            except TimeoutError:
                pass  # 间隔

            cycle += 1
            try:
                await self._renew_leases(wait=False)
            except Exception:
                logger.warning("Heartbeat renewal cycle failed", exc_info=True)

            # 每3个周期调和(=每个周期)
            # lease_seconds) 启动对账(在
            # langgraph_runtime包括初步扫荡。定期通
            # 行证将接收在重新启动之间到期的孤儿——
            # e.g工人 A 碰撞，在租约到期前开始替换,
            # 启动传球跳过仍然有效的租赁。
            if cycle % 3 == 0:
                self._schedule_orphan_reconciliation()

    @staticmethod
    def _awaits_terminal_commit(record: RunRecord) -> bool:
        """Whether a run keeps its active durable row until a deferred terminal commit."""
        return record.scheduled_goal_cleanup_pending or record.terminal_commit_pending or record.rollback_finalization_pending

    async def _release_confirmed_terminal_barrier(self, record: RunRecord, *, timeout: float) -> bool:
        """Wait only for local attempts, never infer attribution from a row read."""
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        while not record.ownership_lost:
            if self._has_final_terminal_ack(record):
                record.scheduled_goal_cleanup_pending = False
                record.terminal_commit_pending = False
                return True
            attempts = set(self._terminal_attempts.get(record.run_id, ()))
            remaining = deadline - asyncio.get_running_loop().time()
            if not attempts or remaining <= 0:
                return False
            done, _ = await asyncio.wait(attempts, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                # 在将已过期的等待当作未知等待之前，再次检
                # 查证据。在超时排出时，可以到达 ACK。
                continue
        return False

    def _clear_lease_deadline(self, run_id: str) -> None:
        handle = self._lease_deadlines.pop(run_id, None)
        if handle is not None:
            handle.cancel()

    def _arm_lease_deadline(self, record: RunRecord) -> None:
        self._clear_lease_deadline(record.run_id)
        if not self.heartbeat_enabled or self._store is None or record.ownership_lost or self._has_final_terminal_ack(record):
            return
        expiry = self._parse_lease_deadline(record.lease_expires_at)
        remaining = max(0.0, (expiry - datetime.now(UTC)).total_seconds()) if expiry else 0.0

        def expired() -> None:
            self._lease_deadlines.pop(record.run_id, None)
            if self._runs.get(record.run_id) is not record or record.ownership_lost or self._has_final_terminal_ack(record):
                return
            current = self._parse_lease_deadline(record.lease_expires_at)
            if current is not None and current > datetime.now(UTC):
                self._arm_lease_deadline(record)
                return
            self._fence_local_record(record, reason="The last confirmed lease expired without a final terminal acknowledgment.")

        # 仅此本地的警卫幸存下来/心跳一/O故障。关闭
        # 不是在最后一次确认的租约之后继续执行的权力。
        self._lease_deadlines[record.run_id] = asyncio.get_running_loop().call_later(remaining, expired)

    def _supervise_lease_task(self, registry: dict, run_id: str, task: asyncio.Task) -> None:
        registry[run_id] = task

        def settled(completed: asyncio.Task) -> None:
            if registry.get(run_id) is completed:
                registry.pop(run_id, None)
            if not completed.cancelled():
                exc = completed.exception()
                if exc is not None:
                    logger.warning("Lease task for run %s failed (%s)", run_id, type(exc).__name__)

        task.add_done_callback(settled)

    async def _renew_leases(self, *, wait: bool = True) -> None:
        """Give every run an independent renewal decision and monotonic budget.

        The heartbeat starts checks without joining them, so its next tick can
        renew healthy runs while a different run is still waiting for Store I/O.
        Explicit callers may join the bounded decisions for one snapshot.
        """
        if self._store is None or self._run_ownership_config is None:
            return
        async with self._lock:
            records = [
                record
                for record in self._runs.values()
                if not record.ownership_lost
                and record.owner_worker_id == self._worker_id
                and (record.status in (RunStatus.pending, RunStatus.running) or self._awaits_terminal_commit(record))
                and (self._awaits_terminal_commit(record) or record.task is None or not record.task.done())
            ]
        checks = []
        for record in records:
            task = self._lease_checks.get(record.run_id)
            if task is None or task.done():
                task = asyncio.create_task(self._renew_one_lease(record), name=f"run-lease-check:{record.run_id}")
                self._supervise_lease_task(self._lease_checks, record.run_id, task)
            checks.append(task)
        if wait and checks:
            # 取消周期不得拆分或取消另一个呼叫者仍然
            # 拥有的每个运行的决定。关闭会排出登记。
            await asyncio.wait(checks)

    def _rollback_retry_authorized(self, record: RunRecord, *, initial_allow_interrupted: bool) -> bool:
        """Whether an active-only rejection may be retried for this rollback."""
        proof = record.terminal_commit_proof
        return (
            not initial_allow_interrupted
            and record.rollback_finalization_pending
            and proof is not None
            and proof.status == RunStatus.interrupted
            and record.owner_worker_id == self._worker_id
            and self._runs.get(record.run_id) is record
            and not record.ownership_lost
            and not self._has_final_terminal_ack(record)
        )

    async def _await_rollback_retry_authority(self, record: RunRecord, *, initial_allow_interrupted: bool, deadline: float) -> bool:
        """Wait for an in-flight admission ACK, never infer it from the row."""
        loop = asyncio.get_running_loop()
        while loop.time() < deadline:
            if self._rollback_retry_authorized(record, initial_allow_interrupted=initial_allow_interrupted):
                return True
            attempts = set(self._terminal_attempts.get(record.run_id, ()))
            remaining = deadline - loop.time()
            if not attempts or remaining <= 0:
                break
            await asyncio.wait(attempts, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        return loop.time() < deadline and self._rollback_retry_authorized(record, initial_allow_interrupted=initial_allow_interrupted)

    async def _renew_one_lease(self, record: RunRecord) -> None:
        assert self._store is not None and self._run_ownership_config is not None
        if self._has_final_terminal_ack(record):
            await self._release_confirmed_terminal_barrier(record, timeout=0)
            return
        self._arm_lease_deadline(record)
        confirmed = self._parse_lease_deadline(record.lease_expires_at)
        remaining = max(0.0, (confirmed - datetime.now(UTC)).total_seconds()) if confirmed else 0.0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + remaining

        async def fence(reason: str) -> None:
            if not await self._release_confirmed_terminal_barrier(record, timeout=max(0.0, deadline - loop.time())):
                await self._mark_ownership_lost(record, reason=reason, require_active=False)

        if remaining <= 0:
            await fence("Lease ownership could not be confirmed before the last confirmed lease expired.")
            return
        if self._awaits_terminal_commit(record) and record.task is not None and record.task.done() and not self._terminal_attempts.get(record.run_id):
            await fence("The worker exited without an attributable terminal acknowledgment.")
            return
        if record.run_id in self._lease_operations:
            # 仍然拥有并观察到一种耐取消操作。
            # 飞行时再不要重新开始
            await fence("A previous lease renewal is still unconfirmed.")
            return

        initial_allow_interrupted = record.rollback_finalization_pending and record.terminal_commit_proof is not None and record.terminal_commit_proof.status == RunStatus.interrupted
        for retry_index in range(2):
            allow_interrupted = record.rollback_finalization_pending and record.terminal_commit_proof is not None and record.terminal_commit_proof.status == RunStatus.interrupted
            new_expiry = (datetime.now(UTC) + timedelta(seconds=self._run_ownership_config.lease_seconds)).isoformat()
            operation = asyncio.create_task(
                self._call_store_with_retry(
                    "renew_lease",
                    record.run_id,
                    lambda: self._store.renew_lease(
                        record.run_id,
                        owner_worker_id=self._worker_id,
                        lease_expires_at=new_expiry,
                        **({"allow_interrupted": True} if allow_interrupted else {}),
                    ),
                ),
                name=f"run-lease-io:{record.run_id}",
            )
            self._supervise_lease_task(self._lease_operations, record.run_id, operation)
            try:
                done, _ = await asyncio.wait({operation}, timeout=max(0.0, deadline - loop.time()))
                if not done:
                    operation.cancel()
                    # 不得加入耐取消的I/O。 监督员观
                    # 察到其晚期结果，不能改变地方当局。
                    await fence("Lease renewal exceeded the last confirmed lease deadline.")
                    return
                try:
                    renewal = operation.result()
                except (Exception, asyncio.CancelledError):
                    if loop.time() >= deadline:
                        await fence("Lease renewal failed through the last confirmed lease deadline.")
                    else:
                        logger.warning("Lease renewal failed for run %s; will retry before expiry", record.run_id)
                    return
                if self._has_final_terminal_ack(record):
                    await self._release_confirmed_terminal_barrier(record, timeout=0)
                    return
                if record.ownership_lost or self._runs.get(record.run_id) is not record:
                    return
                if loop.time() >= deadline:
                    await fence("Lease renewal completed after the last confirmed lease had already expired.")
                    return
                if renewal.renewed is True:
                    record.lease_expires_at = new_expiry
                    self._arm_lease_deadline(record)
                    if renewal.cancel_action is not None:
                        action = renewal.cancel_action if renewal.cancel_action in ("interrupt", "rollback") else "interrupt"
                        # 信号，在加入其他竞选之前
                        await self._signal_local_cancel(record.run_id, action=action)
                    return
                if (
                    retry_index == 0
                    and not initial_allow_interrupted
                    and await self._await_rollback_retry_authority(
                        record,
                        initial_allow_interrupted=initial_allow_interrupted,
                        deadline=deadline,
                    )
                ):
                    # 第一个请求是竞相进行原子回滚录入。 重新检
                    # 查被中断的行一次，根据每个运行的相同决定，
                    # 在Store仍然执行所有者和活租的上游。
                    continue
                await fence("The durable store rejected lease renewal for this worker.")
                return
            except asyncio.CancelledError:
                operation.cancel()
                raise

    async def _reconcile_orphans_periodic(self) -> None:
        """Sweep for expired leases owned by dead peers.

        Scheduled as a single-flight background task by ``_heartbeat_loop``.
        This keeps both the store scan/status writes and the Gateway callback
        off the lease-renewal loop. Startup reconciliation handles the initial
        sweep; this periodic pass catches orphans whose lease expires between
        restarts.
        """
        recovered = await self.reconcile_orphaned_inflight_runs(
            error=LEASE_ORPHAN_RECOVERY_ERROR,
            stop_reason=ORPHAN_RECOVERY_STOP_REASON,
        )
        if recovered:
            logger.warning(
                "Periodic reconciliation recovered %d orphaned run(s) as error",
                len(recovered),
            )
            if self._on_orphans_recovered is not None:
                try:
                    await self._on_orphans_recovered(recovered)
                except Exception:
                    logger.warning(
                        "Periodic orphan recovery callback failed for %d run(s): run_ids=%s",
                        len(recovered),
                        [record.run_id for record in recovered],
                        exc_info=True,
                    )

    def _schedule_orphan_reconciliation(self) -> None:
        """Start one supervised recovery pass unless one is already running."""
        task = self._orphan_recovery_task
        if task is not None and not task.done():
            logger.debug("Skipping periodic orphan reconciliation: previous pass is still running")
            return
        task = asyncio.create_task(self._reconcile_orphans_periodic())
        task.set_name("deerflow-periodic-orphan-recovery")
        self._orphan_recovery_task = task
        task.add_done_callback(self._orphan_reconciliation_done)

    def _orphan_reconciliation_done(self, task: asyncio.Task[None]) -> None:
        """Clear and inspect the supervised single-flight recovery task."""
        if self._orphan_recovery_task is task:
            self._orphan_recovery_task = None
        if task.cancelled():
            return
        try:
            task.result()
        except Exception:
            logger.warning("Periodic orphan reconciliation failed", exc_info=True)

    async def _drain_orphan_recovery_task(self, *, timeout: float) -> None:
        """Boundedly await the supervised recovery pass during shutdown."""
        task = self._orphan_recovery_task
        if task is None or task.done():
            return
        _, pending = await asyncio.wait((task,), timeout=max(0.0, timeout))
        if pending:
            task.cancel()
            await asyncio.sleep(0)  # 无需加入一O就取消
            if task.done():
                self._orphan_reconciliation_done(task)
            # 保留单机引用并进行回调。 取消是请求。
            # 存储器在返回后可继续使用其资源。
            logger.warning(
                "Orphan recovery drain exceeded %.1fs on shutdown; cancellation requested, Store I/O may still be active",
                timeout,
            )

    async def shutdown(self, *, timeout: float = 5.0) -> None:
        """Cancel and bounded-await all in-flight runs on process shutdown.

        Signals active runs first so their cancellation/cleanup can overlap a
        bounded heartbeat stop. The heartbeat may perform one final benign
        lease renewal before it observes the stop event.

        Chat runs execute in fire-and-forget background ``asyncio`` tasks that
        write checkpoints through a shared checkpointer. On shutdown the
        checkpointer's resources (e.g. the postgres connection pool owned by the
        gateway's ``AsyncExitStack``) are torn down; if a run task is still
        mid-graph at that point, langgraph's
        ``AsyncPregelLoop._checkpointer_put_after_previous`` runs its
        ``finally: await checkpointer.aput(...)`` against the closed pool. Because
        that put runs in a langgraph-internal task (not on ``run_agent``'s call
        stack), the resulting ``psycopg_pool.PoolClosed`` is not catchable by the
        worker and surfaces as an unhandled exception during ``asyncio.run()``
        shutdown (bytedance/deer-flow issue #3373).

        Draining in-flight runs *before* the checkpointer is closed lets each
        run that settles within ``timeout`` flush its final checkpoint while
        resources are still open. Only runs that do **not** settle on their own
        are marked ``interrupted`` — a run that completes (e.g. ``success``)
        during the drain keeps its real terminal status instead of being
        blanket-overwritten. Runs whose terminal status is staged in memory with
        a deferred commit are still writing their final duration checkpoint and
        then commit that status. Committed terminal workers may still be running
        hooks, publishing END or closing resources. Both remain visible in this
        bounded drain and are awaited without cancellation (#5542). The whole
        drain, including the trailing status persistence, is bounded by ``timeout`` so a run stuck in cleanup (or a
        slow store under DB pressure) cannot hang worker shutdown — the
        precondition for the signal-reentrancy deadlock guarded by
        ``app.gateway.app._SHUTDOWN_HOOK_TIMEOUT_SECONDS``. Runs still active
        after ``timeout`` are logged and may still race teardown.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        async with self._lock:
            inflight = [record for record in self._runs.values() if record.status in (RunStatus.pending, RunStatus.running) and record.task is not None and not record.task.done()]
            # 最终工人仍然拥有最终决定权，包括持久承
            # 诺(hoks, END )和日记/沙盒清
            # 理之后。 等待他们而不取消，资源撕毁不
            # 能超过在这个排水口预算范围内解决的工人。
            finalizing = [record for record in self._runs.values() if record.status not in (RunStatus.pending, RunStatus.running) and record.task is not None and not record.task.done()]
            finalizing_ids = {record.run_id for record in finalizing}
            for record in inflight:
                record.abort_action = "interrupt"
                record.abort_event.set()
                record.task.cancel()  # type: ignore[union-attr]  # filtered above
                # 排水沟(下)由决定 AFTER,而不是在这里:
                # 排水沟中自行完成的跑道必须保持其真实状态。
            inflight += finalizing

        await self.stop_heartbeat(timeout=max(0.0, deadline - loop.time()))

        if not inflight:
            await self._drain_orphan_recovery_task(timeout=max(0.0, deadline - loop.time()))
            return

        tasks = [record.task for record in inflight]
        _, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline - loop.time()))

        # 仅标记/ 持久性
        # ``interrupted`` 运行时，
        # 运行会保持它为自己设定的状态。
        to_persist: list[RunRecord] = []
        async with self._lock:
            for record in inflight:
                task = record.task
                if task not in pending and not task.cancelled():
                    # 自行完成——检索出任何表面例外，因此
                    # 不报告为"从未检索",并保持其状态。
                    error = task.exception()  # type: ignore[union-attr]  # done & not cancelled
                    if error is not None and record.run_id in finalizing_ids:
                        logger.warning(
                            "Run %s failed during terminal finalization on shutdown; staged status %s may not be committed",
                            record.run_id,
                            record.status.value,
                            exc_info=(type(error), error, error.__traceback__),
                        )
                    continue
                if record.run_id in finalizing_ids:
                    # 已上演的终端状态由运行的自行最终确
                    # 定器执行。关闭时不得被中断所覆盖。
                    continue
                if record.status in (RunStatus.pending, RunStatus.running):
                    record.status = RunStatus.interrupted
                    record.terminal_status_persisted = self._store is None
                    record.updated_at = _now_iso()
                to_persist.append(record)

        # 将落后状态持续控制在剩余预算范围内，因此，一个慢存储
        # ``_call_store_with_retry`` 可以在 DB
        # 压力下退后，无法将关闭推向过去 ``timeout``。
        if to_persist:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.warning("Run drain budget exhausted before persisting %d interrupted run(s) on shutdown", len(to_persist))
            else:
                try:
                    results = await asyncio.wait_for(
                        asyncio.gather(*(self._persist_status(record, RunStatus.interrupted) for record in to_persist), return_exceptions=True),
                        timeout=remaining,
                    )
                except TimeoutError:
                    logger.warning("Run drain status persistence exceeded the %.1fs budget; %d record(s) may not be persisted", timeout, len(to_persist))
                else:
                    # ``_persist_status`` 是最佳
                    # 的:它捕捉并记录自己的故障，返回 ``False``。
                    # 检查总量后，部分故障会浮出关机(与
                    # run_id )的水平，而不是被采集者默默吞没。
                    for record, result in zip(to_persist, results):
                        if isinstance(result, Exception):
                            logger.warning("Unexpected error persisting interrupted status for run %s during shutdown: %r", record.run_id, result)
                        elif result is False:
                            logger.warning("Could not persist interrupted status for run %s during shutdown", record.run_id)
                        record.terminal_status_persisted = result is True

        if pending:
            logger.warning("Run drain exceeded %.1fs on shutdown; %d run task(s) still active and may race checkpointer teardown", timeout, len(pending))
        logger.info("Drained %d in-flight run(s) on shutdown (%d settled within %.1fs)", len(inflight), len(inflight) - len(pending), timeout)
        await self._drain_orphan_recovery_task(timeout=max(0.0, deadline - loop.time()))


class CancelOutcome(StrEnum):
    """Result of a :meth:`RunManager.cancel` call."""

    cancelled = "cancelled"
    requested = "requested"
    taken_over = "taken_over"
    lease_valid_elsewhere = "lease_valid_elsewhere"
    not_cancellable = "not_cancellable"
    not_active_locally = "not_active_locally"
    unknown = "unknown"


class ConflictError(Exception):
    """Raised when multitask_strategy=reject and thread has inflight runs."""


class UnsupportedStrategyError(Exception):
    """Raised when a multitask_strategy value is not yet implemented."""
