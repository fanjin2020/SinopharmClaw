"""Tests for MCP OAuth support."""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from deerflow.config.extensions_config import ExtensionsConfig, McpOAuthConfig
from deerflow.mcp.oauth import OAuthTokenManager, build_oauth_tool_interceptor, get_initial_oauth_headers


class _MockResponse:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _MockAsyncClient:
    def __init__(self, payload: dict[str, Any], post_calls: list[dict[str, Any]], **kwargs):
        self._payload = payload
        self._post_calls = post_calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url: str, data: dict[str, Any]):
        self._post_calls.append({"url": url, "data": data})
        return _MockResponse(self._payload)


def test_oauth_token_manager_fetches_and_caches_token(monkeypatch):
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "token-123",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )

    manager = OAuthTokenManager.from_extensions_config(config)

    first = asyncio.run(manager.get_authorization_header("secure-http"))
    second = asyncio.run(manager.get_authorization_header("secure-http"))

    assert first == "Bearer token-123"
    assert second == "Bearer token-123"
    assert len(post_calls) == 1
    assert post_calls[0]["url"] == "https://auth.example.com/oauth/token"
    assert post_calls[0]["data"]["grant_type"] == "client_credentials"


@pytest.fixture
def oauth_now(monkeypatch):
    now = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz):
            return now

    monkeypatch.setattr("deerflow.mcp.oauth.datetime", _FixedDatetime)
    return now


@pytest.mark.parametrize(
    "expires_in",
    [
        float("inf"),
        float("-inf"),
        float("nan"),
        1e30,
        10**30,
        pytest.param(86_400_000_000_000, id="rounded-timedelta-limit"),
        pytest.param(10**12, id="datetime-overflow"),
        "not-a-number",
    ],
)
def test_unusable_expires_in_falls_back_to_the_default_lifetime(monkeypatch, oauth_now, expires_in):
    """A malformed ``expires_in`` must not abort the token fetch.

    Cover conversion, ``timedelta`` construction and ``datetime`` addition:
    each can reject a lifetime that the token endpoint returns.
    """
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "token-123",
                "token_type": "Bearer",
                "expires_in": expires_in,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )
    manager = OAuthTokenManager.from_extensions_config(config)

    header = asyncio.run(manager.get_authorization_header("secure-http"))

    assert header == "Bearer token-123"
    token = manager._states["secure-http"].token
    assert token is not None
    assert token.expires_at == oauth_now + timedelta(hours=1)


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["below-limit", "at-limit", "above-limit"])
def test_expires_in_at_datetime_limit(monkeypatch, oauth_now, offset):
    # 整数分出保留了最后一个可以加成的整秒，而不用取入
    # timedelta.total_seconds ()的四舍五入。
    ceiling = (datetime.max.replace(tzinfo=UTC) - oauth_now) // timedelta(seconds=1)
    expires_in = ceiling + offset
    _token_endpoint_returns(monkeypatch, {"access_token": "token-123", "expires_in": expires_in})
    manager = OAuthTokenManager.from_extensions_config(_oauth_server_config())

    header = asyncio.run(manager.get_authorization_header("secure-http"))

    assert header == "Bearer token-123"
    token = manager._states["secure-http"].token
    assert token is not None
    expected_lifetime = 3600 if offset > 0 else expires_in
    assert token.expires_at == oauth_now + timedelta(seconds=expected_lifetime)


def test_oauth_extra_token_params_cannot_override_grant_type(monkeypatch):
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "token-123",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                        # 粗心的复制版从另一个 OAuth 配置。
                        "extra_token_params": {
                            "grant_type": "password",
                            "resource": "https://api.example.com",
                        },
                    },
                }
            }
        }
    )

    manager = OAuthTokenManager.from_extensions_config(config)

    asyncio.run(manager.get_authorization_header("secure-http"))

    # 保留 grant_type 必须战胜操作员
    # 提供的参数，所以发送给符号端点的值与下面选
    # 择的 client_credentials
    # 分支逻辑相符。其他扩展参数仍然通过不变。
    assert post_calls[0]["data"]["grant_type"] == "client_credentials"
    assert post_calls[0]["data"]["resource"] == "https://api.example.com"


def test_build_oauth_interceptor_injects_authorization_header(monkeypatch):
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "token-abc",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-sse": {
                    "enabled": True,
                    "type": "sse",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )

    interceptor = build_oauth_tool_interceptor(config)
    assert interceptor is not None

    class _Request:
        def __init__(self):
            self.server_name = "secure-sse"
            self.headers = {"X-Test": "1"}

        def override(self, **kwargs):
            updated = _Request()
            updated.server_name = self.server_name
            updated.headers = kwargs.get("headers")
            return updated

    captured: dict[str, Any] = {}

    async def _handler(request):
        captured["headers"] = request.headers
        return "ok"

    result = asyncio.run(interceptor(_Request(), _handler))

    assert result == "ok"
    assert captured["headers"]["Authorization"] == "Bearer token-abc"
    assert captured["headers"]["X-Test"] == "1"


def test_get_initial_oauth_headers(monkeypatch):
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "token-initial",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                },
                "no-oauth": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://example.com/mcp",
                },
            }
        }
    )

    headers = asyncio.run(get_initial_oauth_headers(config))

    assert headers == {"secure-http": "Bearer token-initial"}
    assert len(post_calls) == 1


def test_get_initial_oauth_headers_one_failing_server_does_not_drop_others(monkeypatch):
    """A single OAuth server whose token endpoint fails must not drop headers
    (and therefore tools) from healthy servers."""

    class _FailingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, data: dict[str, Any]):
            raise RuntimeError("token endpoint unreachable")

    class _OkClient:
        def __init__(self, post_calls: list[dict[str, Any]], **kwargs):
            self._post_calls = post_calls

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, data: dict[str, Any]):
            self._post_calls.append({"url": url, "data": data})
            return _MockResponse(
                payload={
                    "access_token": "token-ok",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            )

    ok_post_calls: list[dict[str, Any]] = []

    def _client_factory(**kwargs):
        # 第一个呼叫是针对失败的服务器，第二个是健康服务器，因为
        # OAuthTokenManager按命令("breaken-http
        # " < safe-http")重排了配置的服务器。
        if not hasattr(_client_factory, "_count"):
            _client_factory._count = 0  # type: ignore[attr-defined]
        _client_factory._count += 1  # type: ignore[attr-defined]
        if _client_factory._count == 1:  # type: ignore[attr-defined]
            return _FailingClient()
        return _OkClient(post_calls=ok_post_calls)

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "broken-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://broken.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.broken.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                },
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id-2",
                        "client_secret": "client-secret-2",
                    },
                },
            }
        }
    )

    headers = asyncio.run(get_initial_oauth_headers(config))

    # 健康服务器头必须还在。
    assert headers == {"secure-http": "Bearer token-ok"}
    assert len(ok_post_calls) == 1


def test_oauth_refresh_token_rotation_persists_rotated_value(monkeypatch):
    """When a provider rotates the refresh_token, _fetch_token must capture
    the new value so the next refresh uses it instead of the stale original."""
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "at-1",
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "rt-rotated-1",
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "rotating-srv": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "refresh_token",
                        "refresh_token": "rt-original-seed",
                    },
                }
            }
        }
    )

    manager = OAuthTokenManager.from_extensions_config(config)

    # 强迫 _is_expiring 选中要总是返回 True 所以我们就打 _fetch_token.
    monkeypatch.setattr(OAuthTokenManager, "_is_expiring", lambda self, token, oauth: True)

    first = asyncio.run(manager.get_authorization_header("rotating-srv"))
    assert first == "Bearer at-1"
    assert len(post_calls) == 1
    # 初召上出出原始种子相相。
    assert post_calls[0]["data"]["refresh_token"] == "rt-original-seed"

    # 二通呼号上，从一通响应中旋转出
    # refresh_token 的必须使用。
    second = asyncio.run(manager.get_authorization_header("rotating-srv"))
    assert second == "Bearer at-1"
    assert len(post_calls) == 2
    assert post_calls[1]["data"]["refresh_token"] == "rt-rotated-1"


def test_get_authorization_header_concurrent_threads_no_deadlock(monkeypatch):
    """Concurrent callers on different event loops/threads must not deadlock.

    The embedded/TUI sync tool-call path (``DeerFlowClient.stream()`` ->
    LangGraph's ``ToolNode._func`` -> a ``ThreadPoolExecutor`` ->
    ``deerflow.tools.sync.make_sync_tool_wrapper``'s per-call ``asyncio.run()``)
    invokes ``get_authorization_header`` from a fresh event loop on a fresh OS
    thread for every concurrent tool call. A per-server ``asyncio.Lock`` binds
    to whichever loop first contends on it; when a caller on a *different*
    loop later releases/wakes a waiter, it does so without
    ``call_soon_threadsafe``, so the waiting loop's selector is never woken
    and that caller hangs forever with no exception (a silent hang). A third
    concurrent caller instead hits a synchronous ``RuntimeError: ... is bound
    to a different event loop``. Both failure modes are reproducible with the
    old ``asyncio.Lock``-per-server implementation.

    This test uses a bounded thread-join timeout so that a regression back to
    the old behavior fails this test quickly instead of hanging the whole
    suite.
    """
    post_calls: list[dict[str, Any]] = []
    post_calls_guard = threading.Lock()
    holder_in_critical_section = threading.Event()

    class _SlowMockAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, data: dict[str, Any]):
            with post_calls_guard:
                post_calls.append({"url": url, "data": data})
            # 信号，这个呼叫在关键部分(锁被扣住),
            # 并短暂地停留在那里，这样另一个会话
            # 有时间达到自己的获取()和真正的竞争，
            # 而不是竞相也走一条没有中断的快道。
            holder_in_critical_section.set()
            await asyncio.sleep(0.3)
            return _MockResponse(
                {
                    "access_token": "concurrent-token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            )

    monkeypatch.setattr("httpx.AsyncClient", _SlowMockAsyncClient)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )

    manager = OAuthTokenManager.from_extensions_config(config)
    results: dict[str, Any] = {}

    def run_in_own_loop(name: str, wait_for_holder: bool) -> None:
        if wait_for_holder:
            # 仅从另一起会话确认为持有锁，
            # 保证这个呼叫会争辩，而不是
            # 竞相寻找没有中断的快道本身。
            assert holder_in_critical_section.wait(timeout=5), "holder thread never entered critical section"
        try:
            results[name] = asyncio.run(manager.get_authorization_header("secure-http"))
        except BaseException as exc:  # noqa: BLE001 - captured to assert absence below
            results[name] = exc

    threads = [
        threading.Thread(target=run_in_own_loop, args=("holder", False), name="holder", daemon=True),
        threading.Thread(target=run_in_own_loop, args=("waiter-1", True), name="waiter-1", daemon=True),
        threading.Thread(target=run_in_own_loop, args=("waiter-2", True), name="waiter-2", daemon=True),
    ]

    for t in threads:
        t.start()

    # 被约束的超时:在旧的倒数服务器 asyncio.Lock
    # 下，其中至少一个会话永远不会返回。 加入
    # 超时让一个回归永远无法挂起测试套房。它却很快失效。
    for t in threads:
        t.join(timeout=5)

    still_alive = [t.name for t in threads if t.is_alive()]
    assert not still_alive, f"deadlock: thread(s) still blocked after bounded timeout: {still_alive}"

    for name, result in results.items():
        assert not isinstance(result, BaseException), f"{name} raised instead of completing: {result!r}"
        assert result == "Bearer concurrent-token"

    # 减相必须保留:三个同时的呼叫者竞相为同一个(
    # 最初没有被标记)服务器出场，仍然只能执行
    # ONE 真正的令牌取回，而不是每个呼叫者一个。
    assert len(post_calls) == 1


def test_get_authorization_header_cancelled_while_waiting_does_not_leak_lock(monkeypatch):
    """A caller cancelled while waiting on the per-server lock must not leak it.

    ``get_authorization_header`` runs ``lock.acquire()`` on a real OS thread via
    ``asyncio.to_thread`` so a blocking wait never blocks the event loop. Once that
    thread has actually started running ``lock.acquire()``, Python cannot interrupt
    it: cancelling the *caller* only stops the caller from continuing, it does not
    stop the thread. If cancellation at that await let the thread go on to acquire
    the lock unobserved (nobody left holding a reference that will call
    ``release()`` for it), the lock would stay held forever and every subsequent
    call for this server would block permanently at the same line -- the very
    cross-thread deadlock this file's lock was introduced to fix, reintroduced via
    a different path.

    This test holds the per-server lock (simulating another in-flight caller),
    starts a second caller that has to wait for it, cancels that waiter while it
    is genuinely blocked in its executor thread, releases the original holder, and
    then asserts a third caller completes within a bounded timeout and performs
    exactly one token fetch. Every potentially-hanging await is wrapped in a
    bounded timeout so a regression fails this test quickly instead of hanging the
    suite.
    """
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(
            payload={
                "access_token": "after-cancel-token",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            post_calls=post_calls,
            **kwargs,
        )

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )

    manager = OAuthTokenManager.from_extensions_config(config)
    lock = manager._states["secure-http"].lock

    async def scenario() -> None:
        # 模拟另一个已经持有了per-server锁的飞
        # 行中呼叫器(未中断，因此此功能立即成功而无阻).
        lock.acquire()
        try:
            waiter = asyncio.create_task(manager.get_authorization_header("secure-http"))

            # 让服务员的 asyncio.to_thread
            # lock.acquire 实际安
            # 排到一个执行者身上会话，并在取消之前真正开
            # 始屏蔽真正的锁 -- -- 否则取消甚至
            # 可以在会话开始前降落，这不会使虫子运动。
            await asyncio.sleep(0.2)

            waiter.cancel()
            # 原持有者完成自己的工作并释放* 在*我们
            # 等待被取消的服务员之前:正确的固定必须使锁
            # 的最终获得屏蔽在这种Coroutine的
            # 取消后等待它实际降落，然后释放，所以等待被
            # 取消的服务员可以合法地屏蔽到锁被解开为止
            # 不管是哪种方式。
            lock.release()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiter, timeout=5)

            # 回归的症结:在bug下，服务员被抛弃的执行
            # 者会话继续用无人能及的状态获得锁来释放它，
            # 因此第三次通话会永远地阻断它。将它捆绑起来，
            # 这样回归就快失败了，而不是将测试本身挂起。
            third = await asyncio.wait_for(manager.get_authorization_header("secure-http"), timeout=5)
            assert third == "Bearer after-cancel-token"
        finally:
            # 测试安全网，独立于上述说法:在bug下，锁
            # 被永久锁上，背景线程(来自哪位呼叫者孤儿的
            # 获得最后降落)仍然停在*后来* 获得(),而
            # 现在它永远不会返回。 asyncio.run
            # ()自己被撕裂的一地一地一地线程加入,
            # 默认执行器在返回前就已创建， 因此， 留下会
            # 话将挂起此测试进程， 即使在上面的失败已经报
            # 告之后， 也会挂起。 将锁打开这里让任何这样
            # 的会话完成， 这样进程就可以退出。 一旦固定
            # 正确保持了锁的平衡， 则它就是一个禁用程序。
            if lock.locked():
                lock.release()

    asyncio.run(scenario())

    # 完全一个真正的代币取来:被取消的服务员必须永远不能到达
    # _fetch_token,所以第三个呼叫是唯一一个执行的。
    assert len(post_calls) == 1


@pytest.mark.parametrize("failure", ["cancel", "error"])
def test_failed_refresh_owner_allows_cross_loop_waiters_to_retry(monkeypatch, failure):
    """Pending callers on other loops elect one replacement after owner failure."""
    owner_entered = threading.Event()
    release_owner = threading.Event()
    retry_entered = threading.Event()
    release_retry = threading.Event()
    waiters_ready = [threading.Event(), threading.Event()]
    attempts = 0
    attempts_guard = threading.Lock()
    post_calls: list[dict[str, Any]] = []

    class HeldClient(_MockAsyncClient):
        async def post(self, url, data):
            nonlocal attempts
            with attempts_guard:
                attempts += 1
                attempt = attempts
            if attempt == 1:
                owner_entered.set()
                assert await asyncio.to_thread(release_owner.wait, 5), "test did not release owner"
                if failure == "cancel":
                    asyncio.current_task().cancel()
                    await asyncio.sleep(0)
                raise RuntimeError("first refresh failed")
            retry_entered.set()
            assert await asyncio.to_thread(release_retry.wait, 5), "test did not release retry"
            return await super().post(url, data)

    monkeypatch.setattr("httpx.AsyncClient", lambda **kwargs: HeldClient(payload={"access_token": "recovered-token", "expires_in": 3600}, post_calls=post_calls, **kwargs))
    manager = OAuthTokenManager({"secure-http": McpOAuthConfig(enabled=True, token_url="https://auth.example.com/token", client_id="client-id", client_secret="client-secret")})

    async def call(ready=None):
        request = asyncio.create_task(manager.get_authorization_header("secure-http"))
        if ready is not None:
            # 在原所有者持有时， 请求中止后运行。
            asyncio.get_running_loop().call_soon(ready.set)
        return await asyncio.wait_for(request, 5)

    with ThreadPoolExecutor(max_workers=3) as callers:
        owner = callers.submit(asyncio.run, call())
        try:
            assert owner_entered.wait(5), "owner did not start refresh"
            waiters = [callers.submit(asyncio.run, call(ready)) for ready in waiters_ready]
            for ready in waiters_ready:
                assert ready.wait(5), "waiter did not suspend its authorization request"
            assert attempts == 1
            release_owner.set()
            with pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError):
                owner.result(timeout=5)
            assert retry_entered.wait(5), "waiters did not retry refresh"
            assert attempts == 2
            release_retry.set()
            assert [waiter.result(timeout=5) for waiter in waiters] == ["Bearer recovered-token", "Bearer recovered-token"]
        finally:
            release_owner.set()
            release_retry.set()

    assert asyncio.run(manager.get_authorization_header("secure-http")) == "Bearer recovered-token"
    assert attempts == 2
    assert len(post_calls) == 1


# --- 无效的请求头值 ---
#
# 符号端点返回的不是这个过程的控制。 带新线的 access_token
# 或 token_type 到达h11, 其值随信
# 件中的全部值而上升， ToolErrorHandlingMiddleware
# 将信件复制成可显示的模型 ToolMessage。
# 所有这些信息都声称，信使从未出现在呼叫者所看到的中。


def _oauth_server_config() -> ExtensionsConfig:
    return ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "secure-http": {
                    "enabled": True,
                    "type": "http",
                    "url": "https://api.example.com/mcp",
                    "oauth": {
                        "enabled": True,
                        "token_url": "https://auth.example.com/oauth/token",
                        "grant_type": "client_credentials",
                        "client_id": "client-id",
                        "client_secret": "client-secret",
                    },
                }
            }
        }
    )


def _token_endpoint_returns(monkeypatch, payload: dict[str, Any]) -> list[dict[str, Any]]:
    post_calls: list[dict[str, Any]] = []

    def _client_factory(*args, **kwargs):
        return _MockAsyncClient(payload=payload, post_calls=post_calls, **kwargs)

    monkeypatch.setattr("httpx.AsyncClient", _client_factory)
    return post_calls


@pytest.mark.parametrize(
    ("payload", "secret"),
    [
        (
            {"access_token": "oauth-secret-123\n", "token_type": "Bearer", "expires_in": 3600},
            "oauth-secret-123",
        ),
        (
            {"access_token": "oauth-secret-456", "token_type": "Bearer\r", "expires_in": 3600},
            "oauth-secret-456",
        ),
        (
            {"access_token": "oauth-secret-caf\u00e9", "token_type": "Bearer", "expires_in": 3600},
            "oauth-secret-caf\u00e9",
        ),
        (
            {"access_token": "oauth-secret-789 ", "token_type": "Bearer", "expires_in": 3600},
            "oauth-secret-789",
        ),
    ],
    ids=["trailing-newline", "cr-in-token-type", "non-ascii", "trailing-space"],
)
def test_illegal_oauth_token_is_denied_without_leaking(monkeypatch, payload, secret):
    _token_endpoint_returns(monkeypatch, payload)
    manager = OAuthTokenManager.from_extensions_config(_oauth_server_config())

    with pytest.raises(ValueError) as excinfo:
        asyncio.run(manager.get_authorization_header("secure-http"))

    message = str(excinfo.value)
    assert secret not in message
    assert "secure-http" in message


def test_oauth_token_kept_legal_by_the_space_after_token_type_is_accepted(monkeypatch):
    # 渲染值是边界，而不是两个字段的自取:这个
    # access_token 带有正白空间，
    # 运输系统一旦遵循了"Bearer",就
    # 容忍它。拒绝它会拒绝服务器会接受的标志。
    _token_endpoint_returns(monkeypatch, {"access_token": " leading-space-token", "token_type": "Bearer", "expires_in": 3600})
    manager = OAuthTokenManager.from_extensions_config(_oauth_server_config())

    assert asyncio.run(manager.get_authorization_header("secure-http")) == "Bearer  leading-space-token"


def test_oauth_interceptor_denies_illegal_token_without_calling_the_handler(monkeypatch):
    _token_endpoint_returns(monkeypatch, {"access_token": "oauth-secret-abc\n", "token_type": "Bearer", "expires_in": 3600})
    config = _oauth_server_config()
    interceptor = build_oauth_tool_interceptor(config)
    assert interceptor is not None

    class _Request:
        server_name = "secure-http"
        headers: dict[str, str] = {}

        def override(self, **kwargs):  # pragma: no cover - denied before reached
            raise AssertionError("the request must never be forwarded with an illegal token")

    handler_calls: list[Any] = []

    async def _handler(request):  # pragma: no cover - denied before reached
        handler_calls.append(request)
        return "ok"

    with pytest.raises(ValueError) as excinfo:
        asyncio.run(interceptor(_Request(), _handler))

    assert "oauth-secret-abc" not in str(excinfo.value)
    assert handler_calls == []


def test_initial_oauth_headers_skips_server_with_illegal_token(monkeypatch, caplog):
    _token_endpoint_returns(monkeypatch, {"access_token": "oauth-secret-xyz\n", "token_type": "Bearer", "expires_in": 3600})
    config = _oauth_server_config()

    with caplog.at_level(logging.WARNING, logger="deerflow.mcp.oauth"):
        headers = asyncio.run(get_initial_oauth_headers(config))

    # 完全没有头条，而是一个被打坏的:连接之后在
    # 服务器上失败认证，这对指使牌没有任何说明。
    assert headers == {}
    assert "oauth-secret-xyz" not in caplog.text
