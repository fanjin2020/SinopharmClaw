"""调度无法唯一选定目标时，本轮直接澄清，避免模型或工具自行猜测。"""

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage

_HINTS = {
    "cancelled": "本轮已取消业务调度，未发起新的查询。",
    "clarify": "请补充要查询的业务指标和范围。本轮没有发起查询。",
    "multi_task": "这条消息里有多个业务任务。您想先处理哪一项？请先发送一个任务，或指定已发布的联合指标名称。",
    "ambiguous": "有多个智能体可以处理这个问题。请指定应用或智能体，再补充要分析的指标。",
    "skill_ambiguous": "有多个技能与问题相近。请说明希望得到的结果，或手动选择一个技能。",
}


class DispatchClarificationMiddleware(AgentMiddleware):
    def __init__(self, reason: str):
        self.reply = _HINTS[reason]

    async def awrap_model_call(self, request, handler):
        return ModelResponse(result=[AIMessage(content=self.reply)])
