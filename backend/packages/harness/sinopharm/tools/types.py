from typing import Any

from langchain.tools import ToolRuntime

from sinopharm.agents.thread_state import ThreadState

# 混凝土运行时型被所有工具 Sinopharm 所使用。
# 使用dict[str, Any]来代替无约束的上下文T TypeVar 防止
# PydanticSerializationUnexpectedValue 当 LangChain
# 在工具自动生成 args_schema 上调用 model_dump ()时的警告。
Runtime = ToolRuntime[dict[str, Any], ThreadState]
