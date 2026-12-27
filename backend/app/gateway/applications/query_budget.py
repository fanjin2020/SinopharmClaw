"""应用取数准入。SQL 连接与 API 分页共享网关进程的预算。"""

import asyncio
import logging
import os
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from math import ceil
from time import monotonic
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy.ext.compiler import compiles

from app.data_targets import normalize_host

logger = logging.getLogger(__name__)


@dataclass
class ReadMeasurements:
    """只记录本轮业务 SQL 和数据分页的耗时，不保留参数、响应或地址。"""

    durations: list[float] = field(default_factory=list)

    @property
    def requests(self):
        return len(self.durations)

    @property
    def p95_ms(self):
        return round(sorted(self.durations)[ceil(self.requests * 0.95) - 1], 2) if self.requests else 0


_reads: ContextVar[ReadMeasurements | None] = ContextVar("report_reads", default=None)


@contextmanager
def measure_reads():
    measured = ReadMeasurements()
    token = _reads.set(measured)
    try:
        yield measured
    finally:
        _reads.reset(token)


def record_read(start):
    if (measured := _reads.get()) is not None:
        measured.durations.append((monotonic() - start) * 1000)


def _setting(name, default, minimum=1, maximum=1000):
    raw = os.getenv("SC_QUERY_" + name)
    if raw is None:
        return default
    if raw.isascii() and raw.isdecimal() and len(raw) <= 8:
        value = int(raw)
        if minimum <= value <= maximum:
            return value
    raise ValueError("应用查询预算配置无效：" + name)


@dataclass(frozen=True)
class Limits:
    total: int
    application: int
    source: int
    queue: int
    wait_ms: int
    execution_ms: int
    slow_ms: int


def _limits():
    return Limits(
        _setting("TOTAL", 12),
        _setting("PER_APP", 4),
        _setting("PER_SOURCE", 3),
        _setting("QUEUE", 24, 0),
        _setting("WAIT_MS", 1500, maximum=60_000),
        _setting("EXECUTION_MS", 15000, maximum=120_000),
        _setting("SLOW_MS", 1000, maximum=120_000),
    )


def source_key(row):
    """同一配置地址跨应用共用容量。按地址和端口汇总同一服务的库与接口。"""
    cfg = row["config"]
    if row.get("kind") != "database" and cfg.get("url"):
        endpoint = urlsplit(cfg["url"])
        return ("http", normalize_host(endpoint.hostname).rstrip("."), endpoint.port or (443 if endpoint.scheme == "https" else 80))
    if cfg.get("host") and cfg.get("port"):
        return ("sql", normalize_host(cfg["host"]).rstrip("."), cfg["port"])
    return ("registered", cfg.get("connection") or row.get("id", "unknown"))


class BudgetError(TimeoutError):
    """沿用现有超时处理，保留可安全呈现的准入原因。"""


@dataclass
class Lease:
    app: str
    source: tuple
    limits: Limits
    ready: asyncio.Future
    phase: str = "connect"

    def connected(self):
        self.phase = "execute"


_redis_client = None
_redis_url_loaded = None


def _get_budget_redis():
    global _redis_client, _redis_url_loaded
    url = (os.getenv("SC_QUERY_BUDGET_REDIS_URL") or os.getenv("SC_REDIS_URL") or "").strip()
    if not url:
        return None
    if _redis_url_loaded == url:
        return _redis_client
    _redis_url_loaded = url
    try:
        import redis  # type: ignore

        _redis_client = redis.Redis.from_url(url, socket_connect_timeout=1.0, socket_timeout=1.0)
    except Exception:
        logger.warning("无法初始化查询预算 Redis 客户端，回退至单进程预算控制")
        _redis_client = None
    return _redis_client


_ACQUIRE_LUA = """
local total_key, app_key, src_key = KEYS[1], KEYS[2], KEYS[3]
local total_lim, app_lim, src_lim, ttl = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local cur_t = tonumber(redis.call('GET', total_key) or '0')
local cur_a = tonumber(redis.call('GET', app_key) or '0')
local cur_s = tonumber(redis.call('GET', src_key) or '0')
if cur_t >= total_lim or cur_a >= app_lim or cur_s >= src_lim then
  return 0
end
redis.call('INCR', total_key); redis.call('EXPIRE', total_key, ttl)
redis.call('INCR', app_key); redis.call('EXPIRE', app_key, ttl)
redis.call('INCR', src_key); redis.call('EXPIRE', src_key, ttl)
return 1
"""

_RELEASE_LUA = """
for i = 1, #KEYS do
  local v = tonumber(redis.call('DECR', KEYS[i]))
  if v <= 0 then
    redis.call('DEL', KEYS[i])
  end
end
return 1
"""


class QueryBudget:
    def __init__(self):
        self._apps = Counter()
        self._sources = Counter()
        self._active = 0
        self._pending = []

    def _redis_keys(self, item: Lease) -> tuple[str, str, str]:
        src_digest = sha256(repr(item.source).encode()).hexdigest()[:16]
        return ("sc:qbudget:total", f"sc:qbudget:app:{item.app}", f"sc:qbudget:src:{src_digest}")

    def _redis_try_acquire(self, item: Lease) -> bool | None:
        client = _get_budget_redis()
        if client is None:
            return None
        try:
            ttl = max(10, int(item.limits.execution_ms / 1000) + 15)
            keys = self._redis_keys(item)
            ok = client.eval(_ACQUIRE_LUA, 3, *keys, item.limits.total, item.limits.application, item.limits.source, ttl)
            return bool(ok)
        except Exception:
            logger.debug("Redis 查询预算获取失败，回退至单进程预算")
            return None

    def _redis_release(self, item: Lease) -> None:
        client = _get_budget_redis()
        if client is None:
            return
        try:
            client.eval(_RELEASE_LUA, 3, *self._redis_keys(item))
        except Exception:
            logger.debug("Redis 查询预算释放失败，依赖安全 TTL 自动回收")

    def _available(self, item):
        return self._active < item.limits.total and self._apps[item.app] < item.limits.application and self._sources[item.source] < item.limits.source

    def _grant(self, item):
        self._active += 1
        self._apps[item.app] += 1
        self._sources[item.source] += 1
        item.ready.set_result(None)

    def _drain(self):
        # 按入队顺序给符合预算的项发放容量。受来源约束的项不占住其他来源的空闲容量。
        for item in self._pending[:]:
            if not item.ready.done() and self._available(item):
                self._pending.remove(item)
                self._grant(item)

    def _release(self, item):
        self._active -= 1
        for counts, key in ((self._apps, item.app), (self._sources, item.source)):
            counts[key] -= 1
            if not counts[key]:
                del counts[key]
        self._drain()

    @asynccontextmanager
    async def admit(self, row, template, *, source=None, limits=None):
        limits = limits or _limits()
        gov = (row.get("config") or {}).get("governance") or {}
        if isinstance(gov, dict):
            max_conc = gov.get("query_max_concurrency")
            exec_ms = gov.get("query_execution_ms")
            if isinstance(max_conc, int) and max_conc >= 1:
                limits = Limits(limits.total, limits.application, min(max_conc, limits.total), limits.queue, limits.wait_ms, limits.execution_ms, limits.slow_ms)
            if isinstance(exec_ms, int) and exec_ms >= 1000:
                limits = Limits(limits.total, limits.application, limits.source, limits.queue, limits.wait_ms, min(exec_ms, 120_000), limits.slow_ms)
        item = Lease(row.get("app_id", ""), source or source_key(row), limits, asyncio.get_running_loop().create_future())
        start = monotonic()
        phase = "queue"
        error = "none"
        redis_acquired = False
        try:
            redis_ok = self._redis_try_acquire(item)
            if redis_ok is True:
                redis_acquired = True
            elif redis_ok is False:
                error = "queue_full"
                raise BudgetError("分布式查询预算已满，请稍后再试")
            if self._available(item):
                self._grant(item)
            else:
                if len(self._pending) >= limits.queue:
                    error = "queue_full"
                    raise BudgetError("查询队列已满，请稍后再试")
                self._pending.append(item)
                try:
                    async with asyncio.timeout(limits.wait_ms / 1000):
                        # 请求取消和容量发放可能同时发生。保留完成状态以便回收已发放的容量。
                        await asyncio.shield(item.ready)
                except TimeoutError:
                    error = "queue_timeout"
                    raise BudgetError("查询排队超时，请稍后再试") from None
            phase = "admitted"
            async with asyncio.timeout(limits.execution_ms / 1000):
                yield item
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except TimeoutError:
            if error == "none":
                error = "execution_timeout"
            raise
        except Exception:
            error = "failed"
            raise
        finally:
            if redis_acquired:
                self._redis_release(item)
            if item.ready.done():
                self._release(item)
            elif item in self._pending:
                self._pending.remove(item)
            elapsed = round((monotonic() - start) * 1000)
            if error != "none" or elapsed >= limits.slow_ms:
                logger.info("应用查询 source=%s template=%s ms=%d stage=%s error=%s", row.get("id", ""), template, elapsed, item.phase if phase == "admitted" else phase, error)


budget = QueryBudget()


class _Estimate(sa.sql.expression.Executable, sa.sql.expression.ClauseElement):
    inherit_cache = False

    def __init__(self, statement):
        self.statement = statement


@compiles(_Estimate, "postgresql")
def _compile_estimate(element, compiler, **kwargs):
    return "EXPLAIN (FORMAT JSON) " + compiler.process(element.statement, **kwargs)


async def explain(conn, row, statement):
    """仅对显式启用的 PostgreSQL asyncpg 指标执行纯规划估算，记录有限的告警标识。"""
    if os.getenv("SC_QUERY_PG_EXPLAIN") != "1" or row["config"].get("connection") != "postgresql":
        return
    if not isinstance(statement, sa.sql.Select) or (conn.dialect.name, conn.dialect.driver) != ("postgresql", "asyncpg"):
        return
    budget_ms = _setting("PG_EXPLAIN_MS", 200, maximum=1000)
    alert_cost = _setting("PG_EXPLAIN_ALERT_COST", 100_000, maximum=10_000_000)
    start = monotonic()
    error = None
    # 无法取得或回滚保存点时事务已不适合继续执行正式查询。
    savepoint = await conn.begin_nested()
    try:
        # PostgreSQL 在本会话执行服务端时间限制。回滚保存点也恢复原有超时。
        await conn.execute(sa.text("SELECT set_config('statement_timeout', :ms, true)"), {"ms": str(budget_ms)})
        estimate = (await conn.execute(_Estimate(statement))).scalar_one()
    except sa.exc.DBAPIError as exc:
        if exc.connection_invalidated or conn.invalidated:
            raise
        error = "estimate_failed"
    else:
        if isinstance(estimate, list) and estimate and isinstance(estimate[0], dict):
            plan = estimate[0].get("Plan")
            cost = plan.get("Total Cost") if isinstance(plan, dict) else None
            if isinstance(cost, (int, float)) and cost >= alert_cost:
                error = "estimated_high_cost"
    finally:
        await savepoint.rollback()
    if error:
        logger.info("应用查询 source=%s template=metric.aggregate ms=%d stage=estimate error=%s", row.get("id", ""), round((monotonic() - start) * 1000), error)


async def execute_metric(conn, row, statement):
    """在已有连接预算内执行指标，慢查询诊断只记录绑定参数占位的模板标识。"""
    slow_ms = _setting("SLOW_MS", 1000, maximum=120_000)
    await explain(conn, row, statement)
    start = monotonic()
    error = "none"
    try:
        return await conn.execute(statement)
    except asyncio.CancelledError:
        error = "cancelled"
        raise
    except TimeoutError:
        error = "execution_timeout"
        raise
    except Exception:
        error = "failed"
        raise
    finally:
        record_read(start)
        elapsed = round((monotonic() - start) * 1000)
        if error != "none" or elapsed >= slow_ms:
            # 只在需要诊断时编译标识。诊断失败不覆盖原业务执行结果。
            label = "metric.aggregate"
            try:
                template = statement.compile(dialect=conn.dialect).string
                label += "." + sha256(template.encode()).hexdigest()[:16]
            except (AttributeError, sa.exc.CompileError):
                pass
            logger.info("应用查询 source=%s template=%s ms=%d stage=execute error=%s", row.get("id", ""), label, elapsed, error)
