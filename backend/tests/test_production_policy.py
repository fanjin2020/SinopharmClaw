"""发布、启动、请求三个入口要遵守同一套生产限制。"""

import os
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request

from app.gateway.auth import config
from app.gateway.auth.session_cookie import resolve_session_cookie_policy
from app.gateway.csrf_middleware import auth_csrf_cookie_settings
from app.gateway.production import validate_runtime
from app.gateway.routers import github_webhooks

BYPASS = "SINOPHARM_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS"
HTTP = "SINOPHARM_AUTH_ALLOW_INSECURE_PERSISTENT_COOKIE"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for key in (BYPASS, HTTP, "SC_PRODUCTION", "ENVIRONMENT", "SINOPHARM_ENV", "SINOPHARM_AUTH_DISABLED", "GITHUB_WEBHOOK_SECRET", "AUTH_JWT_SECRET", "SINOPHARM_MULTI_INSTANCE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GATEWAY_WORKERS", "1")
    monkeypatch.setenv("SINOPHARM_INTERNAL_AUTH_TOKEN", "test-only")
    return SimpleNamespace(sandbox=SimpleNamespace(use="sandbox:RemoteProvider"))


def test_legacy_env_stops_startup_without_disclosing_values(monkeypatch, clean):
    monkeypatch.setenv("DEER_FLOW_CREDENTIALS_KEY", "legacy-value-that-must-stay-secret")

    with pytest.raises(ValueError, match="DEER_FLOW_CREDENTIALS_KEY") as caught:
        validate_runtime(clean)

    assert "legacy-value-that-must-stay-secret" not in str(caught.value)


@pytest.mark.parametrize(("key", "value"), [("SC_PRODUCTION", "1"), ("SC_PRODUCTION", "TRUE"), ("ENVIRONMENT", "production"), ("SINOPHARM_ENV", " Prod ")])
@pytest.mark.parametrize("flag", [BYPASS, HTTP])
def test_no_production_exceptions(monkeypatch, clean, key, value, flag):
    monkeypatch.setenv(key, value)
    validate_runtime(clean)
    monkeypatch.setenv(flag, " Yes ")
    assert not github_webhooks.is_route_enabled()
    with pytest.raises(ValueError, match=flag):
        validate_runtime(clean)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-only")
    assert github_webhooks.is_route_enabled()
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET")
    assert not github_webhooks._unverified_webhooks_allowed()


@pytest.mark.parametrize("host", ["localhost", "example.invalid"])
@pytest.mark.parametrize("remember", [True, False])
def test_production_cookies(monkeypatch, host, remember):
    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv(HTTP, "1")
    monkeypatch.setattr(config, "_auth_config", config.AuthConfig(jwt_secret="test-only"))
    req = Request({"type": "http", "scheme": "http", "path": "/", "headers": [(b"host", host.encode())]})
    policy = resolve_session_cookie_policy(req, remember_me=remember)
    assert policy.secure and bool(policy.max_age) == remember
    assert auth_csrf_cookie_settings(req)[0]


@pytest.mark.parametrize("via_config", [True, False])
def test_shared_key_required_for_multi_instance(monkeypatch, clean, via_config):
    monkeypatch.setenv("SC_PRODUCTION", "1")
    if via_config:
        clean.deployment = SimpleNamespace(multi_instance=True)
    else:
        monkeypatch.setenv("SINOPHARM_MULTI_INSTANCE", "true")
    with pytest.raises(ValueError, match="AUTH_JWT_SECRET"):
        validate_runtime(clean)
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 48)
    monkeypatch.setattr(config, "_auth_config", None)
    validate_runtime(clean)


def test_production_gate_cannot_use_local_fallback(monkeypatch, clean):
    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setattr(config, "_auth_config", None)
    monkeypatch.setattr(config, "_load_or_create_secret", lambda: "single-instance-test-key")
    monkeypatch.setattr("sinopharm.env.load_selected_env_file", lambda: True)
    assert config.get_auth_config().jwt_secret == "single-instance-test-key"
    assert not os.environ.get("AUTH_JWT_SECRET")
    clean.deployment = SimpleNamespace(multi_instance=True)
    with pytest.raises(ValueError, match="AUTH_JWT_SECRET"):
        validate_runtime(clean)


def test_release_disallows_conflicting_flags():
    release = runpy.run_path(str(Path(__file__).resolve().parents[2] / "deploy/verify_release.py"))
    env = {"SC_PRODUCTION": "1", BYPASS: "true", HTTP: "on", "SINOPHARM_MULTI_INSTANCE": "1"}
    errors = release["verify"]({"services": {"gateway": {"environment": env}}})
    for key in (BYPASS, HTTP, "AUTH_JWT_SECRET"):
        assert any(key in error for error in errors)
