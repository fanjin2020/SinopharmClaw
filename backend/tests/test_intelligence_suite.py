"""联合查询、接口学习、经验审批和质量评估的离线端到端测试。"""

import json
from contextlib import asynccontextmanager

import httpx
import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
import test_semantic_analysis as base
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.applications import api_catalog, catalog, execute, experiences, federation, runtime, service
from app.gateway.applications.contracts import Application, Knowledge, Source
from app.gateway.organization.result_scope import current
from app.gateway.organization.role_policy import resources
from sinopharm.persistence.applications import app_users
from sinopharm.persistence.intelligence import observations
from sinopharm.persistence.organization.role_scope import assigned_roles

hr_data = fixtures.hr_data

# 用长整型标记未授权公司的订单数。四位数字容易与微秒时间戳及随机编号重合。
PRIVATE_ORDERS = 900_483_721


def assert_orders_hidden(result):
    text = str(result)
    assert str(PRIVATE_ORDERS) not in text and f"{PRIVATE_ORDERS:,}" not in text


def test_openapi_local_reference_and_pagination_contract():
    doc = {
        "openapi": "3.0.0",
        "paths": {
            "/sales": {
                "get": {
                    "parameters": [{"name": "page", "in": "query"}],
                    "responses": {"200": {"content": {"application/json": {"schema": {"type": "object", "properties": {"rows": {"type": "array", "items": {"$ref": "#/components/schemas/Order"}}}}}}}},
                }
            }
        },
        "components": {"schemas": {"Order": {"properties": {"company_code": {"type": "string"}, "amount": {"type": "number", "description": "订单金额"}}}}},
    }
    result = api_catalog.parse_spec(doc)
    assert result[0]["path"] == "rows" and result[0]["columns"]["amount"]["label"] == "订单金额"
    assert result[0]["company_field"] == "company_code" and "page" in result[0]["parameters"]
    doc["paths"]["/sales"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] = {"$ref": "https://example.invalid/orders"}
    with pytest.raises(ValueError):
        api_catalog.parse_spec(doc)


@pytest.mark.asyncio
async def test_incomplete_or_repeated_pages_never_count(monkeypatch):
    row = dict(config={"page_param": "page", "size_param": "size", "page_size": 1, "company_field": "org", "path": "items", "total_field": "total"})

    async def repeat(*args, **kwargs):
        return '{"total":2,"items":[{"org":"001","price":10}]}'

    monkeypatch.setattr(execute, "_fetch", repeat)
    with pytest.raises(ValueError):
        await api_catalog.fetch_rows(row)


async def prepare(data, monkeypatch):
    uid, home, dbid, sf, _ = await base.prepare_app(data)
    await fixtures.grant_resources(sf, home, dbid, [uid], ["personnel_records"])
    async with sf.begin() as db:
        role = await db.scalar(assigned_roles(uid, home))
    aid = (await service.save_app(Application(name="营销平台", user_ids=[uid])))["id"]
    sid = (await service.save_source(aid, Source(kind="api", name="订单接口", keywords=["订单查询"], url="https://example.invalid/sales", company_field="org", path="items", company_map={"61003": "A1"})))["id"]
    records = [{"org": "A1", "period": 202601, "orders": 4}, {"org": "A1", "period": 202501, "orders": 2}, {"org": "A2", "period": 202601, "orders": PRIVATE_ORDERS}]

    async def fake(row, **kw):
        return json.dumps({"total": len(records), "items": records})

    monkeypatch.setattr(execute, "_fetch", fake)
    draft = await service.learn(aid, sid)
    assert_orders_hidden(json.dumps(draft))
    t = draft["tables"]["rows"]
    t["enabled"] = True
    for f in t["fields"].values():
        f["enabled"] = True
    await service.publish(aid, sid, Knowledge(**{k: draft[k] for k in ("tables", "relations", "revision")}, metrics=[dict(name="有效单量", table="rows", field="orders", time_key="period", unit="单")]))
    await fixtures.grant_resources(sf, aid, sid, [uid], ["rows"], role_name="接口业务角色")
    body = federation.Definition(
        name="每单营业额", unit="元", formula="[营收]/[单数]", roles=[role], parts=[dict(label="营收", app_id=home, source_id=dbid, metric="营业额"), dict(label="单数", app_id=aid, source_id=sid, metric="有效单量")]
    )
    return uid, home, aid, sid, sf, body, records


@pytest.mark.asyncio
async def test_joint_approval_and_revocation(hr_data, monkeypatch):
    uid, home, other, sid, sf, rule, _ = await prepare(hr_data, monkeypatch)

    async def ask(q, ctx=None):
        return await runtime.dispatch(uid, home, q, "data", context=ctx)

    answer = await runtime.dispatch(uid, other, "202601有效单量同比", "data")
    assert "4单" in answer["answer"] and "100%" in answer["answer"]
    assert_orders_hidden(answer)
    pending = await federation.save(home, rule)
    assert "20元" not in str(await ask("202601每单营业额"))
    await federation.publish(home, pending["id"], pending["revision"])
    answer = await ask("2026年1月按公司统计每单营业额")
    assert "20元" in answer["answer"] and "61003" in answer["answer"]
    assert not answer["export_allowed"]
    assert "20元" in (await ask("按月呢", answer["query_context"]))["answer"]
    async with sf.begin() as db:
        before = await current(db, uid, home)
        await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
        assert await current(db, uid, home) != before
    assert "deny" in await ask("2026年1月每单营业额")


@pytest.mark.asyncio
async def test_review_and_regression(hr_data, monkeypatch):
    uid, home, other, sid, sf, _, records = await prepare(hr_data, monkeypatch)
    answer = await runtime.dispatch(uid, other, "202601有效单量", "data")
    key = answer["query_context"]["feedback_id"]
    correction = experiences.Feedback(rating="suggest", suggestion="成交笔数")
    with pytest.raises(HTTPException) as exc:
        await experiences.feedback("not-owner", key, correction)
    assert exc.value.status_code == 404
    await experiences.feedback(uid, key, correction)
    assert "4单" not in str(await runtime.dispatch(uid, other, "202601成交笔数", "data"))
    await experiences.decide(other, key, experiences.Decision(accept=True, source_id=sid, metric="有效单量", alias="成交笔数"))
    assert "4单" in str(await runtime.dispatch(uid, other, "202601成交笔数", "data"))
    case = experiences.Case(question="202601成交笔数", expected="4")
    cid = (await experiences.add_case(uid, other, case))["id"]
    assert (await experiences.run_case(uid, other, cid))["passed"]
    result = (await experiences.dashboard(uid, other))["cases"][0]["last_result"]
    assert result["passed"] and not result["stale"] and "basis" not in result
    # 不发布只是修改草稿，原通过结果仍对应当前线上口径。
    draft = await service.learn(other, sid)
    await service.save_draft(other, sid, Knowledge(**{k: draft[k] for k in ("tables", "relations", "revision", "metrics")}))
    assert not (await experiences.dashboard(uid, other))["cases"][0]["last_result"]["stale"]
    records[0]["orders"] = 7
    assert not (await experiences.run_case(uid, other, cid))["passed"]
    async with sf.begin() as db:
        events = (await db.execute(sa.select(observations))).mappings().all()
        assert len(events) >= 2  # 未匹配且未发起查询时不记录已执行事件。
        assert_orders_hidden(events)
        assert "202601有效单量" not in str(events)
    records[0]["orders"] = "bad"
    error = await runtime.dispatch(uid, other, "202601有效单量", "data")
    assert "7单" not in str(error)
    fresh = await service.learn(other, sid)
    async with sf.begin() as db:
        assert not [r for r in await resources(db, other) if r["source_id"] == sid]
        assert "rows.orders" in fresh["changes"]["changed"]
        assert not (await service.source_row(db, other, sid))["published"]
    assert (await experiences.dashboard(uid, other))["cases"][0]["last_result"]["stale"]


@pytest.mark.asyncio
async def test_two_databases_and_schema_change(hr_data, tmp_path, monkeypatch):
    # 使用两个独立文件和连接，外库沿用线上反射与聚合，只有连接工厂被替换。
    uid, home, primary, sf, _ = await base.prepare_app(hr_data)
    await fixtures.grant_resources(sf, home, primary, [uid], ["personnel_records"])
    async with sf.begin() as db:
        role = await db.scalar(assigned_roles(uid, home))
    engine = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "second.db").as_posix())
    try:
        async with engine.begin() as db:
            await db.exec_driver_sql("create table ledger(company_code text, units integer, ym integer)")
            await db.exec_driver_sql("insert into ledger values ('C3',5,202601),('C4',8900,202601),('C3',1,202512)")
        sid = (await service.save_source(home, Source(name="外部台账", kind="database", connection="mysql", host="example.invalid", database="demo", username="reader", secret="test", tables=["ledger"], company_map={"61003": "C3"})))["id"]
        original = catalog.connection

        @asynccontextmanager
        async def select_db(row):
            if row["id"] == sid:
                async with engine.connect() as db:
                    yield db, None
            else:
                async with original(row) as pair:
                    yield pair

        monkeypatch.setattr(catalog, "connection", select_db)
        draft = await service.learn(home, sid)
        table = draft["tables"]["ledger"]
        table["enabled"] = True
        for field in ("units", "ym"):
            table["fields"][field]["enabled"] = True
        body = Knowledge(**{k: draft[k] for k in ("revision", "tables", "relations")}, metrics=[dict(name="销售件数", table="ledger", field="units", time_key="ym")])
        await service.publish(home, sid, body)
        await fixtures.grant_resources(sf, home, sid, [uid], ["ledger"], role_name="台账角色")
        rule = federation.Definition(name="成交单价", unit="元", formula="[A]/[B]", roles=[role], parts=[dict(label="A", app_id=home, source_id=primary, metric="营业额"), dict(label="B", app_id=home, source_id=sid, metric="销售件数")])
        saved = await federation.save(home, rule)
        await federation.publish(home, saved["id"], saved["revision"])
        from app.gateway.dispatching.runtime import _joints

        async def matching_sources():
            async with sf() as session:
                policy = await runtime._policy(session, uid, home)
                return await _joints(session, uid, home, policy, ("202601按公司统计成交单价",))

        assert await matching_sources() == {"成交单价": [primary, sid]}
        result = await runtime.dispatch(uid, home, "202601按公司统计成交单价", "data")
        assert "16元" in result["answer"] and "61003" in result["answer"] and "8900" not in str(result)
        async with engine.begin() as db:
            await db.exec_driver_sql("alter table ledger add column rate integer")
        updated = await service.learn(home, sid)
        assert "ledger.rate" in updated["changes"]["added"]
        assert not updated["tables"]["ledger"]["fields"]["rate"]["enabled"]
        assert "16元" in (await runtime.dispatch(uid, home, "202601成交单价", "data"))["answer"]
        body.revision = updated["revision"]
        body.tables = updated["tables"]
        body.metrics[0].operation = "平均值"
        await service.publish(home, sid, body)
        assert (await federation.listing(home))["rules"][0]["stale"]
        assert not await matching_sources()
        assert "暂停" in (await runtime.dispatch(uid, home, "202601成交单价", "data"))["answer"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_readonly_oauth_and_page_contract(monkeypatch):
    from app.gateway.applications import api_transport

    cfg = dict(kind="api", name="销量", url="https://example.invalid/orders", keywords=["业务量"], path="rows", company_field="org", method="POST", page_param="page", size_param="size", page_size=1, client_id="reader", token_path="/token")
    with pytest.raises(ValueError):
        Source(**cfg)
    with pytest.raises(ValueError):
        Source(**cfg, readonly_post=True, connection="system-hr")
    row = dict(kind="api", app_id="a", config=Source(**cfg, readonly_post=True).model_dump(), secret="encrypted")
    calls = []

    async def credential(_):
        return "local-fixture"

    async def endpoint(request):
        assert request.method == "POST" and request.url.host == "example.invalid"
        calls.append(request.url.path)
        if request.url.path == "/token":
            assert b"grant_type=client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "test"})
        assert request.headers["Authorization"] == "Bearer test"
        assert json.loads(request.content) == {"page": len(calls) - 1, "size": 1}
        return httpx.Response(200, json={"total": 2, "rows": [{"id": len(calls), "org": "61003", "amt": len(calls)}]})

    monkeypatch.setenv("SC_DATA_TARGETS", '{"a":["example.invalid:443"]}')
    monkeypatch.setattr(catalog, "credential", credential)
    monkeypatch.setattr(api_transport, "personal_httpx_client_factory", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(endpoint), **kw))
    assert len(await api_catalog.fetch_rows(row)) == 2 and calls == ["/token", "/orders", "/orders"]
    with pytest.raises(ValueError):
        api_catalog.translate({"config": {"company_map": {"61004": "T"}}}, {"company": "61003"})


@pytest.mark.asyncio
async def test_admin_workflow_and_personal_feedback_routes(hr_data, monkeypatch):
    from fastapi import FastAPI, Request

    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import application_intelligence, applications

    uid, home, other, sid, _, rule, _ = await prepare(hr_data, monkeypatch)
    app = FastAPI()
    app.include_router(applications.router)
    app.include_router(application_intelligence.router)
    app.include_router(application_intelligence.personal)

    @app.middleware("http")
    async def login(request: Request, call_next):
        request.state.user = hr_data[0][request.headers["x-user"]]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    admin = {"x-user": "admin"}
    member = {"x-user": "branch"}
    root = "/api/v1/admin/applications/"
    joint = root + home + "/joint"
    quality = root + other + "/quality"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(joint, headers=member)).status_code == 403
        assert (await client.get(quality, headers=member)).status_code == 403
        assert (await client.post(root + "api-catalog", json={}, headers=member)).status_code == 403
        assert (await client.get(joint, headers=admin)).status_code == 200
        saved = (await client.post(joint, json=rule.model_dump(), headers=admin)).json()
        change = joint + "/" + saved["id"]
        assert (await client.post(change + "/publish", json={"revision": 1}, headers=admin)).status_code == 200
        assert (await client.post(change + "/disable", json={"revision": 1}, headers=admin)).status_code == 409
        assert (await client.post(change + "/disable", json={"revision": 2}, headers=admin)).status_code == 200
        assert (await client.post(change + "/remove", json={"revision": 3}, headers=admin)).status_code == 200
        answer = await runtime.dispatch(uid, other, "202601有效单量", "data")
        key = answer["query_context"]["feedback_id"]
        endpoint = "/api/v1/analysis/feedback/" + key
        item = {"rating": "suggest", "suggestion": "成交笔数"}
        assert (await client.post(endpoint, json=item, headers=admin)).status_code == 404
        assert (await client.post(endpoint, json=item, headers=member)).status_code == 200
        assert (await client.post(endpoint, json=item, headers=member)).status_code == 404
        response = await client.get(quality, headers=admin)
        assert "no-store" in response.headers["cache-control"]
        assert "202601" not in response.text
        assert_orders_hidden(response.text)
        pending = response.json()
        assert pending["feedback"]["suggest"] == 1
        assert pending["pending"][0]["frequency"] == 1
        decision = {"accept": True, "alias": "成交笔数", "source_id": sid, "metric": "有效单量"}
        assert (await client.post(quality + "/review/" + key, json=decision, headers=member)).status_code == 403
        assert (await client.post(quality + "/review/" + key, json=decision, headers=admin)).status_code == 200
        approved = (await client.get(quality, headers=admin)).json()["terms"]
        assert len(approved) == 1 and approved[0]["active"]
        assert (await client.post(quality + "/terms/" + approved[0]["id"] + "/remove", headers=admin)).status_code == 200
        assert "4单" not in str(await runtime.dispatch(uid, other, "202601成交笔数", "data"))


@pytest.mark.asyncio
async def test_upgrade_0061_without_changing_existing_applications(tmp_path):
    import asyncio

    from sinopharm.persistence import bootstrap
    from sinopharm.persistence.intelligence import TABLES

    engine = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "upgrade.db").as_posix())
    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0061_enterprise_controls")
        async with engine.begin() as conn:
            original = (await conn.exec_driver_sql("SELECT * FROM system_applications")).all()
            assert not await conn.run_sync(lambda c: sa.inspect(c).has_table("sc_joint_rules"))
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        async with engine.connect() as conn:
            assert (await conn.exec_driver_sql("SELECT * FROM system_applications")).all() == original
            assert {t.name for t in TABLES} <= set(await conn.run_sync(lambda c: sa.inspect(c).get_table_names()))
            assert (await conn.exec_driver_sql("SELECT version_num FROM alembic_version")).scalar_one() == "0084_feature_reviews"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_joint_reuses_api_for_all_inputs(hr_data, monkeypatch):
    uid, home, other, sid, _, rule, records = await prepare(hr_data, monkeypatch)
    draft = await service.learn(other, sid)
    checked = Knowledge(**{key: draft[key] for key in ("tables", "relations", "revision", "metrics")})
    checked.metrics.append(checked.metrics[0].model_copy(update={"name": "订单批次", "operation": "记录数"}))
    await service.publish(other, sid, checked)
    rule.parts.append(federation.Part(label="批次", app_id=other, source_id=sid, metric="订单批次"))
    rule.formula = "[营收]/([单数]+[批次])"
    saved = await federation.save(home, rule)
    await federation.publish(home, saved["id"], saved["revision"])
    calls = []

    async def api(row, **kw):
        calls.append(row["id"])
        return json.dumps({"total": len(records), "items": records})

    monkeypatch.setattr(execute, "_fetch", api)
    answer = await runtime.dispatch(uid, home, "202601每单营业额", "data")
    assert "16元" in answer["answer"]
    assert calls == [sid]


@pytest.mark.asyncio
async def test_nested_totals_and_incomplete_batches(monkeypatch):
    cfg = {"page_param": "page", "size_param": "size", "page_size": 1, "company_field": "org", "path": "data.rows", "total_field": "data.total"}
    row = {"config": cfg}
    totals = [2, 2]

    async def next_page(_, params):
        page = params["page"]
        return json.dumps({"data": {"total": totals[page - 1], "rows": [{"id": page, "org": "C1", "amount": page}]}})

    monkeypatch.setattr(execute, "_fetch", next_page)
    assert [r["amount"] for r in await api_catalog.fetch_rows(row)] == [1, 2]
    totals[1] = 3
    with pytest.raises(ValueError):
        await api_catalog.fetch_rows(row)

    async def ambiguous(*args, **kwargs):
        return '{"data":{"total":1,"rows":[{"org":"C1","org":"C2","amount":10}]}}'

    monkeypatch.setattr(execute, "_fetch", ambiguous)
    with pytest.raises(ValueError):
        await api_catalog.fetch_rows(row)


@pytest.mark.asyncio
async def test_export_audit_tracks_only_sources_actually_used_per_run(hr_data, monkeypatch):
    from types import SimpleNamespace

    from app.gateway import services
    from app.gateway.organization import result_scope
    from sinopharm.persistence.governance import audit_events

    uid, home, other, sid, sf, rule, _ = await prepare(hr_data, monkeypatch)
    pending = await federation.save(home, rule)
    await federation.publish(home, pending["id"], pending["revision"])
    agent = SimpleNamespace(_application_id=home, database_capabilities=SimpleNamespace(data_query=True, skill_guidance=False), skills=[], database_source_ids=["app:" + home])

    async def resolve(**kwargs):
        return agent

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    for rid, question in (("single", "202601营业额"), ("joint", "2026年1月按公司统计每单营业额")):
        await result_scope.freeze(rid, "t", uid, "sample", home, config=agent)
        answer = await runtime.dispatch(uid, home, question, "data", run_id=rid)
        assert answer.get("category") == "aggregate", answer
        assert "used_sources" not in answer
        await result_scope.authorize_history("t", uid, run_id=rid, required=True, export=True)
    async with sf() as db:
        changes = dict((await db.execute(sa.select(audit_events.c.target, audit_events.c.changes).where(audit_events.c.action == "导出授权通过"))).all())
    assert changes["single"]["app_ids"] == [home]
    assert changes["joint"]["app_ids"] == sorted([home, other])
    assert sid not in changes["single"]["source_ids"]
    assert sid in changes["joint"]["source_ids"]
    assert len(changes["joint"]["source_ids"]) == 2
