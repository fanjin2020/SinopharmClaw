"""本人档案使用原始用户问题和已授权读取器，不能把旧回复当作新授权。"""

from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage

from app.gateway.data_sources.employee_profile import completed_years
from deerflow.config.database_capabilities import DatabaseCapabilities
from deerflow.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database

TODAY = date(2026, 12, 13)


def test_anniversary():
    assert completed_years(date(2020, 12, 14), TODAY) == 5
    assert completed_years(date(2020, 12, 13), TODAY) == 6
    assert completed_years(date(2027, 1, 1), TODAY) is None
    assert completed_years(None, TODAY) is None


def req(q, *, tools=True):
    prior = AIMessage("上次的私密资料", additional_kwargs={"personal_profile": True})
    return ModelRequest(model=object(), messages=[HumanMessage("我是谁"), prior, HumanMessage(q)], tools=[query_hr_database] if tools else [])


@pytest.mark.asyncio
async def test_context_controls_and_tool_permissions():
    reader = AsyncMock()
    model = AsyncMock(return_value=ModelResponse(result=[AIMessage("普通回答")]))
    for opts in ({"follow_up_context": False}, {"history_turns": 0}):
        mid = HRDatabaseHistoryMiddleware(reader=reader, **opts)
        await mid.awrap_model_call(req("详细介绍一下"), model)
        assert "上次的私密资料" not in model.await_args.args[0].messages[0].text
    for tools, allow in ((False, True), (True, False)):
        mid = HRDatabaseHistoryMiddleware(reader=reader, capabilities=DatabaseCapabilities(data_query=allow))
        result = await mid.awrap_model_call(req("介绍我的基本信息", tools=tools), model)
        assert "权限" in result.result[0].text
    reader.assert_not_awaited()
    mid = HRDatabaseHistoryMiddleware(reader=reader)
    await mid.awrap_model_call(req("换个话题，如何解释工龄？"), model)
    reader.assert_not_awaited()
    assert not model.await_args.args[0].tools


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_private_scope_needs_its_own_authorized_adapter(manual):
    from types import SimpleNamespace

    reader, model = AsyncMock(), AsyncMock()
    reader.dispatch_selection = SimpleNamespace(skill=None if manual else "approved", state="matched", inherited=False)
    question = req("我的学历和年龄")
    if manual:
        question.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    mid = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"approved": "已获准的业务说明"})
    result = (await mid.awrap_model_call(question, model)).result[-1]
    assert result.additional_kwargs["delivery_blocked"] and result.additional_kwargs["export_allowed"] is False
    reader.assert_not_awaited()
    model.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["我的工资呢", "我今年的工资", "我是谁", "我的学历和年龄", "我的基本信息"])
async def test_no_personal_defaults_without_skill(text):
    reader, model = AsyncMock(), AsyncMock()
    result = await HRDatabaseHistoryMiddleware(reader=reader).awrap_model_call(req(text), model)
    assert result.result[-1].additional_kwargs["export_allowed"] is False
    reader.assert_not_awaited()
    model.assert_not_awaited()


@pytest.mark.parametrize("question", ["你有什么能力？", "你的详细信息", "你能介绍下你的详细信息吗？", "介绍一下你的详细信息", "请详细介绍一下你自己。", "你把你的详细信息介绍下"])
def test_capabilities_describe_access_without_query(question):
    reader = AsyncMock()
    mid = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"员工报告": "正文不回显"}, capabilities=DatabaseCapabilities(export_formats=["pdf"]))
    model = Mock(return_value=ModelResponse(result=[AIMessage("助手由模型介绍")]))
    answer = mid.wrap_model_call(req(question), model).result[0].text
    assert answer == "助手由模型介绍"
    assert not model.call_args.args[0].tools
    reader.assert_not_awaited()
