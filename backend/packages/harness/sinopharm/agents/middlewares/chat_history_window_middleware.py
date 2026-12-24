"""限制送给模型的同一会话历史轮数。"""

from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import SystemMessage

from sinopharm.utils.messages import is_real_user_message


class ChatHistoryWindowMiddleware(AgentMiddleware):
    def __init__(self, previous_turns: int):
        self._previous_turns = previous_turns

    def _limit_history(self, request: ModelRequest) -> ModelRequest:
        turns = [index for index, message in enumerate(request.messages) if is_real_user_message(message)]
        if not turns:
            return request
        start = turns[max(0, len(turns) - 1 - self._previous_turns)]
        system_messages = [message for message in request.messages[:start] if isinstance(message, SystemMessage)]
        messages = [*system_messages, *request.messages[start:]]
        if self._previous_turns != 0 or not request.state:
            return request.override(messages=messages)
        # 压缩摘要与跨轮工作记录存放在状态里。只过滤本次模型请求，保留原始检查点和当前运行目标。
        history_keys = {"summary_text", "delegations", "task_notes", "task_history", "skill_context", "tool_artifacts"}
        state = {key: value for key, value in request.state.items() if key not in history_keys}
        return request.override(messages=messages, state=state)

    @override
    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelCallResult:
        return handler(self._limit_history(request))

    @override
    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelCallResult:
        return await handler(self._limit_history(request))
