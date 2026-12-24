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
    assert admin_ops._mask_url("https://open.feishu.cn/open-apis/bot/v2/hook/abcdef123456") == "https://open.feishu.cn/***123456"
    feishu = admin_ops._build_webhook_payload("feishu", "漂移告警", "缺失 1 列")
    assert feishu["msg_type"] == "text"
    assert "漂移告警" in feishu["content"]["text"]

    wecom = admin_ops._build_webhook_payload("wecom", "漂移告警", "缺失 1 列")
    assert wecom["msgtype"] == "markdown"
    assert "### 漂移告警" in wecom["markdown"]["content"]


@pytest.mark.asyncio
async def test_update_alert_webhook_rejects_insecure_http(tmp_path, monkeypatch):
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    monkeypatch.setattr(admin_ops, "_alert_config_memory", None)
    monkeypatch.setattr(admin_ops.closing_cache, "_get_redis", lambda: None)

    with pytest.raises(admin_ops.HTTPException) as exc:
        await admin_ops.update_alert_webhook(
            admin_ops.AlertWebhookUpdate(enabled=True, channel="feishu", url="http://evil.example.com/hook")
        )
    assert exc.value.status_code == 400

    saved = await admin_ops.update_alert_webhook(
        admin_ops.AlertWebhookUpdate(enabled=True, channel="wecom", url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test123456")
    )
    assert saved["enabled"] is True
    assert saved["configured"] is True
    assert saved["channel"] == "wecom"
    assert "123456" in saved["masked_url"]
