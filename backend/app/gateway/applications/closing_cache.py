"""已确认关账的汇总缓存。支持单进程内存与 Redis 分布式后端，按关账 epoch 与版本自动失效，支持命中率观测与可选分组/月序列缓存。"""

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
MAX_CACHED_CELLS = 500
TTL_SECONDS = 1800
CACHEABLE_CONNECTIONS = frozenset({"postgresql", "mysql", "dameng", "vastbase"})
_values = OrderedDict()
_flights = {}
MAX_ACTIVE_KEYS = 1024
MAX_PER_KEY = 16
_redis_client = None

_stats = {"hits": 0, "misses": 0, "redis_hits": 0, "puts": 0, "invalidations": 0}


def _ttl_seconds() -> int:
    raw = os.getenv("SC_CLOSING_CACHE_TTL_SECONDS")
    if raw and raw.isascii() and raw.isdecimal():
        val = int(raw)
        if 60 <= val <= 86400:
            return val
    return TTL_SECONDS


def _get_redis():
    global _redis_client
    url = (os.getenv("SC_CLOSING_CACHE_REDIS_URL") or os.getenv("SC_REDIS_URL") or "").strip()
    if not url:
        return None
    if _redis_client is not None:
        return _redis_client
    try:
        from redis.asyncio import Redis

        _redis_client = Redis.from_url(url, socket_connect_timeout=1.0, socket_timeout=1.0, max_connections=32)
    except Exception:
        logger.warning("无法初始化关账缓存 Redis 客户端，回退至单进程内存缓存")
        _redis_client = None
    return _redis_client


async def close_redis() -> None:
    global _redis_client
    client, _redis_client = _redis_client, None
    if client is not None:
        await client.aclose()


def stats() -> dict:
    total = _stats["hits"] + _stats["misses"]
    return {
        "hits": _stats["hits"],
        "misses": _stats["misses"],
        "redis_hits": _stats["redis_hits"],
        "puts": _stats["puts"],
        "invalidations": _stats["invalidations"],
        "hit_rate": round(_stats["hits"] / total, 4) if total else 0.0,
        "entries": len(_values),
        "ttl_seconds": _ttl_seconds(),
        "redis_enabled": _get_redis() is not None,
    }


GENERATION = "sc:closing-generation:v1"
_local_generation = 0


def _shared_required():
    return bool(os.getenv("SC_CLOSING_CACHE_REDIS_URL") or os.getenv("SC_REDIS_URL") or os.getenv("DEER_FLOW_MULTI_INSTANCE") == "1")


async def _generation():
    from uuid import uuid4

    client = _get_redis()
    if client is None:
        return None if _shared_required() else _local_generation
    try:
        value = await client.get(GENERATION)
        if value is None:
            await client.set(GENERATION, uuid4().hex, nx=True)
            value = await client.get(GENERATION)
        return value
    except Exception:
        return None


async def invalidate_all(*, detailed=False):
    """切换命名空间，旧的在途回填不再可见，旧键由原 TTL 回收。"""
    from uuid import uuid4

    global _local_generation
    client = _get_redis()
    shared = client is not None or _shared_required()
    ok = not shared
    if client is not None:
        try:
            ok = bool(await client.set(GENERATION, uuid4().hex))
        except Exception:
            logger.warning("Redis 关账缓存版本切换失败")
    _local_generation += 1
    cleared = len(_values)
    _values.clear()
    _stats["invalidations"] += 1
    status = "success" if ok else "partial" if cleared else "failed"
    return {"cleared": cleared, "status": status, "shared": shared} if detailed else cleared


@dataclass
class _Stripe:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    count: int = 0


def _allow_grouped_or_monthly(row) -> bool:
    gov = (row.get("config") or {}).get("governance") or {}
    return bool(gov.get("closing_cache_grouped_enabled")) or os.getenv("SC_CLOSING_CACHE_GROUPED") == "1"


def _eligible(row, plan, scope):
    allow_multi = _allow_grouped_or_monthly(row)
    if (
        not row.get("enabled")
        or row["kind"] != "database"
        or row["config"].get("connection") not in CACHEABLE_CONNECTIONS
        or not scope
        or set(scope).intersection(row.get("_partial_companies", ()))
        or row.get("studio_person_key")
        or len(plan.names) != 1
        or plan.required != plan.names
        or (plan.group and not allow_multi)
        or (plan.monthly and not allow_multi)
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
    field_keys = [metric.field, metric.time_key, table["company_key"]]
    if plan.group == "部门" and table.get("dept_key"):
        field_keys.append(table["dept_key"])
    fields = [table["fields"].get(key, {}) for key in field_keys]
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
    from sinopharm.persistence.applications import database_checks, database_targets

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
    generation = await _generation()
    if generation is None:
        return None
    identity = (
        generation,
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
    stripe = _flights.get(key)
    if (stripe is None and len(_flights) >= MAX_ACTIVE_KEYS) or (stripe is not None and stripe.count >= MAX_PER_KEY):
        from app.gateway.applications.query_budget import BudgetError

        raise BudgetError("已结账汇总排队已满，请稍后再试")
    if stripe is None:
        stripe = _flights[key] = _Stripe()
    stripe.count += 1
    try:
        async with stripe.lock:
            yield
    finally:
        stripe.count -= 1
        if not stripe.count:
            del _flights[key]


def _encode_data(data):
    entries = []
    for period_key, metrics_map in data.items():
        encoded_metrics = {}
        for metric_name, val_map in metrics_map.items():
            encoded_metrics[metric_name] = {grp: str(val) for grp, val in val_map.items()}
        entries.append({"p": list(period_key), "m": encoded_metrics})
    return json.dumps({"v2": entries}, ensure_ascii=False)


def _decode_data(raw):
    parsed = json.loads(raw)
    if "v2" in parsed:
        result = {}
        for entry in parsed["v2"]:
            result[tuple(entry["p"])] = {metric_name: {grp: Decimal(val) for grp, val in val_map.items()} for metric_name, val_map in entry["m"].items()}
        return result
    return {tuple(parsed["p"]): {parsed["m"]: {"": Decimal(parsed["v"])}}}


def _store_local(key, data, ttl):
    _values[key] = (monotonic() + ttl, deepcopy(data))
    _values.move_to_end(key)
    while len(_values) > MAX_ENTRIES:
        _values.popitem(last=False)


async def get(key):
    if key is None:
        return None
    if (entry := _values.get(key)) is not None:
        expires, result = entry
        if expires <= monotonic():
            del _values[key]
        else:
            _values.move_to_end(key)
            _stats["hits"] += 1
            return deepcopy(result)
    client = _get_redis()
    if client is not None:
        try:
            name = "sc:closing:" + key.hex()
            started = monotonic()
            raw, remaining = await client.pipeline(transaction=True).get(name).pttl(name).execute()
            ttl = min(remaining / 1000, _ttl_seconds(), 300) - (monotonic() - started)
            if raw is not None and ttl > 0:
                decoded = _decode_data(raw)
                _store_local(key, decoded, ttl)
                _stats["hits"] += 1
                _stats["redis_hits"] += 1
                return decoded
        except Exception:
            logger.debug("读取 Redis 关账缓存失败，回退至回源查询")
    _stats["misses"] += 1
    return None


async def put(key, data, *, allow_grouped: bool = False):
    if key is None or not isinstance(data, dict) or not data:
        return
    if not allow_grouped:
        if len(data) != 1:
            return
        metrics_result = next(iter(data.values()))
        if not isinstance(metrics_result, dict) or len(metrics_result) != 1:
            return
        values = next(iter(metrics_result.values()))
        if not isinstance(values, dict) or set(values) != {""} or not isinstance(values[""], Decimal) or not values[""].is_finite():
            return
    else:
        cell_count = 0
        for period_key, metrics_result in data.items():
            if not isinstance(period_key, tuple) or not isinstance(metrics_result, dict) or not metrics_result:
                return
            for values in metrics_result.values():
                if not isinstance(values, dict) or not values:
                    return
                for grp, val in values.items():
                    if not isinstance(grp, str) or not isinstance(val, Decimal) or not val.is_finite():
                        return
                    cell_count += 1
                    if cell_count > MAX_CACHED_CELLS:
                        return
    ttl = _ttl_seconds()
    _store_local(key, data, ttl)
    _stats["puts"] += 1
    client = _get_redis()
    if client is not None:
        try:
            await client.setex("sc:closing:" + key.hex(), ttl, _encode_data(data))
        except Exception:
            logger.debug("写入 Redis 关账缓存失败，仅保留进程内缓存")
