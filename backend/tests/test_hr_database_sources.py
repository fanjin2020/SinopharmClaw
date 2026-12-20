"""核对前台授权写入、公司范围和人力明细的隔离。"""

import json
import threading
from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.auth.models import User
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.data_sources import database
from app.gateway.data_sources import query as database_query
from app.gateway.data_sources.grants import AccountGrants, CompanyGrant, save_account_grants
from app.gateway.data_sources.query import query_hr_database
from app.gateway.routers import database_sources
from deerflow.config.credentials_key import CredentialsCipher
from deerflow.persistence.base import Base
from deerflow.persistence.organization.access import organization_user_grants
from deerflow.persistence.organization.database_sources import hr_database_sources, hr_system_database_sources
from deerflow.persistence.organization.details import company_details, department_details
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.persistence.user.model import UserRow
from deerflow.tools.hr_database import HRDatabaseHistoryMiddleware, HRDatabaseQuery
from deerflow.tools.hr_database import query_hr_database as hr_tool

PREFIX = "/api/v1/admin/database-sources"
SYSTEM = database.SYSTEM_HR_SOURCE_ID


def _authorized_turn(request):
    question = next(m for m in reversed(request.messages) if isinstance(m, HumanMessage))
    question.additional_kwargs["skill_references"] = ["approved"]
    return HRDatabaseHistoryMiddleware(skill_documents={"approved": "已授权说明"})


@pytest.mark.parametrize("question", ["按性别统计全体员工人数", "今年入职的研究生有多少人？"])
def test_new_hr_question_keeps_only_its_own_tool_exchange(question):
    current = HumanMessage(content=question)
    tool_call = AIMessage(content="", tool_calls=[{"name": "query_hr_database", "args": {"action": "headcount"}, "id": "current-query"}])
    tool_result = ToolMessage('{"summary":{"headcount":100}}', name="query_hr_database", tool_call_id="current-query")
    history = [
        HumanMessage(content="只查 61003 的学历分布"),
        ToolMessage('{"summary":{"headcount":5}}', name="query_hr_database", tool_call_id="old-query"),
        AIMessage(content="统计了 5 人"),
        HumanMessage(content="旧会话摘要", name="summary", additional_kwargs={"hide_from_ui": True}),
        current,
        tool_call,
        tool_result,
    ]
    request = ModelRequest(model=FakeListChatModel(responses=["总人数为100人"]), messages=history, tools=[hr_tool])

    def respond(checked_request):
        assert checked_request.messages[0].text.endswith(question)
        assert "已授权说明" in checked_request.messages[0].text and "61003 的学历分布" not in checked_request.messages[0].text
        assert checked_request.messages[1:] == [tool_call, tool_result]
        return ModelResponse(result=[AIMessage(content="总人数为100人")])

    answer = _authorized_turn(request).wrap_model_call(request, respond)
    assert answer.result[0].content == "总人数为100人"
    assert request.messages == history


@pytest.mark.parametrize("question", ["其中研究生有多少？", "那女生呢？", "刚才统计的人按部门拆一下"])
def test_explicit_follow_up_uses_previous_question_as_reference(question):
    current = HumanMessage(content=[{"type": "text", "text": question}])
    request = ModelRequest(
        model=FakeListChatModel(responses=["已查询"]),
        messages=[
            HumanMessage(content="之前查过 61001"),
            HumanMessage(content="统计 61003 公司的有效主职人数"),
            AIMessage(content="上轮得到 9 人"),
            HumanMessage(content="旧框架提醒", additional_kwargs={"hide_from_ui": True}),
            current,
        ],
        tools=[hr_tool],
    )

    checked = HRDatabaseHistoryMiddleware()._current_data_view(request)
    assert len(checked.messages) == 1
    assert "统计 61003 公司的有效主职人数" in checked.messages[0].text
    assert question in checked.messages[0].text
    assert "61001" not in checked.messages[0].text
    assert "9 人" not in checked.messages[0].text
    assert current.text == question
    independent = HRDatabaseHistoryMiddleware(follow_up_context=False)._current_data_view(request)
    assert independent.messages == [current]


def test_configured_hr_history_keeps_questions_and_reads_fresh_results():
    current = HumanMessage("按人员要求出报告")
    request = ModelRequest(
        model=FakeListChatModel(responses=["已查询"]),
        messages=[
            HumanMessage("更早的组织"),
            HumanMessage("前一轮提问所指的组织"),
            AIMessage("前一轮的旧结果"),
            current,
        ],
        tools=[hr_tool],
    )
    (message,) = HRDatabaseHistoryMiddleware(history_turns=1)._current_data_view(request).messages
    assert "前一轮提问所指的组织" in message.text
    assert "前一轮的旧结果" not in message.text
    assert "更早的组织" not in message.text
    assert HRDatabaseHistoryMiddleware(history_turns=0)._current_data_view(request).messages == [current]
    assert HRDatabaseHistoryMiddleware(follow_up_context=False, history_turns=3)._current_data_view(request).messages == [current]


def test_current_goal_continuation_is_not_discarded():
    continuation = HumanMessage("继续本轮目标", additional_kwargs={"hide_from_ui": True, "deerflow_goal_continuation": True})
    question = HumanMessage("当前问题")
    request = ModelRequest(model=object(), messages=[HumanMessage("上轮问题"), continuation, question, continuation])
    assert HRDatabaseHistoryMiddleware(history_turns=0)._current_data_view(request).messages == [question, continuation]


def test_explicit_quote_in_current_question_is_preserved():
    request = ModelRequest(
        model=FakeListChatModel(responses=["已查询"]),
        messages=[
            HumanMessage(content="历史问题 61001"),
            HumanMessage(content="自动附带的会话内容", additional_kwargs={"hide_from_ui": True}),
            HumanMessage(
                content="按引用的公司查部门人数",
                additional_kwargs={"referenced_message_contexts": [{"role": "user", "content": "公司 61003"}]},
            ),
        ],
        tools=[hr_tool],
    )
    checked = HRDatabaseHistoryMiddleware(follow_up_context=False)._current_data_view(request)
    assert len(checked.messages) == 1
    assert "公司 61003" in checked.messages[0].text
    assert "61001" not in checked.messages[0].text
    assert "自动附带" not in checked.messages[0].text


@pytest.mark.parametrize(
    ("reported", "matches"),
    [
        ("总人数为92,000人。", True),
        ("总人数为42,143人。", False),
        ("原始统计是 92,000。总人数为42,143人。", False),
    ],
)
def test_reply_uses_database_total(reported, matches):
    result = {
        "summary": {"headcount": 92000},
        "as_of": "2026-12-11",
        "population": "统计日生效的有效主职人员",
        "group_labels": {"education": "最高学历"},
        "rows": [{"education": "本科", "headcount": 78137}, {"education": "研究生", "headcount": 13863}],
        "total": 2,
    }
    request = ModelRequest(
        model=FakeListChatModel(responses=[reported]),
        messages=[HumanMessage(content="按最高学历统计人数"), ToolMessage(json.dumps(result), name="query_hr_database", tool_call_id="stat-1")],
        tools=[hr_tool],
    )

    def respond(checked_request):
        assert checked_request.model.disable_streaming is True
        return ModelResponse(result=[AIMessage(content=reported)])

    text = _authorized_turn(request).wrap_model_call(request, respond).result[0].content
    if matches:
        assert text == reported
    else:
        assert "42,143" not in text
        assert "核验" in text and "92,000" not in text


@pytest.mark.parametrize("failed", [False, True])
def test_movement_totals_are_bound_to_their_own_metric_and_require_success(failed):
    summary = {"summary": {"hires": 10, "departures": 3}, "start_date": "2026-01-01", "end_date": "2026-01-31"}
    messages = [HumanMessage("本月入离职"), ToolMessage(json.dumps(summary), name="query_hr_database", tool_call_id="ok")]
    if failed:
        messages.append(ToolMessage('{"error":"查询超时"}', name="query_hr_database", tool_call_id="last"))
    answer = "第二次查询超时" if failed else "入职3人，离职10人"
    request = ModelRequest(model=object(), messages=messages, tools=[hr_tool])
    result = _authorized_turn(request).wrap_model_call(request, lambda _: ModelResponse(result=[AIMessage(answer)]))
    text = result.result[0].content
    assert result.result[0].additional_kwargs["export_allowed"] is False
    assert "核验" in text and "10" not in text and "3" not in text


@pytest_asyncio.fixture
async def hr_data(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'hr.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "get_session_factory", lambda: sessions)
    from deerflow.persistence.agents.model import AgentRow
    from deerflow.persistence.applications import TABLES, app_users
    from deerflow.persistence.evolution import TABLES as learning_tables
    from deerflow.persistence.governance import TABLES as controls
    from deerflow.persistence.intelligence import TABLES as intelligence
    from deerflow.persistence.intelligence_router import TABLES as dispatch_tables
    from deerflow.persistence.organization.business import business_roles, employee_accounts, user_business_roles
    from deerflow.persistence.organization.payroll import payroll_records
    from deerflow.persistence.organization.role_scope import role_apps, role_resources

    tables = [
        *controls,
        *intelligence,
        *learning_tables,
        *dispatch_tables,
        *TABLES,
        role_apps,
        role_resources,
        AgentRow.__table__,
        business_roles,
        employee_accounts,
        user_business_roles,
        payroll_records,
        UserRow.__table__,
        OrganizationUnitRow.__table__,
        company_details,
        department_details,
        organization_user_grants,
        hr_database_sources,
        hr_system_database_sources,
        personnel_records,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))

    users = {key: User(id=uuid4(), email=f"{key}@example.com", system_role="admin" if key == "admin" else "user") for key in ("admin", "branch", "ungranted")}
    company_ids = {code: str(uuid4()) for code in ("61001", "61003", "61004", "62001")}
    dept_ids = {code: str(uuid4()) for code in company_ids}

    def person(code, name, company, start=date(2026, 1, 1), *, state="有效", event="1", education="研究生", sex="女"):
        return {
            "psncode": code,
            "psnname": name,
            "begindate": start,
            "company_unit_id": company_ids[company],
            "department_unit_id": dept_ids[company],
            "ismainjob": "主职",
            "effstatus": state,
            "trnsevent": event,
            "birthdate": date(1990, 1, 1),
            "education": education,
            "sex": sex,
            "isjw": 0,
        }

    try:
        async with sessions() as session, session.begin():
            await session.execute(
                insert(UserRow),
                [{"id": str(user.id), "email": user.email, "system_role": user.system_role} for user in users.values()],
            )
            await session.execute(
                insert(OrganizationUnitRow),
                [
                    {
                        "id": company_ids[code],
                        "kind": "company",
                        "code": code,
                        "name": f"公司 {code}",
                        "parent_id": company_ids.get(parent),
                        "active": True,
                    }
                    for code, parent in (("61001", None), ("61003", "61001"), ("61004", "61003"), ("62001", None))
                ],
            )
            await session.execute(
                insert(OrganizationUnitRow),
                [
                    {"id": dept_ids[code], "kind": "department", "code": "HR", "name": "人力部", "company_id": unit_id, "parent_id": dept_ids.get({"61003": "61001", "61004": "61003"}.get(code), unit_id), "active": True}
                    for code, unit_id in company_ids.items()
                ],
            )
            await session.execute(insert(company_details), [{"unit_id": unit_id} for unit_id in company_ids.values()])
            await session.execute(insert(department_details), [{"unit_id": unit_id} for unit_id in dept_ids.values()])
            await session.execute(
                insert(personnel_records),
                [
                    person("A", "甲", "61003"),
                    person("B", "下级人员", "61004", education="本科", sex="男"),
                    person("C", "集团外人员", "62001"),
                    person("D", "调动前人员", "61003"),
                    person("D", "调动后人员", "62001", date(2026, 9, 1), event="3"),
                    person("E", "离职前人员", "61003"),
                    person("E", "离职后人员", "61003", date(2026, 9, 4), state="无效", event="4"),
                ],
            )
            for name, code in (("admin", "B"), ("branch", "A")):
                rid = await session.scalar(select(personnel_records.c.record_id).where(personnel_records.c.psncode == code))
                await session.execute(employee_accounts.insert().values(user_id=str(users[name].id), record_id=rid, psncode=code))
                await session.execute(user_business_roles.insert().values(user_id=str(users[name].id), role_id="hr"))
                await session.execute(app_users.insert().values(app_id="hr", user_id=str(users[name].id)))
        for user, code, include in (("admin", "61001", True), ("branch", "61003", False)):
            await save_account_grants(
                str(users[user].id),
                AccountGrants(grants=[CompanyGrant(company_unit_id=dept_ids[code], include_descendants=include)]),
            )
        await database.save_system_database_source()
        yield users, dept_ids, sessions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_external_company_mapping_must_be_complete_and_active(hr_data):
    _, _, sessions = hr_data
    async with sessions.begin() as connection:
        await database_query._check_company_mapping(connection, database.ORGANIZATION_UNITS, {"61001", "61003"})
        with pytest.raises(database.DatabaseSourceError, match="缺少"):
            await database_query._check_company_mapping(connection, database.ORGANIZATION_UNITS, {"61001", "未映射"})
        await connection.execute(insert(OrganizationUnitRow).values(id=str(uuid4()), kind="company", code="61009", name="停用单位", active=False))
        with pytest.raises(database.DatabaseSourceError, match="缺少"):
            await database_query._check_company_mapping(connection, database.ORGANIZATION_UNITS, {"61001", "61009"})
        await connection.execute(insert(OrganizationUnitRow).values(id=str(uuid4()), kind="company", code="61003", name="重复映射", active=True))
        with pytest.raises(database.DatabaseSourceError, match="重复"):
            await database_query._check_company_mapping(connection, database.ORGANIZATION_UNITS, {"61003"})


@pytest.mark.asyncio
async def test_same_department_code_can_be_resolved_by_scope_checked_id(hr_data):
    users, company_ids, sessions = hr_data
    branch = str(users["branch"].id)
    empty_department = str(uuid4())
    async with sessions.begin() as session:
        legal = await session.scalar(select(OrganizationUnitRow.company_id).where(OrganizationUnitRow.id == company_ids["61003"]))
        await session.execute(insert(OrganizationUnitRow).values(id=empty_department, kind="department", code="HR", set_id="S02", company_id=legal, parent_id=company_ids["61003"], name="第二人力部", active=True))

    async def read(user, action, **options):
        return await query_hr_database(user, [SYSTEM], HRDatabaseQuery(action=action, **options))

        await session.execute(insert(department_details).values(unit_id=empty_department))

    assert (await read(branch, "departments"))["total"] == 1
    assert "error" in await read(branch, "people", department_unit_id=empty_department)
    await save_account_grants(branch, AccountGrants(grants=[CompanyGrant(company_unit_id=company_ids["61003"]), CompanyGrant(company_unit_id=empty_department)]))
    directory = await read(branch, "departments")
    assert directory["total"] == 2
    assert "department_unit_id" in (await read(branch, "headcount", department_code="HR"))["error"]
    assert (await read(branch, "headcount", department_unit_id=empty_department, as_of="2026-12-11"))["summary"]["headcount"] == 0
    original = next(row["department_unit_id"] for row in directory["rows"] if row["department_unit_id"] != empty_department)
    assert (await read(branch, "headcount", department_unit_id=original, as_of="2026-12-11"))["summary"]["headcount"] == 1
    outside = (await read(str(users["admin"].id), "departments", company_code="61004"))["rows"][0]
    assert "error" in await read(branch, "people", department_unit_id=outside["department_unit_id"])


@pytest.mark.asyncio
async def test_directory_people_movement_and_revocation_share_scope(hr_data):
    users, company_ids, _ = hr_data
    group, branch, ungranted = (str(users[key].id) for key in ("admin", "branch", "ungranted"))

    async def read(user, action, **options):
        return await query_hr_database(user, [SYSTEM], HRDatabaseQuery(action=action, **options))

    assert [row["code"] for row in (await read(group, "companies"))["rows"]] == ["61001", "61003", "61004"]
    assert [row["code"] for row in (await read(branch, "companies"))["rows"]] == ["61003"]
    assert (await read(group, "companies", company_code="61003", include_subcompanies=True))["total"] == 2
    assert (await read(branch, "departments", company_code="61004"))["error"]
    assert (await read(group, "departments", department_code="HR"))["error"]
    assert (await read(ungranted, "headcount"))["error"]

    detail = await read(branch, "people", as_of="2026-12-11")
    assert [row["psnname"] for row in detail["rows"]] == ["甲"]
    row = detail["rows"][0]
    assert len(row) == 29
    assert list(row) == list(personnel_records.c.keys())
    assert row["birthdate"] == date(1990, 1, 1)
    assert row["un2name"] is None
    assert row["department_unit_id"] == company_ids["61003"] and row["company_unit_id"] != row["department_unit_id"]
    assert (await read(branch, "people", company_code="62001", as_of="2026-12-11"))["error"]
    assert (await read(branch, "headcount", as_of="2026-08-30"))["summary"] == {"headcount": 3}
    summary = await read(group, "headcount", group_by="company", as_of="2026-12-11")
    assert summary["summary"] == {"headcount": 2}
    assert [(row["code"], row["headcount"]) for row in summary["rows"]] == [("61001", 0), ("61003", 1), ("61004", 1)]
    movement = await read(branch, "movement", start_date="2026-09-01", end_date="2026-09-30")
    assert movement["summary"] == {"hires": 0, "departures": 1}

    await save_account_grants(branch, AccountGrants(grants=[CompanyGrant(company_unit_id=company_ids["61004"])]))
    assert [row["psnname"] for row in (await read(branch, "people", as_of="2026-12-11"))["rows"]] == ["下级人员"]
    await save_account_grants(branch, AccountGrants(grants=[]))
    assert (await read(branch, "companies"))["error"]


@pytest.mark.asyncio
async def test_generic_statistics_keep_current_assignment_and_company_scope(hr_data):
    users, _, _ = hr_data
    group, branch, ungranted = (str(users[key].id) for key in ("admin", "branch", "ungranted"))

    async def read(user, action="headcount", **options):
        query = HRDatabaseQuery(action=action, as_of=None if action in {"movement", "schema"} else "2026-12-11", **options)
        return await query_hr_database(user, [SYSTEM], query)

    education = {"field": "education", "op": "in", "value": ["研究生", "本科"]}
    schema = await read(branch, "schema")
    fields = {field["name"]: field for field in schema["fields"]}
    assert fields["education"]["label"] == "最高学历"
    assert fields["birthdate"]["type"] == "date"
    assert "gte" in fields["birthdate"]["operators"]
    assert (await read(ungranted, "schema"))["error"]

    scoped = await read(branch, group_by=["education", "sex"], filters=[education])
    assert scoped["summary"] == {"headcount": 1}
    assert scoped["rows"] == [{"education": "研究生", "sex": "女", "headcount": 1}]

    subsequent_group = await read(group, group_by=["education", "sex"], filters=[education], limit=1, offset=1)
    assert subsequent_group["summary"] == {"headcount": 2}
    assert subsequent_group["total"] == 2
    assert subsequent_group["rows"] == scoped["rows"]

    filters = [
        {"field": "birthdate", "op": "gte", "value": "1990-01-01"},
        {"field": "isjw", "value": 0},
        {"field": "school", "op": "is_null"},
        {"field": "company_code", "value": "61004"},
    ]
    assert (await read(branch, filters=filters))["summary"] == {"headcount": 0}
    assert (await read(branch, company_code="61004", filters=filters))["error"]
    assert (await read(group, "people", filters=filters))["rows"][0]["psncode"] == "B"
    assert (await read(group, group_by=["school"], filters=filters))["rows"] == [{"school": None, "headcount": 1}]
    assert (await read(group, group_by="company", filters=filters))["rows"][-1]["headcount"] == 1
    assert (await read(branch, filters=[{"field": "psnname", "op": "contains", "value": "%"}]))["summary"] == {"headcount": 0}
    assert (await read(branch, group_by=["unpublished_field"]))["error"]
    assert (await read(branch, filters=[{"field": "isjw", "value": "0"}]))["error"]
    assert (await read(branch, filters=[{"field": "birthdate", "value": "2026-02-30"}]))["error"]
    assert (await read(branch, filters=[{"field": "birthdate", "op": "contains", "value": "1990"}]))["error"]
    movement = await read(branch, "movement", group_by=["education"], start_date="2026-09-01", end_date="2026-09-30")
    assert movement["rows"] == [{"education": "研究生", "hires": 0, "departures": 1}]


@pytest.mark.asyncio
async def test_system_query_selects_latest_primary_record_at_cutoff(hr_data):
    users, _, sessions = hr_data
    as_of = date(2026, 12, 12)
    async with sessions() as session, session.begin():
        template = dict((await session.execute(select(personnel_records).where(personnel_records.c.psncode == "A"))).mappings().one())
        template.pop("record_id")
        await session.execute(
            insert(personnel_records),
            [
                {**template, "begindate": date(2026, 12, 1), "education": "本科"},
                {**template, "begindate": date(2026, 12, 1), "education": "大专"},
                {**template, "begindate": date(2026, 12, 2), "education": "硕士", "ismainjob": "兼职"},
                {**template, "begindate": date(2027, 1, 1), "education": "博士"},
                {**template, "psncode": "EXPIRED", "enddate": as_of},
            ],
        )

    actor = str(users["branch"].id)
    grouped = await query_hr_database(actor, [SYSTEM], HRDatabaseQuery(action="headcount", group_by=["education"], as_of=as_of))
    assert grouped["summary"] == {"headcount": 1}
    assert grouped["rows"] == [{"education": "大专", "headcount": 1}]
    details = await query_hr_database(actor, [SYSTEM], HRDatabaseQuery(action="people", as_of=as_of))
    assert [(row["psncode"], row["education"]) for row in details["rows"]] == [("A", "大专")]


@pytest.mark.asyncio
async def test_timeout_reports_the_query_failure_reason(monkeypatch):
    monkeypatch.setattr(database_query, "_read", AsyncMock(side_effect=TimeoutError))
    result = await query_hr_database("account", [SYSTEM], HRDatabaseQuery(action="headcount", group_by=["sex"]))
    assert result == {"error": "本次数据库查询超时（20 秒）", "error_code": "query_timeout"}


@pytest.mark.asyncio
async def test_frontend_grant_endpoint_is_admin_only(hr_data):
    users, company_ids, sessions = hr_data
    async with sessions.begin() as session:
        await session.execute(delete(hr_system_database_sources))
    result = await query_hr_database(str(users["branch"].id), [SYSTEM], HRDatabaseQuery(action="companies"))
    assert "error" in result
    app = FastAPI()
    app.include_router(database_sources.router)

    @app.middleware("http")
    async def accept_test_session(request: Request, call_next):
        request.state.user = users[request.headers["x-test-role"]]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    target = f"{PREFIX}/authorization/users/{users['branch'].id}"
    data = {"grants": [{"company_unit_id": company_ids["61004"], "include_descendants": False, "valid_until": None}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        branch = {"x-test-role": "branch"}
        admin = {"x-test-role": "admin"}
        invalid = {"name": "测试库", "host": "db.example.test", "username": "reader", "database": "hr", "password": "仅用于校验的占位符" * 120}
        failure = await client.post(PREFIX, headers=admin, json=invalid)
        assert failure.status_code == 422
        assert "占位符" not in failure.text
        save_target = f"{PREFIX}/{SYSTEM}"
        verify_target = f"{save_target}/verify"
        assert (await client.get(PREFIX, headers=branch)).status_code == 403
        assert (await client.get(verify_target, headers=branch)).status_code == 403
        assert (await client.put(save_target, headers=branch)).status_code == 403
        sources = await client.get(PREFIX, headers=admin)
        assert sources.status_code == 200
        [system_source] = sources.json()
        assert system_source["id"] == SYSTEM
        assert system_source["engine"] == "sqlite"
        assert system_source["registered"] is False
        assert system_source["host"] is None and system_source["database"] is None
        verified = await client.get(verify_target, headers=admin)
        assert verified.status_code == 200
        assert verified.json() == system_source
        with pytest.raises(database.DatabaseSourceError, match="先在能力中心保存"):
            await database.check_database_sources([SYSTEM])
        saved = await client.put(save_target, headers=admin)
        assert saved.status_code == 200
        assert saved.json() == {**system_source, "registered": True}
        assert (await client.put(save_target, headers=admin)).json() == saved.json()
        assert (await client.get(PREFIX, headers=admin)).json() == [saved.json()]
        await database.check_database_sources([SYSTEM])
        async with sessions() as session:
            assert (await session.scalars(select(hr_system_database_sources.c.id))).all() == [SYSTEM]
        assert (await client.put(target, headers=branch, json=data)).status_code == 403
        assert len((await client.get(f"{PREFIX}/authorization/companies", headers=admin)).json()) == 4
        version = (await client.get(target, headers=admin)).json()["revision"]
        stale = {**data, "revision": version}
        data["revision"] = version + 1
        assert (await client.put(target, headers=admin, json=stale)).json() == data
        assert (await client.put(target, headers=admin, json=stale)).status_code == 409
        assert (await client.get(target, headers=admin)).json() == data
        assert (await client.put(target, headers=admin, json={"grants": data["grants"] * 2})).status_code == 422
        assert (await client.put(target, headers=admin, json={"grants": [{"company_unit_id": str(uuid4())}]})).status_code == 422
        assert (await client.get(target, headers=admin)).json() == data


@pytest.mark.asyncio
async def test_company_grant_batches_validate_before_replacing_existing_grants(hr_data):
    users, _, sessions = hr_data
    owner = str(users["branch"].id)
    companies = [str(uuid4()) for _ in range(1001)]
    async with sessions.begin() as session:
        legal = await session.scalar(select(OrganizationUnitRow.id).where(OrganizationUnitRow.kind == "company"))
        await session.execute(insert(OrganizationUnitRow), [{"id": key, "kind": "department", "company_id": legal, "code": str(i), "name": f"公司{i}", "active": True} for i, key in enumerate(companies)])
        await session.execute(insert(department_details), [{"unit_id": key} for key in companies])
    selection = AccountGrants(grants=[CompanyGrant(company_unit_id=key) for key in companies])
    await save_account_grants(owner, selection)
    selection.grants.append(CompanyGrant(company_unit_id="ffffffff-ffff-ffff-ffff-ffffffffffff"))
    with pytest.raises(ValueError, match="部门不存在"):
        await save_account_grants(owner, selection)
    async with sessions() as session:
        remaining = await session.scalars(select(organization_user_grants.c.department_unit_id).where(organization_user_grants.c.user_id == owner))
        assert set(remaining) == set(companies)


@pytest.mark.asyncio
async def test_hr_paging_counts_short_pages_and_empty_offsets(hr_data):
    users, _, _ = hr_data
    for offset, count in [(0, 2), (2, 1), (6, 0)]:
        page = await query_hr_database(str(users["admin"].id), [SYSTEM], HRDatabaseQuery(action="companies", limit=2, offset=offset))
        assert (page["total"], len(page["rows"])) == (3, count)


@pytest.mark.parametrize("options", [{"search": "张三"}, {"company_code": " "}, {"department_code": ""}, {"start_date": "2026-01-01"}])
def test_statistics_reject_conditions_that_would_be_ignored(options):
    with pytest.raises(ValueError):
        HRDatabaseQuery(action="headcount", **options)


@pytest.mark.asyncio
async def test_external_connection_prepares_tls_off_loop_and_uses_one_read_snapshot(monkeypatch):
    """证书加载不能阻塞事件循环，查询失败也要释放连接池。"""
    event_thread = threading.get_ident()
    ctx = object()
    connection = AsyncMock()
    engine = MagicMock()
    engine.begin.return_value.__aenter__.return_value = connection
    engine.dispose = AsyncMock()
    create_engine = MagicMock(return_value=engine)

    def load_tls():
        assert threading.get_ident() != event_thread
        return ctx

    monkeypatch.setattr(database.ssl, "create_default_context", load_tls)
    monkeypatch.setattr(database, "create_async_engine", create_engine)
    profile = database.DatabaseConnection(name="人力库", host="db.example.test", username="reader", database="hr", password="test-only", tls=True)
    with pytest.raises(TimeoutError):
        async with database.external_read_connection(profile) as opened:
            assert opened is connection
            assert create_engine.call_args.kwargs["connect_args"]["ssl"] is ctx
            assert str(connection.execute.await_args.args[0]) == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            raise TimeoutError
    engine.dispose.assert_awaited_once()


@pytest.mark.asyncio
async def test_external_credentials_are_encrypted_and_query_requires_binding(hr_data, monkeypatch):
    users, _, sessions = hr_data
    monkeypatch.setenv("SC_DATA_TARGETS", '{"hr":["db.example.test:5432"]}')
    checked_views = []

    class Connection:
        async def execute(self, statement):
            checked_views.append(str(statement))

    @asynccontextmanager
    async def validated_connection(profile):
        assert profile.host == "db.example.test"
        yield Connection()

    cipher = CredentialsCipher.from_keys([Fernet.generate_key()])
    monkeypatch.setattr(database, "get_credentials_cipher", lambda: cipher)
    monkeypatch.setattr(database, "external_read_connection", validated_connection)
    password = "测试连接密码"
    source = await database.register_database_source(database.DatabaseConnection(name="外部人力库", host="db.example.test", username="reader", database="hr", password=password))
    assert "hr_organization_units" in checked_views[0] and "hr_personnel_records" in checked_views[1]
    async with sessions() as session:
        encrypted = await session.scalar(select(hr_database_sources.c.encrypted_password))
    assert encrypted != password and cipher.decrypt_text(encrypted) == password
    public = (await database.list_database_sources())[1]
    assert password not in public.model_dump_json()
    assert (await database.load_external_source(source.id))[1].password.get_secret_value() == password
    result = await query_hr_database(str(users["branch"].id), [SYSTEM], HRDatabaseQuery(action="companies", source=source.id))
    assert result.get("error")


@pytest.mark.asyncio
async def test_hr_profile_is_scoped_deduplicated_and_aggregate_only(hr_data):
    users, company_ids, _ = hr_data

    async def read(key, **opts):
        return await query_hr_database(str(users[key].id), [SYSTEM], HRDatabaseQuery(action="profile", as_of="2026-12-11", **opts))

    assert "error" in await read("ungranted")
    assert "error" in await read("branch", company_code="61004")
    data = await read("branch")
    assert data["summary"] == {"headcount": 1}
    assert "rows" not in data
    profile = data["profile"]
    assert profile["companies"] == profile["departments"] == profile["names"] == 1
    assert profile["groups"]["sex"] == [["女", 1]]
    assert profile["groups"]["un2name"] == [["未填报", 1]]
    assert profile["groups"]["age"] == [["35–44 岁", 1]]
    assert "甲" not in str(profile) and company_ids["61003"] not in str(profile)
    assert "1990-01-01" not in str(profile)
    assert (await read("admin"))["summary"] == {"headcount": 2}
    assert (await read("branch", filters=[{"field": "sex", "value": "男"}]))["summary"] == {"headcount": 0}


@pytest.mark.asyncio
async def test_business_scope_salary_and_employee_binding(hr_data):
    from app.gateway.organization.accounts import EmployeeAssignment, bind_employee
    from deerflow.persistence.organization.business import user_business_roles
    from deerflow.persistence.organization.payroll import payroll_records, simulate_salary

    users, companies, sessions = hr_data
    branch = str(users["branch"].id)
    other = str(users["ungranted"].id)

    async def report(**args):
        return await query_hr_database(branch, [SYSTEM], HRDatabaseQuery(action="payroll", **args))

    assert "error" in await report()
    async with sessions.begin() as session:
        await session.execute(user_business_roles.insert().values(user_id=branch, role_id="payroll"))
        for rid in (1, 2, 3):
            await session.execute(payroll_records.insert(), [dict(zip(payroll_records.c.keys(), x, strict=True)) for x in simulate_salary(rid, "主管")])
        # 第二个账号可以绑定同一员工，但不能继承首个账号的薪酬角色。
        await bind_employee(session, other, EmployeeAssignment(company_id=companies["61003"], record_id=1, role_ids=["hr"], app_ids=["hr"]))
        with pytest.raises(ValueError):
            await bind_employee(session, other, EmployeeAssignment(company_id=companies["61003"], record_id=3, role_ids=["hr"]))
    assert "error" in await query_hr_database(other, [SYSTEM], HRDatabaseQuery(action="payroll"))
    assert (await report())["totals"]["records"] == 13
    assert "error" in await report(company_code="62001")
    await save_account_grants(branch, AccountGrants(grants=[CompanyGrant(company_unit_id=companies["61003"], include_descendants=True)]))
    assert (await report())["totals"]["records"] == 26
    async with sessions.begin() as session:
        await session.execute(user_business_roles.delete().where(user_business_roles.c.role_id == "payroll"))
    assert "error" in await report()


@pytest.mark.asyncio
async def test_existing_accounts_pending_employee(hr_data):
    from app.gateway.data_sources.payroll import business_access
    from app.gateway.organization.accounts import directory
    from deerflow.persistence.organization.business import employee_accounts, user_business_roles

    users, _, sessions = hr_data
    admin, branch = (str(users[k].id) for k in ("admin", "branch"))
    async with sessions.begin() as session:
        await session.execute(employee_accounts.delete())
        for uid in (admin, branch):
            await session.execute(user_business_roles.insert().values(user_id=uid, role_id="payroll"))
        assert await business_access(session, admin, payroll=True)
        assert await business_access(session, branch)
        assert not await business_access(session, branch, payroll=True)
        info = await directory(session)
        assert info["accounts"][branch]["record_id"] is None
        assert info["accounts"][branch]["role_ids"]


@pytest.mark.asyncio
async def test_personal_followups_use_current_binding_and_never_search_by_name(hr_data):
    users, _, sf = hr_data
    uid = str(users["branch"].id)
    async with sf.begin() as db:
        await db.execute(
            personnel_records.update()
            .where(personnel_records.c.psncode == "A")
            .values(
                postname="数据产品经理",
                jobname="部门主管",
                degree="硕士",
                school="甲大学",
                major="信息管理",
                joinworkdate=date(2020, 3, 1),
                jobadress="北京",
                statename="在岗职工",
                political="不应出现在概览",
            )
        )

    async def read(q):
        return await query_hr_database(uid, [SYSTEM], q)

    for fields in (["education", "age"], ["age", "education"], ["service_years", "jobname"]):
        answer = await read(HRDatabaseQuery(action="my_profile", profile_fields=fields))
        assert list(answer["fields"]) == fields
        if "education" in fields:
            assert answer["fields"]["education"] == "研究生"
        assert "出生日期" not in str(answer) and "1990-01-01" not in str(answer) and "甲大学" not in str(answer)
    for invalid in ([], ["age", "age"], ["birthdate"], ["psncode"], ["pay"]):
        with pytest.raises(ValueError):
            HRDatabaseQuery(action="my_profile", profile_fields=invalid)
    async with sf.begin() as db:
        await db.execute(delete(organization_user_grants).where(organization_user_grants.c.user_id == uid))
    denied = await read(HRDatabaseQuery(action="my_profile", profile_fields=["education"]))
    assert "error" in denied and "fields" not in denied


@pytest.mark.asyncio
async def test_personal_tool_rejects_target_override_and_stale_binding(hr_data):
    from deerflow.persistence.organization.business import user_business_roles

    users, _, sf = hr_data
    uid = str(users["branch"].id)
    q = HRDatabaseQuery(action="my_profile", profile_fields=["education"])
    for override in ({"company_code": "61004"}, {"search": "甲"}, {"user_id": "other"}, {"filters": [{"field": "psncode", "op": "eq", "value": "B"}]}, {"as_of": date(2025, 1, 1)}):
        with pytest.raises(ValueError):
            HRDatabaseQuery(action="my_profile", profile_fields=["education"], **override)
    assert "error" in await query_hr_database(uid, [], q)
    assert "error" in await query_hr_database(str(users["ungranted"].id), [SYSTEM], q)
    assert "error" not in await query_hr_database(uid, [SYSTEM], q)
    async with sf.begin() as db:
        await db.execute(delete(user_business_roles).where(user_business_roles.c.user_id == uid))
    assert "error" in await query_hr_database(uid, [SYSTEM], q)
    async with sf.begin() as db:
        await db.execute(insert(user_business_roles).values(user_id=uid, role_id="hr"))
        a = dict((await db.execute(select(personnel_records).where(personnel_records.c.psncode == "A"))).mappings().one())
        a.pop("record_id")
        await db.execute(insert(personnel_records).values(**{**a, "begindate": date(2026, 2, 1), "effstatus": "无效"}))
    assert "error" in await query_hr_database(uid, [SYSTEM], q)


@pytest.mark.asyncio
async def test_personal_query_matches_exact_employee_and_authorized_month(hr_data):
    """同名员工不能串档，薪资按本人任职记录和月份定位，撤销角色后下一次查询立即拒绝。"""
    from deerflow.persistence.organization.business import user_business_roles
    from deerflow.persistence.organization.payroll import payroll_records, simulate_salary

    users, _, sf = hr_data
    uid = str(users["branch"].id)
    async with sf.begin() as db:
        left = dict((await db.execute(select(personnel_records).where(personnel_records.c.psncode == "A"))).mappings().one())
        other = {**left, "record_id": 101, "psncode": "OTHER", "education": "其他员工的学历"}
        await db.execute(insert(personnel_records).values(**other))
        await db.execute(insert(user_business_roles).values(user_id=uid, role_id="payroll"))
        payments = []
        for key in (left["record_id"], 101):
            for entry in simulate_salary(key, "主管"):
                payments.append(dict(zip(payroll_records.c.keys(), entry, strict=True)))
        await db.execute(insert(payroll_records), payments)

    async def read(q):
        return await query_hr_database(uid, [SYSTEM], q)

    record = await read(HRDatabaseQuery(action="my_profile", profile_fields=["education"]))
    assert record["fields"] == {"education": "研究生"}
    assert "其他员工的学历" not in str(record)
    q = HRDatabaseQuery(action="my_profile", month=202612)
    own = (await read(q))["items"]
    assert {item["pay_kind"]: item["net"] for item in own} == {"regular": payments[11]["net"], "bonus": payments[12]["net"]}
    assert [item["pay_kind"] for item in (await read(HRDatabaseQuery(action="my_profile", month=202611)))["items"]] == ["regular"]
    assert "section" not in hr_tool.args and "month" not in hr_tool.args
    async with sf.begin() as db:
        await db.execute(delete(user_business_roles).where(user_business_roles.c.role_id == "payroll", user_business_roles.c.user_id == uid))
    assert "薪资" in (await read(q))["error"]


@pytest.mark.asyncio
async def test_reject_legal_company_grant_and_stale_department_edit(hr_data):
    """旧法人 ID 不能重新激活公司权限，过期草稿不能覆盖新授权。"""
    from fastapi import HTTPException

    from app.gateway.data_sources.grants import load_account_grants

    users, nodes, sessions = hr_data
    uid = str(users["branch"].id)
    async with sessions() as session:
        legal = await session.scalar(select(OrganizationUnitRow.company_id).where(OrganizationUnitRow.id == nodes["61003"]))
    old = await load_account_grants(uid)
    with pytest.raises(ValueError, match="部门不存在"):
        await save_account_grants(uid, AccountGrants(grants=[CompanyGrant(company_unit_id=legal)]))
    await save_account_grants(uid, AccountGrants(grants=[], revision=old.revision))
    with pytest.raises(HTTPException) as error:
        await save_account_grants(uid, old)
    assert error.value.status_code == 409 and not (await load_account_grants(uid)).grants
