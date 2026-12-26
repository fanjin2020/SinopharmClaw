"""Readiness probe helpers for the gateway health endpoints.

``GET /health`` stays a pure liveness signal: 200 whenever the process is up.
``GET /health/ready`` additionally probes the backends the gateway actually
depends on, so orchestrators (Docker healthchecks, Kubernetes probes) treat the
gateway as ready only when agent runs can be persisted and streamed. Three
probes gate the verdict and can be configured independently:

* the ORM engine behind ``database:`` (application repositories),
* the effective LangGraph checkpointer/Store backend - the legacy
  ``checkpointer:`` section when present, otherwise derived from ``database:``
  (memory/sqlite/postgres), and
* the stream bridge's external backend (Redis for ``stream_bridge.type:
  redis``). Its client connects lazily, so without this ping a gateway whose
  Redis is down starts, reports ready and then fails every run's publish.

A fourth probe is report-only: when ``sandbox.provisioner_url`` is set, the
provisioner's own unauthenticated ``GET /health`` is checked and its verdict
is included in the body, but it never flips the endpoint to 503. Every
replica shares one provisioner, so a blip there must not drain the service.

All probes run concurrently beneath a single endpoint-wide deadline
(:data:`_READINESS_DEADLINE_SECONDS`), so normal probe work completes within
one probe window rather than the sum of the budgets. A probe that overruns the
deadline fails alone; verdicts already collected are kept. Connection teardown
is ownership-critical and is drained to completion after cancellation, so a
stalled close may outlive the probe/deadline budget. Probe targets are
resolved once at startup from the same snapshot ``langgraph_runtime`` builds
its resources from and are stored on ``app.state``; probing a hot-reloaded
config instead could check a backend the running process is not using. A
process-local backend (``memory``) has nothing to probe and reports
``not_configured``; a startup target that cannot be resolved fails closed as
unreachable. Connection-opening probes are serialized behind strict
per-process gates, one per probe kind: the route is public through the
``/health`` auth prefix, so unlimited concurrent requests must never translate
into unlimited new PostgreSQL connections, Redis pool growth or a connection
flood at the provisioner.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import weakref
from collections.abc import Awaitable
from typing import TYPE_CHECKING

import httpx
from sqlalchemy import text

from sinopharm.persistence.engine import get_engine
from sinopharm.utils.file_io import await_drained

if TYPE_CHECKING:
    from sinopharm.config.app_config import AppConfig
    from sinopharm.config.checkpointer_config import CheckpointerConfig
    from sinopharm.runtime.stream_bridge import StreamBridge

logger = logging.getLogger(__name__)

# 连接/ 打开/ 清空工作在一次探针尝试中上方绑定。 清
# 理是所有权的关键: 一旦探针拥有连接， 即使超时， 关闭
# 也会被耗尽， 因此一个被停顿的倒地可能会超过这个约束。
_PROBE_TIMEOUT_SECONDS = 2.0

# 普通探测工作的全终点截止时间。 它们同时运行， 因此健
# 康的反应通常在一个探测窗口内完成。 额外比值吸收了调
# 度/取消的间接费用。 拥有的连接拆解被故意豁免:
# ``await_drained`` 推迟取消直到接近完成，
# 因此一个楔入的关闭可以超过这个截止时间， 同时保留
# 资源所有权。等待请求仍然在自己的截止日期前解答。
# 因此，兽医的超时应超过这个限度，
# 如果拆卸本身的摊子，仍可先发炮。
_READINESS_DEADLINE_SECONDS = 3.0

# ``app.state`` 属性，其中:func:
# `app.gateway.deps.langgraph_runtime` 记录起动的检查器/Store配置了探测目标。
READINESS_CHECKPOINTER_CONFIG_ATTR = "checkpointer_config"

# ``app.state`` 属性，其中:func:
# `app.gateway.deps.langgraph_runtime` 记录了起动后提供方基础 URL
# (未设置时为 ``None``. 溪桥不需要快照:单通本身活在"平地"上。
# ``app.state.stream_bridge``.
READINESS_PROVISIONER_URL_ATTR = "readiness_provisioner_url"

# 其 ``unreachable`` 判决将终点
# 翻到503. 提供商故意缺席:它被每份复制品共
# 享，因此其判决是信息化的，绝不能耗尽整个服务。
_GATING_PROBES = ("database", "checkpointer", "stream_bridge")

# 每个运行的事件环(每个工作进程生产过程一个门。每套测试环一门)是公开的，没有认证的 ``/health/ready``,所以一束雷电探测器——或攻击器——永远不能打开一个没有限
# 制的新连接:下面的每一个连接开口探测器都是通过门进行序列的,
# 将飞行中探测器连接限制在每道进程一个类型上。
# 门是每道类型而不是共享的，因此一个请求的探测
# 器仍然同时运行，终点期限也持续保持健康反应。
# 等待请求仍然在终点截止时间之前得到解答。
_PROBE_GATES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def _probe_gate(kind: str) -> asyncio.Lock:
    """Return the serialization gate for *kind* bound to the running loop."""
    loop = asyncio.get_running_loop()
    gates = _PROBE_GATES.get(loop)
    if gates is None:
        gates = {}
        _PROBE_GATES[loop] = gates
    gate = gates.get(kind)
    if gate is None:
        gate = asyncio.Lock()
        gates[kind] = gate
    return gate


# 每个探测器共享的结果词汇。
PROBE_OK = "ok"
PROBE_NOT_CONFIGURED = "not_configured"
PROBE_UNREACHABLE = "unreachable"


async def check_database_health() -> str:
    """Probe the persistence engine; return one of the PROBE_* values."""
    engine = get_engine()
    if engine is None:
        # 后端=记忆，或引擎尚未初
        # 始化:没有数据库可供探测。
        return PROBE_NOT_CONFIGURED
    try:
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception:
        logger.warning("Readiness database probe failed", exc_info=True)
        return PROBE_UNREACHABLE
    return PROBE_OK


def resolve_checkpointer_config(startup_config: AppConfig) -> CheckpointerConfig | None:
    """Resolve the checkpointer/Store backend bound to a startup config snapshot.

    Mirrors the runtime's own selection (the legacy ``checkpointer`` section
    first, otherwise derived from the unified ``database`` section), so the
    probe targets the exact backend ``langgraph_runtime`` built at startup -
    which can differ from the ORM ``database:`` backend and from a later,
    hot-reloaded config. Returns None when the config cannot be resolved;
    callers must treat that as a failure (unreachable), never as
    ``not_configured``.
    """
    from sinopharm.runtime.checkpointer.provider import _resolve_checkpointer_config

    try:
        return _resolve_checkpointer_config(startup_config)
    except Exception:
        logger.warning(
            "Readiness probe: unable to resolve the startup checkpointer config; failing closed",
            exc_info=True,
        )
        return None


def _sqlite_disk_uri(conn_str: str) -> str:
    """Return a non-creating (``mode=rw``) SQLite URI for a disk-backed database.

    Opening with ``mode=rw`` refuses to create a missing database file, so a
    readiness probe can never resurrect a checkpointer/Store file that was
    deleted or lost after startup - absence must surface as unreachable. The
    path is already absolute after
    ``sinopharm.runtime.store._sqlite_utils.resolve_sqlite_conn_str`` and is
    converted with ``Path.as_uri`` for correct percent-encoding.
    """
    return f"{pathlib.Path(conn_str).as_uri()}?mode=rw"


async def _probe_sqlite_backend(conn_string: str | None) -> str:
    """Probe a SQLite checkpointer/Store database with bounded open/query work.

    Disk-backed databases are opened non-creating (``mode=rw``): a missing
    file stays missing and fails the probe instead of being recreated empty.
    ``:memory:`` only exists inside the running process, so there is nothing
    external to probe and it reports ``not_configured`` like the memory
    backend. A connection string the runtime refuses (a SQLite ``file:`` URI)
    is unreachable.
    """
    try:
        import aiosqlite
    except ImportError:
        logger.error("Readiness probe: aiosqlite is not installed for the sqlite checkpointer backend")
        return PROBE_UNREACHABLE
    from sinopharm.runtime.store._sqlite_utils import resolve_sqlite_conn_str

    try:
        conn_str = resolve_sqlite_conn_str(conn_string or "store.db")
    except ValueError as exc:
        logger.error("Readiness probe: %s", exc)
        return PROBE_UNREACHABLE
    if conn_str == ":memory:":
        return PROBE_NOT_CONFIGURED
    try:
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
            connection = await aiosqlite.connect(_sqlite_disk_uri(conn_str), uri=True)
            try:
                await connection.execute("SELECT 1")
            finally:
                await await_drained(connection.close())
    except Exception:
        logger.warning("Readiness sqlite checkpointer probe failed", exc_info=True)
        return PROBE_UNREACHABLE
    return PROBE_OK


async def _probe_postgres_backend(conn_string: str, schema: str) -> str:
    """Probe PostgreSQL with bounded open/query work and drained connection teardown."""
    try:
        from psycopg import AsyncConnection
    except ImportError:
        logger.error("Readiness probe: psycopg is not installed for the postgres checkpointer backend")
        return PROBE_UNREACHABLE
    try:
        from sinopharm.persistence.postgres_schema import dsn_with_search_path

        dsn = dsn_with_search_path(conn_string, schema)
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
            connection = await AsyncConnection.connect(dsn, connect_timeout=int(_PROBE_TIMEOUT_SECONDS))
            try:
                async with connection.cursor() as cursor:
                    await cursor.execute("SELECT 1")
            finally:
                await await_drained(connection.close())
    except Exception:
        logger.warning("Readiness postgres checkpointer probe failed", exc_info=True)
        return PROBE_UNREACHABLE
    return PROBE_OK


async def _probe_checkpointer_backend(config: CheckpointerConfig) -> str:
    """Probe the LangGraph checkpointer/Store backend described by *config*.

    *config* is the startup-bound snapshot (see :func:`resolve_checkpointer_config`);
    an in-process memory backend has nothing external to probe. Probes that
    open a connection (sqlite file, postgres) are serialized so concurrent
    unauthenticated requests cannot exhaust the database's connections.
    """
    if config.type == "memory":
        # 进程后端:没有外部可探测的。
        return PROBE_NOT_CONFIGURED
    if config.type not in ("sqlite", "postgres"):
        logger.warning("Readiness probe: unknown checkpointer backend %r", config.type)
        return PROBE_UNREACHABLE
    async with _probe_gate("checkpointer"):
        if config.type == "sqlite":
            return await _probe_sqlite_backend(config.connection_string)
        if not config.connection_string:
            return PROBE_UNREACHABLE
        return await _probe_postgres_backend(config.connection_string, config.postgres_schema)


async def _probe_stream_bridge(bridge: StreamBridge | None) -> str:
    """Probe the stream bridge's external backend (Redis for the redis bridge).

    ``None`` fails closed: without a bridge no run can publish, stream or be
    cancelled across instances, so readiness must not be claimed. A
    process-local bridge (``supports_cross_process`` False) has nothing
    external to probe. Pings are serialized so unauthenticated probe traffic
    cannot grow the Redis connection pool; the bridge answers ``False`` for a
    backend-side failure and anything it raises counts the same way.
    """
    if bridge is None:
        logger.error("Readiness probe: no stream bridge recorded on app.state; failing closed")
        return PROBE_UNREACHABLE
    if not bridge.supports_cross_process:
        return PROBE_NOT_CONFIGURED
    async with _probe_gate("stream_bridge"):
        try:
            async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
                reachable = await bridge.ping()
        except Exception:
            logger.warning("Readiness stream bridge probe failed", exc_info=True)
            return PROBE_UNREACHABLE
    if not reachable:
        logger.warning("Readiness stream bridge probe: backend reported unreachable")
        return PROBE_UNREACHABLE
    return PROBE_OK


def resolve_provisioner_url(startup_config: AppConfig) -> str | None:
    """Return the provisioner base URL from the startup snapshot, or ``None``.

    ``sandbox`` is a startup-only section (the provider singleton is built
    once), so the probe target is pinned at startup like the checkpointer
    snapshot. ``provisioner_url`` is an ``extra="allow"`` key on
    ``SandboxConfig`` that only ``AioSandboxProvider`` consumes, not a declared
    field, hence the ``getattr`` access. Blank values mean "no provisioner".
    """
    sandbox = getattr(startup_config, "sandbox", None)
    url = getattr(sandbox, "provisioner_url", None) if sandbox is not None else None
    if not isinstance(url, str):
        return None
    normalized = url.strip().rstrip("/")
    return normalized or None


def _make_provisioner_client(provisioner_url: str) -> httpx.AsyncClient:
    """Build the short-lived client for one provisioner probe (replaced in tests).

    Proxy handling mirrors the provisioner-bound sandbox clients: a loopback,
    private, link-local or cluster-local address (``provisioner``,
    ``*.docker.internal``) is control-plane traffic and bypasses ``HTTP_PROXY``,
    while an external host keeps the environment's proxy settings. Unlike the
    requests-based sandbox calls, httpx does not honour CIDR entries in
    ``NO_PROXY``, so without this a private provisioner behind a proxy-only
    egress would be reported unreachable on every probe.
    """
    # 懒惰: 导入 aio_sandbox 包拉在整体中提供方堆栈。
    from sinopharm.community.aio_sandbox.backend import sandbox_http_trust_env

    return httpx.AsyncClient(timeout=_PROBE_TIMEOUT_SECONDS, trust_env=sandbox_http_trust_env(provisioner_url))


async def _probe_provisioner(provisioner_url: str | None) -> str:
    """Probe the sandbox provisioner's unauthenticated ``GET /health``.

    Report-only: :func:`readiness_payload` never degrades on this verdict,
    because every gateway replica shares one provisioner and a blip there
    must not drain the whole service. The probe is still serialized per
    process so public probe traffic cannot become a connection flood at the
    provisioner, and the per-probe budget bounds a hung connection.
    """
    if not provisioner_url:
        return PROBE_NOT_CONFIGURED
    async with _probe_gate("provisioner"):
        try:
            async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
                async with _make_provisioner_client(provisioner_url) as client:
                    response = await client.get(f"{provisioner_url}/health")
        except Exception:
            logger.warning("Readiness provisioner probe failed", exc_info=True)
            return PROBE_UNREACHABLE
    if response.status_code != 200:
        logger.warning("Readiness provisioner probe: HTTP %s from %s/health", response.status_code, provisioner_url)
        return PROBE_UNREACHABLE
    return PROBE_OK


async def _probe_inbox(service):
    if not service or not service.webhook_inbox or not service.get_status()["service_running"]:
        return PROBE_UNREACHABLE
    try:
        await service.webhook_inbox.check_storage()
        return PROBE_OK
    except Exception:
        return PROBE_UNREACHABLE


async def readiness_payload(
    checkpointer_config: CheckpointerConfig | None = None,
    *,
    stream_bridge: StreamBridge | None = None,
    provisioner_url: str | None = None,
    github_required: bool = False,
) -> tuple[int, dict[str, str]]:
    """Return the (status_code, body) pair served by ``GET /health/ready``.

    Probes the backends the gateway depends on: the ORM engine behind
    ``database:`` (repositories), the effective LangGraph checkpointer/Store
    backend (the legacy ``checkpointer:`` section, otherwise derived from
    ``database:``) and the stream bridge's external backend, plus the
    report-only provisioner check. The probes run concurrently beneath one
    endpoint-wide deadline, so normal probe work is bounded by the slowest
    single probe rather than their sum; a probe that overruns the deadline is
    the only one marked unreachable, so a wedged report-only probe cannot
    flip the endpoint through the deadline path. Connection teardown is
    drained after cancellation to preserve ownership and can therefore extend
    the in-flight request beyond that deadline if close itself stalls.

    ``checkpointer_config`` and ``provisioner_url`` are the startup snapshots
    recorded by ``langgraph_runtime`` and ``stream_bridge`` is the singleton
    it built; a ``None`` checkpointer snapshot or bridge fails closed as
    unreachable rather than reporting ready, while a ``None`` provisioner URL
    simply means none is configured. Each gating backend can be configured
    independently of the others, so an unreachable verdict on any of them
    degrades the endpoint.
    """

    async def _probe_engine() -> str:
        return await check_database_health()

    async def _probe_checkpointer() -> str:
        if checkpointer_config is None:
            # 失败时拒绝访问:没有启动的自定义，我们无法知
            # 道后端智能体运行使用什么，所以不能声称准备。
            logger.error("Readiness probe: no startup checkpointer config snapshot recorded; failing closed")
            return PROBE_UNREACHABLE
        return await _probe_checkpointer_backend(checkpointer_config)

    probes = {
        "database": _probe_engine(),
        "checkpointer": _probe_checkpointer(),
        "stream_bridge": _probe_stream_bridge(stream_bridge),
        "provisioner": _probe_provisioner(provisioner_url),
    }
    from app.channels.service import get_channel_service

    service = get_channel_service()
    if github_required or (service and service.is_channel_enabled("github")):
        probes["github_inbox"] = _probe_inbox(service)
    # 默认判定不可达，超时时保留每个已完成探测的独立结果。
    results = dict.fromkeys(probes, PROBE_UNREACHABLE)
    pending = set(probes)

    async def _record(name: str, probe: Awaitable[str]) -> None:
        results[name] = await probe
        pending.discard(name)

    try:
        async with asyncio.timeout(_READINESS_DEADLINE_SECONDS):
            await asyncio.gather(*(_record(name, probe) for name, probe in probes.items()))
    except TimeoutError:
        logger.error(
            "Readiness probes exceeded the %.1fs endpoint deadline; failing %s",
            _READINESS_DEADLINE_SECONDS,
            ", ".join(sorted(pending)),
        )
    degraded = any(results[name] == PROBE_UNREACHABLE for name in _GATING_PROBES) or results.get("github_inbox") == PROBE_UNREACHABLE
    payload = {
        "status": "degraded" if degraded else "ready",
        "service": "deer-flow-gateway",
        **results,
    }
    return (503 if degraded else 200, payload)
