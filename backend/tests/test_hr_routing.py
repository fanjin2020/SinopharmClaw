"""检查调度只看原始问题，历史报告不触发重新查询。"""

from unittest.mock import Mock

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from sinopharm.config.database_capabilities import DatabaseCapabilities
from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database
from sinopharm.tools.hr_routing import decide_turn


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("把刚才的统计报告导出 PDF", "export"),
        ("告诉我 password 的意思", "chat"),
        ("将公司人员用饼状图和柱状图展示，导出29列人力资源报告", "report"),
        ("你好", "chat"),
        ("写一份年度读书报告", "chat"),
        ("word 和 pdf 有什么区别", "chat"),
        ("如何通过最新数据计算离职率", "chat"),
        ("帮我出一份人力资源报告并导出PDF", "report"),
        ("这个报告请用饼图、柱状图涵盖全部29列，导出人力资源报告PDF", "report"),
        ("帮我解释一下公司的组织架构概念", "chat"),
        ("请查询本月离职人数并解释原因", "data"),
        ("离职率怎么算？", "chat"),
        ("给我一份人力资源报告模板", "chat"),
        ("员工离职需要办理哪些手续", "chat"),
        ("人力资源报告如何导出 PDF？", "chat"),
        ("请把这份薪酬报告导出 PDF", "export"),
        ("我权限内12月工资发了多少钱，和11月相比怎样", "data"),
        ("与上月相比，实发收入如何计算？", "chat"),
        ("帮我写一封通知", "chat"),
        ("请给我出一份本月人力资源报告", "report"),
        ("我们公司有多少人？", "data"),
        ("查询 61003 的人员", "data"),
        ("我属于哪个公司", "personal"),
        ("其中研究生有多少？", "data"),
        ("那女生呢？", "data"),
        ("查询公司列表", "data"),
        ("给上面的报告加一项学历分析", "supplement"),
        ("把报告精简到三句话", "rewrite"),
        ("把刚才的报告导出PDF", "export"),
        ("生成 Word 文档", "export"),
        ("把刚才的报告改写后导出 Word", "rewrite"),
        ("用最新数据重新生成 PDF 报告", "report"),
        ("重新查询公司人数，导出Excel", "data"),
        ("不用查库，把上面报告转成pdf", "export"),
        ("统计本月入离职后输出PDF", "data"),
        ("What does turnover rate mean?", "chat"),
        ("Export the previous report as PDF", "export"),
    ],
)
def test_dispatch(question, expected):
    assert decide_turn(question).kind == expected


def ask(question, *, tools=True, **options):
    previous = AIMessage("# 九月报告\n总人数 70 人", id="answer-id")
    messages = [HumanMessage("上轮查部门"), ToolMessage("内部工具原始数据", tool_call_id="old"), previous, AIMessage("隐藏内容", additional_kwargs={"hide_from_ui": True}), HumanMessage(question)]
    req = ModelRequest(model=object(), messages=messages, tools=[query_hr_database] if tools else [])
    handler = Mock(return_value=ModelResponse(result=[AIMessage("已答复")]))
    if decide_turn(question).kind in ("report", "data", "supplement"):
        messages[-1].additional_kwargs["skill_references"] = ["approved"]
    mid = HRDatabaseHistoryMiddleware(thread_id="t1", guidance="报告技能要求查询数据库", skill_documents={"approved": "授权资料"}, **options)
    res = mid.wrap_model_call(req, handler)
    assert messages[-1].text == question
    return res.result[-1].text, handler


def test_previous_question_does_not_run_previous_query():
    for query in ("我刚才问了什么？", "上一个问题是什么", "你还记得我上个问题是什么吗", "上一轮我问的是什么？"):
        result, handler = ask(query)
        current = handler.call_args.args[0]
        assert result == "已答复" and not current.tools
        assert "上轮查部门" in current.messages[0].text
        assert "内部工具原始数据" not in current.messages[0].text and "70 人" not in current.messages[0].text
    for opts in ({"history_turns": 0}, {"follow_up_context": False}):
        assert "上轮查部门" not in ask("我刚才问了什么", **opts)[1].call_args.args[0].messages[0].text
    assert ask("将我刚才问过的部门按人数拆分")[1].called


def test_answer_reuse_and_data_isolation():
    for q in ("你好", "离职率怎么算", "归纳上面的报告"):
        result, handler = ask(q)
        request = handler.call_args.args[0]
        assert request.tools == [] and "报告技能" not in request.messages[0].text
        assert "内部工具原始数据" not in request.messages[0].text
        assert ("70 人" in request.messages[0].text) == ("归纳" in q)
        assert result == "已答复"
    _, handler = ask("查最新公司人数")
    req = handler.call_args.args[0]
    assert req.tools and "70 人" not in req.messages[0].text
    assert ask("你好", tools=False)[1].called
    assert not ask("查人数", tools=False)[1].called


def test_database_skill_selection_checks_current_grant_without_forcing_a_query():
    mid = HRDatabaseHistoryMiddleware(guidance="系统口径", skill_documents={"monthly": "月度规则", "yearly": "年度规则"})

    def run(text, refs=None):
        question = HumanMessage(text, additional_kwargs={"skill_references": refs} if refs else {})
        request = ModelRequest(model=object(), messages=[question], tools=[query_hr_database])
        handler = Mock(return_value=ModelResponse(result=[AIMessage("完成")]))
        answer = mid.wrap_model_call(request, handler).result[0].text
        assert request.messages == [question]
        return answer, handler

    for text, refs in (("/monthly 查公司人数", None), ("查公司人数", ["monthly"])):
        _, handler = run(text, refs)
        view = handler.call_args.args[0]
        assert view.tools and "月度规则" in view.messages[0].text and "年度规则" not in view.messages[0].text
        assert "系统口径" in view.messages[0].text
    _, handler = run("说明格式，不查数据", ["monthly"])
    view = handler.call_args.args[0]
    assert not view.tools and "月度规则" in view.messages[0].text and "年度规则" not in view.messages[0].text
    for text, refs in (("/revoked 查公司人数", None), ("查公司人数", ["monthly", "removed"])):
        answer, handler = run(text, refs)
        assert "技能" in answer and not handler.called


def test_export_targets_previous_visible_answer_without_model():
    res, handler = ask("把刚才的报告转成PDF和Word")
    assert not handler.called
    assert "answer-id" in res and "pdf" in res and "docx" in res and "70 人" not in res
    assert "answer-id" not in ask("导出PDF", history_turns=0)[0]
    assert "answer-id" not in ask("导出PDF", capabilities=DatabaseCapabilities(report_history=False))[0]
    assert "answer-id" not in ask("导出PDF", capabilities=DatabaseCapabilities(export_formats=[]))[0]
    assert not ask("查今年人数", capabilities=DatabaseCapabilities(data_query=False))[1].called
    assert not ask("你好", capabilities=DatabaseCapabilities(general_chat=False))[1].called


def test_reference_window_does_not_cross_failed_turns():
    messages = [HumanMessage("旧问题"), AIMessage("旧报告", id="old"), HumanMessage("本次未完成"), HumanMessage("导出PDF")]
    req = ModelRequest(model=object(), messages=messages, tools=[query_hr_database])
    mid = HRDatabaseHistoryMiddleware(thread_id="thread", history_turns=1)
    handler = Mock()
    response = mid.wrap_model_call(req, handler)
    assert "message_id=old" not in response.result[-1].text and not handler.called


def test_connected_history_and_new_topic():
    mid = HRDatabaseHistoryMiddleware(skill_documents={"approved": "授权资料"})
    turns = [HumanMessage("请查询61003公司薪酬情况"), AIMessage("上轮汇总结果"), HumanMessage("按部门拆一下"), AIMessage("部门汇总结果")]

    def project(messages, current, middleware=mid):
        request = ModelRequest(model=object(), messages=[*messages, HumanMessage(current)], tools=[query_hr_database])
        if middleware is mid:
            request.messages[-1].additional_kwargs["skill_references"] = ["approved"]
        view, _, _ = middleware._prepare(request)
        return view.messages[0].text, view.tools

    for follow in ("那12月呢", "只看主管", "再对比一下", "第二个呢"):
        text, tools = project(turns, follow)
        assert tools and "61003" in text and "按部门拆一下" in text
    text, tools = project(turns, "为什么？")
    assert not tools and "部门汇总结果" in text
    text, tools = project(turns, "占比是多少？")
    assert tools and "61003" in text
    text, tools = project(turns, "换个话题，如何撰写工作计划")
    assert not tools and "61003" not in text
    chat = [HumanMessage("请把项目起名为梧桐"), AIMessage("梧桐计划，分为两阶段"), AIMessage("隐藏推理", additional_kwargs={"hide_from_ui": True})]
    text, tools = project(chat, "展开第二阶段")
    assert not tools and "梧桐计划" in text and "隐藏推理" not in text
    assert "梧桐" not in project(chat, "继续", HRDatabaseHistoryMiddleware(history_turns=0))[0]
    assert "梧桐" not in project(chat, "继续", HRDatabaseHistoryMiddleware(follow_up_context=False))[0]
