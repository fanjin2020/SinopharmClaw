"""Integration tests for PAT authentication (#4849).

Covers credential precedence in AuthMiddleware, the CSRF boundary for
Bearer-authenticated requests and for the safe-method stream join (#5092),
scope intersection, PAT management routes, and the self-protection rules
(a PAT may not manage PATs or auth state).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

import deerflow.persistence.models  # noqa: F401  (register every table)
from app.gateway.auth_disabled import AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.auth_middleware import AuthMiddleware
from app.gateway.authz import require_cancel_permission_if
from app.gateway.csrf_middleware import CSRFMiddleware
from app.gateway.routers.auth import router as auth_router
from app.gateway.run_models import RunCreateRequest
from deerflow.config.authorization_config import AuthorizationConfig
from deerflow.persistence.base import Base
from deerflow.persistence.personal_access_tokens import PersonalAccessTokenRepository

TEST_JWT_SECRET = "test-pat-jwt-secret-0123456789abcdef"


class _FakeProvider:
    """Minimal LocalAuthProvider stand-in: resolves users by id."""

    def __init__(self, *users) -> None:
        self._users = {str(user.id): user for user in users}

    async def get_user(self, user_id: str):
        return self._users.get(str(user_id))


def _fake_user(user_id: str = "user-1", *, system_role: str = "user"):
    return SimpleNamespace(
        id=user_id,
        email=f"{user_id}@example.com",
        system_role=system_role,
        needs_setup=False,
        token_version=0,
        oauth_provider=None,
        password_hash=None,
    )


@pytest.fixture(autouse=True)
def _default_route_authorization_config(monkeypatch):
    monkeypatch.setattr(
        "app.gateway.authz._get_route_authorization_config",
        lambda: AuthorizationConfig(),
    )
    monkeypatch.setenv("DEER_FLOW_AUTH_DISABLED", "")
    from app.gateway.auth.config import AuthConfig, set_auth_config

    set_auth_config(AuthConfig(jwt_secret=TEST_JWT_SECRET, token_expiry_days=7))


def _make_pat_app(with_pat_repo: bool = True):
    app = FastAPI()
    # 生产订单: AuthMiddleware 先增加(内), CSRF 后增加(外).
    app.add_middleware(AuthMiddleware)
    app.add_middleware(CSRFMiddleware)
    app.include_router(auth_router)

    @app.get("/api/threads/whoami")
    async def whoami(request: Request):
        return {"user_id": str(request.state.user.id), "auth_source": request.state.auth_source}

    @app.get("/api/admin-check")
    async def admin_check(request: Request):
        from app.gateway.deps import is_admin_user

        return {"is_admin": await is_admin_user(request)}

    @app.post("/api/threads/{thread_id}/runs/stream")
    async def run_stream(request: Request):
        return {"ok": True, "permissions": list(request.state.auth.permissions)}

    @app.delete("/api/memory")
    async def memory_delete(request: Request):
        return {"deleted": True}

    @app.delete("/api/threads/{thread_id}")
    async def thread_delete(request: Request):
        return {"deleted": True}

    # 镜像真实的无国籍跑入点(routers/ runs.py
    # ),包括"@ require_permission "
    # 的装饰者，因此范围执行通过中相器的许可相交处进行端到端。
    from app.gateway.authz import require_permission

    @app.post("/api/runs/stream")
    @require_permission("runs", "create")
    async def stateless_run_stream(request: Request):
        return {"ok": True}

    # 镜像真实的取消- 当时的流入点( E)thread_runs.py
    # stream_existing_run: 运行:在装饰器上读取，加上真实的
    # 有条件运行:cancel检查处理器在应用时 `action` 已经设定。
    from app.gateway.routers.thread_runs import require_cancel_permission_when_action

    @app.post("/api/threads/{thread_id}/runs/{run_id}/stream")
    @require_permission("runs", "read")
    async def cancel_then_stream(thread_id: str, run_id: str, request: Request, action: str | None = None):
        require_cancel_permission_when_action(request, action)
        return {"ok": True}

    # 镜像真实 GET - 只加入表面 thread_runs.py
    # join_existing_run_stream:
    # 注册拒绝取消前会话所有权或运行检查动作的
    # 生产路线依赖，因此守护通过上面的生产中件命令来行使。
    from app.gateway.routers.thread_runs import _reject_get_stream_action

    @app.get(
        "/api/threads/{thread_id}/runs/{run_id}/stream",
        dependencies=[Depends(_reject_get_stream_action)],
    )
    @require_permission("runs", "read")
    async def join_stream(thread_id: str, run_id: str, request: Request):
        return {"ok": True}

    # 镜像真实的跑出-创造入站点 thread_runs.py / runs.py:
    # 运行:在装饰器上创建，加上适用于多任务突变策略的
    # start_run 被取消的可启动门。
    # RunCreateRequest 是模块级导入的—— FastAPI
    # 在延迟的注释评价下，针对模块全局解析正文说明。
    @app.post("/api/threads/{thread_id}/runs")
    @require_permission("runs", "create")
    async def create_run(thread_id: str, body: RunCreateRequest, request: Request):
        require_cancel_permission_if(request, body.multitask_strategy != "reject")
        return {"ok": True}

    return app


@pytest.fixture
def pat_env(tmp_path, monkeypatch):
    """Engine + PAT repo + patched user provider; returns (client, repo)."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/pats.db", poolclass=NullPool)
    asyncio.run(_create_tables(engine))
    repo = PersonalAccessTokenRepository(async_sessionmaker(engine, expire_on_commit=False))

    fake_provider = _FakeProvider(_fake_user("user-1"), _fake_user("user-2"), _fake_user("admin-1", system_role="admin"))
    monkeypatch.setattr("app.gateway.deps.get_local_provider", lambda: fake_provider)
    monkeypatch.setattr("app.gateway.routers.auth.get_local_provider", lambda: fake_provider)

    app = _make_pat_app()
    app.state.pat_repo = repo
    return app, repo, engine


async def _create_tables(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
def client(pat_env):
    app, repo, engine = pat_env
    with TestClient(app) as test_client:
        yield test_client
    asyncio.run(engine.dispose())


def _session_cookie(client: TestClient, user_id: str = "user-1", token_version: int = 0) -> str:
    from app.gateway.auth import create_access_token

    token = create_access_token(user_id, token_version=token_version)
    client.cookies.set("access_token", token)
    return token


def _create_pat(client: TestClient, *, name: str = "test-token", scopes: list[str] | None = None, user_id: str = "user-1", expires_in_days: int | None = None) -> dict:
    """Create a PAT via the management API with session auth + CSRF pair."""
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client, user_id=user_id)
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    payload = {"name": name, "scopes": scopes or ["runs:read", "threads:read"]}
    if expires_in_days is not None:
        payload["expires_in_days"] = expires_in_days
    response = client.post(
        "/api/v1/auth/pats",
        json=payload,
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["token"].startswith("dfp_")
    return payload


# 中件优先#4849分) 3分 QQ


def test_valid_pat_authenticates_without_cookie(client):
    created = _create_pat(client)
    client.cookies.clear()
    response = client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 200
    assert response.json() == {"user_id": "user-1", "auth_source": AUTH_SOURCE_PAT}


def test_invalid_bearer_never_falls_back_to_session_cookie(client):
    _session_cookie(client)  # 受害者会议出席并有效
    response = client.get("/api/threads/whoami", headers={"Authorization": "Bearer dfp_not-a-real-token"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token"


def test_non_bearer_authorization_scheme_is_rejected(client):
    _session_cookie(client)
    response = client.get("/api/threads/whoami", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert response.status_code == 401


def test_valid_pat_takes_precedence_over_session_cookie(client):
    created = _create_pat(client)  # 设置会话 cookie 也
    response = client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 200
    assert response.json()["auth_source"] == AUTH_SOURCE_PAT


def test_no_bearer_header_keeps_session_behavior(client):
    _session_cookie(client)
    response = client.get("/api/threads/whoami")
    assert response.status_code == 200
    assert response.json()["auth_source"] == AUTH_SOURCE_SESSION


def test_revoked_pat_is_rejected_immediately(client):
    created = _create_pat(client)
    delete = client.delete(f"/api/v1/auth/pats/{created['id']}", headers={"X-CSRF-Token": client.cookies.get("csrf_token")})
    assert delete.status_code == 200, delete.text

    client.cookies.clear()
    response = client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 401


def test_pat_with_unresolvable_user_is_rejected(client, pat_env):
    app, repo, _engine = pat_env
    # 用户拥有的行提供方无法解析(已删除的用户).
    from app.gateway.auth.pat import generate_pat_token, pat_token_digest

    token = generate_pat_token()
    asyncio.run(repo.create(user_id="user-deleted", name="orphan", scopes=["runs:read"], token_digest=pat_token_digest(token)))
    client.cookies.clear()
    response = client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_pat_without_durable_store_is_rejected():
    from fastapi import FastAPI

    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/api/threads/whoami")
    async def whoami(request):  # pragma: no cover - never reached
        return {}

    with TestClient(app) as bare_client:
        response = bare_client.get("/api/threads/whoami", headers={"Authorization": "Bearer dfp_whatever"})
    assert response.status_code == 401


# 范围相交点


def test_pat_scopes_intersect_user_permissions(client):
    created = _create_pat(client, scopes=["runs:read"])
    client.cookies.clear()
    response = client.post("/api/threads/t1/runs/stream", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 200
    permissions = response.json()["permissions"]
    assert "runs:read" in permissions
    assert "runs:create" not in permissions
    assert "threads:read" not in permissions


# ── CSRF 防护（#4849 第 4 点） ──


def test_bearer_request_skips_double_submit(client):
    created = _create_pat(client)
    client.cookies.clear()  # 否 csrf_token cookie, no X- CSRF - 托肯页眉
    response = client.post("/api/threads/t1/runs/stream", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 200


def test_garbage_bearer_riding_cookie_dies_at_auth_not_csrf(client):
    _session_cookie(client)
    response = client.post("/api/threads/t1/runs/stream", headers={"Authorization": "Bearer garbage"})
    # 401 from AuthMiddleware (无效证书),而非403 from CSRF.
    assert response.status_code == 401


def test_empty_authorization_header_is_present_and_dies_at_auth_not_csrf(client):
    _session_cookie(client)
    response = client.post("/api/threads/t1/runs/stream", headers={"Authorization": ""})
    # 明确为空的页眉是当前但无效的: 相同的 401 来源于
    # AuthMiddleware 永远不要 CSRF 403.
    assert response.status_code == 401


def test_auth_endpoint_origin_check_not_bypassed_by_bearer(client):
    response = client.post(
        "/api/v1/auth/login/local",
        json={"email": "a@b.c", "password": "whatever1!"},
        headers={"Origin": "https://evil.example", "Authorization": "Bearer dfp_garbage"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site auth request denied."


def test_session_get_stream_action_dies_at_route_gate_not_csrf(client):
    """#5092 defence-in-depth, end-to-end through the production middleware
    order: SameSite=Lax still attaches the session cookie to a cross-site
    top-level GET, and CSRF exempts safe methods — so the route gate is the
    only thing standing between that navigation and a run cancel. An
    authenticated GET with ?action=interrupt is answered 405 + Allow: POST by
    the real _reject_get_stream_action dependency, while the same
    unauthenticated GET dies at AuthMiddleware's 401 before any route logic
    runs."""
    _session_cookie(client)
    denied = client.get("/api/threads/t1/runs/run-1/stream?action=interrupt")
    assert denied.status_code == 405
    assert denied.headers["allow"] == "POST"
    assert denied.json()["detail"] == "`action` is only supported on POST requests"

    client.cookies.clear()
    unauthed = client.get("/api/threads/t1/runs/run-1/stream?action=interrupt")
    assert unauthed.status_code == 401


# ── 管理路由和自我保护（#4849 第 6 点） ──


def test_create_returns_show_once_token_and_list_hides_it(client):
    created = _create_pat(client)
    listed = client.get("/api/v1/auth/pats")
    assert listed.status_code == 200
    entries = listed.json()
    assert [entry["id"] for entry in entries] == [created["id"]]
    assert "token" not in entries[0]
    assert "token_digest" not in entries[0]


def test_create_rejects_unknown_scope(client):
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client)
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    response = client.post("/api/v1/auth/pats", json={"name": "bad", "scopes": ["runs:write"]}, headers={CSRF_HEADER_NAME: csrf})
    assert response.status_code == 400
    assert "Unknown PAT scopes" in response.json()["detail"]


def test_create_rejects_whitespace_only_name(client):
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client)
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    for name in (" ", "\t\n"):
        response = client.post("/api/v1/auth/pats", json={"name": name, "scopes": ["runs:read"]}, headers={CSRF_HEADER_NAME: csrf})
        # 在象征性生成之前被请求验证拒绝(422).
        assert response.status_code == 422, name
        assert "non-whitespace" in response.text


def test_create_trims_surrounding_whitespace_in_name(client):
    created = _create_pat(client, name="  ci bot  ")
    assert created["name"] == "ci bot"


def test_revoke_is_scoped_to_owner(client):
    created = _create_pat(client, user_id="user-1")
    # 用户-2试图撤销用户-1的令牌。
    _session_cookie(client, user_id="user-2")
    from app.gateway.csrf_middleware import CSRF_HEADER_NAME

    response = client.delete(f"/api/v1/auth/pats/{created['id']}", headers={CSRF_HEADER_NAME: client.cookies.get("csrf_token")})
    assert response.status_code == 404


def test_pat_cannot_manage_pats(client):
    created = _create_pat(client)
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {created['token']}"}
    assert client.get("/api/v1/auth/pats", headers=headers).status_code == 403
    assert client.post("/api/v1/auth/pats", json={"name": "child", "scopes": ["runs:read"]}, headers=headers).status_code == 403
    assert client.delete(f"/api/v1/auth/pats/{created['id']}", headers=headers).status_code == 403


def test_pat_cannot_change_password(client):
    created = _create_pat(client)
    client.cookies.clear()
    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "x", "new_password": "Whatever123!"},
        headers={"Authorization": f"Bearer {created['token']}"},
    )
    assert response.status_code == 403
    # 默认- denty 路由政策在中间软件上
    # 阻挡请求， 在路由级会话只守护获得机会之前。
    # 403 无论是哪种方式都是安全属性。
    assert "pat" in response.json()["detail"].lower()


def test_successful_pat_auth_stamps_last_used(client, pat_env):
    _app, repo, _engine = pat_env
    created = _create_pat(client)
    client.cookies.clear()
    assert client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {created['token']}"}).status_code == 200

    records = asyncio.run(repo.list_for_user("user-1"))
    assert records[0]["last_used_at"] is not None


def test_expired_pat_rejected_at_middleware(client, pat_env):
    _app, repo, _engine = pat_env
    from app.gateway.auth.pat import generate_pat_token, pat_token_digest

    token = generate_pat_token()
    asyncio.run(
        repo.create(
            user_id="user-1",
            name="already-expired",
            scopes=["runs:read"],
            token_digest=pat_token_digest(token),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    client.cookies.clear()
    response = client.get("/api/threads/whoami", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_create_with_expiry_returns_expires_at(client):
    created = _create_pat(client, expires_in_days=30)
    assert created["expires_at"] is not None


def test_pat_never_carries_admin_capability_even_for_admin_owner(client):
    created = _create_pat(client, user_id="admin-1", scopes=["runs:read"])
    client.cookies.clear()
    # 路由级别默认-拒绝政策在路由运行前会阻挡
    # PAT;其内部的 is_admin_user
    # 警卫仍然作为没有中间软件的成分的深度防御。
    response = client.get("/api/admin-check", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 403

    # 控制:通过会话饼干进行同一管理者保持管理能力。
    _session_cookie(client, user_id="admin-1")
    control = client.get("/api/admin-check")
    assert control.status_code == 200
    assert control.json() == {"is_admin": True}


def test_pat_default_denied_on_route_outside_pat_policy(client):
    """P1 regression (#5041 review): a PAT holding every scope must not reach
    destructive routes that have no PAT policy — scope intersection only
    constrains @require_permission routes, so undecorated mutation routes
    would otherwise accept a runs:read-only token."""
    created = _create_pat(client, scopes=["threads:read", "threads:write", "threads:delete", "runs:create", "runs:read", "runs:cancel"])
    client.cookies.clear()
    response = client.delete("/api/memory", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 403
    assert "PAT" in response.json()["detail"]


def test_session_cookie_reaches_route_that_denies_pat(client):
    """The default-deny is PAT-specific: the same route stays open to the
    owning user's session cookie (PATs narrow, never widen, and never
    restrict the interactive path)."""
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client, user_id="user-1")
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    response = client.delete("/api/memory", headers={CSRF_HEADER_NAME: csrf})
    assert response.status_code == 200
    assert response.json() == {"deleted": True}


def test_pat_policy_allows_thread_lifecycle_routes(client):
    created = _create_pat(client, scopes=["threads:delete"])
    client.cookies.clear()
    response = client.delete("/api/threads/t1", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 200
    assert response.json() == {"deleted": True}


def test_pat_policy_does_not_pre_authorize_unimplemented_methods():
    """Route-policy regression (#5041 review): the allowlist must not admit
    methods the router does not implement. The Gateway has no GET collection
    route for /api/threads — pre-authorizing it would make a future GET
    collection route PAT-reachable without an explicit policy change."""
    from app.gateway.auth.pat import is_pat_allowed_route

    assert is_pat_allowed_route("POST", "/api/threads") is True
    assert is_pat_allowed_route("GET", "/api/threads") is False


def test_pat_runs_policy_admits_exactly_the_mounted_routes():
    """The runs subtree is enumerated, not wildcarded: every GET/POST route
    the thread_runs router actually implements is admitted (derived from the
    mounted router, not a hand-maintained list), routes in this router
    outside the runs subtree stay denied, and representative unimplemented
    neighbors — including the POST-only collection names on GET — are
    default-denied. A new route under /runs fails here until explicitly
    allowlisted; a removed one leaves a dead rule visible."""
    from fastapi.routing import APIRoute

    from app.gateway.auth.pat import is_pat_allowed_route
    from app.gateway.routers.thread_runs import router

    def concrete(path: str) -> str:
        return path.replace("{thread_id}", "t1").replace("{run_id}", "r1")

    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        path = concrete(route.path)
        under_runs = route.path.startswith("/api/threads/{thread_id}/runs")
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            admitted = is_pat_allowed_route(method, path)
            if under_runs:
                assert admitted, f"{method} {path} is implemented but PAT-denied"
            else:
                # /messages, /messages/page, /token-usage sit outside the runs
                # 树种和现在 PAT被拒于投票表层决
                # 定之外被封在这里如此扩大是自觉的编辑
                assert not admitted, f"{method} {path} is outside the PAT policy"

    for method, path in [
        ("GET", "/api/threads/t1/runs/stream"),
        ("GET", "/api/threads/t1/runs/wait"),
        ("GET", "/api/threads/t1/runs/regenerate"),
        ("GET", "/api/threads/t1/runs/edit-regenerate"),
        ("POST", "/api/threads/t1/runs/r1/messages"),
        ("DELETE", "/api/threads/t1/runs/r1"),
        ("POST", "/api/threads/t1/runs/summary"),
        ("GET", "/api/threads/t1/runs/r1/transfer"),
    ]:
        assert not is_pat_allowed_route(method, path), f"{method} {path} is not implemented and must stay denied"


def test_pat_projects_policy_admits_exactly_the_mounted_routes():
    """Projects subtree (and the thread move endpoint) follow the same
    enumerated-no-dead-methods discipline as the runs subtree: every
    method/path the projects router actually implements is admitted (derived
    from the mounted router, not a hand-maintained list), and deliberately
    unimplemented neighbors stay default-denied. A new projects route fails
    here until explicitly allowlisted; a removed one leaves a dead rule
    visible."""
    from fastapi.routing import APIRoute

    from app.gateway.auth.pat import is_pat_allowed_route
    from app.gateway.routers import project_documents, project_thread_files, projects, trash

    def concrete(path: str) -> str:
        return path.replace("{project_id}", "p1").replace("{document_id}", "d1").replace("{thread_id}", "t1")

    for router in (projects.router, project_documents.router, project_thread_files.router, trash.router):
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            path = concrete(route.path)
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                assert is_pat_allowed_route(method, path), f"{method} {path} is implemented but PAT-denied"

    # ``/config`` 是一字形的收集路径，不是项目id:
    # 被PATs持有项目所接纳:被读取，错误的方法默认被否认。
    assert is_pat_allowed_route("GET", "/api/projects/config") is True
    assert is_pat_allowed_route("POST", "/api/projects/config") is False
    assert is_pat_allowed_route("PUT", "/api/projects/config") is False
    for method, path in [
        ("PUT", "/api/projects"),
        ("DELETE", "/api/projects"),
        ("PUT", "/api/projects/p1"),
        ("GET", "/api/projects/p1/archive"),
        ("GET", "/api/projects/p1/restore"),
        ("POST", "/api/projects/p1/threads"),
        # 被必须保持默认-拒绝的文档-已存邻居:
        # 赤子项读取，收藏删除,Slic C路线的
        # 错误方法变体，和Slic D垃圾路线。
        ("GET", "/api/projects/p1/documents/d1"),
        ("POST", "/api/projects/p1/documents/d1"),
        ("PUT", "/api/projects/p1/documents"),
        ("DELETE", "/api/projects/p1/documents"),
        ("DELETE", "/api/projects/p1/documents/d1/content"),
        ("GET", "/api/projects/p1/documents/from-thread"),
        ("GET", "/api/projects/p1/documents/d1/attach-to-thread/t1"),
        ("POST", "/api/projects/p1/thread-files"),
        # 被必须保持默认-拒绝的倒数级邻居:
        # 上市时收集变异,Slices
        # D路线错误的变体，和赤倒倒数根。
        ("POST", "/api/trash/documents"),
        ("DELETE", "/api/trash/documents"),
        ("GET", "/api/trash/documents/d1/restore"),
        ("GET", "/api/trash/documents/d1/purge"),
        ("DELETE", "/api/trash/documents/d1"),
        ("GET", "/api/trash/purge"),
        ("DELETE", "/api/trash/purge"),
        ("GET", "/api/trash"),
    ]:
        assert not is_pat_allowed_route(method, path), f"{method} {path} is not implemented and must stay denied"

    # 会话移取 POST /api/threads/ {id} /move )
    # 被PATs 持有会话: write; 同一路径上的其他方法被拒绝。
    move_path = "/api/threads/6f1c2f0e-3b7a-4d2e-9c1a-2b5f0e8a1d3c/move"
    assert is_pat_allowed_route("POST", move_path) is True
    assert is_pat_allowed_route("GET", move_path) is False


def test_pat_scopes_enforced_on_stateless_run_entry(client):
    """Follow-up to the review's P1-1: the stateless run entrypoints now
    carry @require_permission("runs", "create"), so a threads:read-only PAT
    cannot start runs even though the route sits inside the PAT allowlist."""
    read_only = _create_pat(client, scopes=["threads:read"])
    client.cookies.clear()
    denied = client.post("/api/runs/stream", headers={"Authorization": f"Bearer {read_only['token']}"})
    assert denied.status_code == 403

    create_scope = _create_pat(client, scopes=["runs:create"])
    client.cookies.clear()
    allowed = client.post("/api/runs/stream", headers={"Authorization": f"Bearer {create_scope['token']}"})
    assert allowed.status_code == 200


def test_runs_read_only_pat_cannot_cancel_then_stream(client):
    """Review follow-up: cancel-then-stream (`?action=interrupt|rollback`) must
    require runs:cancel even though the route decorator gates at runs:read —
    otherwise a read-only PAT bypasses the separate cancel scope."""
    read_only = _create_pat(client, scopes=["runs:read"])
    client.cookies.clear()

    denied = client.post(
        "/api/threads/t1/runs/run-1/stream?action=interrupt",
        headers={"Authorization": f"Bearer {read_only['token']}"},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Permission denied: runs:cancel"

    # 没有动作的同一条路线是平
    # 流相接: 跑:读就足够了。
    join = client.post(
        "/api/threads/t1/runs/run-1/stream",
        headers={"Authorization": f"Bearer {read_only['token']}"},
    )
    assert join.status_code == 200

    cancel_scope = _create_pat(client, scopes=["runs:read", "runs:cancel"])
    client.cookies.clear()
    allowed = client.post(
        "/api/threads/t1/runs/run-1/stream?action=rollback",
        headers={"Authorization": f"Bearer {cancel_scope['token']}"},
    )
    assert allowed.status_code == 200

    # 会话呼叫者保留完整的权限集(配对为
    # CSRF 其饼干认证 POST 需要).
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client)
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    session_allowed = client.post(
        "/api/threads/t1/runs/run-1/stream?action=interrupt",
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert session_allowed.status_code == 200


def test_runs_create_only_pat_cannot_use_mutating_multitask_strategy(client):
    """Review round 5, P1-a: interrupt/rollback multitask strategies terminate
    an already-active run — runs:cancel capability, not runs:create — so a
    create-only PAT must be denied; "reject" (the default) stays within
    runs:create and must keep working."""
    create_only = _create_pat(client, scopes=["runs:create"])
    client.cookies.clear()

    for strategy in ("interrupt", "rollback"):
        denied = client.post(
            "/api/threads/t1/runs",
            headers={"Authorization": f"Bearer {create_only['token']}"},
            json={"multitask_strategy": strategy},
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["detail"] == "Permission denied: runs:cancel"

    # "拒绝"——明确并作为被省略的默认——不会
    # 触摸已存在的运行，并保留给只用于创建的证书。
    for body in ({"multitask_strategy": "reject"}, {}):
        allowed = client.post(
            "/api/threads/t1/runs",
            headers={"Authorization": f"Bearer {create_only['token']}"},
            json=body,
        )
        assert allowed.status_code == 200

    cancel_scope = _create_pat(client, scopes=["runs:create", "runs:cancel"])
    client.cookies.clear()
    privileged = client.post(
        "/api/threads/t1/runs",
        headers={"Authorization": f"Bearer {cancel_scope['token']}"},
        json={"multitask_strategy": "interrupt"},
    )
    assert privileged.status_code == 200

    # 会话呼叫者保留完整的权限集(配对为
    # CSRF 其饼干认证 POST 需要).
    from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

    _session_cookie(client)
    csrf = generate_csrf_token()
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    session_allowed = client.post(
        "/api/threads/t1/runs",
        headers={CSRF_HEADER_NAME: csrf},
        json={"multitask_strategy": "interrupt"},
    )
    assert session_allowed.status_code == 200


def test_start_run_gates_mutating_strategies_at_the_choke_point():
    """The strategy gate lives inside start_run itself — the single choke point
    every run-creation path (all five HTTP entrypoints plus internal
    launchers) flows through — so no entry point can bypass it. Mirrored
    routes prove the middleware path; this anchor proves the choke point."""
    import inspect

    from app.gateway.services import start_run

    source = inspect.getsource(start_run)
    assert "require_cancel_permission_if" in source
    assert "multitask_strategy" in source


def test_start_run_gate_denies_create_only_credential_behaviorally():
    """Behavioral pin on the real start_run (the mirror route and source
    anchor above prove wiring, but this drives the production choke point
    itself): a create-only auth context gets 403 for a mutating strategy,
    and the gate never misfires on "reject" — with no cancel permission at
    all, the call proceeds past the gate (failing later on missing test
    wiring, never with a permission 403)."""
    from fastapi import HTTPException

    from app.gateway.authz import AuthContext
    from app.gateway.run_models import RunCreateRequest
    from app.gateway.services import start_run

    def _request(permissions):
        return SimpleNamespace(state=SimpleNamespace(auth=AuthContext(user=SimpleNamespace(id="user-1"), permissions=permissions)))

    async def _denied():
        with pytest.raises(HTTPException) as exc:
            await start_run(RunCreateRequest(multitask_strategy="interrupt"), "t1", _request(["runs:create"]))
        return exc.value

    exc = asyncio.run(_denied())
    assert exc.status_code == 403
    assert exc.detail == "Permission denied: runs:cancel"

    async def _allowed_past_gate():
        try:
            await start_run(RunCreateRequest(), "t1", _request([]))
        except HTTPException as gate_misfire:
            pytest.fail(f"gate misfired on reject: {gate_misfire.status_code} {gate_misfire.detail}")
        except Exception:
            pass  # 预期会有电线故障通过大门——大门让其通过

    asyncio.run(_allowed_past_gate())


def test_auth_disabled_mode_ignores_bearer_header(monkeypatch, tmp_path):
    """DEER_FLOW_AUTH_DISABLED is an operator override of all authentication.

    A stray Authorization header (e.g. added by a proxy in front of an E2E
    sandbox) must not turn into a 401 in that mode.
    """
    monkeypatch.setattr("app.gateway.auth_middleware.is_auth_disabled", lambda: True)
    app = _make_pat_app()
    with TestClient(app) as disabled_client:
        response = disabled_client.get("/api/threads/whoami", headers={"Authorization": "Bearer dfp_garbage"})
    assert response.status_code == 200
    assert response.json()["auth_source"] == "auth_disabled"
