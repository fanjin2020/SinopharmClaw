"""Conformance tests for the shared request-path projection.

``app.gateway.request_path.get_request_route_path()`` exists to answer one
question: *which path string is Starlette's router matching right now?* Auth
and CSRF classify that value, so the security predicates and the dispatcher
must agree on it exactly. When they disagree, a route mounted under a
public-looking prefix can be classified public while the router dispatches to
a protected handler.

These tests pin the agreement itself rather than the mechanism that produces
it, so they stay meaningful whether the projection keeps delegating to
Starlette or is ever reimplemented. Nothing here asserts *how* the value is
computed -- only that middleware and router see the same string.
"""

import pytest
from fastapi import FastAPI
from starlette.requests import Request
from starlette.testclient import TestClient

from app.gateway.auth_middleware import AuthMiddleware
from app.gateway.csrf_middleware import CSRFMiddleware, is_auth_endpoint, should_check_csrf
from app.gateway.request_path import get_request_route_path
from sinopharm.config.authorization_config import AuthorizationConfig


@pytest.fixture(autouse=True)
def _default_route_authorization_config(monkeypatch):
    """Keep minimal middleware apps independent of a repository config.yaml."""
    monkeypatch.setattr(
        "app.gateway.authz._get_route_authorization_config",
        lambda: AuthorizationConfig(),
    )


@pytest.fixture(autouse=True)
def _auth_enabled(monkeypatch):
    """Every case here is about the enabled-auth path."""
    monkeypatch.delenv("SINOPHARM_AUTH_DISABLED", raising=False)


def _request(path: str, root_path: str = "", method: str = "GET") -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "root_path": root_path,
            "query_string": b"",
            "headers": [],
        }
    )


# 预测边缘案例


@pytest.mark.parametrize(
    ("path", "root_path", "expected"),
    [
        # 无挂载:原始路径 ASGI 已经是路由器匹配的路径。
        ("/api/models", "", "/api/models"),
        # 挂载: root_path 被剥去分界线。
        ("/prefix/api/models", "/prefix", "/api/models"),
        # 巢穴山积为 root_path;剥去全部。
        ("/outer/inner/health", "/outer/inner", "/health"),
        # 请求挂载本身。 路由器匹配空路径。
        ("/prefix", "/prefix", ""),
        # root_path 根本不是前缀--永远不脱。
        ("/other/models", "/prefix", "/other/models"),
        # 前缀相接的中段。 脱去这里会产生“
        # foo”, 路由器永远无法匹配的字符串。
        ("/apifoo/models", "/api", "/apifoo/models"),
        ("/apifoo", "/api", "/apifoo"),
    ],
)
def test_projection_strips_root_path_only_on_segment_boundaries(path: str, root_path: str, expected: str):
    assert get_request_route_path(_request(path, root_path)) == expected


# 与路由器达成协议。


def test_projection_matches_the_path_the_router_dispatched_on():
    """The middleware-visible string equals the route's declared path."""
    seen: dict[str, str] = {}

    child = FastAPI()

    @child.get("/health")
    async def health(request: Request):
        seen["projection"] = get_request_route_path(request)
        return {"ok": True}

    middle = FastAPI()
    middle.mount("/inner", child)
    parent = FastAPI()
    parent.mount("/outer", middle)

    assert TestClient(parent).get("/outer/inner/health").status_code == 200
    # 路由器与申报的 " /health " 相符，而不是同线道相匹配。
    assert seen["projection"] == "/health"


def test_public_route_stays_public_under_nested_mounts():
    """Availability direction: a mounted /health must not start 401-ing."""
    child = FastAPI()
    child.add_middleware(AuthMiddleware)

    @child.get("/health")
    async def health():
        return {"ok": True}

    middle = FastAPI()
    middle.mount("/inner", child)
    parent = FastAPI()
    parent.mount("/outer", middle)

    assert TestClient(parent).get("/outer/inner/health").status_code == 200


# ── 这些判断条件防止的绕过方式 ──


def test_mounting_under_a_public_prefix_does_not_expose_protected_routes():
    """Security direction: the mount prefix must not leak into classification.

    Classifying the raw wire path would see "/health/api/models", match the
    "/health" public prefix, and skip authentication entirely -- while the
    router dispatches to the protected "/api/models" handler.
    """
    child = FastAPI()
    child.add_middleware(AuthMiddleware)

    @child.get("/api/models")
    async def models():
        return {"models": []}

    parent = FastAPI()
    parent.mount("/health", child)

    assert TestClient(parent).get("/health/api/models").status_code == 401


def test_csrf_is_enforced_for_routes_mounted_under_the_webhook_prefix():
    """CSRF's webhook exemption keys off the projection, not the wire path."""
    child = FastAPI()
    child.add_middleware(CSRFMiddleware)

    @child.post("/action")
    async def action():
        return {"ok": True}

    parent = FastAPI()
    parent.mount("/api/webhooks", child)

    response = TestClient(parent).post("/api/webhooks/action")

    assert response.status_code == 403
    assert "CSRF token missing" in response.json()["detail"]


# ── CSRF 上游读取相同的投影


def test_csrf_exemptions_follow_the_projection():
    # 真正的宿主 Webhook:没有上山，免入。
    assert should_check_csrf(_request("/api/webhooks/github", method="POST")) is False
    # 同样的线道，但路由器在一挂载内与 " /github " 相匹配 --
    # -- 不是主机的 Webhook 名空间，因此 CSRF 仍然适用。
    assert should_check_csrf(_request("/api/webhooks/github", "/api/webhooks", method="POST")) is True


def test_auth_endpoint_detection_follows_the_projection():
    assert is_auth_endpoint(_request("/api/v1/auth/login/local", method="POST")) is True
    # 其前缀本身为认证命名空间的挂载:路由器匹配
    # " /local ",这不是主机的免责终点。
    assert is_auth_endpoint(_request("/api/v1/auth/login/local", "/api/v1/auth/login", method="POST")) is False
    # 请求挂载点本身。 路由器匹配空路径。
    assert is_auth_endpoint(_request("/api/v1/auth/login/local", "/api/v1/auth/login/local", method="POST")) is False
