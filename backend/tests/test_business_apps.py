"""验证动态部门授权、应用隔离、数据字典学习和只读调度。"""

import json
from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_hr_database_sources as hr_fixtures
from sqlalchemy.orm import sessionmaker

from app.gateway.applications import catalog, service
from app.gateway.applications.contracts import Application, Source
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import TABLES
from sinopharm.persistence.base import Base
from sinopharm.persistence.organization.access import organization_user_grants

hr_data = hr_fixtures.hr_data


async def grant_resources(sf, aid, sid, users, tables=("",), *, role_name="测试业务角色"):
    from app.gateway.organization.role_policy import BusinessRole, Resource, resources, save_role
    from sinopharm.persistence.organization.business import user_business_roles

    async with sf.begin() as db:
        role = str(uuid4())
        columns = {x["table_key"]: x.get("columns", {}) for x in await resources(db, aid) if x["source_id"] == sid}
        grants = [Resource(source_id=sid, table_key=name, permissions={field: ["aggregate", "group"] for field, meta in columns[name].items() if not meta["sensitive"]}) for name in tables]
        await save_role(db, role, BusinessRole(name=role_name, app_id=aid, resources=grants), create=True)
        await db.execute(user_business_roles.insert(), [dict(user_id=user, role_id=role) for user in users])


async def setup(data):
    users, companies, sf = data
    async with sf.begin() as session:
        connection = await session.connection()
        await connection.run_sync(lambda db: Base.metadata.create_all(db, tables=[AgentRow.__table__, agent_account_grants, *TABLES]))
    return {key: str(value.id) for key, value in users.items()}, companies, sf


@pytest.mark.asyncio
async def test_dynamic_company_and_direct_access(hr_data, tmp_path):
    users, companies, sf = await setup(hr_data)
    db = sa.create_engine(f"sqlite:///{tmp_path / 'hr.db'}")
    factory = sessionmaker(db)
    store = AgentGrantStore(factory)
    owner, recipient = users["ungranted"], users["branch"]
    aid = uuid4().hex
    with factory.begin() as s:
        s.add(AgentRow(id=aid, name="test", user_id=owner, config={}))
    store.replace_recipients(owner, "test", [], [companies["61004"]])
    assert not store.list_assigned(recipient)
    assert len(store.list_assigned(users["admin"])) == 1
    store.replace_recipients(owner, "test", [recipient], [companies["61003"]])
    assert len(store.list_assigned(recipient)) == 1
    with factory.begin() as s:
        s.execute(sa.delete(organization_user_grants).where(organization_user_grants.c.user_id == recipient))
    assert store.definition(aid, recipient)
    store.replace_recipients(owner, "test", [], [companies["61003"]])
    assert store.definition(aid, recipient) is None
    db.dispose()


@pytest.mark.asyncio
async def test_discovery_and_publication(hr_data):
    users, companies, sf = await setup(hr_data)
    app = await service.save_app(Application(name="人力系统", user_ids=[users["branch"]]))
    source = await service.save_source(app["id"], Source(name="职工库", kind="database", connection="system-hr"))
    draft = await service.learn(app["id"], source["id"])
    assert "personnel_records" in draft["tables"] and "users" not in draft["tables"]
    assert draft["tables"]["personnel_records"]["fields"]["psnname"]["enabled"] is False
    assert draft["relations"]
    assert not (await service.access(users["admin"], ["app:" + app["id"]]))
    assert await service.access(users["branch"], ["app:" + app["id"]])


@pytest.mark.asyncio
async def test_incremental_knowledge_and_automatic_query(hr_data):
    from app.gateway.applications import runtime
    from app.gateway.applications.contracts import Knowledge

    users, companies, sf = await setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="人力系统", user_ids=[uid, users["admin"]])))["id"]
    sid = (await service.save_source(aid, Source(kind="database", name="人员数据", connection="system-hr")))["id"]
    await service.learn(aid, sid)
    async with sf.begin() as db:
        await db.execute(sa.text("ALTER TABLE personnel_records ADD COLUMN test_budget INTEGER"))
        await db.execute(sa.text("UPDATE personnel_records SET test_budget=case psncode when 'A' then 150 else 300 end"))
    draft = await service.learn(aid, sid)
    t = draft["tables"]["personnel_records"]
    assert not t["fields"]["test_budget"]["enabled"]
    t.update(enabled=True)
    t["fields"]["test_budget"].update(label="年度预算", aliases="测试费用", enabled=True)
    body = Knowledge(**{k: draft[k] for k in ["tables", "relations", "revision"]}, metrics=[dict(name="年度预算合计", aliases="测试费用合计", table="personnel_records", field="test_budget", operation="合计")])
    await service.publish(aid, sid, body)
    assert "deny" in await runtime.dispatch(uid, aid, "测试费用合计", "data")
    await grant_resources(sf, aid, sid, [uid], ["personnel_records"])
    answer = await runtime.dispatch(uid, aid, "测试费用合计", "data")
    assert "150" in answer["answer"] and "300" not in answer["answer"]
    assert "deny" in await runtime.dispatch(users["ungranted"], aid, "测试费用合计", "data")
    rebuilt = await service.learn(aid, sid)
    assert rebuilt["tables"]["personnel_records"]["fields"]["test_budget"]["label"] == "年度预算"
    async with sf.begin() as db:
        await db.execute(sa.delete(organization_user_grants).where(organization_user_grants.c.user_id == uid))
    assert "deny" in await runtime.dispatch(uid, aid, "年度预算合计", "data")


@pytest.mark.asyncio
async def test_membership_precedes_direct_and_company_grants(hr_data, tmp_path):
    users, companies, sf = await setup(hr_data)
    db = sa.create_engine(f"sqlite:///{tmp_path / 'hr.db'}")
    factory = sessionmaker(db)
    store = AgentGrantStore(factory)
    owner, recipient = users["admin"], users["branch"]
    aid = uuid4().hex
    with factory.begin() as s:
        s.add(AgentRow(id=aid, name="test", user_id=owner, config={}))
    store.replace_recipients(owner, "test", [recipient], [companies["61003"]])
    body = Application(name="运营系统", agents={aid: False}, user_ids=[owner])
    app = (await service.save_app(body))["id"]
    assert store.definition(aid, recipient) is None
    body.company_ids = [companies["61003"]]
    body.revision = 1
    await service.save_app(body, app)
    assert store.definition(aid, recipient)[0]._application_id == app
    store.replace_recipients(owner, "test", [], [])
    assert not store.list_assigned(recipient)
    store.replace_recipients(owner, "test", [], [], True)
    assert len(store.list_assigned(recipient)) == 1
    assert not store.list_assigned(users["ungranted"])
    db.dispose()


def test_scope_paths_cannot_cycle_or_branch():
    tables = {k: {"enabled": True, "company_key": ""} for k in "abc"}
    links = [dict(left="a", right="b", enabled=True), dict(left="b", right="c", enabled=True)]
    with pytest.raises(ValueError):
        catalog.scope_path(tables, links + [dict(left="c", right="a", enabled=True)], "a")
    tables["c"]["company_key"] = "company_code"
    assert catalog.scope_path(tables, links, "a")[0] == "c"
    with pytest.raises(ValueError):
        catalog.scope_path(tables, links + [dict(left="a", right="c", enabled=True)], "a")


def test_online_source_requires_published_mapping_and_department_scope():
    from app.gateway.applications import api_catalog, api_metrics

    row = {"kind": "api", "config": {"company_field": "code", "company_map": {"区域一": "A"}}}
    rows = [{"code": "A", "amt": 12}, {"code": "B", "amt": 50}]
    assert api_metrics.restrict(row, {"x": "区域一"}, rows) == [("区域一", rows[0])]
    with pytest.raises(ValueError, match="未映射"):
        api_catalog.translate(row, {"x": "区域二"})
    row["_partial_companies"] = {"x"}
    with pytest.raises(ValueError, match="部门授权"):
        api_catalog.translate(row, {"x": "区域一"})


@pytest.mark.asyncio
async def test_denied_data_never_uses_general_fallback():
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage, HumanMessage

    from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware, query_hr_database

    async def read(q):
        raise AssertionError("无需取数")

    async def gate(*args):
        return {"deny": "无应用权限"}

    read.application_route = gate
    req = ModelRequest(model=object(), tools=[query_hr_database], messages=[HumanMessage("旧请求"), AIMessage("旧资料"), HumanMessage("查询公司薪资")])

    async def respond(current):
        pytest.fail("拒绝查询后不能调用普通模型补写答案")

    req.messages[-1].additional_kwargs["skill_references"] = ["approved"]
    result = await HRDatabaseHistoryMiddleware(reader=read, skill_documents={"approved": "授权资料"}).awrap_model_call(req, respond)
    assert result.result[0].text == "无应用权限" and result.result[0].additional_kwargs["delivery_blocked"]


@pytest.mark.asyncio
async def test_200_fields_two_hop_scope_and_drift(hr_data, monkeypatch):
    """外部库只在连接层用临时库替身。发现、发布、关联、过滤、路由全部用真实实现。"""
    from contextlib import asynccontextmanager

    from app.gateway.applications import runtime
    from app.gateway.applications.contracts import Knowledge
    from sinopharm.persistence.applications import app_sources

    users, companies, sf = await setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="财务系统", keywords=["财务"], user_ids=[uid, users["admin"]])))["id"]
    schema = sa.MetaData()
    org = sa.Table("finance_units", schema, sa.Column("unit_no", sa.Integer, primary_key=True), sa.Column("company_code", sa.String))
    ledger = sa.Table("ledgers", schema, sa.Column("ledger_no", sa.Integer, primary_key=True), sa.Column("unit_ref", sa.ForeignKey("finance_units.unit_no")))
    bills = sa.Table("receivables", schema, sa.Column("ledger_ref", sa.ForeignKey("ledgers.ledger_no")), sa.Column("region", sa.String), *(sa.Column(f"metric_{i}", sa.Integer) for i in range(205)))
    sid = "corp-finance"
    async with sf.begin() as db:
        conn = await db.connection()
        await conn.run_sync(schema.create_all)
        await db.execute(org.insert(), [dict(unit_no=1, company_code="61003"), dict(unit_no=2, company_code="61004")])
        await db.execute(ledger.insert(), [dict(ledger_no=1, unit_ref=1), dict(ledger_no=2, unit_ref=2)])
        await db.execute(bills.insert(), [dict(ledger_ref=1, metric_204=70, region="北区"), dict(ledger_ref=2, metric_204=50, region="东区")])
        await db.execute(app_sources.insert().values(name="应收库", app_id=aid, id=sid, kind="database", config={"connection": "postgresql", "tables": list(schema.tables), "keywords": ["应收"]}))

    @asynccontextmanager
    async def local(row):
        async with sf.begin() as db:
            yield await db.connection(), None

    monkeypatch.setattr(catalog, "connection", local)
    draft = await service.learn(aid, sid)
    assert len(draft["tables"]["receivables"]["fields"]) == 207
    assert next(x for x in await service.listing() if x["id"] != "hr")["sources"][0]["published"] is False
    assert "70" not in str(await runtime.dispatch(uid, aid, "应收金额合计", "data"))
    for t in draft["tables"].values():
        t.update(enabled=True)
    for r in draft["relations"]:
        r["enabled"] = True
    metrics = draft["tables"]["receivables"]["fields"]
    metrics["metric_204"].update(enabled=True, label="应收金额", aliases="赊销余额")
    metrics["region"].update(enabled=True, label="销售大区")
    settings = Knowledge(
        **{k: draft[k] for k in ("tables", "revision", "relations")},
        metrics=[dict(name="应收金额合计", aliases="赊销余额合计", table="receivables", field="metric_204", operation="合计", aggregation={"organization": "可加", "organization_basis": "每张应收账单经账套唯一归属一个法人"})],
    )
    await service.publish(aid, sid, settings)
    await grant_resources(sf, aid, sid, [uid, users["admin"]], list(schema.tables))
    result = await runtime.dispatch(uid, aid, "按销售大区统计赊销余额合计", "data")
    assert "70" in result["answer"] and "北区" in result["answer"] and "东区" not in result["answer"]
    assert "120" in (await runtime.dispatch(users["admin"], aid, "应收金额合计", "data"))["answer"]
    assert "deny" in await runtime.dispatch(uid, aid, "61004 的应收金额合计", "data")
    assert "尚未配置时间字段" in (await runtime.dispatch(uid, aid, "去年应收金额合计", "data"))["answer"]
    async with sf.begin() as db:
        await db.execute(sa.text("ALTER TABLE receivables RENAME COLUMN metric_204 TO old_metric"))
    new = await service.learn(aid, sid)
    assert not new["tables"]["receivables"]["fields"]["old_metric"]["enabled"]
    assert not next(x for x in await service.listing() if x["id"] != "hr")["sources"][0]["published"]


@pytest.mark.asyncio
async def test_admin_assignment_and_role_change(hr_data):
    from fastapi import HTTPException

    from app.gateway.applications import runtime
    from app.gateway.applications.contracts import Recipients
    from sinopharm.persistence.organization.business import user_business_roles

    users, companies, sf = await setup(hr_data)
    uid = users["branch"]
    agent = uuid4().hex
    async with sf.begin() as db:
        db.add(AgentRow(id=agent, user_id=users["admin"], name="dept", config={}))
    body = Application(name="人力资源", user_ids=[uid], agents={agent: False}, selections={agent: Recipients(user_ids=[uid], company_ids=[companies["61003"]])})
    key = (await service.save_app(body))["id"]
    record = next(x for x in await service.listing() if x["id"] != "hr")
    assert record["selections"][agent] == {"user_ids": [uid], "company_ids": [companies["61003"]]}
    with pytest.raises(HTTPException):
        await service.save_app(body, key)
    await service.save_source(key, Source(kind="api", name="培训", url="https://example.org/courses", company_field="co", keywords=["课时"]))
    assert "deny" in await runtime.dispatch(uid, key, "课时合计", "data")
    async with sf.begin() as db:
        await db.execute(sa.delete(user_business_roles).where(user_business_roles.c.user_id == uid))
    assert "deny" in await runtime.dispatch(uid, key, "培训总课时", "data")
    assert "secret" not in next(x for x in await service.listing() if x["id"] != "hr")["sources"][0]


@pytest.mark.asyncio
async def test_application_api_is_admin_only_and_hides_secrets(hr_data, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI, Request
    from httpx import ASGITransport, AsyncClient

    from app.gateway.applications import execute, runtime
    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import applications
    from sinopharm.config.credentials_key import CredentialsCipher

    await setup(hr_data)
    users, companies, sf = hr_data
    app = FastAPI()
    app.include_router(applications.router)

    @app.middleware("http")
    async def logged_in(request: Request, call_next):
        request.state.user = users[request.headers["x-test-role"]]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    cipher = CredentialsCipher.from_keys([Fernet.generate_key()])
    monkeypatch.setattr(service, "get_credentials_cipher", lambda: cipher)
    monkeypatch.setattr(catalog, "get_credentials_cipher", lambda: cipher)

    async def reply(row):
        assert await catalog.credential(row) == "demo-token"
        return '{"rows":[{"amount":8,"code":"61003"},{"amount":120,"code":"61004"}]}'

    monkeypatch.setattr(execute, "_fetch", reply)
    root = "/api/v1/admin/applications"
    admin = {"x-test-role": "admin"}
    member = {"x-test-role": "branch"}
    uid = str(users["branch"].id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(root, headers=member)).status_code == 403
        assert (await client.post(root, headers=member, json={"name": "财务应用"})).status_code == 403
        created = await client.post(root, headers=admin, json={"name": "财务应用", "company_ids": [companies["61003"]]})
        aid = created.json()["id"]
        target = root + "/" + aid + "/sources"
        monkeypatch.setenv("SC_DATA_TARGETS", json.dumps({aid: ["finance.example.com:443"]}))
        body = {"name": "余额", "kind": "api", "url": "https://finance.example.com/report", "keywords": ["欠款"], "path": "rows", "company_field": "code", "value_field": "amount", "secret": "demo-token"}
        result = await client.post(target, headers=admin, json=body)
        assert result.status_code == 200
        listing = await client.get(root, headers=admin)
        assert "demo-token" not in listing.text and next(item for item in listing.json() if item["id"] == aid)["sources"][0]["has_secret"]
        assert "no-store" in listing.headers["cache-control"]
        assert (await client.post(target, headers=admin, json={**body, "url": "http://localhost/rows"})).status_code == 422
        from app.gateway.applications.contracts import Knowledge
        from app.gateway.applications.metric_read import read
        from sinopharm.tools.hr_database import MetricRequest

        sid = result.json()["id"]
        assert "deny" in await runtime.dispatch(uid, aid, "欠款合计", "data")
        draft = await service.learn(aid, sid)
        draft["tables"]["rows"].update(enabled=True, label="应收记录")
        draft["tables"]["rows"]["fields"]["amount"].update(enabled=True, label="余额")
        await service.publish(
            aid,
            sid,
            Knowledge(
                **{k: draft[k] for k in ("tables", "relations", "revision")},
                metrics=[
                    dict(name="欠款合计", table="rows", field="amount", operation="合计"),
                ],
            ),
        )
        await grant_resources(sf, aid, sid, [uid], ["rows"])
        answer = await read(uid, aid, MetricRequest(metrics=["欠款合计"]))
        assert [v["value"] for v in answer["values"]] == ["8"]
        async with sf() as db:
            revision = (await service.source_row(db, aid, sid))["revision"]
        assert (await client.post(target + "/" + result.json()["id"] + "/remove", headers=member, json={"revision": revision})).status_code == 403
        assert (await client.post(target + "/" + result.json()["id"] + "/remove", headers=admin, json={"revision": revision})).status_code == 200


@pytest.mark.asyncio
async def test_automatic_refresh_creates_draft_without_publishing(hr_data):
    users, companies, sf = await setup(hr_data)
    aid = (await service.save_app(Application(name="人力系统", user_ids=[users["branch"]])))["id"]
    await service.save_source(aid, Source(kind="database", connection="system-hr", name="员工"))
    await service.refresh_catalogs()
    entry = next(x for x in await service.listing() if x["id"] != "hr")["sources"][0]
    assert entry["has_draft"] and not entry["published"]
    await service.refresh_catalogs()
    assert next(x for x in await service.listing() if x["id"] != "hr")["sources"][0]["revision"] == entry["revision"]


@pytest.mark.asyncio
async def test_partial_department_scope_cannot_use_company_only_source(hr_data):
    from app.gateway.applications import runtime
    from app.gateway.applications.api_catalog import translate
    from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

    users, departments, sf = await setup(hr_data)
    await service.save_source("hr", Source(kind="database", connection="system-hr", name="部门验证"))
    async with sf.begin() as session:
        legal = await session.scalar(sa.select(Unit.company_id).where(Unit.id == departments["61003"]))
        session.add(Unit(id=str(uuid4()), code="peer", name="未授权平级部门", kind="department", active=True, company_id=legal, parent_id=legal))
        await session.flush()
        _, _, sources = await runtime._policy(session, users["branch"], "hr")
        assert sources and all(legal in src["_partial_companies"] for src in sources)
        row = {**sources[0], "config": {"connection": "external"}}
        with pytest.raises(ValueError, match="部门授权"):
            translate(row, {legal: "61003"})
