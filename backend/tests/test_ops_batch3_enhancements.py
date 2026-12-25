import httpx
import pytest

from app.gateway.routers import admin_ops


def test_sso_status_detection(monkeypatch):
    monkeypatch.delenv("OIDC_ISSUER_URL", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("WECOM_CORP_ID", raising=False)
    monkeypatch.delenv("AUTH_OAUTH_GITHUB_CLIENT_ID", raising=False)
    monkeypatch.delenv("OAUTH_GITHUB_CLIENT_ID", raising=False)

    st = admin_ops._detect_sso_status()
    assert st["oidc_configured"] is False
    assert st["providers"] == []

    monkeypatch.setenv("OIDC_ISSUER_URL", "https://sso.sinopharm.example.com")
    monkeypatch.setenv("OIDC_CLIENT_ID", "sinopharm-claw")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_test")
    st2 = admin_ops._detect_sso_status()
    assert st2["oidc_configured"] is True
    assert "OIDC" in st2["providers"]
    assert "飞书" in st2["providers"]


def test_webhook_payload_formatting_and_masking():
    assert admin_ops._mask_url("https://open.feishu.cn/open-apis/bot/v2/hook/abcdef123456") == "https://open.feishu.cn/***"
    feishu = admin_ops._build_webhook_payload("feishu", "漂移告警", "缺失 1 列")
    assert feishu["msg_type"] == "text"
    assert "漂移告警" in feishu["content"]["text"]

    wecom = admin_ops._build_webhook_payload("wecom", "漂移告警", "缺失 1 列")
    assert wecom["msgtype"] == "markdown"
    assert "### 漂移告警" in wecom["markdown"]["content"]


@pytest.mark.asyncio
async def test_update_alert_webhook_rejects_insecure_http(tmp_path, monkeypatch):
    import socket
    from unittest.mock import AsyncMock

    monkeypatch.setattr(admin_ops.ops_delivery, "load", AsyncMock(return_value=None))
    monkeypatch.setattr(admin_ops.ops_delivery, "save", AsyncMock(side_effect=lambda cfg: cfg))
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr(admin_ops, "_alert_config_memory", None)
    monkeypatch.setattr(admin_ops.closing_cache, "_get_redis", lambda: None)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("101.226.103.60", 443))],
    )

    with pytest.raises(admin_ops.HTTPException) as exc:
        await admin_ops.update_alert_webhook(admin_ops.AlertWebhookUpdate(enabled=True, channel="feishu", url="http://evil.example.com/hook"))
    assert exc.value.status_code == 400

    saved = await admin_ops.update_alert_webhook(admin_ops.AlertWebhookUpdate(enabled=True, channel="wecom", url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test123456"))
    assert saved["enabled"] is True
    assert saved["configured"] is True
    assert saved["channel"] == "wecom"
    assert "123456" not in saved["masked_url"]


@pytest.mark.parametrize(("channel", "code", "expected"), [("feishu", {"code": 0}, True), ("feishu", {"code": 1}, False), ("wecom", {"errcode": 0}, True), ("wecom", {"errcode": 4}, False), ("feishu", [], False)])
def test_webhook_requires_business_acceptance(channel, code, expected):
    assert admin_ops._webhook_accepted(channel, httpx.Response(200, json=code)) is expected
    assert not admin_ops._webhook_accepted(channel, httpx.Response(500, json=code))


@pytest.mark.asyncio
async def test_unavailable_database_is_unhealthy(monkeypatch):
    def offline():
        raise RuntimeError("unavailable")

    monkeypatch.setattr(admin_ops.database, "require_session_factory", offline)
    assert await admin_ops._check_database_health() == {"backend": "unknown", "healthy": False}


@pytest.mark.asyncio
async def test_html_export_refuses_changed_authorization(monkeypatch):
    from types import SimpleNamespace

    from app.gateway.skill_studio import delivery

    def no_audit():
        pytest.fail("a denied export must not record delivery")

    monkeypatch.setattr(delivery, "session", no_audit)
    results = iter([{"proof": "receipt", "export_allowed": True, "cells": []}, {"proof": "receipt", "export_allowed": False}])

    async def refresh():
        return next(results)

    request = SimpleNamespace(format="html", proof="receipt", trial=SimpleNamespace(mode="live"))
    with pytest.raises(admin_ops.HTTPException) as exc:
        await delivery.download("user", "app", "key", 1, SimpleNamespace(title="Report"), request, refresh)
    assert exc.value.status_code == 403


def test_html_report_escapes_title_and_cells():
    from types import SimpleNamespace

    from app.gateway.skill_studio.delivery import render_briefing

    document = render_briefing(SimpleNamespace(title="<Example>"), 1, {"proof": "receipt", "cells": []})
    assert "&lt;Example&gt;" in document
    assert "<Example>" not in document


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8126/api/v1/health",
        "http://localhost:6379/",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://192.168.1.10/hook",
        "https://user:pass@open.feishu.cn/hook",
    ],
)
def test_webhook_ssrf_guard_blocks_internal_and_insecure_urls(monkeypatch, bad_url):
    from app.gateway.applications import ops_webhook

    monkeypatch.delenv("SC_OPS_WEBHOOK_ALLOW_HTTP_LOCALHOST", raising=False)
    with pytest.raises(admin_ops.HTTPException) as exc:
        ops_webhook.validate_webhook_url(bad_url)
    assert exc.value.status_code == 400


def test_webhook_ssrf_guard_blocks_domain_resolving_to_private_ip(monkeypatch):
    import socket

    from app.gateway.applications import ops_webhook

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))],
    )
    with pytest.raises(admin_ops.HTTPException) as exc:
        ops_webhook.validate_webhook_url("https://internal-alias.example.com/hook")
    assert exc.value.status_code == 400


def test_webhook_ssrf_guard_allows_local_http_only_with_explicit_flag(monkeypatch):
    from app.gateway.applications import ops_webhook

    monkeypatch.setenv("SC_OPS_WEBHOOK_ALLOW_HTTP_LOCALHOST", "1")
    ops_webhook.validate_webhook_url("http://127.0.0.1:9999/webhook")
