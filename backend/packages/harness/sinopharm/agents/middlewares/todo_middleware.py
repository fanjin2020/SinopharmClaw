"""Middleware that extends TodoListMiddleware with context-loss detection and premature-exit prevention.

When the message history is truncated (e.g., by SummarizationMiddleware), the
original `write_todos` tool call and its ToolMessage can be scrolled out of the
active context window. This middleware detects that situation and injects a
reminder message so the model still knows about the outstanding todo list.

Additionally, this middleware prevents the agent from exiting the loop while
there are still incomplete todo items. When the model produces a final response
(no tool calls) but todos are not yet complete, the middleware queues a reminder
for the next model request and jumps back to the model node to force continued
engagement. The completion reminder is injected via ``wrap_model_call`` instead
of being persisted into graph state as a normal user-visible message.

The completion guard defers to ``model_length_termination``: when a length-capped
turn has already been terminalized by ``ModelLengthFinishReasonMiddleware``,
re-engaging would only re-emit the same oversized tool call into the same cap.
"""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable
from typing import Any, override

from langchain.agents.middleware import TodoListMiddleware
from langchain.agents.middleware.todo import Todo
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse, hook_config
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from sinopharm.agents.thread_state import ThreadState

TODO_REMINDER_MESSAGE_NAME = "todo_reminder"


def _todos_in_messages(messages: list[Any]) -> bool:
    """Return True if any AIMessage in *messages* contains a write_todos tool call."""
    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for tc in msg.tool_calls:
                if tc.get("name") == "write_todos":
                    return True
    return False


def _reminder_in_messages(messages: list[Any]) -> bool:
    """Return True if a todo_reminder HumanMessage is already present in *messages*."""
    for msg in messages:
        if isinstance(msg, HumanMessage) and getattr(msg, "name", None) == TODO_REMINDER_MESSAGE_NAME:
            return True
    return False


def _format_todos(todos: list[Todo]) -> str:
    """Format a list of Todo items into a human-readable string."""
    lines: list[str] = []
    for todo in todos:
        status = todo.get("status", "pending")
        content = todo.get("content", "")
        lines.append(f"- [{status}] {content}")
    return "\n".join(lines)


def _format_completion_reminder(todos: list[Todo]) -> str:
    """Format a completion reminder for incomplete todo items."""
    incomplete = [t for t in todos if t.get("status") != "completed"]
    incomplete_text = "\n".join(f"- [{t.get('status', 'pending')}] {t.get('content', '')}" for t in incomplete)
    return (
        "<system_reminder>\n"
        "You have incomplete todo items that must be finished before giving your final response:\n\n"
        f"{incomplete_text}\n\n"
        "Please continue working on these tasks. Call `write_todos` to mark items as completed "
        "as you finish them, and only respond when all items are done.\n"
        "</system_reminder>"
    )


_TOOL_CALL_FINISH_REASONS = {"tool_calls", "function_call"}


def _has_tool_call_intent_or_error(message: AIMessage) -> bool:
    """Return True when an AIMessage is not a clean final answer.

    Todo completion reminders should only fire when the model has produced a
    plain final response. Provider/tool parsing details have moved across
    LangChain versions and integrations, so keep all tool-intent/error signals
    behind this helper instead of checking one concrete field at the call site.
    """
    if message.tool_calls:
        return True

    if getattr(message, "invalid_tool_calls", None):
        return True

    # 后向/ 提供兼容性: 有些集成在 additional_kwargs
    # 中保留原始或遗留的工具调用意图， 即使结构 tool_calls 也
    # 是空的。 如果此帮助器更改， 请更新匹配的 sentinel 测试。
    # `TestToolCallIntentOrError.test_langchain_ai_message_tool_fields_are_explicitly_handled`;
    # 如果测试在 LangChain 升级后失败， 请审查此帮助器，
    # 如此新的工具调用/ 错误字段不会被默默地视为干净的最后答案。
    additional_kwargs = getattr(message, "additional_kwargs", {}) or {}
    if additional_kwargs.get("tool_calls") or additional_kwargs.get("function_call"):
        return True

    response_metadata = getattr(message, "response_metadata", {}) or {}
    return response_metadata.get("finish_reason") in _TOOL_CALL_FINISH_REASONS


class TodoMiddleware(TodoListMiddleware):
    """Extends TodoListMiddleware with `write_todos` context-loss detection.

    When the original `write_todos` tool call has been truncated from the message
    history (e.g., after summarization), the model loses awareness of the current
    todo list. This middleware detects that gap in `before_model` / `abefore_model`
    and injects a reminder message so the model can continue tracking progress.
    """

    state_schema = ThreadState

    @property
    def _todo_capability_enabled(self) -> bool:
        """False when authorization Layer 1 narrowed away this build's ``write_todos``.

        An empty narrowed ``tools`` disables the middleware's todo behavior for
        the build: no system-prompt injection, no context-loss or completion
        reminders, no ``jump_to: model`` — the model cannot call a tool that is
        not bound, so demanding updates wastes model rounds against an
        unreachable tool. Keyed off instance state so the state-preserving
        copy chain carries the degradation automatically and the caller-owned
        instance is never touched.
        """
        return bool(getattr(self, "tools", None))

    def release_policy_parameters(self) -> dict[str, object]:
        from sinopharm_extension_api import canonical_hash

        return {
            "system_prompt_hash": canonical_hash(self.system_prompt),
            "tool_description_hash": canonical_hash(self.tool_description),
            "state_channel": "todos",
            "skip_completion_reminder_on_length_cap": True,
        }

    @override
    def before_model(
        self,
        state: ThreadState,
        runtime: Runtime,
    ) -> dict[str, Any] | None:
        """Inject a todo-list reminder when write_todos has left the context window."""
        if not self._todo_capability_enabled:
            # 拒绝为此构建 write_todos; 上下文- 丢
            # 失检测只存在以保护待办事宜。 模式无论如何都无法更新。
            return None
        todos: list[Todo] = state.get("todos") or []  # type: ignore[assignment]
        if not todos:
            return None

        messages = state.get("messages") or []
        if _todos_in_messages(messages):
            # write_todos 在上下文中仍然可见——无所作为。
            return None

        if _reminder_in_messages(messages):
            # 已经注射了提醒，还没有被截断。
            return None

        # 拖行列表存在于状态中，但原始的 write_todos 呼叫已去。
        # 注入一个提醒作为 HumanMessage,所以模型保持了意识。
        formatted = _format_todos(todos)
        reminder = HumanMessage(
            name=TODO_REMINDER_MESSAGE_NAME,
            additional_kwargs={"hide_from_ui": True},
            content=(
                "<system_reminder>\n"
                "Your todo list from earlier is no longer visible in the current context window, "
                "but it is still active. Here is the current state:\n\n"
                f"{formatted}\n\n"
                "Continue tracking and updating this todo list as you work. "
                "Call `write_todos` whenever the status of any item changes.\n"
                "</system_reminder>"
            ),
        )
        return {"messages": [reminder]}

    @override
    async def abefore_model(
        self,
        state: ThreadState,
        runtime: Runtime,
    ) -> dict[str, Any] | None:
        """Async version of before_model."""
        return self.before_model(state, runtime)

    # 在允许智能体退出前， 最多提醒完成数。
    # 这可以防止当智能体无法取得进一步进展时出现无限循环。
    _MAX_COMPLETION_REMINDERS = 2
    # 长寿中件情况下的每跑提醒记账的硬封顶。
    _MAX_COMPLETION_REMINDER_KEYS = 4096

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lock = threading.Lock()
        self._pending_completion_reminders: dict[tuple[str, str], list[str]] = {}
        self._completion_reminder_counts: dict[tuple[str, str], int] = {}
        self._completion_reminder_touch_order: dict[tuple[str, str], int] = {}
        self._completion_reminder_next_order = 0

    @staticmethod
    def _get_thread_id(runtime: Runtime) -> str:
        context = getattr(runtime, "context", None)
        thread_id = context.get("thread_id") if context else None
        return str(thread_id) if thread_id else "default"

    @staticmethod
    def _get_run_id(runtime: Runtime) -> str:
        context = getattr(runtime, "context", None)
        run_id = context.get("run_id") if context else None
        return str(run_id) if run_id else "default"

    def _pending_key(self, runtime: Runtime) -> tuple[str, str]:
        return self._get_thread_id(runtime), self._get_run_id(runtime)

    def _touch_completion_reminder_key_locked(self, key: tuple[str, str]) -> None:
        self._completion_reminder_next_order += 1
        self._completion_reminder_touch_order[key] = self._completion_reminder_next_order

    def _completion_reminder_keys_locked(self) -> set[tuple[str, str]]:
        keys = set(self._pending_completion_reminders)
        keys.update(self._completion_reminder_counts)
        keys.update(self._completion_reminder_touch_order)
        return keys

    def _drop_completion_reminder_key_locked(self, key: tuple[str, str]) -> None:
        self._pending_completion_reminders.pop(key, None)
        self._completion_reminder_counts.pop(key, None)
        self._completion_reminder_touch_order.pop(key, None)

    def _prune_completion_reminder_state_locked(self, protected_key: tuple[str, str]) -> None:
        keys = self._completion_reminder_keys_locked()
        overflow = len(keys) - self._MAX_COMPLETION_REMINDER_KEYS
        if overflow <= 0:
            return

        candidates = [key for key in keys if key != protected_key]
        candidates.sort(key=lambda key: self._completion_reminder_touch_order.get(key, 0))
        for key in candidates[:overflow]:
            self._drop_completion_reminder_key_locked(key)

    def _queue_completion_reminder(self, runtime: Runtime, reminder: str) -> None:
        key = self._pending_key(runtime)
        with self._lock:
            self._pending_completion_reminders.setdefault(key, []).append(reminder)
            self._completion_reminder_counts[key] = self._completion_reminder_counts.get(key, 0) + 1
            self._touch_completion_reminder_key_locked(key)
            self._prune_completion_reminder_state_locked(protected_key=key)

    def _completion_reminder_count_for_runtime(self, runtime: Runtime) -> int:
        key = self._pending_key(runtime)
        with self._lock:
            return self._completion_reminder_counts.get(key, 0)

    def _drain_completion_reminders(self, runtime: Runtime) -> list[str]:
        key = self._pending_key(runtime)
        with self._lock:
            reminders = self._pending_completion_reminders.pop(key, [])
            if reminders or key in self._completion_reminder_counts:
                self._touch_completion_reminder_key_locked(key)
            return reminders

    def _restore_completion_reminders(self, runtime: Runtime, reminders: list[str]) -> None:
        """Requeue reminders taken for a model call that raised.

        LLMErrorHandlingMiddleware sits outside this middleware and retries a
        failed call by running this wrap again, so the retry must still find
        the reminder. The count is not bumped again: it was spent when the
        reminder was queued. A run whose reminder state was dropped meanwhile
        stays dropped.
        """
        if not reminders:
            return
        key = self._pending_key(runtime)
        with self._lock:
            if key not in self._completion_reminder_counts:
                return
            queued = self._pending_completion_reminders.setdefault(key, [])
            queued[:0] = [reminder for reminder in reminders if reminder not in queued]
            self._touch_completion_reminder_key_locked(key)

    def _clear_other_run_completion_reminders(self, runtime: Runtime) -> None:
        thread_id, current_run_id = self._pending_key(runtime)
        with self._lock:
            for key in self._completion_reminder_keys_locked():
                if key[0] == thread_id and key[1] != current_run_id:
                    self._drop_completion_reminder_key_locked(key)

    def _clear_current_run_completion_reminders(self, runtime: Runtime) -> None:
        key = self._pending_key(runtime)
        with self._lock:
            self._drop_completion_reminder_key_locked(key)

    @override
    def before_agent(self, state: ThreadState, runtime: Runtime) -> dict[str, Any] | None:
        self._clear_other_run_completion_reminders(runtime)
        return None

    @override
    async def abefore_agent(self, state: ThreadState, runtime: Runtime) -> dict[str, Any] | None:
        self._clear_other_run_completion_reminders(runtime)
        return None

    @hook_config(can_jump_to=["model"])
    @override
    def after_model(
        self,
        state: ThreadState,
        runtime: Runtime,
    ) -> dict[str, Any] | None:
        """Prevent premature agent exit when todo items are still incomplete.

        In addition to the base class check for parallel ``write_todos`` calls,
        this override intercepts model responses that have no tool calls while
        there are still incomplete todo items. It injects a reminder
        ``HumanMessage`` and jumps back to the model node so the agent
        continues working through the todo list.

        A retry cap of ``_MAX_COMPLETION_REMINDERS`` (default 2) prevents
        infinite loops when the agent cannot make further progress.
        """
        if not self._todo_capability_enabled:
            # 建造时 write_todos 被拒绝:没有完成提醒和
            # jump_to ——模型不能通过无约束的工具来更新待办事宜。
            return None

        # 1. 保存基质类逻辑(并行 write_todos 检测).
        base_result = super().after_model(state, runtime)
        if base_result is not None:
            return base_result

        # 2. 只有在智能体想要干净退出时才进行干预。
        # 工具调用意图或工具调用解析错误应当由工具
        # 路径处理，而不是被待办事宜提醒所掩盖。
        messages = state.get("messages") or []
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if not last_ai or _has_tool_call_intent_or_error(last_ai):
            return None

        if (last_ai.additional_kwargs or {}).get("deerflow_error_fallback"):
            return None

        # 长封顶转弯已经被
        # ModelLengthFinishReasonMiddleware
        # 工具调用被压制，通知被附加。再加速
        # 度只会将同为多的工具调用重置为同为一顶。
        if (last_ai.additional_kwargs or {}).get("model_length_termination"):
            return None

        # 3. 当全部待办事宜完成或没有待办事宜时，允许退出。
        todos: list[Todo] = state.get("todos") or []  # type: ignore[assignment]
        if not todos or all(t.get("status") == "completed" for t in todos):
            return None

        # 4. 执行提醒上限，防止无限再接回回回路。
        if self._completion_reminder_count_for_runtime(runtime) >= self._MAX_COMPLETION_REMINDERS:
            return None

        # 5. 向下一个模型请求发出提醒并跳回。 我们决不能将这
        # 个控制提示作为正常 HumanMessage 来坚
        # 持， 否则它会漏入用户可见的信息流并保存记录片。
        self._queue_completion_reminder(runtime, _format_completion_reminder(todos))
        return {"jump_to": "model"}

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self,
        state: ThreadState,
        runtime: Runtime,
    ) -> dict[str, Any] | None:
        """Async version of after_model."""
        return self.after_model(state, runtime)

    @staticmethod
    def _format_pending_completion_reminders(reminders: list[str]) -> str:
        return "\n\n".join(dict.fromkeys(reminders))

    def _inject_completion_reminders(self, request: ModelRequest, reminders: list[str]) -> ModelRequest:
        if not reminders:
            return request
        new_messages = [
            *request.messages,
            HumanMessage(
                content=self._format_pending_completion_reminders(reminders),
                name="todo_completion_reminder",
                additional_kwargs={"hide_from_ui": True},
            ),
        ]
        return request.override(messages=new_messages)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        if not self._todo_capability_enabled:
            # 建筑的 write_todos 被拒绝:没有系统
            # 即时注入，也没有关于模型无法调用的工具的补全提醒。
            return handler(request)
        # 基准类将 `write_todos` 系统作为请求的提示;
        # 而不称它为模型从来没有被告知关于待办事宜列表的功能。
        # 附加附加待补的提醒，以备
        # 在请求中及时输入注入系统。
        reminders = self._drain_completion_reminders(request.runtime)
        try:
            return super().wrap_model_call(request, lambda req: handler(self._inject_completion_reminders(req, reminders)))
        except Exception:
            self._restore_completion_reminders(request.runtime, reminders)
            raise

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        if not self._todo_capability_enabled:
            # 见 wrap_model_call:能力被否定——通过请求。
            return await handler(request)

        # 见 wrap_model_call: 保留基等系统-即时注射。
        reminders = self._drain_completion_reminders(request.runtime)

        async def augmented_handler(req: ModelRequest) -> ModelResponse:
            return await handler(self._inject_completion_reminders(req, reminders))

        try:
            return await super().awrap_model_call(request, augmented_handler)
        except Exception:
            self._restore_completion_reminders(request.runtime, reminders)
            raise

    @override
    def after_agent(self, state: ThreadState, runtime: Runtime) -> dict[str, Any] | None:
        self._clear_current_run_completion_reminders(runtime)
        return None

    @override
    async def aafter_agent(self, state: ThreadState, runtime: Runtime) -> dict[str, Any] | None:
        self._clear_current_run_completion_reminders(runtime)
        return None
