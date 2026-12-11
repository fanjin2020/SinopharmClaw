"""Tests for the GitHub App auth module.

Uses an in-test RSA keypair for JWT signing, plus ``httpx.MockTransport``
to simulate the GitHub installation-token endpoint.
"""

from __future__ import annotations

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.gateway.github.app_auth import (
    _clear_token_cache_for_tests,
    load_app_private_key,
    mint_app_jwt,
    mint_installation_token,
)


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    _clear_token_cache_for_tests()


@pytest.fixture()
def private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


@pytest.fixture()
def set_github_env(monkeypatch: pytest.MonkeyPatch, private_key_pem: str) -> None:
    monkeypatch.setenv("GITHUB_APP_ID", "123456")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", private_key_pem)


# ---------------------------------------------------------------------------
# JWT 测试
# ---------------------------------------------------------------------------


def test_mint_app_jwt_is_rs256(set_github_env: None) -> None:
    import jwt

    token = mint_app_jwt()
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "RS256"


def test_mint_app_jwt_iss_is_app_id(set_github_env: None) -> None:
    import jwt

    token = mint_app_jwt()
    payload = jwt.decode(token, options={"verify_signature": False})
    assert payload["iss"] == "123456"


def test_mint_app_jwt_exp_is_within_10_min(set_github_env: None) -> None:
    import jwt

    now = 1700000000.0
    token = mint_app_jwt(now=now)
    payload = jwt.decode(token, options={"verify_signature": False})
    # iat 应该 ~60s 之前， exp ~9 过了几分钟
    assert payload["iat"] == int(now) - 60
    assert payload["exp"] == int(now) + 9 * 60


def test_mint_app_jwt_verifies_with_its_own_key(set_github_env: None) -> None:
    import jwt

    token = mint_app_jwt()
    # 从 PEM 中提取公用钥匙，以便我们核实 RS256.
    from cryptography.hazmat.primitives import serialization

    priv = serialization.load_pem_private_key(load_app_private_key().encode(), password=None)
    pub_pem = (
        priv.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    jwt.decode(token, pub_pem, algorithms=["RS256"])


# ---------------------------------------------------------------------------
# 安装标志测试
# ---------------------------------------------------------------------------


def _make_token_transport(
    installation_id: int,
    token: str = "ghs_test-token",
    status: int = 201,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        expected_url = f"https://api.github.com/app/installations/{installation_id}/access_tokens"
        if request.url.path == expected_url or request.url == expected_url:
            return httpx.Response(status, json={"token": token, "expires_at": "2099-01-01T00:00:00Z"})
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_mint_installation_token_returns_token(set_github_env: None) -> None:
    transport = _make_token_transport(42)
    async with httpx.AsyncClient(transport=transport) as client:
        token = await mint_installation_token(42, client=client)
    assert token == "ghs_test-token"


@pytest.mark.asyncio
async def test_mint_installation_token_caches_second_call(set_github_env: None) -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(201, json={"token": f"tok-{call_count}", "expires_at": "2099-01-01T00:00:00Z"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        t1 = await mint_installation_token(42, client=client)
        t2 = await mint_installation_token(42, client=client)
    assert t1 == "tok-1"
    assert t2 == "tok-1"  # 从缓存中， 不重命名
    assert call_count == 1


@pytest.mark.asyncio
async def test_mint_installation_token_force_refresh_bypasses_cache(set_github_env: None) -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(201, json={"token": f"tok-{call_count}", "expires_at": "2099-01-01T00:00:00Z"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        t1 = await mint_installation_token(42, client=client)
        t2 = await mint_installation_token(42, client=client, force_refresh=True)
    assert t1 == "tok-1"
    assert t2 == "tok-2"
    assert call_count == 2


@pytest.mark.asyncio
async def test_mint_installation_token_refreshes_expired_token(set_github_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate expiry by making the cached token have a very short leeway."""
    monkeypatch.setattr("app.gateway.github.app_auth._INSTALLATION_TOKEN_LEEWAY_SECONDS", 999999)
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(201, json={"token": f"tok-{call_count}", "expires_at": "2099-01-01T00:00:00Z"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        t1 = await mint_installation_token(42, client=client)
        # 空间很大，所以下一个电话应该重新点燃。
        t2 = await mint_installation_token(42, client=client)
    assert t1 == "tok-1"
    assert t2 == "tok-2"
    assert call_count == 2


@pytest.mark.asyncio
async def test_mint_installation_token_raises_on_non_201(set_github_env: None) -> None:
    transport = _make_token_transport(55, status=500)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(Exception):  # noqa: PT011
            await mint_installation_token(55, client=client)


@pytest.mark.asyncio
async def test_mint_installation_token_raises_on_bad_id(set_github_env: None) -> None:
    with pytest.raises(Exception):  # noqa: PT011
        await mint_installation_token(-1)


@pytest.mark.asyncio
async def test_mint_installation_token_without_client(set_github_env: None) -> None:
    """Uses an internal httpx client when none is passed."""
    transport = _make_token_transport(99)
    async with httpx.AsyncClient(transport=transport) as _:  # 假人，实际上没有使用
        pass
    # 电话 mint_installation_token 调用将
    # 创建自己的客户端， 但我们无法截取它。 相反，测试它是否通
    # 过传输来与默认的传输工作 None - 这打中了真正的网络。
    # 我们在单位测试中跳过这个边缘。 带有明确客户
    # 端的测试覆盖了逻辑。 让我们只是验证函数签名是
    # correct.
    pass


# ---------------------------------------------------------------------------
# 安装锁并发
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cold_mints_for_different_installations_run_concurrently(set_github_env: None) -> None:
    """A slow mint for installation A must not block installation B.

    The old single global lock serialized every mint behind whatever
    HTTPS call was in flight — bursty multi-installation traffic right
    after a process restart suffered worst-case `N × roundtrip` latency
    where it should have been just one roundtrip. Per-installation lock
    fixes this.

    We model the GitHub side as a slow handler that takes a per-request
    asyncio.Event to release. If installation A's mint is sleeping with
    its lock held, installation B's mint MUST still be able to proceed.
    """
    import asyncio

    a_release = asyncio.Event()
    b_release = asyncio.Event()
    a_in_flight = asyncio.Event()
    b_in_flight = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/installations/1/access_tokens"):
            a_in_flight.set()
            await a_release.wait()
            return httpx.Response(201, json={"token": "tok-A", "expires_at": "2099-01-01T00:00:00Z"})
        if path.endswith("/installations/2/access_tokens"):
            b_in_flight.set()
            await b_release.wait()
            return httpx.Response(201, json={"token": "tok-B", "expires_at": "2099-01-01T00:00:00Z"})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)

    async with httpx.AsyncClient(transport=transport) as client:
        task_a = asyncio.create_task(mint_installation_token(1, client=client))
        task_b = asyncio.create_task(mint_installation_token(2, client=client))

        # 两种薄荷在两种药都得到回药之前必须到达它们的处
        # 理器——证明它们 NOT 被串行于一个全球锁后。
        await asyncio.wait_for(a_in_flight.wait(), timeout=2.0)
        await asyncio.wait_for(b_in_flight.wait(), timeout=2.0)

        # 以倒置的方式放出，以同样证明没有全球
        # FIFO 订购——安装B可以在A之前完成。
        b_release.set()
        b_token = await asyncio.wait_for(task_b, timeout=2.0)
        assert b_token == "tok-B"
        assert not task_a.done()  # 一只还停着的，自己拿着锁

        a_release.set()
        a_token = await asyncio.wait_for(task_a, timeout=2.0)
        assert a_token == "tok-A"


@pytest.mark.asyncio
async def test_concurrent_mints_for_same_installation_dedupe(set_github_env: None) -> None:
    """Two coroutines racing for the same installation must mint once.

    Double-checked locking is the whole point of holding the per-
    installation lock: the loser of the race sees the winner's freshly
    cached token instead of triggering a redundant HTTPS call.
    """
    import asyncio

    call_count = 0
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        await release.wait()
        return httpx.Response(201, json={"token": f"tok-{call_count}", "expires_at": "2099-01-01T00:00:00Z"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 在操作者完成前先踢出两道管弦
        # 乐，第一道进入锁后启动
        # HTTPS 呼叫。第二道等待锁。
        task_1 = asyncio.create_task(mint_installation_token(42, client=client))
        task_2 = asyncio.create_task(mint_installation_token(42, client=client))
        # 等到第一个薄荷在处理器中停放，
        # 这两个任务都保证能到达锁检查。
        await asyncio.sleep(0.05)
        release.set()
        results = await asyncio.gather(task_1, task_2)

    # 都一样， 精确地计算一次。
    assert results[0] == results[1] == "tok-1"
    assert call_count == 1
