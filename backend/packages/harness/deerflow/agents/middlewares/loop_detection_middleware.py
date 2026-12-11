"""Middleware to detect and break repetitive tool call loops.

P0 safety: prevents the agent from calling the same tool with the same
arguments indefinitely until the recursion limit kills the run.

Detection strategy:
  1. After each model response, hash the tool calls (name + args).
  2. Track recent hashes in a sliding window.
  3. If the same hash appears >= warn_threshold times, queue a
     "you are repeating yourself — wrap up" warning for the current
     thread/run. The warning is **injected at the next model call** (in
     ``wrap_model_call``) as a ``HumanMessage`` appended to the message
     list, *after* all ToolMessage responses to the previous
     AIMessage(tool_calls).
  4. If it appears >= hard_limit times, strip all tool_calls from the
     response so the agent is forced to produce a final text answer.

Why the warning is injected at ``wrap_model_call`` instead of
``after_model``:

  ``after_model`` fires immediately after the model emits an
  ``AIMessage`` that may carry ``tool_calls``. The tools node has not
  run yet, so no matching ``ToolMessage`` exists in the history. Any
  message we add here lands *between* the assistant's tool_calls and
  their responses. OpenAI/Moonshot reject the next request with
  ``"tool_call_ids did not have response messages"`` because their
  validators require the assistant's tool_calls to be followed
  immediately by tool messages. Anthropic also disallows mid-stream
  ``SystemMessage``. By deferring the warning to ``wrap_model_call``,
  every prior ToolMessage is already present in the request's message
  list and the warning is appended at the end — pairing intact, no
  ``AIMessage`` semantics are mutated.

Queued warnings are intentionally transient. If a run ends before the
next model request drains a queued warning, ``after_agent`` drops it
instead of carrying it into a later invocation for the same thread. The
hard-stop path still forces termination when the configured safety limit
is reached.

Detection histories and warning-suppression state are scoped by
``(thread_id, run_id)`` because one compiled graph can serve many runs for
the same conversation. They deliberately survive ``after_agent``: a
single Gateway run may re-enter that graph for hidden goal continuations,
and those continuations share one loop budget. A later user run receives a
fresh budget even when it reuses the graph. Standalone library invocations
that omit ``run_id`` receive an opaque fallback ID anchored to LangGraph's
run-scoped ``Runtime.control`` object, so replacement ``Runtime`` wrappers
share one budget within an invocation while a later invocation starts fresh.

Stop-reason surfacing (#3875 Phase 2):
  Like the token-budget guard, the loop hard stop does NOT raise — it
  strips ``tool_calls`` so the agent loop terminates naturally with a
  final answer. To let the caller (the subagent executor) distinguish a
  loop-capped completion from a clean one, the run that triggered the hard
  stop is recorded in ``_stop_reason`` and exposed via
  :meth:`consume_stop_reason`. The executor collects that reason alongside
  the token-budget guard's so a loop-capped run surfaces as
  ``completed + loop_capped`` and the lead/ledger can tell it was capped
  without parsing result text.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

from deerflow.agents.middlewares._bounded_dict import BoundedDict
from deerflow.agents.middlewares.audit_context import (
    LOOP_DETECTION_RECORDER_CONTEXT_KEY,
    resolve_audit_recorder,
)
from deerflow.agents.middlewares.tool_call_metadata import clone_ai_message_with_tool_calls
from deerflow.runtime.events.catalog import MIDDLEWARE_LOOP_DETECTION_TAG

if TYPE_CHECKING:
    from deerflow.config.loop_detection_config import LoopDetectionConfig

logger = logging.getLogger(__name__)

# 默认——可以通过构建器被推翻
_DEFAULT_WARN_THRESHOLD = 3  # 3次相同通话后注射警告
_DEFAULT_HARD_LIMIT = 5  # 5个相同电话后停止使用
_DEFAULT_WINDOW_SIZE = 20  # 最后一个 N 工具调用音轨
_DEFAULT_MAX_TRACKED_THREADS = 100  # 履带式线程/运行范围限制 LRU
_DEFAULT_TOOL_FREQ_WARN = 30  # 30次呼叫后警告同一工具类型
_DEFAULT_TOOL_FREQ_HARD_LIMIT = 50  # 50次呼叫后， 部队停止使用同一工具类型
_MAX_PENDING_WARNINGS_PER_RUN = 4
# 代表 ``read_file`` 在调用键中省略
# ``end_line``:读取行到最后一行，这与任何编号的绑定都不同。
_OPEN_ENDED_READ = "end"
# 沙箱通用键道上的工具， ``description`` 只是对调用的解释
# UI,在其他地方 ``description`` 可以是操作的请求数据
# ``update_agent`` / ``setup_agent`` 坚持。 MCP
# 等工具，如 ``create_issue`` 发送，所以它留在了键道上。
_UI_NARRATION_TOOLS = frozenset({"bash", "ls", "glob", "grep"})

type _RunScopeKey = tuple[str, str | None]


def _normalize_tool_call_args(raw_args: object) -> tuple[dict, str | None]:
    """Normalize tool call args to a dict plus an optional fallback key.

    Some providers serialize ``args`` as a JSON string instead of a dict.
    We defensively parse those cases so loop detection does not crash while
    still preserving a stable fallback key for non-dict payloads.
    """
    if isinstance(raw_args, dict):
        return raw_args, None

    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}, raw_args

        if isinstance(parsed, dict):
            return parsed, None
        return {}, json.dumps(parsed, sort_keys=True, default=str)

    if raw_args is None:
        return {}, None

    return {}, json.dumps(raw_args, sort_keys=True, default=str)


def _coerce_line_number(value: object) -> int | None:
    """Parse one ``read_file`` line bound, or ``None`` when absent or unusable."""
    try:
        line = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        # OverflowError: 模型发送 JSON 数字，例如 ``1e999``
        # 将浮点画为“ inf”, ``int()`` 拒绝。 把它当作其
        # 他无法使用的约束， 这样密钥衍生不能崩溃 after_model 钩子。
        return None
    return max(line, 1)


def _normalized_read_range(args: dict) -> tuple[int, int | None]:
    """Normalize ``read_file``'s line range into one comparable window.

    Omitting ``end_line`` reads through the last line, so it normalizes to
    ``None`` (open-ended) rather than collapsing onto ``start_line``: that keeps
    ``read_file(path)`` and ``read_file(path, start_line=1)`` — the same read,
    written two ways — on a single key. A reversed range is ordered, so one
    window written either way also produces a single key.

    The window is otherwise kept exact. Quantizing it into 200-line buckets (the
    original heuristic) collapsed every read shorter than a bucket onto its
    neighbours, so an agent paging a file in 40-line chunks tripped the hard
    stop on its fifth *distinct* read — while ``read_file``'s own truncation
    notice tells the model to page with ``start_line``/``end_line``. Bucketing
    cannot separate progress from repetition in general: equality keys can only
    approximate range overlap, and the approximation was erasing the offset that
    distinguishes the two. An exact window still catches the loop this layer
    exists for — the same read emitted over and over — and a loop that jitters
    its bounds is what Layer 2's per-tool frequency window covers.
    """
    start_line = _coerce_line_number(args.get("start_line"))
    end_line = _coerce_line_number(args.get("end_line"))
    if start_line is None:
        start_line = 1
    if end_line is not None and end_line < start_line:
        start_line, end_line = end_line, start_line
    return start_line, end_line


def _stable_tool_key(name: str, args: dict, fallback_key: str | None) -> str:
    """Derive a stable key from the args that change what a call does."""
    if name == "read_file" and fallback_key is None:
        path = args.get("path") or ""
        start_line, end_line = _normalized_read_range(args)
        return f"{path}:{start_line}-{end_line if end_line is not None else _OPEN_ENDED_READ}"

    # write_file / str_replace 内容敏感: 相
    # 同路径在迭接期间可能会被不同的有效载荷所更新。 只有突出的域(路
    # 径)才能崩溃不同的呼叫，所以我们散去全速减速 false 正数。
    if name in {"write_file", "str_replace"}:
        if fallback_key is not None:
            return fallback_key
        return json.dumps(args, sort_keys=True, default=str)

    if fallback_key is not None:
        return fallback_key

    # 所有其他论点都能够改变呼叫的作用:只按键一个突出领域(``path``
    # /``url``/``query``倒闭的呼唤 a URL 或查询
    # (``start_index``, ``page``, ``cursor``)
    # 并重写一个技能文件到一个单一的密钥上，所以第五个*ix*
    # 调用硬通取了运行。 A 沙箱工具的 UI 解开叙述，所以重写不能重复
    # 调用新( #1905).
    if name in _UI_NARRATION_TOOLS:
        args = {field: value for field, value in args.items() if field != "description"}
    return json.dumps(args, sort_keys=True, default=str)


def _hash_tool_calls(tool_calls: list[dict]) -> str:
    """Deterministic hash of a set of tool calls (name + stable key).

    This is intended to be order-independent: the same multiset of tool calls
    should always produce the same hash, regardless of their input order.
    """
    # 将每个工具调用规范为稳定(名称，密钥)结构。
    normalized: list[str] = []
    for tc in tool_calls:
        name = tc.get("name", "")
        args, fallback_key = _normalize_tool_call_args(tc.get("args", {}))
        key = _stable_tool_key(name, args, fallback_key)

        normalized.append(f"{name}:{key}")

    # 排序相同多集呼叫的相接方式发出相同的命令。
    normalized.sort()
    blob = json.dumps(normalized, sort_keys=True, default=str)
    return hashlib.md5(blob.encode()).hexdigest()[:12]


# 警告级别信件要求智能体收尾， 但不能让它放弃它被要求坚
# 持的工作: a 子智能体任务名称输出文件会停止 * *
# 工具调用， 包括发送结果的写入， 并在磁盘上无内容的
# 情况下以“ 完成” 完成。 因此， 结束可以让一个有界
# 限的保存/ 读取/ 重写在最后的答案之前， 而不重用。
# 循环写入或绕过已读出前的写出器。它也叫
# present_files:一个智能体只告诉停止调用工
# 具，以显示它已经创建的输出，所以运行失败了它的发
# 送检查。下面的硬站路径没有改变(它条工具调用)。
_WRAP_UP_INSTRUCTIONS = (
    "If your task asks you to save results to a file, first write what you have collected so far to that file "
    "with a file-writing tool (for example write_file, unless it is the looping tool). "
    "If the writer is itself looping, use a different available file-writing tool. "
    "If a save is blocked by a read-before-write check, read the target file and retry the save once. "
    "Do not use a tool that this warning tells you to stop, or repeat a failed save loop. "
    "If no permitted save path is available or the retry fails, include the collected results in your final answer "
    "and state that the file was not saved. "
    "If present_files is available, present the files you already created in /mnt/user-data/outputs "
    "with one present_files call before answering, unless it is the looping tool. "
    "Then stop calling tools and produce your final answer. "
    "If you cannot complete the task, summarize what you accomplished so far."
)

_WARNING_MSG = "[LOOP DETECTED] You are repeating the same tool calls. Stop repeating them and wrap up now. " + _WRAP_UP_INSTRUCTIONS

_TOOL_FREQ_WARNING_MSG = "[LOOP DETECTED] You have called {tool_name} {count} times without producing a final answer. Stop calling {tool_name} and wrap up now. " + _WRAP_UP_INSTRUCTIONS

_HARD_STOP_MSG = "[FORCED STOP] Repeated tool calls exceeded the safety limit. Producing final answer with results collected so far."

_TOOL_FREQ_HARD_STOP_MSG = "[FORCED STOP] Tool {tool_name} called {count} times — exceeded the per-tool safety limit. Producing final answer with results collected so far."


@dataclass(frozen=True)
class _LoopDecision:
    """A loop-detection transition that may be persisted for audit."""

    message: str
    action: Literal["warn", "hard_stop"]
    detection_layer: Literal["identical_call_set", "tool_frequency"]
    tool_names: tuple[str, ...]
    count: int
    threshold: int

    @property
    def hard_stop(self) -> bool:
        return self.action == "hard_stop"


class LoopDetectionMiddleware(AgentMiddleware[AgentState]):
    """Detects and breaks repetitive tool call loops.

    Threshold parameters are validated upstream by :class:`LoopDetectionConfig`;
    construct via :meth:`from_config` to ensure values pass Pydantic validation.

    Args:
        warn_threshold: Number of identical tool call sets before injecting
            a warning message. Default: 3.
        hard_limit: Number of identical tool call sets before stripping
            tool_calls entirely. Default: 5.
        window_size: Size of the sliding window for tracking calls.
            Default: 20.
        max_tracked_threads: Maximum number of thread/run scopes to track before
            evicting the least recently used. The configuration name is retained
            for compatibility. Default: 100.
        tool_freq_warn: Maximum number of same-tool-type calls within a
            sliding window of ``_tool_freq_window`` before injecting a
            frequency warning. Catches cross-file read loops that
            hash-based detection misses. Default: 30 (within a window
            of 50).
        tool_freq_hard_limit: Maximum number of same-tool-type calls within
            a sliding window of ``_tool_freq_window`` before forcing a
            stop. Default: 50 (within a window of 50).
        tool_freq_overrides: Per-tool overrides for frequency thresholds,
            keyed by tool name. Each value is a ``(warn, hard_limit)`` tuple
            that replaces ``tool_freq_warn`` / ``tool_freq_hard_limit`` for
            that specific tool. Tools not listed here fall back to the global
            thresholds. Useful for raising limits on intentionally
            high-frequency tools (e.g. ``bash`` in batch pipelines) without
            weakening protection on all other tools. Default: ``None``
            (no overrides).
    """

    def __init__(
        self,
        warn_threshold: int = _DEFAULT_WARN_THRESHOLD,
        hard_limit: int = _DEFAULT_HARD_LIMIT,
        window_size: int = _DEFAULT_WINDOW_SIZE,
        max_tracked_threads: int = _DEFAULT_MAX_TRACKED_THREADS,
        tool_freq_warn: int = _DEFAULT_TOOL_FREQ_WARN,
        tool_freq_hard_limit: int = _DEFAULT_TOOL_FREQ_HARD_LIMIT,
        tool_freq_overrides: dict[str, tuple[int, int]] | None = None,
    ):
        super().__init__()
        self.warn_threshold = warn_threshold
        self.hard_limit = hard_limit
        self.window_size = window_size
        self.max_tracked_threads = max_tracked_threads
        self.tool_freq_warn = tool_freq_warn
        self.tool_freq_hard_limit = tool_freq_hard_limit
        self._default_tool_freq_thresholds = (tool_freq_warn, tool_freq_hard_limit)
        self._tool_freq_overrides: dict[str, tuple[int, int]] = tool_freq_overrides or {}
        # 第二层的窗口频率计数永远不能超过分数长度，因此分数
        # MUST 至少要与其相比最大的硬度限制——否则硬站
        # 分机是死码。 Do NOT 再用第1层'
        # ``window_size`` (不相干，默认低于freq阈
        # 值， e.g. 20 < 硬50; 频率窗口大小为
        # 在游戏中最大的硬度限制(全球+每个工具的覆盖),因此在
        # 分散的呼叫仍然从窗口衰减时，紧凑的爆发可以实际到达它。
        # 警告阈值被故意排除:一个理智的配置强制强制警告了QQ硬度
        # (用缩放来覆盖到硬度),而一个错误的配置加警告>硬度无
        # 论如何都会被硬度阻止，所以无法到达的警告是不可到达的。
        # 无害的，不能给窗户充气。
        self._tool_freq_window = max(
            self.window_size,
            self.tool_freq_hard_limit,
            *(hard for _, hard in self._tool_freq_overrides.values()),
        )
        self._lock = threading.Lock()
        # LangGraph 替换运行时每个图表节点，但保留一个用于整个
        # 引用的对象 RunControl。 嵌入器省略 run_id
        # 时稳定地锚到不透明符号的地图。 保留重注的锚也使CPython
        # 在地图直播时无法重新使用其地址。 使用“ CPython”。
        # after_agent 释放出正常引用，而盖子约束异常引用。
        self._fallback_run_ids: OrderedDict[int, tuple[object, str]] = OrderedDict()
        self._max_fallback_run_ids = max(1, self.max_tracked_threads * 2)
        self._history: OrderedDict[_RunScopeKey, list[str]] = OrderedDict()
        self._warned: dict[_RunScopeKey, set[str]] = defaultdict(set)
        # 窗口为每工具型频率:最近每跑范围的工具名，被修剪为
        # ``window_size``,因此计数衰变而不是生长为单调
        # (取代了旧的单调 ``_tool_freq`` 整数).
        self._tool_name_history: defaultdict[_RunScopeKey, deque[str]] = defaultdict(deque)
        # 倒计时器，倒置 freq_count 是在 O(1)
        # 而不是扫描每个窗口的全窗口工具调用单高的每台工具覆
        # 盖(e.g。击打 :{hard_limit:1000}
        # )在全球范围充气了窗口，因此扫描每个工具的每个呼叫
        # 都要花费1000美元。 反向附加增量和弹出左侧减值。
        self._tool_name_counter: defaultdict[_RunScopeKey, Counter[str]] = defaultdict(Counter)
        # 每套工具名已经在Layle 2中警告过， 因此
        # 频率警告被一次而不是每次呼叫中都排出。 当窗口
        # 计数衰减回到警告阈值以下时， 每个名称都清除，
        # 并反映散列层 ``_warned`` 的穿行。
        self._tool_freq_warned: dict[_RunScopeKey, set[str]] = defaultdict(set)
        # 下个模式调用时， 每行/ 运行警告队列以注入。
        # 由 ``after_model`` (检测)来充气并被
        # ``wrap_model_call`` (注射);参见模块多克弦。
        self._pending_warnings: dict[_RunScopeKey, list[str]] = defaultdict(list)
        self._pending_warning_touch_order: OrderedDict[_RunScopeKey, None] = OrderedDict()
        self._max_pending_warning_keys = max(1, self.max_tracked_threads * 2)
        # 停止理性的设定当一站起火#3875 第二阶段由键入 run_id (对齐)
        # ``TokenBudgetMiddleware``)和被约束——领先智能体中
        # 间软件实例在许多运行中是长寿命的， 因此没有上限， 每个循环的铅运行都会累积一
        # 个条目。 故意 NOT 清关出处 ``after_agent``/
        # ``_clear_current_run_pending_warnings`` 这么说
        # 编号子智能体执行器在运行返回后可以消耗它。 ``reset()``
        # 仍然丢弃它。 平行的边框所有者地图允许
        # ``reset(thread_id)`` 只删除会话其未确定的原因;
        # 地图都写下来，被拆掉，一起被弹出 ``_lock``.
        self._stop_reason: BoundedDict[str | None, str] = BoundedDict(1000)
        self._stop_reason_thread_id: BoundedDict[str | None, str] = BoundedDict(1000)

    def release_policy_parameters(self) -> dict[str, object]:
        return {
            "warn_threshold": self.warn_threshold,
            "hard_limit": self.hard_limit,
            "window_size": self.window_size,
            "max_tracked_threads": self.max_tracked_threads,
            "tool_freq_warn": self.tool_freq_warn,
            "tool_freq_hard_limit": self.tool_freq_hard_limit,
            "tool_freq_overrides": self._tool_freq_overrides,
        }

    @classmethod
    def from_config(cls, config: LoopDetectionConfig) -> LoopDetectionMiddleware:
        """Construct from a Pydantic-validated config, trusting its validation."""
        return cls(
            warn_threshold=config.warn_threshold,
            hard_limit=config.hard_limit,
            window_size=config.window_size,
            max_tracked_threads=config.max_tracked_threads,
            tool_freq_warn=config.tool_freq_warn,
            tool_freq_hard_limit=config.tool_freq_hard_limit,
            tool_freq_overrides={name: (o.warn, o.hard_limit) for name, o in config.tool_freq_overrides.items()},
        )

    def _get_thread_id(self, runtime: Runtime) -> str:
        """Extract thread_id from runtime context for per-thread tracking."""
        thread_id = runtime.context.get("thread_id") if runtime.context else None
        if thread_id:
            return str(thread_id)
        return "default"

    def _get_run_id(self, runtime: Runtime) -> str | None:
        """Extract run_id from runtime context for per-run warning scoping.

        Context presence is authoritative, including an explicit ``None``:
        ``SubagentExecutor`` later consumes the stop reason with its raw,
        possibly-None run_id, so normalizing that value would lose the signal.

        A RunnableConfig run_id exposed through ``Runtime.execution_info`` is
        the next-best stable identifier. If neither source provides one, use
        LangGraph's run-scoped ``Runtime.control`` object as the invocation
        anchor. LangGraph creates replacement Runtime wrappers per graph node,
        but preserves that control object across the invocation. The anchor is
        mapped to an opaque generated token instead of embedding ``id(anchor)``
        in the key, because CPython may reuse an address after garbage
        collection. The bounded map keeps a strong reference while active and
        is released by ``after_agent`` on the normal completion path.
        """
        ctx = getattr(runtime, "context", None)
        if isinstance(ctx, dict) and "run_id" in ctx:
            return ctx["run_id"]

        execution_info = getattr(runtime, "execution_info", None)
        execution_run_id = getattr(execution_info, "run_id", None)
        if execution_run_id is not None:
            return str(execution_run_id)

        control = getattr(runtime, "control", None)
        anchor = control if control is not None else runtime
        anchor_id = id(anchor)
        with self._lock:
            existing = self._fallback_run_ids.get(anchor_id)
            if existing is not None and existing[0] is anchor:
                self._fallback_run_ids.move_to_end(anchor_id)
                return existing[1]

            fallback_run_id = f"__invocation__:{uuid.uuid4().hex}"
            self._fallback_run_ids[anchor_id] = (anchor, fallback_run_id)
            self._fallback_run_ids.move_to_end(anchor_id)
            while len(self._fallback_run_ids) > self._max_fallback_run_ids:
                self._fallback_run_ids.popitem(last=False)
            return fallback_run_id

    def _release_fallback_run_id(self, runtime: Runtime) -> None:
        """Release a completed invocation's fallback anchor, if it used one."""
        ctx = getattr(runtime, "context", None)
        if isinstance(ctx, dict) and "run_id" in ctx:
            return

        execution_info = getattr(runtime, "execution_info", None)
        if getattr(execution_info, "run_id", None) is not None:
            return

        control = getattr(runtime, "control", None)
        anchor = control if control is not None else runtime
        anchor_id = id(anchor)
        with self._lock:
            existing = self._fallback_run_ids.get(anchor_id)
            if existing is not None and existing[0] is anchor:
                self._fallback_run_ids.pop(anchor_id, None)

    def consume_stop_reason(self, run_id: str | None) -> str | None:
        """Pop and return the stop reason the hard-stop set for this run.

        Returns ``"loop_capped"`` when a repeated tool-call loop tripped the hard
        stop during the run — the run still completed with a forced final answer
        (the hard stop strips ``tool_calls`` rather than raising). The subagent
        executor calls this after the run returns so a loop-capped completion
        carries ``stop_reason=loop_capped`` to the lead instead of looking like
        a clean ``completed``. Mirrors ``TokenBudgetMiddleware.consume_stop_reason``;
        popping keeps the dict from accumulating on a reused instance.
        """
        with self._lock:
            reason = self._stop_reason.pop(run_id, None)
            self._stop_reason_thread_id.pop(run_id, None)
            return reason

    def _run_scope_key(self, runtime: Runtime) -> _RunScopeKey:
        """Return the shared tracking key for the current thread/run."""
        return self._get_thread_id(runtime), self._get_run_id(runtime)

    def _pending_key(self, runtime: Runtime) -> _RunScopeKey:
        """Return the pending-warning key for the current thread/run."""
        return self._run_scope_key(runtime)

    def _evict_if_needed(self) -> None:
        """Evict least recently used thread/run scopes if over the limit.

        Must be called while holding self._lock.
        """
        while len(self._history) > self.max_tracked_threads:
            evicted_key, _ = self._history.popitem(last=False)
            self._warned.pop(evicted_key, None)
            self._tool_name_history.pop(evicted_key, None)
            self._tool_name_counter.pop(evicted_key, None)
            self._tool_freq_warned.pop(evicted_key, None)
            self._drop_pending_warning_key_locked(evicted_key)
            logger.debug(
                "Evicted loop tracking for thread/run scope (LRU)",
                extra={"thread_id": evicted_key[0], "run_id": evicted_key[1]},
            )

    def _drop_pending_warning_key_locked(self, key: _RunScopeKey) -> None:
        """Drop all pending-warning bookkeeping for one thread/run key.

        Must be called while holding self._lock.
        """
        self._pending_warnings.pop(key, None)
        self._pending_warning_touch_order.pop(key, None)

    def _touch_pending_warning_key_locked(self, key: _RunScopeKey) -> None:
        """Mark a pending-warning key as recently used.

        Must be called while holding self._lock.
        """
        self._pending_warning_touch_order[key] = None
        self._pending_warning_touch_order.move_to_end(key)

    def _prune_pending_warning_state_locked(self, protected_key: _RunScopeKey) -> None:
        """Cap pending-warning state across abnormal or concurrent runs.

        Must be called while holding self._lock.
        """
        overflow = len(self._pending_warning_touch_order) - self._max_pending_warning_keys
        if overflow <= 0:
            return

        candidates = [key for key in self._pending_warning_touch_order if key != protected_key]
        for key in candidates[:overflow]:
            self._drop_pending_warning_key_locked(key)

    def _queue_pending_warning(self, runtime: Runtime, warning: str) -> None:
        """Queue one transient warning for the current thread/run with caps."""
        pending_key = self._pending_key(runtime)
        with self._lock:
            warnings = self._pending_warnings[pending_key]
            if warning not in warnings:
                warnings.append(warning)
            if len(warnings) > _MAX_PENDING_WARNINGS_PER_RUN:
                del warnings[: len(warnings) - _MAX_PENDING_WARNINGS_PER_RUN]
            self._touch_pending_warning_key_locked(pending_key)
            self._prune_pending_warning_state_locked(protected_key=pending_key)

    def _track_and_check(
        self,
        state: AgentState,
        runtime: Runtime,
    ) -> _LoopDecision | None:
        """Track tool calls and check for loops.

        Two detection layers:
          1. **Hash-based** (existing): catches identical tool call sets.
          2. **Frequency-based** (new): catches the same *tool type* being
             called many times with varying arguments (e.g. ``read_file``
             on 40 different files).

        Returns:
            A structured decision when a warning or hard stop is triggered.
        """
        messages = state.get("messages", [])
        if not messages:
            return None

        last_msg = messages[-1]
        if getattr(last_msg, "type", None) != "ai":
            return None

        tool_calls = getattr(last_msg, "tool_calls", None)
        if not tool_calls:
            return None

        scope_key = self._run_scope_key(runtime)
        thread_id, run_id = scope_key
        call_hash = _hash_tool_calls(tool_calls)

        with self._lock:
            # 触摸/ 创建条目( 移动至结束 LRU )
            if scope_key in self._history:
                self._history.move_to_end(scope_key)
            else:
                self._history[scope_key] = []
                self._evict_if_needed()

            history = self._history[scope_key]
            history.append(call_hash)
            if len(history) > self.window_size:
                history[:] = history[-self.window_size :]

            warned_hashes = self._warned.get(scope_key)
            if warned_hashes is not None:
                warned_hashes.intersection_update(history)
                if not warned_hashes:
                    self._warned.pop(scope_key, None)

            count = history.count(call_hash)
            tool_names = [str(tc.get("name") or "?") for tc in tool_calls]

            # -- -- 第1层:基于散列(同声调用) -- --
            if count >= self.hard_limit:
                logger.error(
                    "Loop hard limit reached — forcing stop",
                    extra={
                        "thread_id": thread_id,
                        "run_id": run_id,
                        "call_hash": call_hash,
                        "count": count,
                        "tools": tool_names,
                    },
                )
                return _LoopDecision(
                    message=_HARD_STOP_MSG,
                    action="hard_stop",
                    detection_layer="identical_call_set",
                    tool_names=tuple(tool_names),
                    count=count,
                    threshold=self.hard_limit,
                )

            # 警告会接受整批， 因此它们不能跳过频率核算或
            # 隐藏一个后期的硬限制。 在每次被允许的呼叫被
            # 检查之前， 保留一个候选选项( 提醒会保留
            # 相对于频率警告的优先级)。 只有选中的警告会
            # 被标记/ 记录。 硬站可能会取代下面的提醒。
            warning: _LoopDecision | None = None
            if count >= self.warn_threshold and call_hash not in self._warned.get(scope_key, set()):
                warning = _LoopDecision(
                    message=_WARNING_MSG,
                    action="warn",
                    detection_layer="identical_call_set",
                    tool_names=tuple(tool_names),
                    count=count,
                    threshold=self.warn_threshold,
                )

            # -- -- 第2层:每工具类型的频率(窗形) -- --
            tool_name_history = self._tool_name_history[scope_key]
            name_counter = self._tool_name_counter[scope_key]
            for tc in tool_calls:
                name = tc.get("name", "")
                if not name:
                    continue
                # 窗口计数: 将名称和修剪附加到频率窗口( QQ
                # 最大阈值) 上， 以便计数在紧快的爆破上达到警
                # 告/ 硬度极限， 但仍会衰减， 用于扩展调用。
                # 一个镜像计数器给 O(1) freq_count,
                # 即使一个每台工具覆盖全球范围窗口充气。
                tool_name_history.append(name)
                name_counter[name] += 1
                while len(tool_name_history) > self._tool_freq_window:
                    old = tool_name_history.popleft()
                    c = name_counter[old] - 1
                    if c <= 0:
                        del name_counter[old]
                    else:
                        name_counter[old] = c
                    old_warn = self._tool_freq_overrides.get(old, self._default_tool_freq_thresholds)[0]
                    if c < old_warn:
                        # 任何工具都可以将一个更古老的名称从共享窗口
                        # 中驱逐出。 当它崩溃后， 即使是当前调用属
                        # 于另一个工具时， 也立即重新武装它的名称。
                        self._tool_freq_warned[scope_key].discard(old)
                freq_count = name_counter.get(name, 0)

                eff_warn, eff_hard = self._tool_freq_overrides.get(name, self._default_tool_freq_thresholds)

                if freq_count >= eff_hard:
                    logger.error(
                        "Tool frequency hard limit reached — forcing stop",
                        extra={
                            "thread_id": thread_id,
                            "run_id": run_id,
                            "tool_name": name,
                            "count": freq_count,
                        },
                    )
                    return _LoopDecision(
                        message=_TOOL_FREQ_HARD_STOP_MSG.format(tool_name=name, count=freq_count),
                        action="hard_stop",
                        detection_layer="tool_frequency",
                        tool_names=(name,),
                        count=freq_count,
                        threshold=eff_hard,
                    )

                if freq_count >= eff_warn:
                    freq_warned = self._tool_freq_warned[scope_key]
                    if warning is None and name not in freq_warned:
                        warning = _LoopDecision(
                            message=_TOOL_FREQ_WARNING_MSG.format(tool_name=name, count=freq_count),
                            action="warn",
                            detection_layer="tool_frequency",
                            tool_names=(name,),
                            count=freq_count,
                            threshold=eff_warn,
                        )
                else:
                    # 窗口计数衰减到警告阈值以下。
                    # 允许未来这个工具爆发再次警告。
                    self._tool_freq_warned[scope_key].discard(name)

            if warning is not None:
                if warning.detection_layer == "identical_call_set":
                    self._warned[scope_key].add(call_hash)
                    logger.warning(
                        "Repetitive tool calls detected — injecting warning",
                        extra={
                            "thread_id": thread_id,
                            "run_id": run_id,
                            "call_hash": call_hash,
                            "count": warning.count,
                            "tools": list(warning.tool_names),
                        },
                    )
                else:
                    warned_name = warning.tool_names[0]
                    # 这批次的后期电话可能已经衰减了。 不要
                    # 用 Stale 标记压制下一批的破损。
                    if name_counter.get(warned_name, 0) >= warning.threshold:
                        self._tool_freq_warned[scope_key].add(warned_name)
                    logger.warning(
                        "Tool frequency warning — too many calls to same tool type",
                        extra={
                            "thread_id": thread_id,
                            "run_id": run_id,
                            "tool_name": warned_name,
                            "count": warning.count,
                        },
                    )
            return warning

    @staticmethod
    def _append_text(content: str | list | None, text: str) -> str | list:
        """Append *text* to AIMessage content, handling str, list, and None.

        When content is a list of content blocks (e.g. Anthropic thinking mode),
        we append a new ``{"type": "text", ...}`` block instead of concatenating
        a string to a list, which would raise ``TypeError``.
        """
        if content is None:
            return text
        if isinstance(content, list):
            return [*content, {"type": "text", "text": f"\n\n{text}"}]
        if isinstance(content, str):
            return content + f"\n\n{text}"
        # 回退:强迫出乎意料的类型来被字符串所避免 TypeError.
        return str(content) + f"\n\n{text}"

    def _record_audit_event(
        self,
        decision: _LoopDecision,
        runtime: Runtime,
    ) -> None:
        """Persist a loop-detection transition without sensitive tool data."""
        recorder, is_subagent, agent_id = resolve_audit_recorder(
            getattr(runtime, "context", None),
            recorder_key=LOOP_DETECTION_RECORDER_CONTEXT_KEY,
        )
        if recorder is None:
            return

        try:
            recorder.record_middleware(
                tag=MIDDLEWARE_LOOP_DETECTION_TAG,
                name=type(self).__name__,
                hook="after_model",
                action=decision.action,
                changes={
                    "is_subagent": is_subagent,
                    "agent_id": agent_id,
                    "detection_layer": decision.detection_layer,
                    "tool_names": list(decision.tool_names),
                    "count": decision.count,
                    "threshold": decision.threshold,
                },
            )
        except Exception:  # noqa: BLE001
            # 审计的持久性绝不能打破智能体运行。
            logger.warning(
                "Failed to record middleware:loop_detection event",
                exc_info=True,
            )

    def _apply(self, state: AgentState, runtime: Runtime) -> dict | None:
        decision = self._track_and_check(state, runtime)
        if decision is None:
            return None

        # 保留共享的环路检测锁的临界部分被绑定。日
        # 记附件是廉价的，非屏蔽的，但不属于其下。
        self._record_audit_event(decision, runtime)
        warning = decision.message

        if decision.hard_stop:
            # 记录停止原因，使执行器在运行返回后#3875可以浮出
            # ``stop_reason=loop_capped`` 第2阶段。
            # 硬站不会提高——它剥去 tool_calls,让跑跑以强制最后回答
            # 结束——所以没有这个，呼叫者会看到一个干净 ``completed``.
            # See ``consume_stop_reason``.
            # 由锁下写出以匹配 ``TokenBudgetMiddleware``:
            # 铅智能体的中件实例是并存的网
            # 关会话，所以被捆绑的-被标注的书写需要同一位后卫。
            thread_id, run_id = self._run_scope_key(runtime)
            with self._lock:
                self._stop_reason[run_id] = "loop_capped"
                self._stop_reason_thread_id[run_id] = thread_id
            # 也写到 runtime.context,这样领头工人
            # 就可以读取它，而不需要参考这个中间软件实例#4176.
            ctx = getattr(runtime, "context", None)
            if isinstance(ctx, dict):
                ctx["stop_reason"] = "loop_capped"
            # 将工具调用从上一个AIMessage(结构化，原始
            # 的，和内容块)的每个提供方表面剥去，强制文本输出。
            # 由于任何表面都没有任何呼叫,AIMessage
            # 不再需要匹配 ToolMessage 的响应，所
            # 以在这里替换它对于严格的提供方对等验证器是安全的。
            messages = state.get("messages", [])
            last_msg = messages[-1]
            content = self._append_text(last_msg.content, warning or _HARD_STOP_MSG)
            stripped_msg = clone_ai_message_with_tool_calls(last_msg, [], content=content)
            return {"messages": [stripped_msg]}

        if decision.action == "warn":
            # 下个模特儿电话要打推迟注射，我们必须 NOT 更改图
            # 像( E)tool_calls=.)这里(会把框架词
            # 放入模型的口中，污染下游消费者喜欢 MemoryMiddleware)
            # ,也不再插入单独的非工具消息(会打破
            # OpenAI/Moonshot 工具调用对等，因为
            # 工具节点尚未生成 ToolMessage 警告通过下列途径
            # 发出: ``wrap_model_call`` 下同为下。
            self._queue_pending_warning(runtime, warning)
            return None

        return None

    def _clear_current_run_pending_warnings(self, runtime: Runtime) -> None:
        """Drop pending warnings owned by the current thread/run."""
        pending_key = self._pending_key(runtime)
        with self._lock:
            self._drop_pending_warning_key_locked(pending_key)

    @staticmethod
    def _format_warning_message(warnings: list[str]) -> str:
        """Merge pending warnings into one prompt message."""
        deduped = list(dict.fromkeys(warnings))
        return "\n\n".join(deduped)

    @override
    def before_agent(self, state: AgentState, runtime: Runtime) -> dict | None:
        # 将这个钩子保存在编译的图表地形中。 等待警告已经运
        # 行了范围。 触摸的兄弟会在这里中断重复引用， 而
        # after_agent 和被约束的队列会自行清理。
        return None

    @override
    async def abefore_agent(self, state: AgentState, runtime: Runtime) -> dict | None:
        # 同步地貌必须照亮上面的同步钩。
        return None

    @override
    def after_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        return self._apply(state, runtime)

    @override
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        return self._apply(state, runtime)

    @override
    def after_agent(self, state: AgentState, runtime: Runtime) -> dict | None:
        self._clear_current_run_pending_warnings(runtime)
        self._release_fallback_run_id(runtime)
        return None

    @override
    async def aafter_agent(self, state: AgentState, runtime: Runtime) -> dict | None:
        self._clear_current_run_pending_warnings(runtime)
        self._release_fallback_run_id(runtime)
        return None

    def _drain_pending_warnings(self, runtime: Runtime) -> list[str]:
        """Pop and return all queued warnings for *runtime*'s thread/run."""
        pending_key = self._pending_key(runtime)
        with self._lock:
            warnings = self._pending_warnings.pop(pending_key, [])
            self._pending_warning_touch_order.pop(pending_key, None)
        return warnings

    def _restore_pending_warnings(self, runtime: Runtime, warnings: list[str]) -> None:
        """Requeue warnings taken for a model call that raised.

        LLMErrorHandlingMiddleware sits outside this middleware and retries a
        failed call by running this wrap again, so the retry must still find
        the warning. It would not be queued again: it is already marked warned.
        """
        if not warnings:
            return
        pending_key = self._pending_key(runtime)
        with self._lock:
            queued = self._pending_warnings[pending_key]
            queued[:0] = [warning for warning in warnings if warning not in queued]
            # 保持恢复的警告在前。 修剪他们之后的线索。
            del queued[_MAX_PENDING_WARNINGS_PER_RUN:]
            self._touch_pending_warning_key_locked(pending_key)
            self._prune_pending_warning_state_locked(protected_key=pending_key)

    def _inject_warnings(self, request: ModelRequest, warnings: list[str]) -> ModelRequest:
        """Append *warnings* to the outgoing message list.

        The warning is placed *after* every existing message, including the
        ToolMessage responses to the previous AIMessage(tool_calls). This
        keeps ``assistant tool_calls -> tool_messages`` pairing intact for
        OpenAI/Moonshot, avoids the Anthropic mid-stream SystemMessage
        restriction (we use HumanMessage), and never mutates an existing
        AIMessage.
        """
        if not warnings:
            return request
        new_messages = [
            *request.messages,
            HumanMessage(content=self._format_warning_message(warnings), name="loop_warning"),
        ]
        return request.override(messages=new_messages)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        warnings = self._drain_pending_warnings(request.runtime)
        try:
            return handler(self._inject_warnings(request, warnings))
        except Exception:
            self._restore_pending_warnings(request.runtime, warnings)
            raise

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        warnings = self._drain_pending_warnings(request.runtime)
        try:
            return await handler(self._inject_warnings(request, warnings))
        except Exception:
            self._restore_pending_warnings(request.runtime, warnings)
            raise

    def reset(self, thread_id: str | None = None) -> None:
        """Clear tracking state. If thread_id given, clear only that thread."""
        with self._lock:
            if thread_id:
                for mapping in (
                    self._history,
                    self._warned,
                    self._tool_name_history,
                    self._tool_name_counter,
                    self._tool_freq_warned,
                ):
                    for key in list(mapping):
                        if key[0] == thread_id:
                            mapping.pop(key, None)
                pending_keys = set(self._pending_warnings) | set(self._pending_warning_touch_order)
                for key in pending_keys:
                    if key[0] == thread_id:
                        self._drop_pending_warning_key_locked(key)
                for run_id, owner_thread_id in list(self._stop_reason_thread_id.items()):
                    if owner_thread_id == thread_id:
                        self._stop_reason.pop(run_id, None)
                        self._stop_reason_thread_id.pop(run_id, None)
            else:
                self._history.clear()
                self._warned.clear()
                self._tool_name_history.clear()
                self._tool_name_counter.clear()
                self._tool_freq_warned.clear()
                self._pending_warnings.clear()
                self._pending_warning_touch_order.clear()
                self._stop_reason.clear()
                self._stop_reason_thread_id.clear()
                self._fallback_run_ids.clear()
