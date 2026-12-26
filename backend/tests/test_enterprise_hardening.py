"""生产配置和业务历史授权的离线回归，使用临时 SQLite 与模拟账号。"""

from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException

from app.gateway import config, services
from app.gateway.applications.targets import check_target
from app.gateway.organization import result_scope
from sinopharm.persistence.governance import audit_events
from sinopharm.persistence.user.model import UserRow

hr_data = fixtures.hr_data


def test_gateway_defaults(monkeypatch):
    monkeypatch.setattr(config, "_gateway_config", None)
    monkeypatch.delenv("GATEWAY_ENABLE_DOCS", raising=False)
    monkeypatch.setenv("SC_PRODUCTION", "1")
    assert not config.get_gateway_config().enable_docs
    monkeypatch.setattr(config, "_gateway_config", None)
    monkeypatch.setenv("SC_PRODUCTION", "0")
    assert config.get_gateway_config().enable_docs


def test_approved_destinations(monkeypatch):
    monkeypatch.delenv("SC_DATA_TARGETS", raising=False)
    monkeypatch.delenv("SC_ALLOW_DEV_TARGETS", raising=False)
    monkeypatch.setenv("SC_PRODUCTION", "0")
    cfg = dict(host="db.example.test", port=5432, tls=True)
    with pytest.raises(ValueError):
        check_target("hr", cfg)
    monkeypatch.setenv("SC_DATA_TARGETS", '{"hr":["db.example.test:5432","example.test:443"]}')
    check_target("hr", cfg)
    with pytest.raises(ValueError):
        check_target("hr", {"url": "http://example.test:443"})
    with pytest.raises(ValueError):
        check_target("another", cfg)
    monkeypatch.setenv("SC_PRODUCTION", "1")
    with pytest.raises(ValueError):
        check_target("hr", dict(cfg, tls=False))


def test_production_sandbox_and_workers(monkeypatch):
    from app.gateway.production import validate_runtime

    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv("GATEWAY_WORKERS", "1")
    cfg = SimpleNamespace(sandbox=SimpleNamespace(use="sinopharm.sandbox.local:LocalSandboxProvider"))
    with pytest.raises(ValueError, match="沙箱"):
        validate_runtime(cfg)
    cfg.sandbox.use = "sinopharm.community.aio_sandbox:AioSandboxProvider"
    validate_runtime(cfg)
    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    monkeypatch.delenv("SINOPHARM_INTERNAL_AUTH_TOKEN", raising=False)
    with pytest.raises(ValueError, match="内部"):
        validate_runtime(cfg)


@pytest.mark.asyncio
async def test_history_changes_and_audit_identity(hr_data, monkeypatch):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    agent = SimpleNamespace(_application_id="hr", database_capabilities=SimpleNamespace(data_query=True, skill_guidance=True), skills=["staff"], database_source_ids=["system-hr"])

    async def resolve(**kwargs):
        return agent

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    await result_scope.freeze("r", "t", uid, "sample", "hr", config=agent)
    await result_scope.authorize_history("t", uid, required=True, export=True)
    async with sf.begin() as db:
        events = (await db.execute(sa.select(audit_events.c.actor).where(audit_events.c.action.in_(["业务会话授权", "导出授权通过"])))).scalars().all()
        assert events == [uid, uid]
    for field in ("skills", "database_source_ids"):
        saved = getattr(agent, field)
        setattr(agent, field, [])
        for options in ({}, {"export": True, "run_id": "r"}):
            with pytest.raises(HTTPException) as error:
                await result_scope.authorize_history("t", uid, **options)
            assert error.value.status_code == 403
        setattr(agent, field, saved)
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == uid).values(disabled=True))
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("t", uid, required=True)


@pytest.mark.asyncio
async def test_request_is_mandatory_and_download_rechecks_scope(monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import Request

    from app.gateway import deps
    from app.gateway.authz import AuthContext, require_auth, require_permission

    @require_permission("threads", "read", owner_check=True)
    async def read_file(thread_id, request):
        return "ok"

    @require_auth
    async def secured(request):
        return "ok"

    for fn, args in ((read_file, ("t",)), (secured, ())):
        with pytest.raises(HTTPException) as error:
            await fn(*args)
        assert error.value.status_code == 401

    request = Request({"type": "http", "headers": []})
    request.state.auth = AuthContext(user=SimpleNamespace(id="reader"), permissions=["threads:read"])
    monkeypatch.setattr(deps, "get_thread_store", lambda request: SimpleNamespace(check_access=AsyncMock(return_value=True)))
    check = AsyncMock(side_effect=result_scope.denied())
    monkeypatch.setattr(result_scope, "authorize_history", check)
    with pytest.raises(HTTPException) as error:
        await read_file("t", request)
    assert error.value.status_code == 403
    check.assert_awaited_once_with("t", "reader")


@pytest.mark.asyncio
async def test_concurrent_accounts_keep_separate_company_ranges(hr_data):
    import asyncio

    from test_hr_database_sources import SYSTEM, HRDatabaseQuery, query_hr_database

    users, _, _ = hr_data

    async def query(name):
        result = await query_hr_database(str(users[name].id), [SYSTEM], HRDatabaseQuery(action="companies"))
        if name == "ungranted":
            assert result["error"] and not result.get("rows")
        else:
            assert [row["code"] for row in result["rows"]] == (["61003"] if name == "branch" else ["61001", "61003", "61004"])

    await asyncio.gather(*(query(name) for name in ["branch", "ungranted", "admin"] * 4))


@pytest.mark.asyncio
async def test_disabled_skill_blocks_old_export(hr_data, monkeypatch):
    from app.gateway.dispatching import runtime

    users, _, _ = await fixtures.setup(hr_data)
    uid = users["branch"]
    owner = users["admin"]
    agent = SimpleNamespace(_application_id="hr", _assigned_owner_id=owner, database_capabilities=SimpleNamespace(data_query=True, skill_guidance=True), skills=["staff"], database_source_ids=["system-hr"])
    grants = {"staff": "员工分布"}

    async def resolve(**kwargs):
        return agent

    def enabled(creator, viewer):
        assert creator == owner and viewer.id == uid
        return grants

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    monkeypatch.setattr(runtime, "enabled_skills", enabled)
    await result_scope.freeze("r", "t", uid, "sample", "hr", config=agent, skill="staff")
    await result_scope.authorize_history("t", uid, required=True, export=True)
    grants.clear()
    with pytest.raises(HTTPException) as error:
        await result_scope.authorize_history("t", uid, required=True, export=True)
    assert error.value.status_code == 403


@pytest.mark.parametrize(("name", "value"), [("SC_PRODUCTION", "1"), ("SINOPHARM_ENV", "production"), ("ENVIRONMENT", "prod")])
def test_production_flags_apply_to_all_guards(monkeypatch, name, value):
    from app.gateway.auth_disabled import is_auth_disabled
    from app.gateway.production import validate_runtime
    from app.gateway.routers.auth import _local_registration_enabled

    cfg = SimpleNamespace(sandbox=SimpleNamespace(use="sinopharm.community.aio_sandbox:AioSandboxProvider"))
    monkeypatch.setenv(name, value)
    monkeypatch.setenv("SINOPHARM_AUTH_DISABLED", "1")
    assert not is_auth_disabled()
    assert not _local_registration_enabled()
    with pytest.raises(ValueError, match="身份验证"):
        validate_runtime(cfg)
    monkeypatch.delenv("SINOPHARM_AUTH_DISABLED")
    monkeypatch.delenv("GATEWAY_WORKERS", raising=False)
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.delenv("SINOPHARM_INTERNAL_AUTH_TOKEN", raising=False)
    with pytest.raises(ValueError, match="内部"):
        validate_runtime(cfg)
    monkeypatch.setenv("SC_PAYROLL_DATASET", "test-data")
    with pytest.raises(ValueError, match="薪酬"):
        validate_runtime(cfg)


def test_single_sign_on_state_is_separate_from_login_tokens(monkeypatch):
    import secrets
    import time

    import jwt

    from app.gateway.auth import oidc_state as state

    key = secrets.token_urlsafe(40)
    monkeypatch.setattr(state, "get_auth_config", lambda: SimpleNamespace(jwt_secret=key))
    payload = state.OIDCStatePayload(provider="test", state="accepted")
    token = state._sign_state_payload(payload)
    assert state._verify_state_signed(token) == payload
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, key, algorithms=["HS256"])
    assert state._verify_state_signed(jwt.encode(payload.model_dump(), key, algorithm="HS256")) is None
    for delta in (-301, 301):
        expired = payload.model_copy(update={"issued_at": time.time() + delta})
        assert state._verify_state_signed(state._sign_state_payload(expired)) is None
    key = secrets.token_urlsafe(40)
    assert state._verify_state_signed(token) is None


@pytest.mark.parametrize("entry", ["[2001:db8::1]:5432", "2001:0db8:0000:0000:0000:0000:0000:0001:5432"])
def test_target_ipv6_uses_exact_address_and_port(monkeypatch, entry):
    import json

    from app.gateway.applications.contracts import Source
    from app.gateway.data_sources.database import DatabaseConnection

    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv("SC_DATA_TARGETS", json.dumps({"hr": [entry]}))
    check_target("hr", dict(url="https://[2001:db8::1]:5432/data"))
    check_target("hr", dict(host="2001:db8::1", port=5432, tls=True))
    for host, port in (("2001:db8::1", 5433), ("2001:db8::2", 5432), ("[2001:db8::1]:5432", 5432)):
        with pytest.raises(ValueError):
            check_target("hr", dict(host=host, port=port, tls=True))
    options = dict(name="数据源", host="[2001:0DB8::1]", port=5432, database="db", username="reader", db_schema="public")
    assert Source(kind="database", connection="postgresql", tables=["staff"], **options).host == "2001:db8::1"
    assert DatabaseConnection(**options, password="fixture").host == "2001:db8::1"


def test_production_target_distinguishes_driver_tls_from_saved_profile(monkeypatch):
    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv("SC_DATA_TARGETS", '{"hr":["DB.TEST:5432","example.org:443"]}')
    cfg = dict(host="db.test", port=5432)
    check_target("hr", dict(url="https://example.org"))
    check_target("hr", dict(cfg, tls=True))
    for invalid in ({}, {"tls": None}, {"tls": "false"}, {"tls": 1}, {"connection": "mysql", "tls": False}):
        with pytest.raises(ValueError, match="加密"):
            check_target("hr", {**cfg, **invalid})
    for engine in ("postgresql", "vastbase", "mysql", "oracle"):
        check_target("hr", dict(cfg, connection=engine))
    monkeypatch.delenv("SC_DM_TLS_VERIFIED", raising=False)
    with pytest.raises(ValueError, match="达梦"):
        check_target("hr", dict(cfg, connection="dameng"))
    monkeypatch.setenv("SC_DM_TLS_VERIFIED", "1")
    monkeypatch.delenv("SC_DM_SSL_PATH", raising=False)
    with pytest.raises(ValueError, match="达梦"):
        check_target("hr", dict(cfg, connection="dameng"))
    monkeypatch.setenv("SC_DM_SSL_PATH", "/run/sc/dm-certs")
    check_target("hr", dict(cfg, connection="dameng"))


@pytest.mark.asyncio
async def test_history_storage_failure_and_memory_mode(monkeypatch):
    monkeypatch.setattr(result_scope.database, "get_session_factory", lambda: None)
    monkeypatch.setattr(result_scope, "history_store_expected", lambda: True)
    with pytest.raises(HTTPException) as unavailable:
        await result_scope.authorize_history("t", "user")
    assert unavailable.value.status_code == 503
    monkeypatch.setattr(result_scope, "history_store_expected", lambda: False)
    await result_scope.authorize_history("t", "user")
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("t", "user", required=True)


@pytest.mark.asyncio
async def test_history_rejects_missing_owner_and_unbound_business_runs(hr_data, monkeypatch):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    with pytest.raises(HTTPException):
        await result_scope.freeze("blank", "t", uid, "sample", None)
    await result_scope.freeze("r", "t", uid, "sample", "hr")
    for actor in (None, "", "other"):
        with pytest.raises(HTTPException) as denied:
            await result_scope.authorize_history("t", actor)
        assert denied.value.status_code in (401, 403)
    await result_scope.authorize_history("ordinary", uid)


def test_dameng_verification_and_driver_certificates(tmp_path, monkeypatch):
    from app.gateway.applications.connectors import driver_settings

    cfg = dict(connection="dameng", host="dm.example", port=5236, username="readonly")
    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv("SC_DM_TLS_VERIFIED", "1")
    monkeypatch.delenv("SC_DM_SSL_PATH", raising=False)
    with pytest.raises(ValueError, match="达梦"):
        driver_settings(cfg, "")
    monkeypatch.setenv("SC_DM_SSL_PATH", str(tmp_path))
    with pytest.raises(ValueError, match="达梦"):
        driver_settings(cfg, "")
    (tmp_path / "client.crt").write_text("仅测试路径传递", encoding="utf-8")
    assert driver_settings(cfg, "")[1]["ssl_path"] == str(tmp_path)
    monkeypatch.setenv("SC_DM_TLS_VERIFIED", "0")
    with pytest.raises(ValueError, match="达梦"):
        driver_settings(cfg, "")


@pytest.mark.asyncio
async def test_persistent_history_requires_a_working_session_factory(monkeypatch):
    monkeypatch.setattr(result_scope.database, "get_session_factory", lambda: None)
    monkeypatch.setattr(result_scope, "peek_loaded_app_config", lambda: SimpleNamespace(database=SimpleNamespace(backend="sqlite")))
    with pytest.raises(HTTPException) as unavailable:
        await result_scope.authorize_history("saved", "u")
    assert unavailable.value.status_code == 503
