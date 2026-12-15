"""企业身份、公司管理边界、运行策略和用量快照的回归验证。"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def test_identity_intent_and_no_overreach():
    from deerflow.agents.middlewares.account_identity import identity_intent, identity_reply

    for value in ["请问你是谁？", "你的身份是谁", "你叫什么名字？", "你能告诉我你是谁吗？"]:
        assert identity_intent(value) == "assistant"
    for value in ["我叫什么名字", "我是谁？", "我属于哪个公司", "我的姓名是什么", "我的身份是谁"]:
        assert identity_intent(value) == "self"
    for value in ["你是谁的上级", "帮我查同事张三是谁", "我公司的人数", "我的工资是多少", "你是谁？另外统计人数", "请翻译“我是谁”", "谁是我的下属"]:
        assert identity_intent(value) is None
    self_reply = identity_reply("self", ("张三", "北京公司", "综合部"))
    assert "张三" in self_reply and "北京公司" in self_reply and "智能助手" not in self_reply
    assert "国药云智" in identity_reply("assistant", ("张三", "北京公司", "综合部"))
    assert "绑定" in identity_reply("self", None)


def test_history_longer_than_six():
    from langchain_core.messages import AIMessage, HumanMessage

    from deerflow.tools.hr_database import HRDatabaseHistoryMiddleware

    messages = [HumanMessage("查询华南公司人数"), AIMessage("第一个答复")]
    for n in range(14):
        messages.extend([HumanMessage(f"那第{n}家呢"), AIMessage("汇总")])
    assert len(HRDatabaseHistoryMiddleware()._recent_turns(messages, len(messages))) == 15
    assert len(HRDatabaseHistoryMiddleware(history_turns=3)._recent_turns(messages, len(messages))) == 3


@pytest.mark.asyncio
async def test_admin_schema_and_snapshot(tmp_path):
    from deerflow.persistence import bootstrap
    from deerflow.persistence.organization.administration import insert_snapshot, login_origin, record_usage, system_policy, usage
    from deerflow.persistence.user.model import UserRow

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "scope.db"))
    try:
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        sf = async_sessionmaker(engine, expire_on_commit=False)
        async with sf.begin() as session:
            await session.execute(sa.insert(UserRow).values(id="a", email="a@example.com", system_role="user"))
            now = datetime.now(UTC)
            token = login_origin.set(("a", "192.0.2.25", now))
            try:
                await insert_snapshot(session, "r1", "a", now, {"model_name": "demo", "status": "running"})
                await insert_snapshot(session, "r2", "b", now, {"model_name": "demo", "status": "running"})
            finally:
                login_origin.reset(token)
            for count in (1, 5, 5):
                await record_usage(session, "r1", {"total_input_tokens": count, "total_output_tokens": 3, "total_tokens": count + 3, "status": "success", "first_human_message": "不可保存"})
            rows = (await session.execute(sa.select(usage).order_by(usage.c.run_id))).mappings().all()
            assert len(rows) == 2 and rows[0]["login_ip"] == "192.0.2.25" and rows[1]["login_ip"] is None
            assert rows[0]["total_tokens"] == 8 and "first_human_message" not in rows[0]
            assert rows[0]["account"] == "a@example.com"
            assert not await session.scalar(sa.select(sa.func.count()).select_from(system_policy))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_regional_boundary_and_usage(tmp_path, monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import HTTPException
    from langchain_core.messages import HumanMessage
    from starlette.requests import Request

    from app.gateway.organization.management import check_account, managed_users
    from app.gateway.routers import management
    from deerflow.agents.middlewares.account_identity import AccountIdentityMiddleware
    from deerflow.persistence import bootstrap
    from deerflow.persistence import engine as engine_module
    from deerflow.persistence.agents.model import AgentRow
    from deerflow.persistence.organization.access import organization_user_grants as grants
    from deerflow.persistence.organization.administration import login_origin, usage
    from deerflow.persistence.organization.business import employee_accounts as binding
    from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
    from deerflow.persistence.organization.personnel import personnel_records as persons
    from deerflow.persistence.run.sql import RunRepository
    from deerflow.persistence.user.model import UserRow

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "regional.db"))
    await bootstrap.bootstrap_schema(engine, backend="sqlite")
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        request = Request({"type": "http", "headers": []})
        request.state.user = SimpleNamespace(id="manager", system_role="regional_admin", disabled=False)
        repo = SimpleNamespace(session_factory=sf)
        monkeypatch.setattr(management, "_require_agents_api_enabled", lambda: None)
        monkeypatch.setattr(engine_module, "get_session_factory", lambda: sf)
        async with sf.begin() as session:
            for cid, parent in [("root", None), ("child", "root"), ("other", None)]:
                session.add(Unit(id=cid, name="公司" + cid, kind="company", code=cid, active=True, parent_id=parent))
            for n, (uid, role, cid) in enumerate([("manager", "regional_admin", "root"), ("one", "user", "root"), ("two", "user", "child"), ("outside", "user", "other"), ("admin", "admin", "root")], 1):
                session.add(UserRow(id=uid, email=uid + "@example.com", system_role=role))
                await session.execute(persons.insert().values(record_id=n, psncode=uid, psnname="员工" + uid, company_unit_id=cid, department_unit_id="dept", begindate=date(2020, 1, 1), effstatus="有效", ismainjob="主职"))
                await session.execute(binding.insert().values(user_id=uid, psncode=uid, record_id=n))
                session.add(AgentRow(id=uuid4().hex, user_id=uid, name="shared-name", config={"display_name": uid}, soul=uid + "的指令"))
            await session.execute(grants.insert().values(user_id="manager", company_unit_id="root", include_descendants=False))
        async with sf.begin() as session:
            assert set(await session.scalars(managed_users("manager"))) == {"one"}
            with pytest.raises(HTTPException):
                await check_account(session, "manager", "outside")
            await session.execute(grants.update().values(include_descendants=True))
            assert set(await session.scalars(managed_users("manager"))) == {"one", "two"}
        agents = await management.list_managed_agents(request, repo)
        assert {row["display_name"] for row in agents} == {"one", "two"}

        async def never(_):
            pytest.fail("身份问答不应调用模型")

        result = await AccountIdentityMiddleware("two").awrap_model_call(SimpleNamespace(messages=[HumanMessage("你的身份是谁？")]), never)
        assert "员工two" in result.result[0].content and "公司child" in result.result[0].content
        runs = RunRepository(sf)
        for uid in ["one", "two", "outside"]:
            tag = login_origin.set((uid, "192.0.2.18", datetime.now(UTC)))
            try:
                await runs.create_thread_operation_atomic("run-" + uid, thread_id=uid, user_id=uid, owner_worker_id="worker", lease_expires_at=None)
                await runs.update_run_completion("run-" + uid, status="success", total_input_tokens=4, total_output_tokens=2, total_tokens=6)
            finally:
                login_origin.reset(tag)
        data = await management.token_usage(request, q="", start=None, end=None, offset=0, limit=50, repo=repo)
        assert data["summary"]["total_tokens"] == 12 and data["summary"]["records"] == 2
        assert {entry["company_id"] for entry in data["items"]} == {"root", "child"}
        assert all(entry["login_ip"] == "192.0.2.18" for entry in data["items"])
        async with sf.begin() as session:
            await session.execute(grants.update().values(include_descendants=False))
            assert await session.scalar(sa.select(sa.func.count()).select_from(usage)) == 3
        data = await management.token_usage(request, q="", start=None, end=None, offset=0, limit=50, repo=repo)
        assert data["summary"]["total_tokens"] == 6
        assert len(await management.list_managed_agents(request, repo)) == 1
    finally:
        await engine.dispose()
