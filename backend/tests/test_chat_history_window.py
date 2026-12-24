"""验证历史轮数只改变发送给模型的消息视图。"""

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from sinopharm.agents.middlewares.chat_history_window_middleware import ChatHistoryWindowMiddleware
from sinopharm.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY, BrowserRunPreferences
from sinopharm.runtime.runs.worker import _build_runtime_context


@pytest.mark.parametrize("turns,start", [(0, 5), (1, 3), (2, 1)])
def test_history_window_preserves_current_tools_and_system_message(turns, start):
    messages = [
        SystemMessage("系统约束"),
        HumanMessage("第一轮"),
        AIMessage("第一轮回答"),
        HumanMessage("第二轮"),
        AIMessage("第二轮回答"),
        HumanMessage("当前问题", additional_kwargs={"referenced_message_contexts": [{"content": "本轮选中的引用"}]}),
        AIMessage("", tool_calls=[{"name": "read_items", "id": "read", "args": {}}]),
        ToolMessage("本轮查询结果", tool_call_id="read"),
    ]
    request = ModelRequest(model=object(), messages=messages)
    scoped = ChatHistoryWindowMiddleware(turns)._limit_history(request)
    assert scoped.messages == [messages[0], *messages[start:]]
    assert request.messages == messages


def test_zero_history_excludes_prior_summary_without_modifying_checkpoint():
    state = {"summary_text": "旧摘要", "task_notes": {"old": "旧任务"}, "goal": {"objective": "当前目标"}}
    request = ModelRequest(model=object(), messages=[HumanMessage("新问题")], state=state)
    scoped = ChatHistoryWindowMiddleware(0)._limit_history(request)
    assert "summary_text" not in scoped.state and "task_notes" not in scoped.state
    assert scoped.state["goal"] == state["goal"]
    assert request.state["summary_text"] == "旧摘要"
    assert ChatHistoryWindowMiddleware(1)._limit_history(request).state["summary_text"] == "旧摘要"


def test_browser_run_preferences_only_come_from_server_runtime():
    stored = BrowserRunPreferences(chat_history_turns=0)
    caller = {BROWSER_RUN_PREFERENCES_KEY: BrowserRunPreferences(chat_history_turns=50)}
    assert BROWSER_RUN_PREFERENCES_KEY not in _build_runtime_context("thread", "run", caller)
    assert _build_runtime_context("thread", "run", caller, browser_preferences=stored)[BROWSER_RUN_PREFERENCES_KEY] is stored
