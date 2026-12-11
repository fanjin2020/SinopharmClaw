"""Deterministic read-before-write gate for file-modifying tools (issue #3857).

The lead agent's duplicate-output failure mode (the same report section
appended five times) came from "append-only, never read back" writes. This
middleware enforces a version gate: modifying an existing file requires a
``read_file`` of the file's *current* version earlier in the conversation.

Design invariants:
- Tools stay stateless. The read mark (``sha256`` of the full file content)
  is stamped on the ``read_file`` ToolMessage's ``additional_kwargs``, so the
  gate's state lives in ``state["messages"]``.
- Summarization deleting the read result deletes the mark with it — the gate
  can never pass while the read content is gone from context.
- Writes never refresh marks: any successful write changes the file hash and
  therefore invalidates every earlier read, forcing a re-read between
  consecutive modifications.
- Gate check and tool execution are serialized per (scope, path): LangGraph
  runs the tool calls of one AIMessage concurrently, so without a critical
  section two same-turn writes could both pass on one stale mark before
  either mutation lands. The same lock covers ``read_file`` + mark stamping,
  so a mark always hashes the version the model was actually shown.
- Fail-open: if the gate itself cannot inspect the file (sandbox hiccup,
  binary content, or sandboxes like AIO/E2B that report read failures as
  ``"Error: ..."`` strings instead of raising), it lets the tool run and
  produce its own error.
- Blocked payloads are dead weight: the call never ran, and the gate demands
  a re-read plus a fresh call, so the model re-emits the content anyway. The
  blocked ToolMessage carries ``WRITE_BLOCK_KEY`` and ``wrap_model_call``
  replaces the paired call's payload arguments (``content``, ``old_str``,
  ``new_str``) with a short deterministic placeholder in the *model-bound
  request only*. ``state["messages"]``, tool receipts, and the run journal
  keep the original arguments, and nothing is externalized to disk: handing
  the model a file reference to content it must re-derive after reading the
  target would only invite bypassing the gate through ``bash``.
"""

import asyncio
import hashlib
import logging
import posixpath
import threading
import weakref
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, InvalidStateError
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from deerflow.agents.middlewares.tool_call_args import pair_tool_call_results, rewrite_messages_tool_call_args
from deerflow.agents.middlewares.tool_result_meta import TOOL_META_KEY, normalize_tool_result, stamp_exception_meta
from deerflow.config.read_before_write_config import ReadBeforeWriteConfig
from deerflow.sandbox.exceptions import SandboxAuthorizationError
from deerflow.sandbox.read_file_contract import READ_FILE_EMPTY, READ_FILE_NO_CONTENT_RESULTS, count_file_lines
from deerflow.sandbox.tools import (
    read_current_file_content,
    sandbox_authorization_scope,
    sandbox_authorization_scope_async,
)

logger = logging.getLogger(__name__)

READ_MARK_KEY = "deerflow_read_mark"
#:被印在门口被锁的通电话错误上 ToolMessage ``{"path", "tool"}``.
WRITE_BLOCK_KEY = "deerflow_write_block"

_READ_TOOLS = frozenset({"read_file"})
_GATED_WRITE_TOOLS = frozenset({"write_file", "str_replace"})
# 请求数据每个门上工具的参数——大部分是写出调用，
# 其他所有(路径，描述，旗帜)在块后都保持可见。
_PAYLOAD_FIELDS: dict[str, tuple[str, ...]] = {
    "write_file": ("content",),
    "str_replace": ("old_str", "new_str"),
}
# 对给定请求数据的定型，所以重复的模型调用会保留
# 相同的请求前缀(即时caching)而不会漂移。
_ELIDED_PAYLOAD_TEMPLATE = "[payload elided: {chars} chars; this {tool_name} call was blocked by the read-before-write gate and nothing was written]"

# AIO / E2B -tyle 沙箱将读出失败(包括缺失的
# 文件)转换为"错误:."字符串而不是提高。 带有这个前缀
# 的内容被视作"不能检查"——大门没有打开，没有标记被盖章。
_UNINSPECTABLE_CONTENT_PREFIX = "Error:"

_BLOCK_MESSAGE = "Error: {tool_name} blocked — {path} already exists ({line_desc}) and you have not read its current version. Any write invalidates earlier reads, so re-read before every modification. {read_hint}"


# per-(scope, path) 锁定序列化门检查 + 工具执行。
# 模式与 sandbox/ file_operation_lock.py
# 相同 WeakValueDictionary, 但单独命
# 名空间: 工具内部文件锁只守护突变， 而这个也跨越了它之前的授权。
class _GateLock:
    """Cross-thread gate whose async waiters never occupy executor workers."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._locked = False
        self._waiters: set[Future[None]] = set()

    def acquire(self) -> bool:
        with self._condition:
            self._condition.wait_for(lambda: not self._locked)
            self._locked = True
        return True

    async def acquire_async(self) -> None:
        while True:
            with self._condition:
                if not self._locked:
                    self._locked = True
                    return
                waiter: Future[None] = Future()
                self._waiters.add(waiter)
            try:
                # 每个呼叫者拥有它的信号，因此取消不能取消
                # 另一个循环的服务员，或者留下最终的锁收购。
                await asyncio.wrap_future(waiter)
            finally:
                with self._condition:
                    self._waiters.discard(waiter)

    def release(self) -> None:
        with self._condition:
            if not self._locked:
                raise RuntimeError("release unlocked gate")
            self._locked = False
            waiters = tuple(self._waiters)
            self._waiters.clear()
            self._condition.notify_all()
        # 未来的回调可以安排其他事件循环的工作。 释放状
        # 态锁后通知， 并容忍同时取消服务员。 Name
        # 唤醒大家:重新获得之前取消的呼叫者，不
        # 得让剩下的服务员在一扇未解锁的门上入睡。
        for waiter in waiters:
            try:
                waiter.set_result(None)
            except InvalidStateError:
                if not waiter.cancelled():
                    raise

    def locked(self) -> bool:
        with self._condition:
            return self._locked

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()


_GATE_LOCKS: weakref.WeakValueDictionary[tuple[str, str], _GateLock] = weakref.WeakValueDictionary()
_GATE_LOCKS_GUARD = threading.Lock()


def _get_gate_lock(scope: str, norm_path: str) -> _GateLock:
    key = (scope, norm_path)
    with _GATE_LOCKS_GUARD:
        lock = _GATE_LOCKS.get(key)
        if lock is None:
            lock = _GateLock()
            _GATE_LOCKS[key] = lock
        return lock


def _normalize_mark_path(path: str) -> str:
    return posixpath.normpath(path)


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


async def _await_off_thread(task: asyncio.Task[Any]) -> Any:
    """Drain an already-dispatched worker operation before propagating cancellation."""
    first_cancel: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if task.cancelled():
                if first_cancel is not None:
                    raise first_cancel
                raise
            if first_cancel is None:
                first_cancel = exc
            if not task.done():
                continue
        except BaseException:
            if first_cancel is None:
                raise
        else:
            if first_cancel is None:
                return result

        if first_cancel is not None:
            if task.done() and not task.cancelled():
                task.exception()
            raise first_cancel


async def _acquire_gate_lock(lock: _GateLock) -> None:
    """Wait without reserving the executor needed by the current gate holder."""
    await lock.acquire_async()


class ReadBeforeWriteMiddleware(AgentMiddleware):
    """Version gate: block writes to existing files not read at their current version."""

    def __init__(
        self,
        content_reader: Callable[[Any, str], str] | None = None,
        *,
        config: ReadBeforeWriteConfig | None = None,
    ) -> None:
        super().__init__()
        self._content_reader = content_reader or read_current_file_content
        self._config = config if config is not None else ReadBeforeWriteConfig()

    def release_policy_parameters(self) -> dict[str, object]:
        return {"config": self._config.model_dump(mode="python")}

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        name = request.tool_call.get("name")
        if name in _GATED_WRITE_TOOLS:
            path = self._requested_path(request)
            if path is None:
                return handler(request)
            try:
                with sandbox_authorization_scope(request.runtime):
                    with self._lock_for(request, path):
                        blocked = self._check_write_gate(request)
                        if blocked is not None:
                            # 印花 deerflow_tool_meta,所以 ToolProgressMiddleware
                            # 可以将被封杀的书写进行分类，即使它绕过 ToolErrorHandlingMiddleware.
                            return normalize_tool_result(blocked)
                        return handler(request)
            except SandboxAuthorizationError as exc:
                return self._authorization_error_result(request, exc)
        if name in _READ_TOOLS:
            path = self._requested_path(request)
            if path is None:
                return handler(request)
            try:
                with sandbox_authorization_scope(request.runtime):
                    with self._lock_for(request, path):
                        result = handler(request)
                        self._attach_read_mark(request, result)
                        return result
            except SandboxAuthorizationError as exc:
                return self._authorization_error_result(request, exc)
        return handler(request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        name = request.tool_call.get("name")
        if name in _GATED_WRITE_TOOLS:
            path = self._requested_path(request)
            if path is None:
                return await handler(request)
            try:
                async with sandbox_authorization_scope_async(request.runtime):
                    lock = self._lock_for(request, path)
                    await _acquire_gate_lock(lock)
                    try:
                        check_task = asyncio.create_task(asyncio.to_thread(self._check_write_gate, request))
                        blocked = await _await_off_thread(check_task)
                        if blocked is not None:
                            return normalize_tool_result(blocked)
                        return await handler(request)
                    finally:
                        lock.release()
            except SandboxAuthorizationError as exc:
                return self._authorization_error_result(request, exc)
        if name in _READ_TOOLS:
            path = self._requested_path(request)
            if path is None:
                return await handler(request)
            try:
                async with sandbox_authorization_scope_async(request.runtime):
                    lock = self._lock_for(request, path)
                    await _acquire_gate_lock(lock)
                    try:
                        result = await handler(request)
                        mark_task = asyncio.create_task(asyncio.to_thread(self._attach_read_mark, request, result))
                        await _await_off_thread(mark_task)
                        return result
                    finally:
                        lock.release()
            except SandboxAuthorizationError as exc:
                return self._authorization_error_result(request, exc)
        return await handler(request)

    @staticmethod
    def _authorization_error_result(request: ToolCallRequest, exc: SandboxAuthorizationError) -> ToolMessage:
        """Return the normal tool-level denial instead of failing open or the run."""
        tool_name = str(request.tool_call.get("name") or "unknown_tool")
        tool_call_id = str(request.tool_call.get("id") or "missing-tool-call-id")
        detail = str(exc).strip() or exc.__class__.__name__
        message = ToolMessage(
            content=f"Error: {detail}",
            tool_call_id=tool_call_id,
            name=tool_name,
            status="error",
        )
        return stamp_exception_meta(message, f"{exc.__class__.__name__}: {detail}")

    # --锁取 -- --"入"出"入"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"出"

    def _lock_for(self, request: ToolCallRequest, path: str) -> _GateLock:
        return _get_gate_lock(self._lock_scope(request), _normalize_mark_path(path))

    @staticmethod
    def _lock_scope(request: ToolCallRequest) -> str:
        """Scope locks per thread (or sandbox) so unrelated agents never contend."""
        context = getattr(request.runtime, "context", None)
        if isinstance(context, dict):
            thread_id = context.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                return thread_id
        state = request.state
        if isinstance(state, dict):
            from deerflow.sandbox.overwrite import unwrap_sandbox

            sandbox_state, _ = unwrap_sandbox(state.get("sandbox"))
            if isinstance(sandbox_state, dict):
                sandbox_id = sandbox_state.get("sandbox_id")
                if isinstance(sandbox_id, str) and sandbox_id:
                    return sandbox_id
        return "global"

    # ——出门--------------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _check_write_gate(self, request: ToolCallRequest) -> ToolMessage | None:
        tool_call = request.tool_call
        path = self._requested_path(request)
        if path is None:
            return None
        try:
            current = self._content_reader(request.runtime, path)
        except FileNotFoundError:
            # write_file 创建文件。 str_replace 显示自己的错误。
            return None
        except SandboxAuthorizationError:
            raise
        except Exception:
            logger.warning("read-before-write gate could not inspect %r; allowing the write (fail-open)", path, exc_info=True)
            return None
        if current.startswith(_UNINSPECTABLE_CONTENT_PREFIX):
            # 出错-字符串沙箱读取道 AIO / E2B:"失
            # 差"和"不可读"在这里是无法分辨的，所以失败时允许
            # 访问——创建收益和真正的失败与工具本身相去相去。
            logger.debug("read-before-write gate got an error-string read for %r; allowing the write (fail-open)", path)
            return None
        norm_path = _normalize_mark_path(path)
        if self._latest_mark_hash(request.state, norm_path) == _content_hash(current):
            return None
        tool_name = str(tool_call.get("name", "write"))
        # count_file_lines 匹配 LocalSandbox. read_file
        # 行号与出站时间的通缩-标记公式在_truncate_read_file_output中，因
        # 此这里所报的数字与 start_line / end_line 相符合，该模式可以回放。
        line_count = count_file_lines(current)
        line_desc = f"{line_count} line" if line_count == 1 else f"{line_count} lines"
        if line_count == 0:
            # 空文件: 区域读取没有问题。 提示要简单。
            read_hint = "Call read_file on it first, check what is already there, then retry."
        else:
            start = max(1, line_count - 29)
            read_hint = f"Call read_file on it first (e.g. start_line={start}, end_line={line_count}), check what is already there, then retry."
        blocked = ToolMessage(
            content=_BLOCK_MESSAGE.format(tool_name=tool_name, path=path, line_desc=line_desc, read_hint=read_hint),
            tool_call_id=str(tool_call.get("id", "")),
            name=tool_name,
            status="error",
            additional_kwargs={
                WRITE_BLOCK_KEY: {"path": norm_path, "tool": tool_name},
                # 封口前门元数据这么说 normalize_tool_result文本时速
                # 不能错误分类一个数值行数(e.g. 401, 403, 500))作为。
                # HTTP 错误代码。 normalize_tool_message 当存
                # 在时返回早期 TOOL_META_KEY 找到条目( 编号:幂等性警卫。
                TOOL_META_KEY: {
                    "status": "error",
                    "error_type": None,
                    "recoverable_by_model": True,
                    "recommended_next_action": "try_alternative",
                    "source": "tool_return",
                },
            },
        )
        return blocked

    @staticmethod
    def _requested_path(request: ToolCallRequest) -> str | None:
        args = request.tool_call.get("args") or {}
        if not isinstance(args, dict):
            return None
        path = args.get("path")
        return path if isinstance(path, str) and path else None

    @staticmethod
    def _latest_mark_hash(state: Any, norm_path: str) -> str | None:
        messages = state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
        if not messages:
            return None
        for message in reversed(messages):
            if not isinstance(message, ToolMessage):
                continue
            mark = (message.additional_kwargs or {}).get(READ_MARK_KEY)
            if isinstance(mark, dict) and mark.get("path") == norm_path:
                mark_hash = mark.get("hash")
                return mark_hash if isinstance(mark_hash, str) else None
        return None

    # --型号为请求数据平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-平面-

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        return handler(self._elide_blocked_payloads(request))

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        # 纯入宫重写:没有沙箱或文件一/O,所以它会留在回环上。
        return await handler(self._elide_blocked_payloads(request))

    def _elide_blocked_payloads(self, request: ModelRequest) -> ModelRequest:
        if not self._config.elide_blocked_payloads:
            return request
        messages = getattr(request, "messages", None)
        if not isinstance(messages, list):
            return request
        patched = elide_blocked_write_payloads(messages, min_chars=self._config.elide_min_chars)
        if patched is None:
            return request
        return request.override(messages=patched)

    # ——标记印记 --------------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _attach_read_mark(self, request: ToolCallRequest, result: ToolMessage | Command) -> None:
        path = self._requested_path(request)
        if path is None:
            return
        tool_call_id = str(request.tool_call.get("id") or "")
        message = self._extract_tool_message(result, tool_call_id=tool_call_id)
        if message is None:
            logger.debug("read-before-write mark skipped for %r: no result matching request tool_call_id %r", path, tool_call_id)
            return
        if message.status == "error":
            return
        # 带内合同出错(无效范围， start_line 超过文
        # 件长度等)由 LangChain 以状态="成功"来返
        # 回，尽管模型没有收到真实的文件内容。 印出散列将打开模
        # 型从未实际读过的文件的写出门——问题的根源#6019.
        # READ_FILE_EMPTY 是空文件或仅包含空
        # 白行的有效区域的成功读取。它像任何成功的读取范围
        # 一样，会印出当前文件的全散列并能够满足大门的要求。
        tool_content = message.content if isinstance(message.content, str) else ""
        if tool_content.strip() in READ_FILE_NO_CONTENT_RESULTS - {READ_FILE_EMPTY}:
            logger.debug(
                "read-before-write mark skipped for %r: in-band no-content result from read_file",
                path,
            )
            return
        try:
            content = self._content_reader(request.runtime, path)
        except SandboxAuthorizationError:
            raise
        except Exception:
            logger.debug("read-before-write mark skipped for %r: file not hashable", path, exc_info=True)
            return
        if content.startswith(_UNINSPECTABLE_CONTENT_PREFIX):
            logger.debug("read-before-write mark skipped for %r: error-string read channel", path)
            return
        message.additional_kwargs[READ_MARK_KEY] = {
            "path": _normalize_mark_path(path),
            "hash": _content_hash(content),
        }

    @staticmethod
    def _extract_tool_message(result: ToolMessage | Command, *, tool_call_id: str) -> ToolMessage | None:
        if isinstance(result, ToolMessage):
            return result if result.tool_call_id == tool_call_id else None
        if isinstance(result, Command) and isinstance(result.update, dict):
            messages = result.update.get("messages")
            if isinstance(messages, ToolMessage):
                messages = [messages]
            if isinstance(messages, (list, tuple)):
                # 命令更新可能包含其他调用的结果。 它们不
                # 是此读取成功的证据， 绝不能收到它的标记。
                return next((message for message in reversed(messages) if isinstance(message, ToolMessage) and message.tool_call_id == tool_call_id), None)
        return None


# --被封请求数据去除(政策) -- --.


def elide_blocked_write_payloads(messages: list[Any], *, min_chars: int) -> list[Any] | None:
    """Return ``messages`` with gate-blocked write payloads replaced by placeholders, or ``None`` if unchanged.

    Only the policy lives here: a call qualifies when a ``WRITE_BLOCK_KEY``
    ToolMessage answered it, and its payload fields become
    ``_ELIDED_PAYLOAD_TEMPLATE``. The surface-by-surface rewrite (structured
    ``tool_calls``, raw provider payload, ``tool_use`` blocks, chunk args) is
    ``tool_call_args.rewrite_messages_tool_call_args``, which never mutates the
    input and passes untouched messages through by identity, so the stored
    history keeps the original arguments and the output is identical across
    model calls.
    """
    blocked = _blocked_call_occurrences(messages)
    if not blocked:
        return None

    def replacement_for(message: AIMessage, tool_call: dict[str, Any]) -> dict[str, Any] | None:
        if (id(message), tool_call.get("id")) not in blocked:
            return None
        args = tool_call.get("args")
        return _elide_args(args, str(tool_call.get("name")), min_chars) if isinstance(args, dict) else None

    return rewrite_messages_tool_call_args(messages, replacement_for)


def _blocked_call_occurrences(messages: list[Any]) -> set[tuple[int, str]]:
    """Return ``(id(ai_message), call_id)`` for every call occurrence answered by a gate-blocked result.

    Pairing is per occurrence (``tool_call_args.pair_tool_call_results``):
    tool-call ids may repeat across assistant turns, so a history-wide id set
    would also hit an earlier (or later) *successful* call with the same id
    and mislabel it as blocked.
    """
    return {(id(occurrence.message), occurrence.call_id) for occurrence in pair_tool_call_results(messages) if occurrence.result is not None and isinstance((occurrence.result.additional_kwargs or {}).get(WRITE_BLOCK_KEY), dict)}


def _elide_args(args: dict[str, Any], tool_name: str, min_chars: int) -> dict[str, Any] | None:
    fields = _PAYLOAD_FIELDS.get(tool_name)
    if not fields:
        return None
    elided: dict[str, Any] | None = None
    for field in fields:
        value = args.get(field)
        if not isinstance(value, str) or not value or len(value) < min_chars:
            continue
        if elided is None:
            elided = dict(args)
        elided[field] = _ELIDED_PAYLOAD_TEMPLATE.format(chars=len(value), tool_name=tool_name)
    return elided
