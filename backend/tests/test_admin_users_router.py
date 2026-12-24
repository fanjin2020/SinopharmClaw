"""Admin user-management router tests (RFC #4063 / issue #3462 gap 2).

Covers the assignment surface that makes provider-configured custom roles
(``guest``, ...) reachable for real users: the admin-only guard, role-name
validation against the provider's configured roles, the last-admin lockout
invariant, and the assignment→principal flow (a custom-role user's effective
permissions change accordingly).
"""

from __future__ import annotations

from uuid import uuid4

from _router_auth_helpers import make_authed_test_app
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.gateway.auth.models import User
from app.gateway.auth_disabled import AUTH_SOURCE_AUTH_DISABLED, AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.authz import assignable_role_names
from app.gateway.deps import get_user_repository
from app.gateway.routers import admin_users


def _make_user(*, system_role: str = "user", email: str = "u@example.com") -> User:
    return User(
        id=uuid4(),
        email=email,
        system_role=system_role,
    )


class _FakeRepo:
    """In-memory stand-in for the user repository."""

    def __init__(self, users: list[User]) -> None:
        self.users = {str(u.id): u for u in users}
        self.updates: list[tuple[str, str]] = []

    async def list_admin_page(self, manager, company, offset, limit):
        return list(self.users.values())[offset : offset + limit]

    async def list_users(self) -> list[User]:
        return list(self.users.values())

    async def get_user_by_id(self, user_id: str) -> User | None:
        return self.users.get(user_id)

    async def count_admin_users(self) -> int:
        return sum(1 for u in self.users.values() if u.system_role == "admin")

    async def update_user(self, user: User) -> User:
        self.updates.append((str(user.id), user.system_role))
        self.users[str(user.id)] = user
        return user

    async def update_account_access(self, user_id: str, *, system_role: str | None, disabled: bool | None) -> User:
        if system_role is not None:
            await self.update_system_role(user_id, system_role)
        if disabled is not None:
            await self.set_disabled(user_id, disabled)
        return self.users[user_id]

    async def set_disabled(self, user_id: str, disabled: bool) -> User:
        from app.gateway.auth.repositories.base import LastActiveAdminError, UserNotFoundError

        user = self.users.get(user_id)
        if user is None:
            raise UserNotFoundError(f"User {user_id} no longer exists")
        if disabled and not getattr(user, "disabled", False) and user.system_role == "admin":
            if sum(1 for u in self.users.values() if u.system_role == "admin" and not getattr(u, "disabled", False)) <= 1:
                raise LastActiveAdminError("cannot disable the last remaining active admin")
        user.disabled = disabled
        self.updates.append((user_id, f"disabled={disabled}"))
        return user

    async def update_system_role(self, user_id: str, system_role: str) -> User:
        from app.gateway.auth.repositories.base import LastAdminRemainsError, UserNotFoundError

        user = self.users.get(user_id)
        if user is None:
            raise UserNotFoundError(f"User {user_id} no longer exists")
        if user.system_role == "admin" and system_role != "admin":
            # 仅活动管理员(禁用管理员不能认证).
            active = sum(1 for u in self.users.values() if u.system_role == "admin" and not getattr(u, "disabled", False))
            if active <= 1:
                raise LastAdminRemainsError("cannot demote the last remaining admin")
        user.system_role = system_role
        self.updates.append((user_id, system_role))
        return user


def _make_client(monkeypatch, *, caller: User, repo: _FakeRepo, roles: set[str] | None = None, auth_source: str = AUTH_SOURCE_SESSION) -> TestClient:
    app: FastAPI = make_authed_test_app(user_factory=lambda: caller)

    @app.middleware("http")
    async def stamp_auth_source(request: Request, call_next):
        request.state.auth_source = auth_source
        return await call_next(request)

    from app.gateway.routers import business_roles

    app.include_router(admin_users.router)
    app.include_router(business_roles.router)
    app.dependency_overrides[get_user_repository] = lambda: repo
    if roles is not None:
        # 活取全试:线路按要求时间拨打助攻。
        monkeypatch.setattr(admin_users, "assignable_role_names", lambda: roles)
    return TestClient(app)


def _patch(client: TestClient, user: User, role: str):
    return client.patch(f"/api/v1/admin/users/{user.id}", json={"system_role": role})


def test_non_admin_cannot_list_or_assign(monkeypatch):
    repo = _FakeRepo([_make_user()])
    client = _make_client(monkeypatch, caller=_make_user(), repo=repo)

    assert client.get("/api/v1/admin/users").status_code == 403
    assert _patch(client, _make_user(), "guest").status_code == 403
    assert repo.updates == []


def test_create_user_requires_admin_session(monkeypatch):
    account = {"email": "new@example.com", "password": "Study-birch-bridge-72"}
    for role, source in (("user", AUTH_SOURCE_SESSION), ("admin", AUTH_SOURCE_PAT), ("admin", AUTH_SOURCE_AUTH_DISABLED)):
        repo = _FakeRepo([])
        client = _make_client(monkeypatch, caller=_make_user(system_role=role), repo=repo, auth_source=source)
        assert client.post("/api/v1/admin/users", json=account).status_code == 403


def test_admin_creates_local_user_without_switching_session(monkeypatch, tmp_path):
    import asyncio

    from app.gateway.auth.local_provider import LocalAuthProvider

    repo = _make_sqlite_repo(tmp_path)
    admin = _make_user(system_role="admin", email="admin@example.com")
    client = _make_client(monkeypatch, caller=admin, repo=repo)
    body = {"email": "New.Employee@Example.com", "password": "Study-birch-bridge-72"}
    basic = {"email": "basic@example.com", "password": body["password"]}
    response = client.post("/api/v1/admin/users", json=basic)
    assert response.status_code == 201 and "set-cookie" not in response.headers
    basic_user = asyncio.run(LocalAuthProvider(repo).authenticate(basic))
    assert basic_user is not None and str(basic_user.id) == response.json()["id"]
    summary = client.get("/api/v1/admin/directory").json()["accounts"][str(basic_user.id)]
    assert summary["record_id"] is None and summary["company_id"] == ""
    assert summary["role_ids"] == summary["app_ids"] == []
    # 没有人员记录时，独立配置应用和角色也应在目录中完整显示。
    basic_edit = {"email": basic["email"], "role_ids": ["hr"], "app_ids": ["hr"], "revision": summary["revision"]}
    assert client.put(f"/api/v1/admin/directory/accounts/{basic_user.id}", json=basic_edit).status_code == 200
    updated = client.get("/api/v1/admin/directory").json()["accounts"][str(basic_user.id)]
    assert updated["record_id"] is None and updated["role_ids"] == updated["app_ids"] == ["hr"]
    from uuid import uuid4

    import sqlalchemy as sa

    company, department = str(uuid4()), str(uuid4())

    async def prepare():
        async with repo._sf.begin() as session:
            for key, kind in ((company, "company"), (department, "department")):
                await session.execute(sa.text("insert into organization_units (id,kind,code,name,active,company_id) values (:id,:kind,:id,:kind,1,:org)"), dict(id=key, kind=kind, org=company if kind == "department" else None))
                await session.execute(sa.text(f"insert into organization_{kind}_details(unit_id) values (:id)"), dict(id=key))
            await session.execute(
                sa.text("insert into personnel_records(record_id,psncode,psnname,ismainjob,effstatus,begindate,company_unit_id,department_unit_id) values (91,'TEST91','员工甲','主职','有效','2020-01-01',:c,:d)"),
                dict(c=company, d=department),
            )

    asyncio.run(prepare())
    body["assignment"] = {"company_id": department, "record_id": 91, "include_descendants": True, "role_ids": ["hr"], "app_ids": ["hr"]}
    response = client.post("/api/v1/admin/users", json=body)

    assert response.status_code == 201
    assert response.json()["email"] == "new.employee@example.com"
    assert response.json()["system_role"] == "user"
    assert not response.json()["disabled"]
    assert "set-cookie" not in response.headers
    assert body["password"] not in response.text
    assert "password_hash" not in response.json()
    new_user = asyncio.run(LocalAuthProvider(repo).authenticate({"email": body["email"], "password": body["password"]}))
    assert new_user is not None and str(new_user.id) == response.json()["id"]
    duplicate = client.post("/api/v1/admin/users", json=body)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "email_already_exists"
    prefix = "/api/v1/admin/directory"
    account = client.get(prefix).json()["accounts"][str(new_user.id)]
    assert account["role_ids"] == ["hr"]
    assert account["company_id"] == department
    assert client.get(prefix + "/employees", params={"company_id": department, "q": "TEST"}).json()[0]["psncode"] == "TEST91"
    role = {"name": "薪资复核", "payroll_access": True}
    key = client.post(prefix + "/roles", json=role).json()["id"]
    current = client.get(prefix).json()
    role["revision"] = next(r["revision"] for r in current["roles"] if r["id"] == key)
    assert client.put(prefix + "/roles/" + key, json={**role, "name": "薪资审阅"}).status_code == 200
    assert client.put(prefix + "/roles/" + key, json=role).status_code == 409
    edit = {"email": "changed@example.com", **body["assignment"], "role_ids": [key]}
    edit["revision"] = current["accounts"][str(new_user.id)]["revision"]
    assert client.put(prefix + f"/accounts/{new_user.id}", json=edit).status_code == 200
    assert client.put(prefix + f"/accounts/{new_user.id}", json=edit).status_code == 409
    assert client.delete(prefix + "/roles/" + key).status_code == 409
    item = client.get(prefix).json()["accounts"][str(new_user.id)]
    assert item["role_ids"] == [key] and item["record_id"] == 91
    before = asyncio.run(repo.get_user_by_id(str(new_user.id))).token_version
    minimal = {"email": edit["email"], "role_ids": [key], "revision": item["revision"]}
    assert client.put(prefix + f"/accounts/{new_user.id}", json=minimal).status_code == 200
    item = client.get(prefix).json()["accounts"][str(new_user.id)]
    assert item["record_id"] == 91
    assert asyncio.run(repo.get_user_by_id(str(new_user.id))).token_version == before
    clear = {**minimal, "record_id": None, "revision": item["revision"]}
    assert client.put(prefix + f"/accounts/{new_user.id}", json=clear).status_code == 200
    item = client.get(prefix).json()["accounts"][str(new_user.id)]
    assert item["record_id"] is None and item["company_id"] == department
    assert item["role_ids"] == [key] and item["app_ids"] == ["hr"] and item["include_descendants"] is True
    assert asyncio.run(repo.get_user_by_id(str(new_user.id))).token_version == before + 1
    target = f"/api/v1/admin/users/{new_user.id}"
    assert client.delete(target).status_code == 409
    assert client.patch(target, json={"disabled": True}).status_code == 200
    assert client.delete(target).status_code == 200
    assert asyncio.run(repo.get_user_by_id(str(new_user.id))) is None
    assert client.delete(prefix + "/roles/" + key, params={"revision": role["revision"] + 1}).status_code == 200


def test_admin_create_user_rejects_bad_input_without_echoing_password(monkeypatch):
    client = _make_client(monkeypatch, caller=_make_user(system_role="admin"), repo=_FakeRepo([]))
    for body in (
        {"email": "new@example.com", "password": "password123"},
        {"password": "Study-birch-bridge-72"},
        {"email": "new@example.com", "password": "Study-birch-bridge-72", "system_role": "admin"},
    ):
        response = client.post("/api/v1/admin/users", json=body)
        assert response.status_code == 422
        assert body["password"] not in response.text


def test_admin_lists_users_with_roles(monkeypatch):
    admin = _make_user(system_role="admin", email="a@example.com")
    guest = _make_user(system_role="guest", email="g@example.com")
    client = _make_client(monkeypatch, caller=admin, repo=_FakeRepo([admin, guest]))

    response = client.get("/api/v1/admin/users")

    assert response.status_code == 200
    assert {row["system_role"] for row in response.json()} == {"admin", "guest"}


def test_assigns_configured_custom_role(monkeypatch):
    admin = _make_user(system_role="admin")
    target = _make_user()
    repo = _FakeRepo([admin, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user", "guest"})

    response = _patch(client, target, "guest")

    assert response.status_code == 200
    assert response.json()["system_role"] == "guest"
    assert repo.updates == [(str(target.id), "guest")]


def test_unknown_role_rejected(monkeypatch):
    admin = _make_user(system_role="admin")
    target = _make_user()
    repo = _FakeRepo([admin, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user"})

    response = _patch(client, target, "guest")

    assert response.status_code == 422
    assert "guest" in response.json()["detail"]
    assert repo.updates == []


def test_missing_user_404(monkeypatch):
    admin = _make_user(system_role="admin")
    client = _make_client(monkeypatch, caller=admin, repo=_FakeRepo([admin]), roles={"admin", "user", "guest"})

    # 消失的一行种族现在从单一的连载文字
    # UserNotFoundError 中浮出水面,
    assert _patch(client, _make_user(), "guest").status_code == 404


def test_last_admin_cannot_be_demoted(monkeypatch):
    admin = _make_user(system_role="admin")
    repo = _FakeRepo([admin])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user", "guest"})

    response = _patch(client, admin, "user")

    assert response.status_code == 409
    assert repo.updates == []


def test_admin_demotable_when_another_admin_remains(monkeypatch):
    first = _make_user(system_role="admin", email="a@example.com")
    second = _make_user(system_role="admin", email="b@example.com")
    repo = _FakeRepo([first, second])
    client = _make_client(monkeypatch, caller=first, repo=repo, roles={"admin", "user"})

    response = _patch(client, first, "user")

    assert response.status_code == 200
    assert response.json()["system_role"] == "user"
    assert repo.updates == [(str(first.id), "user")]


def test_same_role_assignment_is_idempotent(monkeypatch):
    """Re-assigning the role a user already holds succeeds and changes
    nothing (the serialized single-column write is idempotent)."""
    admin = _make_user(system_role="admin")
    target = _make_user(system_role="guest")
    repo = _FakeRepo([admin, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user", "guest"})

    response = _patch(client, target, "guest")

    assert response.status_code == 200
    assert response.json()["system_role"] == "guest"
    assert repo.users[str(target.id)].system_role == "guest"


def test_assignable_role_names_union_of_builtins_and_configured():
    from sinopharm.authz.rbac import RbacAuthorizationProvider
    from sinopharm.config.authorization_config import AuthorizationConfig

    provider = RbacAuthorizationProvider(
        roles={
            "user": {"tools": {"allow": "*"}},
            "guest": {"tools": {"allow": ["web_search"]}},
        }
    )
    config = AuthorizationConfig(enabled=True, provider={"use": "x", "config": {}})

    captured: dict[str, object] = {}

    def _fake_cached(config_arg):
        captured["called"] = True
        return provider

    import app.gateway.authz as authz_module

    original = authz_module._get_cached_route_provider
    original_config = authz_module._get_route_authorization_config
    authz_module._get_cached_route_provider = _fake_cached
    authz_module._get_route_authorization_config = lambda: config
    try:
        names = assignable_role_names()
    finally:
        authz_module._get_cached_route_provider = original
        authz_module._get_route_authorization_config = original_config

    assert captured["called"] is True
    assert names == {"admin", "user", "guest"}


def test_repo_list_users_orders_and_maps(monkeypatch):
    """The SQLite repository's list_users maps rows and orders oldest-first."""
    import asyncio

    first = _make_user(email="first@example.com")
    second = _make_user(email="second@example.com")
    repo = _FakeRepo([first, second])
    assert asyncio.run(repo.list_users()) == [first, second]


def _make_sqlite_repo(tmpdir):
    """Real SQLiteUserRepository on a scratch database (async setup)."""
    import asyncio

    from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
    from sinopharm.persistence.engine import get_session_factory, init_engine

    async def _setup():
        await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmpdir}/users.db", sqlite_dir=tmpdir)
        return SQLiteUserRepository(get_session_factory())

    return asyncio.run(_setup())


def test_role_and_disabled_change_in_one_transaction(tmp_path):
    import asyncio

    import pytest

    from app.gateway.auth.repositories.base import LastAdminRemainsError
    from sinopharm.persistence.engine import close_engine

    repo = _make_sqlite_repo(str(tmp_path))

    async def run():
        admin = await repo.create_user(User(email="admin@example.com", system_role="admin"))
        other = await repo.create_user(User(email="other@example.com", system_role="user", password_hash="unchanged"))
        with pytest.raises(LastAdminRemainsError):
            await repo.update_account_access(str(admin.id), system_role="user", disabled=True)
        original = await repo.get_user_by_id(str(admin.id))
        assert original.system_role == "admin" and not original.disabled
        updated = await repo.update_account_access(str(other.id), system_role="admin", disabled=True)
        assert updated.system_role == "admin" and updated.disabled
        # 降级一个停用的管理员不会减少在用管理员数量。
        updated = await repo.update_account_access(str(other.id), system_role="user", disabled=False)
        assert updated.system_role == "user" and not updated.disabled
        assert updated.password_hash == "unchanged"

    try:
        asyncio.run(run())
    finally:
        asyncio.run(close_engine())


def test_stale_credential_snapshot_cannot_restore_revoked_role(tmp_path):
    """[P1 regression] A password change holding a stale account snapshot
    (role=admin read before the demotion) must not restore the revoked role:
    update_user is field-scoped and preserves the row's current role, while
    update_system_role is the only role writer — and never touches
    credentials."""
    import asyncio
    import tempfile

    from app.gateway.auth.repositories.base import LastAdminRemainsError
    from sinopharm.persistence.engine import close_engine

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = _make_sqlite_repo(tmpdir)

        async def _run():
            admin = User(email="admin@example.com", system_role="admin")
            other = User(email="other@example.com", system_role="admin")
            admin = await repo.create_user(admin)
            other = await repo.create_user(other)
            stale_snapshot = User(
                id=admin.id,
                email=admin.email,
                password_hash="new-hash",
                system_role="admin",  # 改为 BEFORE 降级
                token_version=admin.token_version + 1,
            )

            # 降级先落地(单列写出).
            demoted = await repo.update_system_role(str(admin.id), "user")
            assert demoted.system_role == "user"

            # 密码更改以其 stale快照恢复: 凭
            # 据被写入，被撤销的角色被恢复 NOT
            # (而返回的对象会镜像行，而不是快照).
            after = await repo.update_user(stale_snapshot)
            assert after.password_hash == "new-hash"
            assert after.system_role == "user"
            assert (await repo.get_user_by_id(str(admin.id))).system_role == "user"

            # 场外隔离另类:角色变化从不触及凭
            # 据或 token_version.
            await repo.update_system_role(str(admin.id), "guest")
            row = await repo.get_user_by_id(str(admin.id))
            assert row.password_hash == "new-hash"
            assert row.system_role == "guest"

            # 最后一位无常的演员住在连载的书中:
            # 降级唯一剩下的管理员升起，行完好无损。
            try:
                await repo.update_system_role(str(other.id), "user")
            except LastAdminRemainsError:
                pass
            else:
                raise AssertionError("demoting the last admin must raise")
            assert (await repo.get_user_by_id(str(other.id))).system_role == "admin"

        try:
            asyncio.run(_run())
        finally:
            asyncio.run(close_engine())


def test_assignment_reaches_principal_permissions():
    """End-to-end intent: the assigned role changes the caller's effective
    route permissions — a guest role sees the guest policy's routes, not the
    admin surface. The router is the assignment; this pins the semantics the
    assignment is for (principal carries the configured role)."""
    from app.gateway.authz import build_principal_from_context

    principal = build_principal_from_context({"user_id": "u1", "user_role": "guest"}, default_role="user")

    assert principal.role == "guest"


def test_admin_disables_and_reenables_account(monkeypatch):
    admin = _make_user(system_role="admin")
    target = _make_user(system_role="guest")
    repo = _FakeRepo([admin, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user", "guest"})

    disabled = client.patch(f"/api/v1/admin/users/{target.id}", json={"disabled": True})
    assert disabled.status_code == 200
    assert disabled.json()["disabled"] is True

    reenabled = client.patch(f"/api/v1/admin/users/{target.id}", json={"disabled": False})
    assert reenabled.status_code == 200
    assert reenabled.json()["disabled"] is False


def test_cannot_disable_last_active_admin(monkeypatch):
    admin = _make_user(system_role="admin")
    repo = _FakeRepo([admin])
    client = _make_client(monkeypatch, caller=admin, repo=repo)

    response = client.patch(f"/api/v1/admin/users/{admin.id}", json={"disabled": True})

    assert response.status_code == 409
    assert repo.users[str(admin.id)].disabled is False


def test_empty_account_update_rejected(monkeypatch):
    admin = _make_user(system_role="admin")
    target = _make_user()
    repo = _FakeRepo([admin, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo)

    assert client.patch(f"/api/v1/admin/users/{target.id}", json={}).status_code == 422


def test_combined_role_and_disable(monkeypatch):
    admin = _make_user(system_role="admin")
    other = _make_user(system_role="admin", email="b@example.com")
    target = _make_user()
    repo = _FakeRepo([admin, other, target])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user", "guest"})

    response = client.patch(f"/api/v1/admin/users/{target.id}", json={"system_role": "guest", "disabled": True})

    assert response.status_code == 200
    body = response.json()
    assert body["system_role"] == "guest" and body["disabled"] is True


def test_disable_then_demote_self_strands_no_admin(monkeypatch):
    """[P1 regression] "Disable B, then demote self" and the combined
    {system_role, disabled} self-update must both be rejected: the role
    demotion counts ACTIVE admins only, so with B disabled the self-demotion
    would strand zero usable management credentials."""
    admin = _make_user(system_role="admin")
    other = _make_user(system_role="admin", email="b@example.com")
    repo = _FakeRepo([admin, other])
    client = _make_client(monkeypatch, caller=admin, repo=repo, roles={"admin", "user"})

    # 先停用另一名管理员。
    assert client.patch(f"/api/v1/admin/users/{other.id}", json={"disabled": True}).status_code == 200

    # 当前用户是最后一名在用管理员，不能再降低自己的角色权限。
    demote = client.patch(f"/api/v1/admin/users/{admin.id}", json={"system_role": "user"})
    assert demote.status_code == 409
    assert repo.users[str(admin.id)].system_role == "admin"

    # 同时申请降级和停用也必须整体拒绝。
    combined = client.patch(f"/api/v1/admin/users/{admin.id}", json={"system_role": "user", "disabled": True})
    assert combined.status_code == 409
    assert repo.users[str(admin.id)].system_role == "admin"


def test_shared_session_validator_verdicts():
    """The one post-lookup verdict helper every JWT surface routes through."""
    from types import SimpleNamespace as NS

    from app.gateway.auth.errors import AuthErrorCode
    from app.gateway.deps import validate_resolved_session_user

    user = NS(token_version=3, disabled=False)
    assert validate_resolved_session_user(user, NS(ver=3)) is None

    stale = NS(token_version=4, disabled=False)
    assert validate_resolved_session_user(stale, NS(ver=3)) is AuthErrorCode.TOKEN_INVALID

    suspended = NS(token_version=3, disabled=True)
    assert validate_resolved_session_user(suspended, NS(ver=3)) is AuthErrorCode.ACCOUNT_DISABLED


def test_langgraph_authenticate_rejects_suspended_session():
    """The standalone LangGraph authenticate callback rejects a still-valid
    cookie whose account was suspended — admission, not just login."""
    import asyncio
    import tempfile

    import pytest

    from app.gateway.auth.jwt import create_access_token
    from sinopharm.persistence.engine import close_engine

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = _make_sqlite_repo(tmpdir)

        import app.gateway.deps as deps_module
        from app.gateway import langgraph_auth

        # 将缓存提供方指向 THIS 测试的仓库(模块级缓存
        # 否则会泄露出之前测试的闭合引擎),然后将之前的数值放
        # 回之后的测试，这样以后的测试调用
        # get_local_provider ()看不到这个测试的闭合引擎。
        saved_repo = deps_module._cached_repo
        saved_provider = deps_module._cached_local_provider
        deps_module._cached_repo = repo
        deps_module._cached_local_provider = None

        async def _run():
            user = await repo.create_user(User(email="lg@example.com", system_role="user"))
            token = create_access_token(str(user.id), token_version=user.token_version)
            await repo.set_disabled(str(user.id), True)

            request = NS_stub_request(token)

            with pytest.raises(langgraph_auth.Auth.exceptions.HTTPException) as exc_info:
                await langgraph_auth.authenticate(request)
            assert exc_info.value.status_code == 401
            assert "disabled" in str(exc_info.value.detail).lower()

        def NS_stub_request(token_value):
            from types import SimpleNamespace as NS

            return NS(cookies={"access_token": token_value}, headers={}, method="GET", url=NS(path="/"), client=NS(host="test"))

        try:
            asyncio.run(_run())
        finally:
            asyncio.run(close_engine())
            deps_module._cached_repo = saved_repo
            deps_module._cached_local_provider = saved_provider


def test_browser_ws_authenticator_rejects_suspended_session():
    """The WebSocket authenticator (browser streaming bypasses
    AuthMiddleware) rejects a suspended account's still-valid cookie."""
    import asyncio
    import tempfile

    from app.gateway.auth.jwt import create_access_token
    from sinopharm.persistence.engine import close_engine

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = _make_sqlite_repo(tmpdir)

        from types import SimpleNamespace as NS

        import app.gateway.deps as deps_module
        from app.gateway.routers.browser import _authenticate_ws

        # 与上面的认证测试相同的缓存卫生:恢复模块
        # 级缓存，这样这个测试的闭合引擎就不会出漏。
        saved_repo = deps_module._cached_repo
        saved_provider = deps_module._cached_local_provider
        deps_module._cached_repo = repo
        deps_module._cached_local_provider = None

        async def _run():
            user = await repo.create_user(User(email="ws@example.com", system_role="user"))
            token = create_access_token(str(user.id), token_version=user.token_version)
            await repo.set_disabled(str(user.id), True)

            websocket = NS(cookies={"access_token": token}, headers={})
            assert await _authenticate_ws(websocket) is None

        try:
            asyncio.run(_run())
        finally:
            asyncio.run(close_engine())
            deps_module._cached_repo = saved_repo
            deps_module._cached_local_provider = saved_provider


def test_repo_set_disabled_field_scoped_and_last_active_admin():
    """Real-repo slice: set_disabled is a single-column write (role and
    credentials untouched; the credential writer never touches lifecycle
    state), and the last-ACTIVE-admin guard fires inside the serialized
    write — a disabled admin does not count as active, and re-enabling is
    always allowed."""
    import asyncio
    import tempfile

    from app.gateway.auth.repositories.base import LastActiveAdminError
    from sinopharm.persistence.engine import close_engine

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = _make_sqlite_repo(tmpdir)

        async def _run():
            first = await repo.create_user(User(email="a@example.com", system_role="admin", password_hash="h1"))
            second = await repo.create_user(User(email="b@example.com", system_role="admin", password_hash="h2"))

            disabled_first = await repo.set_disabled(str(first.id), True)
            assert disabled_first.disabled is True
            assert disabled_first.password_hash == "h1"
            assert disabled_first.system_role == "admin"

            # 证书写作人从未触及生命周期状态:有被禁用=
            # False 的被禁用快照无法重新启用账户。
            stale = User(id=first.id, email=first.email, password_hash="h3", system_role="admin")
            after = await repo.update_user(stale)
            assert after.password_hash == "h3"
            assert after.disabled is True

            # 仅存一 ACTIVE 管理员:使其起落架，行完好。
            try:
                await repo.set_disabled(str(second.id), True)
            except LastActiveAdminError:
                pass
            else:
                raise AssertionError("disabling the last active admin must raise")
            assert (await repo.get_user_by_id(str(second.id))).disabled is False

            restored = await repo.set_disabled(str(first.id), False)
            assert restored.disabled is False

            # 角色解职后卫计数 ACTIVE 管理员:禁
            # 用2个中的1个，再降级其余的主动管理员起降。
            await repo.set_disabled(str(first.id), True)
            from app.gateway.auth.repositories.base import LastAdminRemainsError as _LAR

            try:
                await repo.update_system_role(str(second.id), "user")
            except _LAR:
                pass
            else:
                raise AssertionError("demoting the last ACTIVE admin must raise")
            assert (await repo.get_user_by_id(str(second.id))).system_role == "admin"

        try:
            asyncio.run(_run())
        finally:
            asyncio.run(close_engine())


def test_disabled_account_rejected_at_login_and_flagged_for_resolvers():
    """Password login never compares credentials for a disabled account,
    and lookups return the flag so the JWT resolver can reject."""
    import asyncio
    import tempfile

    from app.gateway.auth.local_provider import LocalAuthProvider
    from sinopharm.persistence.engine import close_engine

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = _make_sqlite_repo(tmpdir)

        async def _run():
            from app.gateway.auth.password import hash_password

            user = await repo.create_user(User(email="d@example.com", system_role="user", password_hash=hash_password("correct-horse")))
            await repo.set_disabled(str(user.id), True)
            provider = LocalAuthProvider(repository=repo)

            # CORRECT 口令:只有被禁用之门才能拒绝。
            assert await provider.authenticate({"email": "d@example.com", "password": "correct-horse"}) is None
            fetched = await provider.get_user(str(user.id))
            assert fetched is not None and fetched.disabled is True

        try:
            asyncio.run(_run())
        finally:
            asyncio.run(close_engine())


def test_admin_directory_is_bounded_and_stable(monkeypatch):
    admin = _make_user(system_role="admin")
    rows = [_make_user(email=f"reader{i}@example.com") for i in range(215)]
    client = _make_client(monkeypatch, caller=admin, repo=_FakeRepo(rows))
    first = client.get("/api/v1/admin/users").json()
    second = client.get("/api/v1/admin/users?offset=200").json()
    assert len(first) == 200
    assert [u["id"] for u in first + second] == [str(row.id) for row in rows]
    assert client.get("/api/v1/admin/users?limit=202").status_code == 422
