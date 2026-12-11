"""Inbound webhook dedupe store.

The manager-level inbound dedupe (``ChannelManager._inbound_dedupe_key``) guards an
agent run / final answer against provider redeliveries. The default store is an
in-process ``OrderedDict`` (backward compatible, single-pod). A shared store (e.g.
Postgres) can be injected for multi-pod deployments so a redelivery landing on a
different pod is still dropped as a duplicate. See issue #4120.
"""

from __future__ import annotations

import logging
import os
import time
from collections import OrderedDict
from typing import Any, Protocol

from sqlalchemy import text

from deerflow.config.deployment_config import multi_instance_declaration

logger = logging.getLogger(__name__)

INBOUND_DEDUPE_TTL_SECONDS = 10 * 60
INBOUND_DEDUPE_MAX_ENTRIES = 4096

# 密钥tuple匹配 ChannelManager. _ inbound_dedupe_key:
# (channel_name, workspace_id, chat_id, message_id).
InboundDedupeKey = tuple[str, str, str, str]


class InboundDedupeStore(Protocol):
    """Async contract for recording / releasing inbound dedupe keys.

    ``try_record`` returns ``True`` if the key already existed (duplicate -> drop)
    and ``False`` if it was newly recorded or its prior entry had expired (proceed).
    Shared-state implementations must be atomic; the Postgres variant uses a single
    conditional upsert (``INSERT ... ON CONFLICT DO UPDATE ... WHERE first_seen < TTL``).
    """

    async def try_record(self, key: InboundDedupeKey) -> bool: ...
    async def release(self, key: InboundDedupeKey) -> None: ...


class MemoryInboundDedupeStore:
    """Process-local ``OrderedDict`` store — preserves the pre-#4120 behavior exactly."""

    def __init__(
        self,
        ttl_seconds: int = INBOUND_DEDUPE_TTL_SECONDS,
        max_entries: int = INBOUND_DEDUPE_MAX_ENTRIES,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        # 插入命令 == (键从未被再插入),所以
        # OrderedDict 让我们将过期/流出条目从O(k)中
        # 的前方驱逐出，而不是扫描每个输入消息上的所有条目。
        self._store: OrderedDict[InboundDedupeKey, float] = OrderedDict()

    async def try_record(self, key: InboundDedupeKey) -> bool:
        now = time.monotonic()
        # 条目按时间顺序插入，所以前面已过期的一组:
        # 从前面弹出，直到我们击中一个静态的条目。
        while self._store:
            _, oldest_at = next(iter(self._store.items()))
            if now - oldest_at > self._ttl:
                self._store.popitem(last=False)
            else:
                break
        while len(self._store) > self._max:
            self._store.popitem(last=False)

        if key in self._store:
            return True

        self._store[key] = now
        return False

    async def release(self, key: InboundDedupeKey) -> None:
        self._store.pop(key, None)


class PostgresInboundDedupeStore:
    """Shared Postgres-backed dedupe store (issue #4120).

    One row per dispatched inbound webhook (keyed by the 4-tuple). A redelivery
    routed to a different gateway pod hits the same table. The acquire is a single
    atomic conditional upsert:

        INSERT ... ON CONFLICT (4-tuple) DO UPDATE SET first_seen = now()
        WHERE first_seen < now() - TTL RETURNING channel

    - No conflict -> row inserted -> proceed.
    - Conflict + expired row -> DO UPDATE refreshes ``first_seen``, row RETURNED ->
      proceed (honors the 10-minute ceiling and re-admits a never-released/expired
      redelivery, e.g. a manual provider "Redeliver").
    - Conflict + live row -> WHERE fails, no row RETURNED -> drop as duplicate.

    Because the upsert is a single row-locked statement, two pods racing on the same
    expired key cannot both proceed (one wins the update; the other sees the fresh row
    and is dropped). Lazy cleanup (``DELETE`` of rows older than the TTL) runs in the
    same transaction, amortized into the proceed path with no background task.

    Fail-open: any DB error is logged and treated as "allow" so a storage
    outage never drops a webhook or returns 5xx to the provider.
    """

    def __init__(self, session_factory: Any | None = None) -> None:
        # 被注入测试中。否则从应用引擎中懒散地解决。
        self._session_factory = session_factory

    def _resolve_session_factory(self) -> Any:
        if self._session_factory is not None:
            return self._session_factory
        from deerflow.persistence.engine import get_session_factory

        sf = get_session_factory()
        if sf is None:
            raise RuntimeError("PostgresInboundDedupeStore requires a Postgres session factory")
        return sf

    async def try_record(self, key: InboundDedupeKey) -> bool:
        channel, workspace_id, chat_id, message_id = key
        try:
            sf = self._resolve_session_factory()
            async with sf() as session:
                async with session.begin():
                    # 原子在 ONE 行锁语句中得到+ TTL 再生。
                    #
                    # - 无冲突 - > 插入了新行， RETURNING 一行 - > 继续。
                    # - 冲突 + 现有行为 EXPIRED (first_seen
                    #   长于 TTL) -> DO UPDATE 刷新( T)
                    #   first_seen 改为现在( ), 行是 RETURNED,
                    #   因此重送的重送是重新接收的(已获得)。这是跨波德安
                    #   全等同的记忆商店的"在会员资格检查前已过期的条目",它尊重
                    #   10分钟的"发行"#4120甚至连一
                    #   行从未放出 e.g. 坠机跑道: 旧消
                    #   息的手动提供方"转发"(再发)被重新
                    #   收录，而不是被静静地部署中永远地丢出。
                    # - 冲突+现有行仍然是 LIVE -> WHERE 失败，号为
                    #   UPDATE,无行 RETURNED ->重复->倒行。
                    #
                    # 单一有条件的提升键没有 TOCTOU 窗口(不同于
                    # 单独的 DELETE -then- INSERT )
                    # ,因此在同一过期键上的两个吊舱赛跑不能同时进行:
                    # 一个赢得更新和收益，另一个看到现在的新行并被丢弃。
                    result = await session.execute(
                        text(
                            "INSERT INTO webhook_deliveries "
                            "(channel, workspace_id, chat_id, message_id, first_seen) "
                            "VALUES (:c, :w, :ch, :m, now()) "
                            "ON CONFLICT (channel, workspace_id, chat_id, message_id) "
                            "DO UPDATE SET first_seen = now() "
                            "WHERE webhook_deliveries.first_seen < now() - make_interval(secs => :ttl) "
                            "RETURNING channel"
                        ),
                        {
                            "c": channel,
                            "w": workspace_id,
                            "ch": chat_id,
                            "m": message_id,
                            "ttl": INBOUND_DEDUPE_TTL_SECONDS,
                        },
                    )
                    # 返回行表示密钥被接受(新交付，或被重新接受的过期
                    # 行),任何一行都指必须丢弃的活的重复。
                    # RETURNING 使用(不是行数)是因为行数可靠性用于
                    # ON CONFLICT DO NOTHING/DO
                    # UPDATE 不同，不尽相同 DB 司机们。
                    inserted = result.fetchone() is not None
                    # 同名事务懒散清理:倒行比 TTL 老。
                    # 只有当一行被录取(已成功路径),
                    # 所以周期性扫荡被分期摊还为正常入行流量，
                    # 再也没有重新接通的钥匙仍然被收回。
                    if inserted:
                        await session.execute(
                            text("DELETE FROM webhook_deliveries WHERE first_seen < now() - make_interval(secs => :ttl)"),
                            {"ttl": INBOUND_DEDUPE_TTL_SECONDS},
                        )
            # 插入= True - > 被接受(已获得，而非重复)。
            return not inserted
        except Exception:
            # 无法打开: 如果商店没有空， 我们必须 NOT 放弃
            # 消息。 返回 False, 所以呼叫者将它视为新的送货
            # 并进行( 最糟糕的是可能重复， 绝不沉默地丢失 )。
            logger.exception("PostgresInboundDedupeStore.try_record failed; proceeding without dedupe (fail-open)")
            return False

    async def release(self, key: InboundDedupeKey) -> None:
        channel, workspace_id, chat_id, message_id = key
        try:
            sf = self._resolve_session_factory()
            async with sf() as session:
                async with session.begin():
                    await session.execute(
                        text("DELETE FROM webhook_deliveries WHERE channel = :c AND workspace_id = :w AND chat_id = :ch AND message_id = :m"),
                        {"c": channel, "w": workspace_id, "ch": chat_id, "m": message_id},
                    )
        except Exception:
            logger.exception("PostgresInboundDedupeStore.release failed; key left for TTL expiry (fail-open)")


# 工人计数网关有两个拼法: ``GATEWAY_WORKERS``,即:
# docker-compose forwards as ``--workers``, and ``WEB_CONCURRENCY``, which uvicorn reads
# 完全没有通过计数 ``backend/Dockerfile``,
# ``scripts/serve.sh``。 读
# 取两者， 否则共享不调值状态的多工作舱会报告自己为单工。
_WORKER_COUNT_ENV_VARS = ("GATEWAY_WORKERS", "WEB_CONCURRENCY")


def _gateway_workers() -> tuple[int, str]:
    """Resolve the Gateway worker count the same way the startup gates do.

    Returns the count and the name of the variable that set it, so a warning can name
    the knob the operator actually has to change. A blank value means "unset".

    This is a second reader of the same two spellings, not an import of
    ``app/gateway/deps.py``'s helper, so the two can drift; and it differs on purpose
    from ``app/gateway/routers/channel_connections.py``, which turns an unparsable value
    into 0 and refuses, while here an unparsable value is skipped and only a resolved
    count above 1 warns.
    """
    for name in _WORKER_COUNT_ENV_VARS:
        raw = os.environ.get(name)
        if not raw or not raw.strip():
            continue
        try:
            return int(raw), name
        except (TypeError, ValueError):
            # 不要让一个无法解析的 ``GATEWAY_WORKERS`` 掩盖
            # ``WEB_CONCURRENCY`` 中的真实计数:在通过 ``--workers``
            # 的发射器上，前者从未到达乌维克纳，所以后者才是启动过程的开始。
            continue
    return 1, _WORKER_COUNT_ENV_VARS[0]


def _build_postgres_store() -> InboundDedupeStore:
    """Build the shared Postgres dedupe store."""
    return PostgresInboundDedupeStore()


def make_inbound_dedupe_store(app_config: Any | None = None) -> InboundDedupeStore:
    """Resolve the inbound dedupe store from app config.

    - ``memory`` -> in-process store (per-pod; a redelivery routed to a different
      replica is NOT deduped).
    - ``postgres`` -> shared Postgres store. Requires ``database.backend='postgres'``;
      if the application DB is not Postgres the store falls back to the in-process
      memory store and logs a WARNING (otherwise cross-pod dedupe would be silently
      disabled).
    - ``auto`` (default) -> shared Postgres store whenever the application DB is
      Postgres. This is the recommended setting for any deployment that may run more
      than one replica, including Kubernetes with ``GATEWAY_WORKERS=1`` per pod where
      multiple pods still share the single Postgres DB. For non-Postgres DBs ``auto``
      falls back to the cheaper in-process memory store (correct for a single-DB,
      single-pod deployment).

    Emits a WARNING when a multi-worker/multi-replica deployment cannot use the shared
    Postgres store (the cross-pod dedupe gap becomes an explicit misconfiguration
    rather than silent default behavior).
    """
    backend = "auto"
    db_is_postgres = False
    db_backend = None
    if app_config is not None:
        dedupe_cfg = getattr(app_config, "dedupe_storage", None)
        if dedupe_cfg is not None:
            backend = str(dedupe_cfg.backend.value if hasattr(dedupe_cfg.backend, "value") else dedupe_cfg.backend)
        db = getattr(app_config, "database", None)
        db_backend = getattr(db, "backend", None)
        db_is_postgres = db_backend == "postgres"

    workers, worker_env = _gateway_workers()
    # 工人只看到一棵过程树。 Kubernetes 复制品通过
    # deployment.multi_instance / DEER_FLOW_MULTI_INSTANCE.
    declaration = multi_instance_declaration(app_config)
    multi_worker = workers > 1 or declaration is not None
    topology = f"{worker_env}>1" if workers > 1 else getattr(declaration, "knob", None)

    if backend == "postgres":
        if not db_is_postgres:
            logger.warning(
                "dedupe_storage=postgres requires database.backend='postgres' (got '%s'). Falling back to the in-process memory store; inbound webhook dedupe is per-pod and cross-pod redeliveries will NOT be deduped. See issue #4120.",
                db_backend,
            )
            return MemoryInboundDedupeStore()
        return _build_postgres_store()
    if backend == "memory":
        if multi_worker:
            logger.warning(
                f"dedupe_storage=memory with {topology}: inbound webhook dedupe "
                "is per-pod and will NOT drop redeliveries routed to a different replica. "
                "Use dedupe_storage=postgres (or remove the setting to let 'auto' pick it) "
                "for multi-worker deployments. See issue #4120."
            )
        return MemoryInboundDedupeStore()
    # auto
    if db_is_postgres:
        logger.info("dedupe_storage=auto resolved to the shared Postgres store (database.backend=postgres); inbound webhook dedupe is shared across pods.")
        return _build_postgres_store()
    if multi_worker:
        logger.warning(
            "Multi-worker deployment detected but dedupe_storage=auto resolved to the "
            "in-process memory store (application database is not Postgres). Inbound "
            "webhook dedupe is per-pod and will NOT drop redeliveries routed to a different "
            "replica. Set database.backend=postgres (required for multi-worker) so dedupe "
            "shares state across pods. See issue #4120."
        )
    return MemoryInboundDedupeStore()
