"""SQLAlchemy-backed RunEventStore implementation.

Persists events to the ``run_events`` table. Trace content is truncated
at ``max_trace_content`` bytes to avoid bloating the database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import weakref
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from deerflow.persistence.models.run_event import RunEventRow, RunEventThreadSeqRow
from deerflow.persistence.run.model import CompletedRunSnapshotRow, RunRow
from deerflow.persistence.run.sql import RunRepository
from deerflow.runtime.events.message_identity import message_identity
from deerflow.runtime.events.store.base import RunEventLifecycleRejected, RunEventStore, SessionAwareRunEventLifecycleGuard
from deerflow.runtime.user_context import AUTO, _AutoSentinel, get_current_user, resolve_user_id
from deerflow.utils.time import coerce_iso

logger = logging.getLogger(__name__)


def _parse_created_at(value: str | None) -> datetime:
    timestamp = datetime.fromisoformat(value) if value else datetime.now(UTC)
    # SQLite 会降低tzinfo,因此在到达存储之前会转换出时钟值。
    # 保留现有公约，即无抵消时间戳为 UTC.
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)


class DbRunEventStore(RunEventStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], *, max_trace_content: int = 10240):
        self._sf = session_factory
        self._max_trace_content = max_trace_content
        # 同一会话上同时进行的进程内作者的连锁(pers-thread
        # asyncio)将以下任务序列化。 DB -
        # 级别 FOR UPDATE /咨询锁守卫跨进程竞赛。这
        # 个保护常见的单一进程案例，即两个接合体在最大(seq)
        # 读取和 INSERT 之间相接，否则会碰撞在以下各段。
        #
        # 弱的注册保存一个锁代，而被承认的持有者/等待
        # 者仍然引用它。单独的一个发夹将历史的一锁一
        # 通的每通路程行为保存到 delete_by_thread
        # () 明确退休， 会话。退休后，
        # 杰出用户独自保持一代的生命，直到他们排出。
        self._write_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._write_lock_pins: dict[str, asyncio.Lock] = {}

    def _get_write_lock(self, thread_id: str) -> asyncio.Lock:
        """Return (creating if needed) the per-thread seq-assignment lock."""
        lock = self._write_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._write_locks[thread_id] = lock
        # 删除后的新呼叫者使会话再次活化。 重置当
        # 前一代， 这样正常的活线注册寿命是稳定的。
        self._write_lock_pins[thread_id] = lock
        return lock

    @staticmethod
    def _row_to_dict(row: RunEventRow) -> dict:
        d = row.to_dict()
        d["metadata"] = d.pop("event_metadata", {})
        val = d.get("created_at")
        if isinstance(val, datetime):
            # SQLite 读取时减少tzinfo,尽管 ``DateTime(timezone=True)``;
            # ``coerce_iso`` 将天真的日期时间正常化为 UTC.
            d["created_at"] = coerce_iso(val)
        d.pop("id", None)
        # 恢复结构化内容， 其结构化为 JSON - 序列化的写作。
        raw = d.get("content", "")
        metadata = d.get("metadata", {})
        if isinstance(raw, str) and (metadata.get("content_is_json") or metadata.get("content_is_dict")):
            try:
                d["content"] = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                # 内容看起来像 JSON,但未能解析;
                # 保持原始的字符串为-is。
                logger.debug("Failed to deserialize content as JSON for event seq=%s", d.get("seq"))
        return d

    def _truncate_trace(self, category: str, content: Any, metadata: dict | None) -> tuple[Any, dict]:
        if category == "trace":
            text = content if isinstance(content, str) else json.dumps(content, default=str, ensure_ascii=False)
            encoded = text.encode("utf-8")
            if len(encoded) > self._max_trace_content:
                # 由字节进行分叉，然后解码回(可能切出多字节字符，故使用错误="ignore")
                content = encoded[: self._max_trace_content].decode("utf-8", errors="ignore")
                metadata = {**(metadata or {}), "content_truncated": True, "original_byte_length": len(encoded)}
        return content, metadata or {}

    @staticmethod
    def _content_to_db(content: Any, metadata: dict | None) -> tuple[str, dict]:
        metadata = metadata or {}
        if isinstance(content, str):
            return content, metadata

        db_content = json.dumps(content, default=str, ensure_ascii=False)
        metadata = {**metadata, "content_is_json": True}
        if isinstance(content, dict):
            metadata["content_is_dict"] = True
        return db_content, metadata

    @staticmethod
    def _user_id_from_context() -> str | None:
        """Soft read of user_id from contextvar for write paths.

        Returns ``None`` (no filter / no stamp) if contextvar is unset,
        which is the expected case for background worker writes. HTTP
        request writes will have the contextvar set by auth middleware
        and get their user_id stamped automatically.

        Coerces ``user.id`` to ``str`` at the boundary: ``User.id`` is
        typed as ``UUID`` by the auth layer, but ``run_events.user_id``
        is ``VARCHAR(64)`` and aiosqlite cannot bind a raw UUID object
        to a VARCHAR column ("type 'UUID' is not supported") — the
        INSERT would silently roll back and the worker would hang.
        """
        user = get_current_user()
        return str(user.id) if user is not None else None

    #:Charles json.dumps 在所存储的内容中逃脱
    #``ensure_ascii``:是 False,所以非 ASCII 活了下来，可以保持相配。
    _LIKE_UNSAFE_ID = re.compile(r'["\\\x00-\x1f]')

    @classmethod
    def _prefilter_substrings(cls, wanted: set[str]) -> list[str] | None:
        """Return the raw ids to LIKE-match in ``content``, or ``None`` to full-scan.

        An identity is ``kind:raw_id`` and the raw id appears verbatim in the
        stored JSON string (``u1`` is a substring of a re-keyed ``u1__user``
        copy too), so a row not containing any wanted id cannot resolve any
        wanted identity. An id json.dumps would escape breaks that verbatim
        guarantee — one such id falls the whole set back to the full scan
        rather than silently missing it. LIKE wildcards are escaped, not
        rejected.
        """
        ids = []
        for identity in wanted:
            _kind, _sep, raw_id = identity.partition(":")
            if not raw_id or cls._LIKE_UNSAFE_ID.search(raw_id):
                return None
            ids.append(raw_id)
        return ids

    @staticmethod
    async def _acquire_thread_mutation_fence(session: AsyncSession, thread_id: str) -> None:
        """Take the cross-process thread mutation fence, if the dialect has one.

        PostgreSQL rejects ``SELECT max(...) FOR UPDATE`` because aggregate
        results are not lockable rows, so it serializes a thread's mutations with
        a transaction-level advisory lock keyed by ``thread_id``. This is the
        database half of the contract whose in-process half is
        ``_get_write_lock()``: every thread mutation — ``put``, ``put_batch``,
        ``put_if_absent`` and both deletions — takes this fence before touching
        rows, so an admitted writer can never land a row between a deletion's
        count and its commit.

        Dialects without a cross-process fence (SQLite) rely on the in-process
        per-thread lock alone, so this is a no-op there.
        """
        bind = session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""

        if dialect_name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(CAST(:thread_id AS text))::bigint)"),
                {"thread_id": thread_id},
            )

    @staticmethod
    async def _max_seq_for_thread(session: AsyncSession, thread_id: str) -> int | None:
        """Return the current seq high-water mark while serializing writers.

        The row aggregate is the source of truth for existing data, while the
        durable watermark preserves sequence values after a run is deleted.
        Takes the shared thread mutation fence before reading either value, so
        the read is ordered against every other mutation of the same thread.
        """
        await DbRunEventStore._acquire_thread_mutation_fence(session, thread_id)

        stmt = select(func.max(RunEventRow.seq)).where(RunEventRow.thread_id == thread_id)
        bind = session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""

        if dialect_name == "postgresql":
            row_max = await session.scalar(stmt)
        else:
            row_max = await session.scalar(stmt.with_for_update())

        watermark = await session.scalar(select(RunEventThreadSeqRow.seq).where(RunEventThreadSeqRow.thread_id == thread_id))
        values = [value for value in (row_max, watermark) if value is not None]
        return max(values) if values else None

    @staticmethod
    async def _raise_seq_watermark(session: AsyncSession, thread_id: str, seq: int) -> None:
        """Persist *seq* as the thread's new minimum allocation floor."""
        if seq <= 0:
            return
        watermark = await session.get(RunEventThreadSeqRow, thread_id)
        if watermark is None:
            session.add(RunEventThreadSeqRow(thread_id=thread_id, seq=seq))
        elif watermark.seq < seq:
            watermark.seq = seq

    async def put(self, *, thread_id, run_id, event_type, category, content="", metadata=None, created_at=None):  # noqa: D401
        """Write a single event — low-frequency path only.

        This opens a dedicated transaction with a FOR UPDATE lock to
        assign a monotonic *seq*.  For high-throughput writes use
        :meth:`put_batch`, which acquires the lock once for the whole
        batch.  Currently the only caller is ``worker.run_agent`` for
        the initial ``human_message`` event (once per run).
        """
        content, metadata = self._truncate_trace(category, content, metadata)
        db_content, metadata = self._content_to_db(content, metadata)
        user_id = self._user_id_from_context()
        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    max_seq = await self._max_seq_for_thread(session, thread_id)
                    seq = (max_seq or 0) + 1
                    row = RunEventRow(
                        thread_id=thread_id,
                        run_id=run_id,
                        user_id=user_id,
                        event_type=event_type,
                        category=category,
                        content=db_content,
                        content_sha256=hashlib.sha256(db_content.encode("utf-8")).hexdigest(),
                        event_metadata=metadata,
                        seq=seq,
                        created_at=_parse_created_at(created_at),
                    )
                    session.add(row)
                    await self._raise_seq_watermark(session, thread_id, seq)
                return self._row_to_dict(row)

    async def put_batch(self, events):
        if not events:
            return []
        thread_ids = {e["thread_id"] for e in events}
        if len(thread_ids) > 1:
            raise ValueError(f"put_batch requires all events to belong to the same thread; got {thread_ids!r}")
        user_id = self._user_id_from_context()
        # 所有事件都属于同一事件会话(上文已确认)。
        thread_id = events[0]["thread_id"]
        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    max_seq = await self._max_seq_for_thread(session, thread_id)
                    seq = max_seq or 0
                    rows = []
                    for e in events:
                        seq += 1
                        content = e.get("content", "")
                        category = e.get("category", "trace")
                        metadata = e.get("metadata")
                        content, metadata = self._truncate_trace(category, content, metadata)
                        db_content, metadata = self._content_to_db(content, metadata)
                        row = RunEventRow(
                            thread_id=e["thread_id"],
                            run_id=e["run_id"],
                            user_id=e.get("user_id", user_id),
                            event_type=e["event_type"],
                            category=category,
                            content=db_content,
                            content_sha256=hashlib.sha256(db_content.encode("utf-8")).hexdigest(),
                            event_metadata=metadata,
                            seq=seq,
                            created_at=_parse_created_at(e.get("created_at")),
                        )
                        session.add(row)
                        rows.append(row)
                    await self._raise_seq_watermark(session, thread_id, seq)
                return [self._row_to_dict(r) for r in rows]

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
        """Idempotently insert a run-scoped singleton event.

        ``_max_seq_for_thread`` takes the same PostgreSQL advisory lock used by
        every normal writer (and the in-process lock covers SQLite), so the
        existence check cannot race another ``put_if_absent`` or journal write.
        Terminal delivery receipts use this method on both the worker and
        recovery paths; ordinary event types remain append-only.
        """
        content, metadata = self._truncate_trace(category, content, metadata)
        db_content, metadata = self._content_to_db(content, metadata)
        user_id = self._user_id_from_context() if user_id is AUTO else user_id
        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    max_seq = await self._max_seq_for_thread(session, thread_id)
                    if lifecycle_guard is not None:
                        admitted = await lifecycle_guard.check_in_session(session) if isinstance(lifecycle_guard, SessionAwareRunEventLifecycleGuard) else await lifecycle_guard()
                        if not admitted:
                            raise RunEventLifecycleRejected(f"Run lifecycle no longer admits terminal evidence for {thread_id}/{run_id}")
                    stmt = (
                        select(RunEventRow)
                        .where(
                            RunEventRow.thread_id == thread_id,
                            RunEventRow.run_id == run_id,
                            RunEventRow.event_type == event_type,
                        )
                        .order_by(RunEventRow.seq.asc())
                        .limit(1)
                    )
                    existing = await session.scalar(stmt)
                    if existing is not None:
                        return self._row_to_dict(existing), False
                    row = RunEventRow(
                        thread_id=thread_id,
                        run_id=run_id,
                        user_id=user_id,
                        event_type=event_type,
                        category=category,
                        content=db_content,
                        content_sha256=hashlib.sha256(db_content.encode("utf-8")).hexdigest(),
                        event_metadata=metadata,
                        seq=(max_seq or 0) + 1,
                        created_at=_parse_created_at(created_at),
                    )
                    session.add(row)
                    await self._raise_seq_watermark(session, thread_id, row.seq)
                return self._row_to_dict(row), True

    async def list_messages(
        self,
        thread_id,
        *,
        limit=50,
        before_seq=None,
        after_seq=None,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.list_messages")
        stmt = select(RunEventRow).where(RunEventRow.thread_id == thread_id, RunEventRow.category == "message")
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        if before_seq is not None:
            stmt = stmt.where(RunEventRow.seq < before_seq)
        if after_seq is not None:
            stmt = stmt.where(RunEventRow.seq > after_seq)

        if after_seq is not None:
            # 前进页: 第一张 `limit` 光标后的记录
            stmt = stmt.order_by(RunEventRow.seq.asc()).limit(limit)
            async with self._sf() as session:
                result = await session.execute(stmt)
                return [self._row_to_dict(r) for r in result.scalars()]
        else:
            # before_seq 或默认(最晚):取最后 `limit` 记录，回升
            stmt = stmt.order_by(RunEventRow.seq.desc()).limit(limit)
            async with self._sf() as session:
                result = await session.execute(stmt)
                rows = list(result.scalars())
                return [self._row_to_dict(r) for r in reversed(rows)]

    async def evidence_receipt(self, thread_id: str, run_id: str):
        """Capture acknowledged durable bounds after the journal's producer drain."""
        from deerflow.runtime.events.evidence import JournalSealReceipt

        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    await self._acquire_thread_mutation_fence(session, thread_id)
                    run = (await session.execute(select(RunRow.user_id, RunRow.evidence_retention_revision).where(RunRow.run_id == run_id, RunRow.thread_id == thread_id))).one_or_none()
                    if run is None:
                        return None
                    bounds = await session.execute(
                        select(func.max(RunEventRow.seq), func.count()).where(
                            RunEventRow.thread_id == thread_id,
                            RunEventRow.run_id == run_id,
                            or_(RunEventRow.user_id == run.user_id, RunEventRow.user_id.is_(None)),
                        )
                    )
                    upper, count = bounds.one()
                    return JournalSealReceipt(run_id, thread_id, upper or 0, count, run.evidence_retention_revision, self._sf)

    @staticmethod
    async def _invalidate_evidence(session, thread_id: str, user_id: str | None, change_seq: int, run_id: str | None = None) -> None:
        conditions = [RunRow.thread_id == thread_id]
        if user_id is not None:
            conditions.append(RunRow.user_id == user_id)
        if run_id is not None:
            conditions.append(RunRow.run_id == run_id)
        await session.execute(
            update(RunRow)
            .where(*conditions)
            .values(
                evidence_retention_revision=RunRow.evidence_retention_revision + 1,
                evidence_seal_state="partial",
                change_seq=change_seq,
            )
        )
        await session.execute(delete(CompletedRunSnapshotRow).where(CompletedRunSnapshotRow.run_id.in_(select(RunRow.run_id).where(*conditions))))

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
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.list_events")
        stmt = select(RunEventRow).where(RunEventRow.thread_id == thread_id, RunEventRow.run_id == run_id)
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        if event_types is not None:
            stmt = stmt.where(RunEventRow.event_type.in_(event_types))
        if task_id is not None:
            # 打开过滤器元数据["task_id" ] 进 SQL (在 LIMIT)
            # 所以光标在一面上子智能体任务保持正确( E)#3779。查询的范围已经扩
            # 大到(thread_id, run_id),所以， JSON 探测器只
            # 运行在这个小的候选者组。 ``.as_string()`` 使为
            # json_extract (SQLite) / ->> (Postgres).
            stmt = stmt.where(RunEventRow.event_metadata["task_id"].as_string() == task_id)
        if after_seq is not None:
            stmt = stmt.where(RunEventRow.seq > after_seq)
        stmt = stmt.order_by(RunEventRow.seq.asc()).limit(limit)
        async with self._sf() as session:
            result = await session.execute(stmt)
            return [self._row_to_dict(r) for r in result.scalars()]

    async def list_messages_by_run(
        self,
        thread_id,
        run_id,
        *,
        limit=50,
        before_seq=None,
        after_seq=None,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.list_messages_by_run")
        stmt = select(RunEventRow).where(
            RunEventRow.thread_id == thread_id,
            RunEventRow.run_id == run_id,
            RunEventRow.category == "message",
        )
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        if before_seq is not None:
            stmt = stmt.where(RunEventRow.seq < before_seq)
        if after_seq is not None:
            stmt = stmt.where(RunEventRow.seq > after_seq)

        if after_seq is not None:
            stmt = stmt.order_by(RunEventRow.seq.asc()).limit(limit)
            async with self._sf() as session:
                result = await session.execute(stmt)
                return [self._row_to_dict(r) for r in result.scalars()]
        else:
            stmt = stmt.order_by(RunEventRow.seq.desc()).limit(limit)
            async with self._sf() as session:
                result = await session.execute(stmt)
                rows = list(result.scalars())
                return [self._row_to_dict(r) for r in reversed(rows)]

    async def get_last_visible_ai_seq_by_run(
        self,
        thread_id,
        run_ids,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        if not run_ids:
            return {}
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.get_last_visible_ai_seq_by_run")
        caller = RunEventRow.event_metadata["caller"].as_string()
        # RunJournal 相去甚远 AI 电文行作为 ``llm.ai.response``;
        # ``ai_message`` 留下的相容性仍保留下来。
        stmt = (
            select(RunEventRow.run_id, func.max(RunEventRow.seq))
            .where(
                RunEventRow.thread_id == thread_id,
                RunEventRow.run_id.in_(run_ids),
                RunEventRow.category == "message",
                RunEventRow.event_type.in_(("llm.ai.response", "ai_message")),
                ~func.coalesce(caller, "").like("middleware:%"),
            )
            .group_by(RunEventRow.run_id)
        )
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        async with self._sf() as session:
            result = await session.execute(stmt)
            return {run_id: seq for run_id, seq in result if isinstance(seq, int)}

    async def count_messages(
        self,
        thread_id,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.count_messages")
        stmt = select(func.count()).select_from(RunEventRow).where(RunEventRow.thread_id == thread_id, RunEventRow.category == "message")
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        async with self._sf() as session:
            return await session.scalar(stmt) or 0

    async def get_message_seqs(
        self,
        thread_id,
        identities,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        wanted = set(identities)
        if not wanted:
            return {}
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.get_message_seqs")
        # ``content`` 是一 TEXT 列，持有 JSON *
        # string * (参见 ``_content_to_db`` )
        # ,不是一 JSON 列，因此无法在 SQL 中预测身份字段——
        # 匹配行在此被解码。 ``content`` 列载有完整的工具输出，
        # 一个没有在消息中被通缉的身份(一条信息仍然流出)会击败早期的。
        # 出口在下面，所以没有预过滤器 a `/state`/`/history`
        # 读取长会话每条消息行都支付一个完整的取回和去除代码。
        # LIKE 预过滤器将成本保持在内 SQL: 只有包含通缉的ID
        # 作为生底弦的行会被取出( ) :false 阳性值由
        # ``message_identity``; ID 预过滤器无法表示返回
        # 完全扫描。
        stmt = select(RunEventRow.seq, RunEventRow.content).where(RunEventRow.thread_id == thread_id, RunEventRow.category == "message").order_by(RunEventRow.seq)
        if resolved_user_id is not None:
            stmt = stmt.where(RunEventRow.user_id == resolved_user_id)
        prefilter_ids = self._prefilter_substrings(wanted)
        if prefilter_ids is not None:
            stmt = stmt.where(or_(*[RunEventRow.content.like(f"%{i.replace('%', '\\%').replace('_', '\\_')}%", escape="\\") for i in prefilter_ids]))

        found: dict[str, int] = {}
        async with self._sf() as session:
            result = await session.execute(stmt)
            for seq, raw in result:
                # 平话内容( 绝不是消息 dict) 被跳
                # 过， 而不为失败 JSON 解析支付费用。
                if not isinstance(raw, str) or not raw.startswith("{"):
                    continue
                try:
                    content = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(content, dict):
                    continue
                identity = message_identity(content)
                # 厄利斯特后台获胜:一个消息被重覆
                # 后保留了它最初在种子中占据的位置。
                if identity in wanted and identity not in found:
                    found[identity] = seq
                    # 后行只能被重覆已失去"断接"的
                    # 复制，因此扫描(及其 JSON
                    # 解码)以最后被通缉的后行结
                    # 束，而不用会话的完整消息计数。
                    if len(found) == len(wanted):
                        break
        return found

    async def delete_by_thread(
        self,
        thread_id,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        """Delete every event of *thread_id* inside the thread mutation fence.

        Deletion takes the same critical section as the writers — the in-process
        per-thread lock plus, on PostgreSQL, the transaction advisory lock — so a
        writer admitted before this call can no longer land a row between the
        count below and the commit, which would resurrect a deleted thread. The
        JSONL store serializes deletion the same way (``_run_mutation``).
        """
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.delete_by_thread")
        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    change_seq = await RunRepository._next_change_seq(session)
                    await self._acquire_thread_mutation_fence(session, thread_id)
                    await self._invalidate_evidence(session, thread_id, resolved_user_id, change_seq)
                    count_conditions = [RunEventRow.thread_id == thread_id]
                    if resolved_user_id is not None:
                        count_conditions.append(RunEventRow.user_id == resolved_user_id)
                    count_stmt = select(func.count()).select_from(RunEventRow).where(*count_conditions)
                    count = await session.scalar(count_stmt) or 0
                    if count > 0:
                        await session.execute(delete(RunEventRow).where(*count_conditions))
                    # 拥有者范围删除是网关的正常路径。
                    # 只重置一空会话: 任何所有者幸存的
                    # 事件仍然需要被删除的运行的配置下限。
                    remaining_events = select(RunEventRow.id).where(RunEventRow.thread_id == thread_id).exists()
                    await session.execute(delete(RunEventThreadSeqRow).where(RunEventThreadSeqRow.thread_id == thread_id, ~remaining_events))
            # 退去活字接线针，但绝不直接去掉弱的注册条目。
            # asyncio.Lock.release ()在排队
            # 的服务员恢复前清除 ``locked()``,因此
            # 解锁的检查可以观察接线窗口并分出一会话到两个锁代。
            # 持枪者/候车者让旧世代活到倒水。
            # 因此，后来的呼叫者解决了同一种
            # 锁而不是用一款新鲜的锁来赛跑。
            self._write_lock_pins.pop(thread_id, None)
        return count

    async def delete_by_run(
        self,
        thread_id,
        run_id,
        *,
        user_id: str | None | _AutoSentinel = AUTO,
    ):
        """Delete one run's events inside the thread mutation fence.

        Shares ``delete_by_thread``'s critical section; deleting a single run
        leaves the thread alive, so the write-lock pin is deliberately kept.
        """
        resolved_user_id = resolve_user_id(user_id, method_name="DbRunEventStore.delete_by_run")
        async with self._get_write_lock(thread_id):
            async with self._sf() as session:
                async with session.begin():
                    change_seq = await RunRepository._next_change_seq(session)
                    max_seq = await self._max_seq_for_thread(session, thread_id)
                    await self._invalidate_evidence(session, thread_id, resolved_user_id, change_seq, run_id)
                    count_conditions = [RunEventRow.thread_id == thread_id, RunEventRow.run_id == run_id]
                    if resolved_user_id is not None:
                        count_conditions.append(RunEventRow.user_id == resolved_user_id)
                    count_stmt = select(func.count()).select_from(RunEventRow).where(*count_conditions)
                    count = await session.scalar(count_stmt) or 0
                    if count > 0:
                        await session.execute(delete(RunEventRow).where(*count_conditions))
                        await self._raise_seq_watermark(session, thread_id, max_seq or 0)
        return count
