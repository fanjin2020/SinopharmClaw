from ipaddress import ip_address

import httpx
import pytest

from app.gateway.applications import api_catalog, api_transport, catalog, execute, targets


@pytest.mark.asyncio
async def test_deployment_approved_internal_api_uses_same_https_origin_for_token_and_data(monkeypatch):
    row = {
        "id": "fixture-service",
        "app_id": "fixture",
        "kind": "api",
        "secret": "fixture",
        "config": {"url": "https://hr.fixture.test:8443/data", "token_path": "/token", "client_id": "reader"},
    }
    monkeypatch.setenv("SC_ROUTER_INTERNAL_API_IDS", row["id"])
    monkeypatch.setenv("SC_DATA_TARGETS", '{"fixture":["hr.fixture.test:8443"]}')
    monkeypatch.setattr(targets, "resolve_host_addresses", lambda host: [ip_address("10.23.45.67")])

    async def read_secret(row):
        return "fixture-key"

    captured = []

    async def respond(request):
        captured.append(request.url.path)
        assert request.url.host == "10.23.45.67"
        assert request.headers["host"] == "hr.fixture.test:8443"
        assert request.extensions["sni_hostname"] == "hr.fixture.test"
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "fixture-token"})
        assert request.headers["authorization"] == "Bearer fixture-token"
        return httpx.Response(200, text='{"status":"valid"}')

    def transport(verify, trust_env):
        assert verify.check_hostname is True
        assert trust_env is False
        return httpx.MockTransport(respond)

    monkeypatch.setattr(catalog, "credential", read_secret)
    monkeypatch.setattr(api_transport.httpx, "AsyncHTTPTransport", transport)
    token = await api_catalog._token(row)
    assert await execute._fetch(row, access_token=token) == '{"status":"valid"}'
    assert captured == ["/token", "/data"]


def test_internal_catalog_flag_does_not_replace_deployment_approval(monkeypatch):
    monkeypatch.setenv("SC_ROUTER_INTERNAL_API_IDS", "fixture")
    monkeypatch.setenv("SC_ALLOW_DEV_TARGETS", "1")
    monkeypatch.delenv("SC_DATA_TARGETS", raising=False)
    row = {"id": "fixture", "app_id": "fixture", "kind": "api", "config": {"url": "https://hr.fixture.test/data"}}
    with pytest.raises(ValueError, match="地址|端口"):
        api_transport.client_for(row, headers={})


def test_database_local_certificate_exception_does_not_extend_the_general_address_policy():
    with pytest.raises(ValueError, match="连接目标"):
        targets.resolve_data_addresses("127.0.0.1")
    assert targets.resolve_data_addresses("127.0.0.1", allow_loopback=True) == ("127.0.0.1",)
