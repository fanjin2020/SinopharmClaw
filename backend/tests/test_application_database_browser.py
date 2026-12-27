"""覆盖应用级连接审批、目录选择、草稿学习与角色隔离。"""

import ssl
from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa
import test_business_apps as hr_fixtures
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request

from app.gateway.applications import catalog, database_access, database_browser, service
from app.gateway.applications.contracts import Application, DatabaseTarget, Knowledge, Source, TableSelection
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.routers import applications
from sinopharm.config.credentials_key import CredentialsCipher
from sinopharm.persistence.applications import database_checks
from sinopharm.persistence.governance import fields
from sinopharm.persistence.organization.role_scope import role_resources

hr_data = hr_fixtures.hr_data


@pytest.mark.asyncio
async def test_database_workflow(hr_data, monkeypatch):
    await hr_fixtures.setup(hr_data)
    users, _, factory = hr_data
    monkeypatch.delenv("SC_DATA_TARGETS", raising=False)
    monkeypatch.delenv("SC_ALLOW_DEV_TARGETS", raising=False)
    cipher = CredentialsCipher.from_keys([Fernet.generate_key()])
    monkeypatch.setattr(service, "get_credentials_cipher", lambda: cipher)
    monkeypatch.setattr(catalog, "get_credentials_cipher", lambda: cipher)
    aid = (await service.save_app(Application(name="部门数据")))["id"]
    body = Source(kind="database", name="业务连接", connection="postgresql", host="DB.test", port=5433, username="reader", database="hr", db_schema="main", secret="test-secret")
    sid = (await service.save_source(aid, body))["id"]
    async with factory.begin() as db:
        await db.execute(sa.text("CREATE TABLE 业务表 (编号 INTEGER PRIMARY KEY,名称 VARCHAR)"))
        await db.execute(sa.text("CREATE VIEW 名称视图 AS SELECT 名称 FROM 业务表"))
    calls = []

    @asynccontextmanager
    async def independent(cfg, name, password, *, trusted_context=None):
        assert password == "test-secret" and trusted_context is None
        calls.append(cfg["host"])
        async with factory.begin() as db:
            yield await db.connection(), "main"

    monkeypatch.setattr(catalog, "independent", independent)
    app = FastAPI()
    app.include_router(applications.router)

    @app.middleware("http")
    async def user(request: Request, call_next):
        request.state.user = users[request.headers.get("role", "admin")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    root = "/api/v1/admin/applications"
    path = root + "/" + aid + "/sources/" + sid
    target = root + "/" + aid + "/database-targets"
    grant = dict(host="db.test", port=5433, enabled=True, revision=0)
    from _review_browser import client_for

    async with client_for(app) as client:
        assert (await client.put(target, headers={"role": "branch"}, json=grant)).status_code == 403
        assert (await client.post(path + "/browse", headers={"role": "branch"}, json={})).status_code == 403
        assert (await client.post(path + "/verify")).status_code == 422
        assert (await client.put(target, json={**grant, "port": 5434})).status_code == 422
        assert not calls
        monkeypatch.setenv("SC_DATA_TARGETS", "{}")
        assert (await client.put(target, json=grant)).status_code == 422
        monkeypatch.delenv("SC_DATA_TARGETS")
        assert (await client.put(target, json=grant)).status_code == 200
        with pytest.raises(ValueError):
            await database_access.authorize("another", body.model_dump())
        assert (await client.post(path + "/verify")).status_code == 200
        assert (await client.post(path + "/learn?mode=full&revision=2")).status_code == 422
        rows = (await client.post(path + "/browse", json={})).json()
        assert {"name": "业务表", "kind": "table"} in rows["objects"]
        assert {"name": "名称视图", "kind": "view"} in rows["objects"]
        assert (await client.post(path + "/browse", json={"db_schema": "pg_catalog"})).status_code == 422
        assert rows["revision"] == 2
        selection = dict(revision=rows["revision"], tables=["业务表", "名称视图"], db_schema="main")
        assert (await client.put(path + "/selection", json={**selection, "tables": ["不存在"]})).status_code == 422
        assert (await client.put(path + "/selection", json=selection)).status_code == 200
        assert (await client.put(path + "/selection", json=selection)).status_code == 409
        assert (await client.post(path + "/learn?mode=incremental&revision=3")).status_code == 422
        full = (await client.post(path + "/learn?mode=full&revision=3")).json()
        assert set(full["tables"]) == set(selection["tables"])
        assert (await client.post(path + "/learn?mode=full&revision=3")).status_code == 409
        full["tables"]["业务表"]["fields"]["名称"]["label"] = "人工名称"
        draft = {k: full[k] for k in ("tables", "revision", "relations")}
        saved = await client.put(path + "/draft", json=draft)
        assert saved.status_code == 200, saved.text
        saved_revision = saved.json()["revision"]
        assert saved_revision == 5
        inc = (await client.post(path + f"/learn?mode=incremental&revision={saved_revision}")).json()
        assert inc["revision"] == saved_revision
        assert inc["tables"]["业务表"]["fields"]["名称"]["label"] == "人工名称"
        fresh = (await client.post(path + f"/learn?mode=full&revision={inc['revision']}")).json()
        assert fresh["revision"] == inc["revision"] + 1
        assert fresh["tables"]["业务表"]["fields"]["名称"]["label"] == "名称"
        listing = await client.get(root)
        assert listing.status_code == 200, listing.text
        assert "test-secret" not in listing.text and "tls_certificate" not in listing.text
        src = next(a for a in listing.json() if a["id"] == aid)["sources"][0]
        assert src["last_check"]["ok"] and src["learned_count"] == 2 and not src["published"]
        assert (await client.put(target, json={**grant, "enabled": False, "revision": 1})).status_code == 200
        assert (await client.put(target, json={**grant, "revision": 1})).status_code == 409
        count = len(calls)
        assert (await client.post(path + "/browse", json={})).status_code == 422
        assert len(calls) == count


@pytest.mark.asyncio
async def test_verification_finishing_after_target_change_is_discarded(hr_data, monkeypatch):
    """管理员在验证返回前停用地址，旧请求不能把列表改回验证成功。"""
    await hr_fixtures.setup(hr_data)
    _, _, factory = hr_data
    monkeypatch.delenv("SC_DATA_TARGETS", raising=False)
    cipher = CredentialsCipher.from_keys([Fernet.generate_key()])
    monkeypatch.setattr(service, "get_credentials_cipher", lambda: cipher)
    monkeypatch.setattr(catalog, "get_credentials_cipher", lambda: cipher)
    aid = (await service.save_app(Application(name="验证状态测试")))["id"]
    body = Source(kind="database", name="测试连接", connection="postgresql", host="db.test", port=5433, username="reader", database="hr", secret="test-secret")
    sid = (await service.save_source(aid, body))["id"]
    other = (await service.save_source(aid, body.model_copy(update={"port": 5434, "name": "另一端口"})))["id"]
    target = DatabaseTarget(host="db.test", port=5433, enabled=True, revision=0)
    await database_access.decide(aid, target)
    async with factory() as db:
        row = await service.source_row(db, aid, sid)

    @asynccontextmanager
    async def delayed(*args, **kwargs):
        async with factory.begin() as db:
            yield await db.connection(), "main"
        await database_access.decide(aid, target.model_copy(update={"enabled": False, "revision": 1}))

    monkeypatch.setattr(catalog, "independent", delayed)
    with pytest.raises(HTTPException) as conflict:
        await database_browser.verify(row)
    assert conflict.value.status_code == 409
    async with factory() as db:
        assert (await service.source_row(db, aid, sid))["revision"] == row["revision"] + 1
        assert (await service.source_row(db, aid, other))["revision"] == 1
        assert not await db.scalar(sa.select(database_checks.c.source_id).where(database_checks.c.source_id == sid))


@pytest.mark.asyncio
async def test_builtin_never_exposes_admin_tables(hr_data):
    row = {"kind": "database", "config": {"connection": "system-hr"}, "revision": 1}
    result = await database_browser.browse(row)
    assert {x["name"] for x in result["objects"]} == catalog.SYSTEM_TABLES
    assert result["selected"] == sorted(catalog.SYSTEM_TABLES)


def test_database_errors_and_trust():
    assert "TLS" in database_browser.safe_error(ssl.SSLCertVerificationError("test-secret"))
    assert "test-secret" not in database_browser.safe_error(ValueError("test-secret"))
    with pytest.raises(ValueError, match="证书"):
        database_access._local_context({"host": "db.test", "tls_name": "local", "tls_certificate": "invalid"})


@pytest.mark.asyncio
async def test_rebuild_and_remove(hr_data):
    """补选新表和重学不会扩大原授权，移除已发布对象必须同时收回角色及字段授权。"""
    users, _, sf = await hr_fixtures.setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="系统选表", user_ids=[uid])))["id"]
    sid = (await service.save_source(aid, Source(kind="database", connection="system-hr", name="测试来源", tables=["personnel_records"])))["id"]

    async def current():
        async with sf.begin() as db:
            return await service.source_row(db, aid, sid), [len((await db.execute(sa.select(t).where(t.c.source_id == sid))).all()) for t in (role_resources, fields)]

    d = await service.learn(aid, sid, mode="full", revision=1)
    t = d["tables"]["personnel_records"]
    t.update(enabled=True)
    t["fields"]["psncode"].update(label="测试编码", enabled=True, sensitive=False)
    await service.publish(aid, sid, Knowledge(**{k: d[k] for k in ["tables", "relations", "revision"]}))
    await hr_fixtures.grant_resources(sf, aid, sid, [uid], ["personnel_records"])
    row, grants = await current()
    assert all(grants), grants
    await service.select_tables(aid, sid, TableSelection(tables=["personnel_records", "organization_units"], revision=row["revision"]))
    new, retained = await current()
    assert new["published"] == row["published"] and retained == grants
    for mode in ("incremental", "full", "incremental"):
        await service.learn(aid, sid, revision=new["revision"], mode=mode)
        new, existing = await current()
        assert new["published"]["tables"] == row["published"]["tables"] and existing == grants
    await service.select_tables(aid, sid, TableSelection(tables=["organization_units"], revision=new["revision"]))
    withdrawn, gone = await current()
    assert not withdrawn["published"] and not withdrawn["draft"] and gone == [0, 0]
