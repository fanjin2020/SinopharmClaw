"""本人档案使用原始用户问题和已授权读取器，不能把旧回复当作新授权。"""

from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage

from app.gateway.data_sources.employee_profile import completed_years
from deerflow.config.database_capabilities import DatabaseCapabilities
from deerflow.tools.employee_questions import personal_question
from deerflow.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database

TODAY = date(2026, 12, 13)


@pytest.mark.parametrize(
    ("question", "previous", "section"),
    [
        ("你把我的个人基本信息介绍下", [], "overview"),
        ("详细介绍一下我", [], "overview"),
        ("能否详细介绍一下我的个人信息？", [], "overview"),
        ("请介绍一下我的个人档案", [], "overview"),
        ("还有呢？", [], None),
        ("我今年多大了？", [], "age"),
        ("我的岗位和职级是什么？", [], "job"),
        ("我的学历呢？", [], "education"),
        ("我毕业于哪所学校", [], "education"),
        ("那我的工龄是多少？", [], "service"),
        ("我在哪个大学毕业的", [], "education"),
        ("我什么时候参加工作的？", [], "service"),
        ("我的入职时间", [], "entry"),
        ("我的工号是多少", [], "code"),
        ("我的同事有多少人", [], "team"),
        ("我所在部门有多少人", [], "team"),
        ("我的工资呢", [], "pay"),
        ("你把我的个人资料介绍下", ["新问题"], "overview"),
        ("详细介绍一下", ["你是谁？"], "overview"),
        ("再详细一点", ["我是谁"], "overview"),
        ("学历呢", ["详细介绍一下", "你是谁"], "education"),
        ("我的详细信息呢？", ["你是谁"], "overview"),
        ("把我的详细信息告诉我", ["你是谁"], "overview"),
        ("能再详细一点吗？", ["我是谁"], "overview"),
        ("详细说说", ["你是谁"], "overview"),
        ("再具体一些吧", ["你是谁"], "overview"),
        ("详细介绍一下", ["换个话题", "我是谁"], None),
        ("学历呢", ["统计公司人数", "我是谁"], None),
        ("说说我的同事的学历", [], None),
        ("你能介绍下你的详细信息吗？", ["我是谁"], None),
        ("你有什么能力", ["我是谁"], None),
        ("我部门有多少人是研究生", [], None),
        ("翻译“我的详细信息”", ["我是谁"], None),
        ("我的公司薪酬分布", [], None),
        ("我个人的工资怎么算", [], None),
        ("我们公司有多少人", ["我是谁"], None),
        ("我的个人信息不要查库", [], None),
        ("我公司职级数据", [], None),
        ("查询张三的工资", ["我的工资"], None),
        ("我的学历和李四相比如何", [], None),
        ("帮我写一份个人简历模板", ["你是谁"], None),
        ("上个月呢", ["今年人力报告"], None),
        ("上个月呢", ["学历呢", "我的工资"], None),
    ],
)
def test_personal_subject(question, previous, section):
    intent = personal_question(question, previous, TODAY)
    assert (intent.section if intent else None) == section


def test_month_and_anniversary():
    assert personal_question("那上个月呢？", ["我的工资呢？"], TODAY).month == 202611
    assert personal_question("那上个月呢？", ["上月呢", "我的12月工资"], TODAY).month == 202610
    assert personal_question("上月呢", ["我的2026年1月工资"], TODAY).month == 202512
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


def test_ambiguous_self_question_only_allows_my_profile():
    mid = HRDatabaseHistoryMiddleware(reader=AsyncMock())
    question = req("请结合我的教育背景给我一些职业发展建议")
    for action in ("my_profile", "people"):
        answer = AIMessage("", tool_calls=[{"name": "query_hr_database", "args": {"action": action}, "id": "choice"}])
        model = Mock(return_value=ModelResponse(result=[answer]))
        result = mid.wrap_model_call(question, model)
        current = model.call_args.args[0]
        assert current.tools and "my_profile" in current.system_message.text
        assert "上次的私密资料" not in current.messages[0].text
        assert bool(result.result[0].tool_calls) == (action == "my_profile")
    plain = Mock(return_value=ModelResponse(result=[AIMessage("答复")]))
    mid.wrap_model_call(req("什么是学历？"), plain)
    assert not plain.call_args.args[0].tools


@pytest.mark.parametrize("question", ["你有什么能力？", "你的详细信息", "你能介绍下你的详细信息吗？", "介绍一下你的详细信息", "请详细介绍一下你自己。", "你把你的详细信息介绍下"])
def test_capabilities_describe_access_without_query(question):
    reader = AsyncMock()
    mid = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"员工报告": "正文不回显"}, capabilities=DatabaseCapabilities(export_formats=["pdf"]))
    answer = mid.wrap_model_call(req(question), Mock(side_effect=AssertionError("不应查库或调用模型"))).result[0].text
    assert "国药云智" in answer and "员工报告" in answer and "PDF" in answer and "正文不回显" not in answer and "Excel" not in answer
    reader.assert_not_awaited()
