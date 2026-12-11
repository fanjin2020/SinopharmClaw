"""Replay a recorded LLM trace deterministically — the "replay" half of
record/replay e2e (mirrors open-design's ``mocks/`` golden traces).

A fixture is a JSON file capturing the *real* model calls of one scenario,
keyed by a normalized hash of the **caller + input** each call received::

    {
      "scenario": "write_read_file",
      "mode": "ultra",
      "model": "gpt-5.5",
      "turns": [
        {
          "caller": "lead_agent",
          "conversation_hash": "<sha256>",
          "input_hash": "<sha256>",
          "output": <message dict>,
        },
        ...
      ]
    }

Why hash-by-input (not turn index)
----------------------------------
A real run makes model calls from several callers — the lead agent's own turns,
``TitleMiddleware`` (auto-title), memory, and possibly subagents. They interleave
and their count/order is not something we want a replay to depend on. Matching by
a normalized hash of the *input messages* means each call gets back exactly the
output that was recorded for that input, regardless of order or which middleware
issued it. The caller name (``lead_agent``, ``middleware:title``,
``suggest_agent``, ``subagent:*``, ...) is included so two different model
callers with the same conversation text do not compete for the same replay
bucket. That keeps the in-graph, deterministic title call part of the recording;
memory/summarization, by contrast, are disabled in the replay config
(``_replay_fixture.py``) because their background, debounced timing is not
reproducible across runs.

Volatile fields (UUID thread/run/user ids, timestamps, dates, tmp/home paths)
are normalized out before hashing so a recording replays across processes with
different temp dirs. The same ``hash_messages`` is used by the recorder
(``scripts/record_gateway.py``) and here, so record and replay agree by
construction.

This lives in ``tests/`` (not in the publishable ``deerflow-harness`` package),
matching the repo convention for test-only fakes (cf. ``FakeToolCallingModel`` in
``_agent_e2e_helpers.py``). In-process tests get ``tests/`` on ``sys.path`` for
free via pytest; a standalone replay gateway just needs ``PYTHONPATH`` to include
``backend/tests`` so the config ``use:`` below resolves.

Point a config model's ``use`` at this class and set the fixture via env::

    models:
      - name: replay-model
        use: replay_provider:ReplayChatModel
        model: gpt-5.5            # placeholder; ignored

    DEERFLOW_REPLAY_FIXTURE=/path/to/write_read_file.ultra.json

A cache miss raises loudly with a diagnostic — that is the signal that the
replayed run diverged from the recording (graph changed, a new volatile field
slipped through normalization, or a non-deterministic tool result changed a
downstream input). Re-record or extend normalization; never pass silently.

Recording lives outside production code too (``scripts/record_gateway.py`` +
``scripts/build_fixture_from_jsonl.py``); CI consumes the fixtures through this
replay side with no API key.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import deque
from collections.abc import Iterator
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler, CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, messages_from_dict
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from pydantic import PrivateAttr

_FIXTURE_ENV = "DEERFLOW_REPLAY_FIXTURE"
_DEFAULT_CALLER = "lead_agent"
_CALLER_TAG_PREFIXES = ("middleware:", "subagent:")
_CALLER_NAME_ALIASES = {
    # TitleMiddleware 使用此 run_name 并标记调用为中件:title.
    # 一些执行路径不会将标记保存到模式回调，因此将
    # run_name 和标记保存在同一回放名片空间。
    "title_agent": "middleware:title",
}

# 重放的全过程记录缺失。 模式内部出现一个错失， 但网关的
# LLMErrorHandlingMiddleware 将它吞入普通助理错误信
# 息中 — 因此 SSE * 事件形状* 没有改变， 且仅形状的金色
# 在 stale 测试夹具上保持绿色。 进程层-1 测试检查此列表时会
# 大声失败于错失。 ( Layer-2 已经失败了: 记录的转弯 )
# 永远不要妥协。 )
_replay_misses: list[str] = []


def replay_misses() -> list[str]:
    """Hashes that missed the fixture since the last reset (see ``_replay_misses``)."""
    return list(_replay_misses)


def reset_replay_misses() -> None:
    _replay_misses.clear()


def _normalize_caller(caller: str | None) -> str:
    value = _normalize_text(str(caller or "").strip())
    if not value:
        return _DEFAULT_CALLER
    return _CALLER_NAME_ALIASES.get(value, value)


def _caller_from_tags(tags: list[str] | None) -> str | None:
    for tag in tags or []:
        if isinstance(tag, str) and (tag == _DEFAULT_CALLER or tag.startswith(_CALLER_TAG_PREFIXES)):
            return tag
    return None


def caller_identity(*, name: str | None = None, tags: list[str] | None = None) -> str:
    """Stable model-caller identity shared by record and replay.

    Tags win because graph middleware and subagents already use them as the
    explicit caller marker. ``run_name`` is exposed to callbacks as ``name`` and
    covers route-level callers such as ``suggest_agent``.
    """
    return _normalize_caller(_caller_from_tags(tags) or name)


# 不同记录运行和重播运行的活性子字符串， 但不会
# 带语义上的重来匹配。 正常化到稳定占位符后，
# 散开时， 相同的逻辑输入会相同地跨进程进行。
# 前端注入了每请求 ``<system-reminder>``
# (当前日期，周日，动态上下文),后端-直接路径不会——其日期/
# 周日每天都会改变。 将整块块剥去后再将测试夹具散开后再播放(a)
# 从日取出(a)从浏览器再播放和 POST 直取出(b)从行走。
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# 每跑隔离 macOS +Linux+ DEER_FLOW_HOME tmp)时使用的绝对临时/家用根。
_PATH_RE = re.compile(r"(?:/private)?/(?:var/folders|tmp)/[^\s\"']*")

# InputSanitizationMiddleware 用平正文字边界标记来包装用户内容。
# 这是运输层的转换，而不是语义上的变化—
# —将包装(包括周围的新线)剥去后再将
# 中间件保持有效之前记录的散列测试夹具。
_BOUNDARY_BEGIN_RE = re.compile(r"--- BEGIN USER INPUT ---\n?")
_BOUNDARY_END_RE = re.compile(r"\n?--- END USER INPUT ---")


# 在_SYSTEM_REMINDER_RE 后，会剥去一个"系统重置"块，像
# "用户:"或"助理:"这样的角色标签可能在其后无所事事(只是白空/新线).
# 将空出的角色线折叠，使散列能够抵御前端的提醒漏出 e.g. a
# HumanMessage hide_from_ui = True,其"
# 系统重现"内容被剥去，留下"用户:\n"残片，否则会造成散列不匹配。
_EMPTY_ROLE_LINE_RE = re.compile(r"^(User|Assistant):\s*$\n?", re.MULTILINE)


def _normalize_text(text: str) -> str:
    text = _SYSTEM_REMINDER_RE.sub("", text)
    text = _EMPTY_ROLE_LINE_RE.sub("", text)
    text = _BOUNDARY_BEGIN_RE.sub("", text)
    text = _BOUNDARY_END_RE.sub("", text)
    text = _UUID_RE.sub("<UUID>", text)
    text = _ISO_TS_RE.sub("<TS>", text)
    text = _DATE_RE.sub("<DATE>", text)
    text = _PATH_RE.sub("<PATH>", text)
    return text


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", "") or json.dumps(block, sort_keys=True, ensure_ascii=False))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def _canonical_messages(messages: list[BaseMessage]) -> str:
    """Project messages to a stable shape that excludes volatile metadata/ids.

    Keeps only what determines which recorded turn to replay: the conversation
    (human / ai / tool messages — role, text content, tool-call name+args). Drops
    ``id``, ``response_metadata``, ``usage_metadata``, ``tool_call_id`` (all
    volatile), then normalizes embedded volatile substrings.

    **The system message is excluded entirely.** The lead-agent system prompt is
    a living, frequently-edited implementation detail (its wording changes across
    PRs), not part of the front-back contract this harness verifies. Hashing it
    would make every fixture go stale — and red-fail on unrelated PRs — the moment
    anyone edits the prompt. The conversation flow (user input -> tool calls ->
    results -> answer) is the stable key that identifies a recorded turn.
    """
    projected: list[dict[str, Any]] = []
    for message in messages:
        # 将系统从匹配键中排除出——参见docstring,它
        # 是被测试的被快速键中最编辑的部分，而不是合同的一部分。
        if message.type == "system":
            continue
        # 排除框架输入的隐藏信件(动态-文本提醒， 记忆注入等),
        # 不论类型如何。 这些信件包含不稳定的会话数据( 当前日期，
        # 用户记忆 ), 并且不是用户授权的内容， 因此它们不能参与
        # 匹配密钥。 在 p1 分支上， 它们 HumanMessages
        # 的内容是 < system- reminder>。
        # 剥去 → 空出 → 被下面的空入检查排除。 p0 上，它们可能是
        # SystemMessages (按类型不包括在内) 或 HumanMessages,
        # 内容是独立的 < 记忆 > (没有被
        # _SYSTEM_REMINDER_RE 剥去，不是空出，所以以前泄露到散列中)。 检查
        # hide_from_ui 直接使散列在所有中间软件执行中保持稳定。
        additional_kwargs = getattr(message, "additional_kwargs", None) or {}
        if additional_kwargs.get("hide_from_ui"):
            continue
        content = _normalize_text(_content_to_text(message.content))
        tool_calls = getattr(message, "tool_calls", None)
        # 将正常状态后空出的信件丢出 e.g。 转弯时
        # 只能是前端输入的“ 系统重播器 ”。 它们
        # 没有与决定相关的内容， 并且客户端路径不同。
        if not content.strip() and not tool_calls:
            continue
        entry: dict[str, Any] = {"type": message.type, "content": content}
        if tool_calls:
            entry["tool_calls"] = [{"name": tc.get("name"), "args": tc.get("args")} for tc in tool_calls]
        name = getattr(message, "name", None)
        if name:
            entry["name"] = name
        projected.append(entry)
    raw = json.dumps(projected, sort_keys=True, ensure_ascii=False)
    return _normalize_text(raw)


def hash_messages(messages: list[BaseMessage]) -> str:
    """Legacy stable hash of only a model call's conversation input."""
    return hashlib.sha256(_canonical_messages(messages).encode("utf-8")).hexdigest()


def hash_replay_input(messages: list[BaseMessage], *, caller: str | None) -> str:
    """Stable replay key for a caller-specific model input."""
    return hash_input_key(hash_messages(messages), caller=caller)


def hash_input_key(conversation_hash: str, *, caller: str | None) -> str:
    """Namespace a conversation hash by caller identity.

    Keeping this as ``hash(caller + legacy_conversation_hash)`` lets existing
    fixtures migrate without a live-model re-record: their old ``input_hash`` is
    exactly the conversation hash.
    """
    payload = json.dumps(
        {"caller": _normalize_caller(caller), "conversation_hash": conversation_hash},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_fixture(fixture_path: str) -> dict[str, deque[AIMessage]]:
    with open(fixture_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    table: dict[str, deque[AIMessage]] = {}
    for index, turn in enumerate(payload.get("turns", [])):
        input_hash = turn["input_hash"]
        (message,) = messages_from_dict([turn["output"]])
        if not isinstance(message, AIMessage):
            raise ValueError(f"replay fixture {fixture_path!r} turn {index} output is {type(message).__name__}, expected AIMessage")
        table.setdefault(input_hash, deque()).append(message)
    return table


class ReplayChatModel(BaseChatModel):
    """Returns the recorded assistant output whose input matches this call.

    ``bind_tools`` is a no-op returning ``self`` — recorded turns already carry
    the real ``tool_calls``, so the agent dispatches them as if a live model had
    produced them.
    """

    _table: dict[str, deque] = PrivateAttr(default_factory=dict)
    _fixture_path: str = PrivateAttr(default="")
    _run_callers: dict[str, str] = PrivateAttr(default_factory=dict)

    def __init__(self, **kwargs: Any) -> None:
        # 忽略提供方从配置(模型， api_key, base_url,.) 中发出厂
        # 家前进的噪声。 测试夹具路径出自 ``fixture`` kwarg或env.
        fixture_path = kwargs.pop("fixture", None) or os.environ.get(_FIXTURE_ENV)
        callbacks = kwargs.pop("callbacks", None)
        super().__init__(callbacks=callbacks)
        if not fixture_path:
            raise ValueError(f"ReplayChatModel needs a fixture path via the ``fixture`` kwarg or ${_FIXTURE_ENV}")
        self._fixture_path = fixture_path
        self._table = _load_fixture(fixture_path)
        self.callbacks = [*(self.callbacks or []), _ReplayCallerCapture(self._run_callers)]

    @property
    def _llm_type(self) -> str:
        return "deerflow-replay"

    def _caller_from_run_manager(self, run_manager: CallbackManagerForLLMRun | None) -> str:
        if run_manager is None:
            if len(self._run_callers) == 1:
                # 一些async LangGraph 路径起火
                # on_chat_model_start 与呼叫者元
                # 数据一起，但引用模式执行时没有a run_manager。
                # 当只有一个待启动事件时， 是当前调
                # 用。 使用它来记录/重播时共享相同的呼叫者密钥。
                return self._run_callers.pop(next(iter(self._run_callers)))
            return _DEFAULT_CALLER
        run_id = str(getattr(run_manager, "run_id", ""))
        caller = self._run_callers.pop(run_id, None)
        if caller:
            return caller
        return caller_identity(
            name=getattr(run_manager, "run_name", None) or getattr(run_manager, "name", None),
            tags=getattr(run_manager, "tags", None),
        )

    def _match(self, messages: list[BaseMessage], run_manager: CallbackManagerForLLMRun | None = None) -> AIMessage:
        caller = self._caller_from_run_manager(run_manager)
        key = hash_replay_input(messages, caller=caller)
        bucket = self._table.get(key)
        if not bucket:
            # 后向兼容性，用于测试夹具在调用者-意识键之前记录的。 新
            # 的录音写出调用者-意识 ``input_hash`` 值。
            legacy_key = hash_messages(messages)
            bucket = self._table.get(legacy_key)
            if bucket:
                key = legacy_key
        if not bucket:
            _replay_misses.append(key)
            preview = _canonical_messages(messages)
            raise KeyError(
                f"replay miss: no recorded output for input hash {key} in {self._fixture_path!r}. "
                "The replayed run diverged from the recording (graph changed, a non-deterministic tool result "
                "altered a downstream input, or a volatile field slipped past normalization). "
                f"Caller: {caller!r}. "
                f"Known hashes: {sorted(self._table)}. "
                f"Normalized input (first 800 chars): {preview[:800]!r}"
            )
        return bucket.popleft()

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._match(messages, run_manager))])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        turn = self._match(messages, run_manager)
        text = turn.content if isinstance(turn.content, str) else ""
        chunk = ChatGenerationChunk(
            message=AIMessageChunk(
                content=turn.content,
                tool_calls=turn.tool_calls,
                additional_kwargs=turn.additional_kwargs,
                id=turn.id,
            )
        )
        if run_manager is not None and text:
            run_manager.on_llm_new_token(text, chunk=chunk)
        yield chunk

    def bind_tools(self, tools: Any, **kwargs: Any) -> Runnable:  # type: ignore[override]
        return self


class _ReplayCallerCapture(BaseCallbackHandler):
    def __init__(self, run_callers: dict[str, str]) -> None:
        self._run_callers = run_callers

    def on_chat_model_start(
        self,
        serialized: dict,
        messages: list[list[BaseMessage]],
        *,
        run_id: Any = None,
        tags: list[str] | None = None,
        name: str | None = None,
        **kwargs: Any,
    ) -> None:
        if run_id is not None:
            self._run_callers[str(run_id)] = caller_identity(name=name, tags=tags)


# 重新出口，所以记录者分享确切的散开逻辑。
__all__ = [
    "ReplayChatModel",
    "caller_identity",
    "hash_input_key",
    "hash_messages",
    "hash_replay_input",
    "replay_misses",
    "reset_replay_misses",
]
