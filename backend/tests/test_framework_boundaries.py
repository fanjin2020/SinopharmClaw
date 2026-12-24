"""框架可以拒绝不安全的交付，但不能代替模型编写业务答案。"""

import json
from unittest.mock import AsyncMock, Mock

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from app.gateway.applications import api_catalog, execute
from app.gateway.data_sources import query
from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware, HRDatabaseQuery, query_hr_database


def request(text):
    return ModelRequest(model=object(), messages=[HumanMessage("测试前文"), HumanMessage(text)], tools=[query_hr_database])


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["你是谁", "你的详细信息", "我刚才问了什么？"])
async def test_no_scripted_chat(question):
    model = AsyncMock(return_value=ModelResponse(result=[AIMessage("模型实际输出")]))
    result = await HRDatabaseHistoryMiddleware().awrap_model_call(request(question), model)
    assert result.result[-1].text == "模型实际输出"
    assert model.await_count == 1


@pytest.mark.asyncio
async def test_no_aggregate_shortcut_or_implicit_answer():
    reader = AsyncMock()
    reader.application_route = AsyncMock(return_value={"answer": "计算结果 386", "category": "aggregate", "export_allowed": False})
    model = AsyncMock(side_effect=AssertionError("未接入的应用结果不应进入通用模型"))
    question = request("统计公司人数")
    question.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    result = await HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"approved": "授权内容"}).awrap_model_call(question, model)
    assert "386" not in result.result[-1].text
    assert result.result[-1].additional_kwargs["export_allowed"] is False
    reader.assert_not_awaited()
    model.assert_not_awaited()


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"start_date": "2026-06-01"},
        {"end_date": "2026-06-30"},
        {"start_date": "2026-06-30", "end_date": "2026-06-01"},
        {"start_date": "2026-06-01", "end_date": "2026-06-30", "as_of": "2026-06-30"},
    ],
)
def test_inconsistent_periods(params):
    with pytest.raises(ValidationError):
        HRDatabaseQuery(action="metric", **params)


@pytest.mark.asyncio
async def test_revalidate_before_io(monkeypatch):
    valid = HRDatabaseQuery(action="departments")
    forbidden = AsyncMock(side_effect=AssertionError("无效条件不应进入数据层"))
    monkeypatch.setattr(query, "list_database_sources", forbidden)
    invalid = valid.model_copy(update={"action": "movement"})
    assert "error" in await query.query_hr_database("u", ["s"], invalid)
    forbidden.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "overlap", "missing_key", "missing_id", "snapshot", "wrong_page", "repeat", "composite"])
async def test_pages_need_a_stable_key(monkeypatch, mode):
    cfg = {"company_field": "org", "path": "items", "page_param": "page", "page_size": 2, "size_param": "size", "total_field": "total", "snapshot_field": "version", "page_field": "page"}
    if mode == "composite":
        cfg["record_keys"] = ["order", "line"]

    async def fetch(row, *, params):
        page = params["page"]
        ids = [1, 2] if page == 1 else [2, 4] if mode == "overlap" else [3, 4]
        if mode == "repeat" and page == 1:
            ids = [1, 1]
        batch = [{"org": "C1", "id": i, "order": "A", "line": i, "amount": 10 * i} for i in ids]
        for item in batch:
            if mode in ("missing_id", "composite") or mode == "missing_key" and item["id"] == 4:
                del item["id"]
        return json.dumps({"total": 4, "items": batch, "version": page if mode == "snapshot" else 1, "page": 1 if mode == "wrong_page" else page})

    monkeypatch.setattr(execute, "_fetch", fetch)
    source = {"kind": "api", "config": cfg}
    if mode in ("ok", "composite"):
        assert sum(r["amount"] for r in await api_catalog.fetch_rows(source)) == 100
    else:
        with pytest.raises(ValueError):
            await api_catalog.fetch_rows(source)


@pytest.mark.parametrize("answer", ["总人数为9人。女性6人，男性2人，未填报1人。", "总人数约为99人。", "本次统计共有99名员工。", "总人数为9人，其中女性2人、男性6人，未填报1人。", "总人数为9人，另外统计有99名。", "建议补录缺失的性别信息。"])
def test_numbers_are_checked_without_generating_a_replacement(answer):
    from langchain_core.messages import ToolMessage

    req = request("生成一份综合人力资源报告，列出总人数和性别分布")
    data = {"as_of": "2026-06-30", "summary": {"headcount": 9}, "profile": {"as_of": "2026-06-30", "total": 9, "groups": {"sex": [["女", 6], ["男", 2], ["未填报", 1]]}}}
    req.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    req.messages.append(ToolMessage(json.dumps(data), tool_call_id="1", name="query_hr_database"))
    result = HRDatabaseHistoryMiddleware(skill_documents={"approved": "授权资料"}).wrap_model_call(req, lambda _: ModelResponse(result=[AIMessage(answer)])).result[0]
    if "女性6人" in answer:
        assert result.text == answer and result.additional_kwargs["statistics_ref"]
    else:
        assert result.additional_kwargs["export_allowed"] is False and answer not in result.text
        assert not any(ch.isdigit() for ch in result.text)


def test_missing_read_cannot_invent_facts():
    req = request("统计公司人数")
    req.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    result = HRDatabaseHistoryMiddleware(skill_documents={"approved": "授权资料"}).wrap_model_call(req, lambda _: ModelResponse(result=[AIMessage("公司有999人")])).result[0]
    assert result.additional_kwargs["export_allowed"] is False and "999" not in result.text


@pytest.mark.asyncio
async def test_data_without_skill_never_starts_a_read():
    model, reader = AsyncMock(), AsyncMock()
    reader.application_route = AsyncMock()
    result = await HRDatabaseHistoryMiddleware(reader=reader).awrap_model_call(request("统计公司人数"), model)
    model.assert_not_awaited()
    reader.application_route.assert_not_awaited()
    reader.assert_not_awaited()
    assert result.result[0].additional_kwargs["delivery_blocked"]


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.asyncio
async def test_only_a_bound_skill_can_plan_a_tool_call(manual):
    from types import SimpleNamespace

    reader = AsyncMock()
    reader.dispatch_selection = SimpleNamespace(skill=None if manual else "approved", state="matched", inherited=False)
    question = request("统计公司人数")
    if manual:
        question.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    call = AIMessage(content="", tool_calls=[{"name": "query_hr_database", "args": {"action": "metric", "metrics": ["期末在职人数"]}, "id": "t1"}])
    handler = AsyncMock(return_value=ModelResponse(result=[call]))
    response = await HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"approved": "已授权资料", "another": "不相关内容"}).awrap_model_call(question, handler)
    assert response.result[0].tool_calls == call.tool_calls
    current = handler.await_args.args[0]
    assert "已授权资料" in current.messages[0].text and "不相关内容" not in current.messages[0].text
    reader.assert_not_awaited()


@pytest.mark.asyncio
async def test_skill_preflight_never_executes_a_suggested_metric(monkeypatch):
    from unittest.mock import MagicMock

    from app.gateway.applications import runtime

    factory = MagicMock()
    monkeypatch.setattr(runtime.database, "require_session_factory", lambda: factory)
    monkeypatch.setattr(runtime, "_choose", AsyncMock(return_value=({"id": "source"}, ("table", "value", None), {"c": "A"})))
    run = AsyncMock(side_effect=AssertionError("聊天预检不能执行试算"))
    monkeypatch.setattr(runtime.analysis, "collect", run)
    assert await runtime.check_skill_access("u", "app", "统计金额", "data") == {"requires_skill": True}
    factory.return_value.__aenter__.return_value.scalar.assert_not_called()
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_skill_does_not_grant_access():
    question = request("统计公司人数")
    question.messages[0].additional_kwargs["skill_references"] = ["old"]
    question.messages[-1].additional_kwargs["skill_references"] = ["empty"]
    reader, model = AsyncMock(), AsyncMock()
    reader.application_route = AsyncMock()
    mid = HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"old": "旧资料", "empty": "   "})
    result = await mid.awrap_model_call(question, model)
    assert result.result[0].additional_kwargs["delivery_blocked"]
    model.assert_not_awaited()
    reader.application_route.assert_not_awaited()
    reader.assert_not_awaited()


@pytest.mark.asyncio
async def test_bound_skill_can_proceed_after_read_only_preflight():
    reader = AsyncMock()
    reader.application_route = AsyncMock(return_value={"requires_skill": True})
    reader.authorize_skills = Mock()
    question = request("统计公司人数")
    question.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    tool = AIMessage(content="", tool_calls=[{"name": "query_hr_database", "args": {"action": "metric", "metrics": ["期末在职人数"]}, "id": "current"}])
    answer = await HRDatabaseHistoryMiddleware(reader=reader, skill_documents={"approved": "已核准取数说明"}).awrap_model_call(question, AsyncMock(return_value=ModelResponse(result=[tool])))
    assert answer.result[0].tool_calls == tool.tool_calls
    reader.authorize_skills.assert_called_once_with(["approved"])
    reader.assert_not_awaited()


@pytest.mark.asyncio
async def test_skill_metric_tool_keeps_injected_runtime_out_of_public_schema():
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    from sinopharm.constants import HR_DATABASE_READER_KEY

    assert "runtime" not in query_hr_database.tool_call_schema.model_json_schema()["properties"]
    reader = AsyncMock(return_value={"metadata_only": True})
    graph = StateGraph(MessagesState, context_schema=dict)
    graph.add_node("tool", ToolNode([query_hr_database]))
    graph.add_edge(START, "tool")
    call = AIMessage(content="", tool_calls=[{"name": "query_hr_database", "args": {"action": "metric", "metrics": ["核对"], "company_code": "61003"}, "id": "probe"}])
    result = await graph.compile().ainvoke({"messages": [call]}, context={HR_DATABASE_READER_KEY: reader})
    assert result["messages"][-1].status == "success"
    reader.assert_awaited_once()
    actual = reader.await_args.args[0]
    assert actual.metrics == ["核对"] and actual.company_code == "61003"
