"""运行流事件、文件工具分片和消息序号。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from langchain_core.messages import AIMessage, AIMessageChunk
from sinopharm_extension_api.agent_runs import AGENT_RUNS_CONTEXT_KEY

from sinopharm.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY
from sinopharm.constants import CONVERSATION_READER_CONTEXT_KEY, HR_DATABASE_READER_KEY
from sinopharm.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY
from sinopharm.mcp_scope import (
    THREAD_INCARNATION_CONTEXT_KEY,
    THREAD_INCARNATION_METADATA_GUARD_KEY,
)
from sinopharm.runtime.context_keys import (
    CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
    PROJECT_CONTEXT_KEY,
)
from sinopharm.runtime.events.message_identity import attach_message_seq, message_identity
from sinopharm.runtime.serialization import serialize
from sinopharm.runtime.user_context import get_current_user
from sinopharm.sandbox.lease import SANDBOX_SERVER_OWNED_CONTEXT_KEYS
from sinopharm.scheduler.runtime import SCHEDULER_CAPABILITY_CONTEXT_KEY
from sinopharm.trace_context import SINOPHARM_TRACE_METADATA_KEY
from sinopharm.utils.messages import message_to_text

logger = logging.getLogger("sinopharm.runtime.runs.worker")


# 保持此流政策与中件写授权集相分离。
_LARGE_FILE_TOOL_NAMES = frozenset({"str_replace", "write_file"})
_LARGE_FILE_TOOL_BATCH_SIZE = 32


@dataclass
class _PartialAssistantResponseAccumulator:
    """Collect root assistant text that was successfully streamed to clients."""

    text_by_id: dict[str, str] = field(default_factory=dict)

    def observe(self, chunk: Any) -> None:
        if not isinstance(chunk, tuple) or len(chunk) != 2:
            return
        message, _metadata = chunk
        if not isinstance(message, (AIMessage, AIMessageChunk)):
            return
        additional_kwargs = getattr(message, "additional_kwargs", None)
        if isinstance(additional_kwargs, Mapping) and additional_kwargs.get("hide_from_ui") is True:
            return
        message_id = getattr(message, "id", None)
        if not isinstance(message_id, str) or not message_id:
            return
        text = message_to_text(message, text_attribute_fallback=True)
        if not text:
            return
        self.text_by_id[message_id] = self.text_by_id.get(message_id, "") + text

    def messages(self) -> list[AIMessage]:
        return [AIMessage(id=message_id, content=text) for message_id, text in self.text_by_id.items() if text.strip()]


@dataclass
class _LargeFileToolChunkBatcher:
    """Batch file-body argument deltas to avoid quadratic browser parsing.

    Normal assistant text and non-file tool calls remain token-streamed. Large
    file arguments still update progressively, but in bounded batches instead
    of forcing the browser to reparse the growing JSON on every model token.
    """

    batch_size: int = _LARGE_FILE_TOOL_BATCH_SIZE
    tool_names: dict[tuple[str, str, str], str] = field(default_factory=dict)
    pending_identity: tuple[str, str, str] | None = None
    pending_message: Any | None = None
    pending_metadata: dict[str, Any] = field(default_factory=dict)
    pending_count: int = 0

    def push(self, chunk: Any) -> list[Any]:
        if not isinstance(chunk, tuple) or len(chunk) != 2:
            return [*self.flush(), chunk]

        message, metadata = chunk
        message_id = getattr(message, "id", None)
        tool_call_chunks = getattr(message, "tool_call_chunks", None)
        if not isinstance(message_id, str) or not message_id or not isinstance(tool_call_chunks, list) or len(tool_call_chunks) != 1:
            return [*self.flush(), chunk]

        tool_chunk = tool_call_chunks[0]
        if not isinstance(tool_chunk, dict):
            return [*self.flush(), chunk]
        index = tool_chunk.get("index")
        tool_call_id = tool_chunk.get("id")
        if isinstance(index, int):
            discriminator = f"index:{index}"
        elif isinstance(tool_call_id, str) and tool_call_id:
            discriminator = f"id:{tool_call_id}"
        else:
            discriminator = "single"
        raw_namespace = None
        if isinstance(metadata, dict):
            raw_namespace = metadata.get("langgraph_checkpoint_ns") or metadata.get("checkpoint_ns")
        namespace = raw_namespace if isinstance(raw_namespace, str) else ""
        identity = (namespace, message_id, discriminator)
        name_fragment = tool_chunk.get("name")
        tool_name = self.tool_names.get(identity, "")
        if tool_name not in _LARGE_FILE_TOOL_NAMES and isinstance(name_fragment, str) and name_fragment:
            tool_name += name_fragment
            if any(candidate.startswith(tool_name) for candidate in _LARGE_FILE_TOOL_NAMES):
                self.tool_names[identity] = tool_name
            else:
                self.tool_names.pop(identity, None)
        # 接击只从累积名称匹配后开始。 分出或不
        # 完整的名称片段会被每圆块切入到此为止。
        if tool_name not in _LARGE_FILE_TOOL_NAMES:
            return [*self.flush(), chunk]

        model_copy = getattr(message, "model_copy", None)
        if not callable(model_copy):
            return [*self.flush(), chunk]
        additional_kwargs = getattr(message, "additional_kwargs", None)
        sanitized_additional_kwargs = additional_kwargs
        if isinstance(additional_kwargs, dict) and ("function_call" in additional_kwargs or "tool_calls" in additional_kwargs):
            sanitized_additional_kwargs = {key: value for key, value in additional_kwargs.items() if key not in {"function_call", "tool_calls"}}
        has_non_tool_payload = bool(getattr(message, "content", None) or sanitized_additional_kwargs or getattr(message, "usage_metadata", None) or getattr(message, "response_metadata", None))
        outputs: list[Any] = []
        if self.pending_identity is not None and self.pending_identity != identity:
            outputs.extend(self.flush())
        if has_non_tool_payload:
            visible_message = model_copy(
                update={
                    "additional_kwargs": sanitized_additional_kwargs,
                    "invalid_tool_calls": [],
                    "tool_call_chunks": [],
                    "tool_calls": [],
                }
            )
            outputs.append((visible_message, metadata))

        tool_only_message = model_copy(
            update={
                "additional_kwargs": {},
                "content": "",
                "invalid_tool_calls": [],
                "response_metadata": {},
                "tool_calls": [],
                "usage_metadata": None,
            }
        )
        self.pending_identity = identity
        self.pending_message = tool_only_message if self.pending_message is None else self.pending_message + tool_only_message
        if isinstance(metadata, dict):
            self.pending_metadata.update(metadata)
        self.pending_count += 1
        if self.pending_count >= self.batch_size:
            outputs.extend(self.flush())
        return outputs

    def flush(self) -> list[Any]:
        if self.pending_message is None:
            return []
        chunk = (self.pending_message, self.pending_metadata)
        self.pending_identity = None
        self.pending_message = None
        self.pending_metadata = {}
        self.pending_count = 0
        return [chunk]

    def finish(self) -> list[Any]:
        """Flush and release identities at a values or end-of-stream boundary.

        A regular batch-size or interleaved-mode flush must retain identities
        because continuation chunks commonly omit the tool name.
        """
        chunks = self.flush()
        self.tool_names.clear()
        return chunks


# 运行时的密钥是工作进程直接拥有的。 调用者 ``config['context']`` 中一个同名密钥被丢弃而不是合并:网关条 ``__`` -prefixed密钥是
# build_run_config,但嵌入式的调用者没有这种过滤器， ``deerflow_trace_id`` 也没有它要抓住的前缀。
_SERVER_OWNED_RUNTIME_CONTEXT_KEYS: Final[frozenset[str]] = (
    frozenset(
        {
            CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY,
            SINOPHARM_TRACE_METADATA_KEY,
            CONVERSATION_READER_CONTEXT_KEY,
            HR_DATABASE_READER_KEY,
            BROWSER_RUN_PREFERENCES_KEY,
            SCHEDULER_CAPABILITY_CONTEXT_KEY,
            AGENT_RUNS_CONTEXT_KEY,
            THREAD_INCARNATION_CONTEXT_KEY,
            THREAD_INCARNATION_METADATA_GUARD_KEY,
            "is_subagent",
            "agent_id",
            "__run_loop_detection_recorder",
            "__run_tool_promotion_recorder",
            "__run_tool_progress_recorder",
            # 网关号机在受理时将跑道的项目快照钉在这个键下(Spec §7.1);在 ``config['context']`` 中，一个呼叫器提供值绝对不能被合并(§12).
            PROJECT_CONTEXT_KEY,
            KNOWLEDGE_SCOPE_RUNTIME_KEY,
        }
    )
    | SANDBOX_SERVER_OWNED_CONTEXT_KEYS
)


class _SubagentEventBuffer:
    """Buffer subagent ``task_*`` step events and flush them in one locked batch (#3779).

    The live SSE bridge already forwards these events for real-time display; this
    additionally writes them so the subtask card's step history survives a reload.

    ``RunEventStore.put`` is documented as a low-frequency path — on Postgres each
    call opens its own transaction and takes a per-thread advisory lock. A deep
    subagent (``general-purpose`` runs up to ``max_turns=150``) emits hundreds of
    ``task_running`` steps on the hot stream loop, so persisting each with
    ``put()`` would serialize against the run's own message-batch writer. This
    accumulates recognized subagent events and writes them with ``put_batch``,
    which acquires the lock once per batch, honoring the store's contract.

    Best-effort: a missing store (run_events not configured) or an unrecognized
    chunk is a no-op, flush failures are logged but never propagate into the
    stream loop, and terminal ``subagent.end`` events flush eagerly so a completed
    subagent's step history is durable promptly rather than only at run end.
    """

    #:Flush)一旦这多起事件被缓冲，被捆绑记忆并
    # 重载后后缀:一出一出深子智能体而无需支付每步锁。
    FLUSH_THRESHOLD = 25

    def __init__(self, event_store: Any | None, thread_id: str, run_id: str) -> None:
        self._event_store = event_store
        self._thread_id = thread_id
        self._run_id = run_id
        self._pending: list[dict[str, Any]] = []

    async def add(self, chunk: Any) -> None:
        """Buffer one custom stream chunk; flush on a terminal event or threshold."""
        if self._event_store is None:
            return
        # 懒惰导入:在模块负载时导入 sinopharm.subagents
        # 会触发其包件-init_(executor-智能体- task_tool
        # ),从 sinopharm.subagents 和网关启动时会
        # 返回并陷入僵局。推迟到调用时间(在所有模块被装入之后)会打破该周期。
        from sinopharm.subagents.step_events import subagent_run_event

        record = subagent_run_event(chunk)
        if record is None:
            return
        self._pending.append({"thread_id": self._thread_id, "run_id": self._run_id, **record})
        if record["event_type"] == "subagent.end" or len(self._pending) >= self.FLUSH_THRESHOLD:
            await self.flush()

    async def flush(self) -> None:
        """Persist buffered events in one ``put_batch`` call; swallow store errors."""
        if self._event_store is None or not self._pending:
            return
        batch = self._pending
        self._pending = []
        write_task = asyncio.create_task(self._event_store.put_batch(batch))
        cancellation: asyncio.CancelledError | None = None
        failure: Exception | None = None
        while True:
            try:
                await asyncio.shield(write_task)
                break
            except asyncio.CancelledError as exc:
                host_task = asyncio.current_task()
                if host_task is None or not host_task.cancelling():
                    # 商店任务本身被取消， 它没有确认耐用性， 因此保留批次作为后期刷新。
                    self._pending = batch + self._pending
                    raise
                if cancellation is None:
                    cancellation = exc
                while host_task.cancelling():
                    host_task.uncancel()
            except Exception as exc:
                failure = exc
                break

        if failure is not None:
            # 重缓存已失败的批次( 之前的任何事件排队), 因
            # 此一个瞬态存储错误不会默默地跳出子智能体步骤事件。
            self._pending = batch + self._pending
            logger.warning(
                "Run %s: failed to persist %d subagent step event(s)",
                self._run_id,
                len(batch),
                exc_info=(type(failure), failure, failure.__traceback__),
            )
        if cancellation is not None:
            raise cancellation


def _lg_mode_to_sse_event(mode: str) -> str:
    """Map LangGraph internal stream_mode name to SSE event name.

    LangGraph's ``astream(stream_mode="messages")`` produces message
    tuples.  The SSE protocol calls this ``messages-tuple`` when the
    client explicitly requests it, but the default SSE event name used
    by LangGraph Platform is simply ``"messages"``.
    """
    # 所有 LG 模式映射 1:1至 SSE 事件名称——"消息"保留"消息".
    return mode


def _error_fallback_message_from_metadata(metadata: dict[str, Any], content: Any) -> str:
    detail = metadata.get("error_detail")
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    reason = metadata.get("error_reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    if isinstance(content, str) and content.strip():
        return content.strip()[:2000]
    return "LLM provider failed after retries"


def _message_id(obj: Any) -> str | None:
    """Best-effort extraction of a stable message id from a message-like object."""
    msg_id = getattr(obj, "id", None)
    if isinstance(msg_id, str) and msg_id:
        return msg_id
    if isinstance(obj, dict):
        raw = obj.get("id")
        if isinstance(raw, str) and raw:
            return raw
    return None


def _try_extract_from_message(obj: Any, pre_existing_ids: set[str] | None = None) -> str | None:
    """Try to extract fallback marker from a single message object or dict.

    Messages whose id appears in ``pre_existing_ids`` are skipped — those are
    history checkpointed by a *prior* run on this thread and any fallback
    marker on them was already accounted for when that earlier run finished.
    Without this filter, a single past run that ended with a fallback marker
    would mark every subsequent run on the same thread as ``error``, because
    LangGraph replays the full message history through ``stream_mode="values"``.
    """
    if pre_existing_ids:
        msg_id = _message_id(obj)
        if msg_id is not None and msg_id in pre_existing_ids:
            return None

    additional_kwargs = getattr(obj, "additional_kwargs", None)
    if isinstance(additional_kwargs, dict) and additional_kwargs.get("deerflow_error_fallback"):
        return _error_fallback_message_from_metadata(additional_kwargs, getattr(obj, "content", None))

    if isinstance(obj, dict):
        nested_kwargs = obj.get("additional_kwargs")
        if isinstance(nested_kwargs, dict) and nested_kwargs.get("deerflow_error_fallback"):
            return _error_fallback_message_from_metadata(nested_kwargs, obj.get("content"))
    return None


def _extract_llm_error_fallback_message(value: Any, pre_existing_ids: set[str] | None = None) -> str | None:
    """Find LLM fallback markers in streamed LangGraph chunks.

    Error fallback messages returned by model-call middleware are not guaranteed
    to pass through LLM end callbacks, but they do appear in graph state chunks.

    Messages whose id appears in ``pre_existing_ids`` are ignored — they are
    history from prior runs on the same thread (LangGraph replays the full
    messages channel in ``stream_mode="values"`` chunks), and any error
    fallback in that history was already resolved when its run finished.
    """
    # 快道:由 stream_mode ="值"所
    # 出出出的巨大状态块具有顶级"消息"列表，只扫描
    # 该列表避免了昂贵的深度重现为大型状态地道克。
    if isinstance(value, dict):
        messages = value.get("messages")
        if isinstance(messages, (list, tuple)):
            for msg in messages:
                result = _try_extract_from_message(msg, pre_existing_ids)
                if result is not None:
                    return result
            # 回退标记附在消息通道 AI 的一条消息
            # 上。它永远不会出现在其它地方的值块中。
            return None
        # 没有顶级"消息"——这很可能是一个"更
        # 新"块(由节点名键入的小字节). 倒入
        # 深行走，对于这些有效载荷来说是便宜的。

    # 深行更新 / 消息 / tuple / 列表模式。
    # 有效载荷很小， 因此在此可以接受完全的重现。
    seen: set[int] = set()

    def walk(obj: Any) -> str | None:
        oid = id(obj)
        if oid in seen:
            return None
        seen.add(oid)

        result = _try_extract_from_message(obj, pre_existing_ids)
        if result is not None:
            return result

        if isinstance(obj, dict):
            for item in obj.values():
                result = walk(item)
                if result is not None:
                    return result
            return None

        if isinstance(obj, (list, tuple, set)):
            for item in obj:
                result = walk(item)
                if result is not None:
                    return result
        return None

    return walk(value)


def _collect_pre_existing_message_ids(values: Any) -> set[str]:
    """Collect stable message IDs from graph-materialized channel values."""
    if not isinstance(values, dict):
        return set()
    messages = values.get("messages")
    if not isinstance(messages, (list, tuple)):
        return set()
    return {message_id for message in messages if (message_id := _message_id(message)) is not None}


def _unpack_stream_item(
    item: Any,
    lg_modes: list[str],
    stream_subgraphs: bool,
) -> tuple[str | None, Any, tuple[str, ...]]:
    """Unpack a multi-mode or subgraph stream item into (mode, chunk, namespace).

    ``namespace`` is the subgraph namespace tuple LangGraph prefixes onto each
    frame when ``subgraphs=True``; it is empty for root-graph frames. Delegated
    subagent graphs inherit the parent's checkpoint namespace (see
    ``subagents/executor.py``), so their frames arrive here with a non-empty
    namespace and must not be mistaken for root frames.

    Returns ``(None, None, ())`` if the item cannot be parsed.
    """
    if stream_subgraphs:
        if isinstance(item, tuple) and len(item) == 3:
            ns, mode, chunk = item
            namespace = tuple(str(part) for part in ns) if isinstance(ns, (list, tuple)) else (str(ns),)
            return str(mode), chunk, namespace
        if isinstance(item, tuple) and len(item) == 2:
            mode, chunk = item
            return str(mode), chunk, ()
        return None, None, ()

    if isinstance(item, tuple) and len(item) == 2:
        mode, chunk = item
        return str(mode), chunk, ()

    # 回退: 第一种模式的单元输出
    return lg_modes[0] if lg_modes else None, item, ()


def _compose_sse_event(sse_event: str, namespace: tuple[str, ...]) -> str:
    """Namespace-qualified SSE event name, LangGraph Platform style.

    Root frames keep the bare event name; subgraph frames become
    ``mode|ns1|ns2`` so clients can tell them apart. The LangGraph SDK parses
    exactly this shape (``event.split("|").slice(1)``) and routes
    subagent-namespaced values away from the thread view.
    """
    if not namespace:
        return sse_event
    return "|".join((sse_event, *namespace))


#: 哨兵一代寻找身份还没有错过任何搜索。 在每一代人下面:
# 真实一代，所以它从来没有读作“已经在这个一代人那里要求”的。
_NEVER_LOOKED_UP = -1


def _NO_FEED_WRITES() -> int:  # noqa: N802 — a callable constant, not a class
    """Generation source for a path with no journal: the feed never moves."""
    return 0


class _MessageSeqStamper:
    """Attach each already-persisted message's feed seq to a ``values`` frame.

    A checkpoint carries no seq of its own and loses messages to summarization,
    so a client merging it with the seq-ordered thread feed cannot place a
    surviving old message once the feed's loaded page window no longer reaches
    back to it (#4666). The seq exists in the event store keyed by message
    identity; this carries it to the client and writes nothing back to the
    checkpoint.

    Cost is bounded to frames that introduce identities it has not resolved
    yet: a resolved seq is final (the feed's earliest-seq-wins rule), so it is
    never looked up twice, and in a real run the only frame that pays for a
    query is the one where compaction brings older messages back into view.

    A miss, unlike a hit, is only provisional. A message this run produces
    reaches a frame before ``RunJournal`` flushes it, so it legitimately misses
    and would stay unstamped for the whole run if that answer were kept — the
    long run that then rolls past the history page and compacts is exactly the
    case this stamper exists for. Misses are therefore re-asked, but only once
    the feed has actually gained rows, which *feed_generation* reports; frames
    alone never trigger a retry. A failed lookup is a miss under the same rule,
    so a transient store error costs one generation, not the run.

    An unstamped message needs no seq while it is still streaming: appending it
    at the tail is already its correct position.
    """

    __slots__ = ("_store", "_thread_id", "_user_id", "_seqs", "_missing", "_feed_generation")

    def __init__(self, event_store: Any, thread_id: str, *, feed_generation: Callable[[], int] | None = None) -> None:
        self._store = event_store
        self._thread_id = thread_id
        # 没有一代源(此路径上没有日记),没有任何信息可以
        # 报告一个种子写入，所以一个错失会被缓存而不再在
        # 每个帧被重新请求:一个常数读作"种子没有移动".
        self._feed_generation = feed_generation if feed_generation is not None else _NO_FEED_WRITES
        # 软解一次于构建时间，如后台任务的写道:一个从未继承过 auth上下文var e.g. ). 一个无主的预定任务)写行，编号为 user_id,因此由同名的ID来进行搜索过滤，
        # 被盖有-或根本不用- 而不是由db商店严格的 AUTO 默认每帧提高。
        user = get_current_user()
        self._user_id: str | None = str(user.id) if user is not None else None
        self._seqs: dict[str, int] = {}
        # 身份 - > 种子生成器其最后一次浏览缺失。
        self._missing: dict[str, int] = {}

    async def stamp(self, payload: Any) -> Any:
        if self._store is None or not isinstance(payload, Mapping):
            return payload
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            return payload

        identities = [message_identity(m) if isinstance(m, Mapping) else None for m in messages]
        # 在搜索前读取， 永远不要读取: 写入中
        # 后， 就会通过错误记录的生成， 从而
        # 重新显示。 反向命令可以隐藏这样的写。
        generation = self._feed_generation()
        unresolved = {i for i in identities if i is not None and i not in self._seqs and self._missing.get(i, _NEVER_LOOKED_UP) != generation}
        if unresolved:
            try:
                found = await self._store.get_message_seqs(self._thread_id, sorted(unresolved), user_id=self._user_id)
            except Exception:
                # 定位是一种增强:一个没有后续的客户返
                # 回到自己的命令规则。 绝不会失败它。
                logger.warning("Failed to resolve message seqs for thread %s", self._thread_id, exc_info=True)
                found = {}
            self._seqs.update(found)
            self._missing.update(dict.fromkeys(unresolved - found.keys(), generation))

        stamped = [attach_message_seq(message, seq) if identity is not None and (seq := self._seqs.get(identity)) is not None else message for message, identity in zip(messages, identities, strict=True)]
        return {**payload, "messages": stamped}


def _build_seq_stamper(event_store: Any, thread_id: str, journal: Any) -> _MessageSeqStamper:
    """Build the run's stamper, reading feed writes from *journal*.

    The journal owns the writes that turn a lookup miss into a hit, so it is
    also what can tell the stamper that a cached miss is worth re-asking. A run
    without one has no writer to report, and the stamper falls back to keeping
    its misses.
    """
    return _MessageSeqStamper(
        event_store,
        thread_id,
        feed_generation=(lambda: journal.feed_generation) if journal is not None else None,
    )


async def _publish_stream_item(
    *,
    bridge: Any,
    run_id: str,
    mode: str,
    chunk: Any,
    namespace: tuple[str, ...],
    file_tool_chunk_batcher: Any,
    subagent_events: Any,
    seq_stamper: Any = None,
) -> None:
    """Publish one stream frame, preserving the subgraph namespace.

    A subgraph frame published under a bare event name impersonates the root
    graph: a delegated subagent's ``values`` snapshot then replaces the whole
    thread view in SDK clients and its token chunks flood the parent message
    stream (#4399). Subgraph frames therefore keep their namespace in the event
    name and bypass the root-only consumers (file-tool chunk batcher, subagent
    event persistence — task_* lifecycle events are root frames already).
    """
    sse_event = _compose_sse_event(_lg_mode_to_sse_event(mode), namespace)
    if namespace:
        await bridge.publish(run_id, sse_event, serialize(chunk, mode=mode))
        return
    if file_tool_chunk_batcher is not None and mode != "messages":
        pending_chunks = file_tool_chunk_batcher.finish() if mode == "values" else file_tool_chunk_batcher.flush()
        for publish_chunk in pending_chunks:
            await bridge.publish(run_id, "messages", serialize(publish_chunk, mode="messages"))
    chunks_to_publish = file_tool_chunk_batcher.push(chunk) if mode == "messages" and file_tool_chunk_batcher is not None else [chunk]
    for publish_chunk in chunks_to_publish:
        payload = serialize(publish_chunk, mode=mode)
        if mode == "values" and seq_stamper is not None:
            # 根帧仅: a 子智能体' s快照不属于此
            # 会话的种子命令(上面的命名空间分支返回)。
            payload = await seq_stamper.stamp(payload)
        await bridge.publish(run_id, sse_event, payload)
    if mode == "custom":
        await subagent_events.add(chunk)
