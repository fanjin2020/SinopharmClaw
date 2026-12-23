"""已确认关账的简单汇总缓存。支持单进程内存与可选 Redis 分布式后端，按关账 epoch 与版本自动失效。"""

import asyncio
import json
import logging
import os
from collections import OrderedDict
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from hashlib import sha256
from time import monotonic

logger = logging.getLogger(__name__)

MAX_ENTRIES = 512
TTL_SECONDS = 1800
CACHEABLE_CONNECTIONS = frozenset({"postgresql", "mysql", "dameng", "vastbase"})
_values = OrderedDict()
_stripes = {}
_redis_client = None
_redis_url_loaded = None


def _ttl_seconds() -> int:
    raw = os.getenv("SC_CLOSING_CACHE_TTL_SECONDS")
    if raw and raw.isascii() and raw.isdecimal():
        val = int(raw)
        if 60 <= val <= 86400:
            return val
    return TTL_SECONDS


def _get_redis():
    global _redis_client, _redis_url_loaded
    url = (os.getenv("SC_CLOSING_CACHE_REDIS_URL") or os.getenv("SC_REDIS_URL") or "").strip()
    if not url:
        return None
    if _redis_url_loaded == url:
        return _redis_client
    _redis_url_loaded = url
    try:
        import redis  # type: ignore

        _redis_client = redis.Redis.from_url(url, socket_connect_timeout=1.0, socket_timeout=1.0)
    except Exception:
        logger.warning("无法初始化关账缓存 Redis 客户端，回退至单进程内存缓存")
        _redis_client = None
    return _redis_client


@dataclass
class _Stripe:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    count: int = 0


def _eligible(row, plan, scope):
    if (
        not row.get("enabled")
        or row["kind"] != "database"
        or row["config"].get("connection") not in CACHEABLE_CONNECTIONS
        or not scope
        or set(scope).intersection(row.get("_partial_companies", ()))
        or row.get("studio_person_key")
        or len(plan.names) != 1
        or plan.required != plan.names
        or plan.group
        or plan.monthly
        or plan.threshold
        or not plan.period.start
        or not plan.period.end
        or plan.period.comparison
    ):
        return False
    from app.gateway.applications import catalog, disclosure, metrics

    pub = row["published"]
    metric = metrics.Graph(pub["metrics"]).items[plan.names[0]]
    if metric.formula or metric.filters or metric.time_mode not in {"自动", "日期", "年月"} or metric.operation not in {"合计", "记录数", "非空数"}:
        return False
    _, edges = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
    if edges or metric.table in {"payroll_records", "personnel_records"}:
        return False
    table = pub["tables"][metric.table]
    fields = [table["fields"].get(key, {}) for key in (metric.field, metric.time_key, table["company_key"])]
    return all(field.get("sensitive") is False for field in fields) and disclosure.minimum(row, fields) == 1


def _stable(value):
    if isinstance(value, dict):
        return tuple(sorted((_stable(k), _stable(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(map(_stable, value))
    if isinstance(value, (set, frozenset)):
        return tuple(sorted(map(_stable, value)))
    return value


async def token(db, actor, row, plan, scope):
    """调用方同一会话先重编译授权计划。任一状态缺失时跳过缓存。"""
    if os.getenv("SC_CLOSING_CACHE_DISABLED") == "1":
        return None
    source_id = row["id"]
    opted_in = os.getenv("SC_CLOSING_CACHE_SOURCE_IDS", "").split(",")
    gov_enabled = bool((row.get("config") or {}).get("governance", {}).get("closing_cache_enabled"))
    env_enabled = source_id in {item.strip() for item in opted_in if item.strip()}
    if not actor or not (gov_enabled or env_enabled) or not _eligible(row, plan, scope):
        return None
    import sqlalchemy as sa

    from app.data_targets import normalize_host
    from app.gateway.applications import closing, database_access, disclosure, periods
    from deerflow.persistence.applications import database_checks, database_targets

    cfg = row["config"]
    target = database_targets
    grant = (await db.execute(sa.select(target.c.enabled, target.c.revision).where(target.c.app_id == row["app_id"], target.c.host == normalize_host(cfg["host"]), target.c.port == cfg["port"]))).mappings().one_or_none()
    database_access._authorize(row["app_id"], cfg, grant)
    check = (await db.execute(sa.select(database_checks.c.ok, database_checks.c.checked_at).where(database_checks.c.source_id == source_id))).one_or_none()
    if check is None or not check.ok:
        return None
    status = await closing.read_watermark(db, row, set(scope.values()), plan.period.start, periods.shift(plan.period.end, -1))
    if not status["complete"] or not status["epoch"]:
        return None
    identity = (
        actor,
        row["app_id"],
        source_id,
        row["revision"],
        cfg,
        row["published"],
        row["permissions"],
        row["columns"],
        row["_department_ids"],
        row["_partial_companies"],
        row.get("minimum_people", 1),
        row.get("_breakdown_limit", 10_000),
        disclosure.POLICY_VERSION,
        asdict(plan),
        scope,
        grant["revision"] if grant is not None else 0,
        check.checked_at,
        status["epoch"],
    )
    return sha256(repr(_stable(identity)).encode()).digest()


@asynccontextmanager
async def singleflight(key):
    if key is None:
        yield
        return
    index = key[0] % 64
    stripe = _stripes.get(index)
    if stripe is None:
        stripe = _stripes[index] = _Stripe()
    if stripe.count >= 16:
        from app.gateway.applications.query_budget import BudgetError

        raise BudgetError("已结账汇总排队已满，请稍后再试")
    stripe.count += 1
    try:
        async with stripe.lock:
            yield
    finally:
        stripe.count -= 1
        if not stripe.count:
            del _stripes[index]


def _encode_data(data):
    period_key, metrics_map = next(iter(data.items()))
    metric_name, val_map = next(iter(metrics_map.items()))
    return json.dumps({"p": list(period_key), "m": metric_name, "v": str(val_map[""])})


def _decode_data(raw):
    parsed = json.loads(raw)
    return {tuple(parsed["p"]): {parsed["m"]: {"": Decimal(parsed["v"])}}}


def get(key):
    if key is None:
        return None
    if (entry := _values.get(key)) is not None:
        expires, result = entry
        if expires <= monotonic():
            del _values[key]
        else:
            _values.move_to_end(key)
            return deepcopy(result)
    client = _get_redis()
    if client is not None:
        try:
            raw = client.get("sc:closing:" + key.hex())
            if raw is not None:
                decoded = _decode_data(raw)
                _values[key] = (monotonic() + min(_ttl_seconds(), 300), deepcopy(decoded))
                return decoded
        except Exception:
            logger.debug("读取 Redis 关账缓存失败，回退至回源查询")
    return None


def put(key, data):
    if key is None or len(data) != 1:
        return
    # 只接收具有单个值的已披露汇总结构，空结果和任意附带明细均不缓存。
    metrics_result = next(iter(data.values()))
    if len(metrics_result) != 1:
        return
    values = next(iter(metrics_result.values()))
    if set(values) != {""} or not isinstance(values[""], Decimal) or not values[""].is_finite():
        return
    ttl = _ttl_seconds()
    _values[key] = (monotonic() + ttl, deepcopy(data))
    _values.move_to_end(key)
    while len(_values) > MAX_ENTRIES:
        _values.popitem(last=False)
    client = _get_redis()
    if client is not None:
        try:
            client.setex("sc:closing:" + key.hex(), ttl, _encode_data(data))
        except Exception:
            logger.debug("写入 Redis 关账缓存失败，仅保留进程内缓存")
