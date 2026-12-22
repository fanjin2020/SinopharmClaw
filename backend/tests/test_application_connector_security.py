import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.gateway.applications import api_catalog, api_transport, catalog, execute, targets
from app.gateway.data_sources import database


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


def test_both_tls_entrypoints_verify_the_database_service_name():
    address = "192.0.2.10"
    context = database.connection_tls(address, "db.example.test")
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    assert context.wrap_bio(incoming, outgoing, server_hostname=address).server_hostname == "db.example.test"
    client, server = socket.socketpair()
    with client, server, context.wrap_socket(client, server_hostname=address, do_handshake_on_connect=False) as stream:
        assert stream.server_hostname == "db.example.test"
        assert stream.context.check_hostname and stream.context.verify_mode == ssl.CERT_REQUIRED


def test_oracle_socket_uses_original_identity_when_driver_omits_sni(monkeypatch):
    from app.gateway.applications.connectors import driver_settings

    monkeypatch.delenv("SC_ORACLE_TLS_DN", raising=False)
    cfg = dict(connection="oracle", host="db.example.test", port=2484, username="readonly", database="service")
    url, options, _ = driver_settings(cfg, "fixture", address="192.0.2.10")
    assert url.host == "192.0.2.10" and options["protocol"] == "tcps"
    context = options["ssl_context"]
    # 模拟驱动正常选择的 TLS 配置。真正创建 SSL 流时仍按业务域名校验证书。
    context.check_hostname = False
    wrapped = context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO())
    assert wrapped.server_hostname == cfg["host"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


def test_tls_socket_preserves_certificate_san_over_local_pair(tmp_path):
    service = "db.example.test"
    address = "192.0.2.10"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, service)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .issuer_name(name)
        .subject_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=10))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(service)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    cert_file, key_file = tmp_path / "server.pem", tmp_path / "server.key"
    cert_file.write_bytes(pem)
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_file, key_file)
    client_context = database.connection_tls(address, service, cadata=pem.decode("ascii"))
    client, server = socket.socketpair()
    with client, server, ThreadPoolExecutor(max_workers=1) as pool:
        client.settimeout(5)
        server.settimeout(5)

        def send():
            with server_context.wrap_socket(server, server_side=True) as peer:
                peer.sendall(b"ok")

        result = pool.submit(send)
        with client_context.wrap_socket(client, server_hostname=address) as peer:
            assert peer.recv(2) == b"ok"
        result.result(timeout=5)
