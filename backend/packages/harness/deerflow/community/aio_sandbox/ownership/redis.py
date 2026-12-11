"""Redis-backed ownership store for multi-instance gateways (#4206).

Ownership is a single key per sandbox whose value encodes both the owner and the
lease state — ``own:<owner_id>`` (responsible for this container) or
``del:<owner_id>`` (tearing it down) — with a TTL the owning instance refreshes.

The state prefix is what makes the destroy window safe without a lock: a
takeover is refused against a ``del:`` lease, so a container cannot be
re-acquired between a destroy path's claim and its container stop.

The sync client is deliberate: this store is driven from provider construction
and from background threads, never from the event loop (see ``base`` for the
contract). ``redis.asyncio`` would be the wrong client here.

Every mutation goes through a Lua script so the read and the write cannot be
interleaved by a peer. ``SET NX`` alone is not enough: it fails on a key we
already own, and a GET-then-SET fallback in Python reopens the race the script
closes.
"""

from __future__ import annotations

import logging
import math

from .base import OwnershipBackendError, RenewOutcome, SandboxOwnershipStore

try:
    from redis import Redis
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - only hit when the optional extra is missing
    # ``redis`` 是可选的额外(模仿 stream_bridge redis路径)。
    # 此模块仅在 ``sandbox.ownership.type == "redis"``
    # 时懒然从 ``make_sandbox_ownership_store`` 导
    # 入， 所以这个提示在没有软件包的情况下请求 redis 所有权商店时会完全浮出水面。
    raise ImportError(
        "sandbox.ownership.type is set to 'redis' but the redis package is not installed.\n"
        "Install it with:\n"
        "    cd backend && uv sync --all-packages --extra redis\n"
        "On the next `make dev` the redis extra is auto-detected from config.yaml\n"
        "(sandbox.ownership.type: redis) and reinstalled, so it will not be wiped again.\n"
        "Or switch to sandbox.ownership.type: memory in config.yaml for single-instance deployment."
    ) from None

logger = logging.getLogger(__name__)

_OWN = "own:"
_DEL = "del:"

# 将每个商店围成一圈，这样一个停滞的 Redis 无法让一
# 个呼叫者绕开。 这对撕裂的心跳来说最为重要:它退出 — —
# 以及最后的租赁释放 — — 必须保持有限，否则黑洞连接
# 上被屏蔽的新鲜信息会永远地打开一个破坏路径(及其被推迟的释
# 放 )。 没有一个插孔超时再扭曲的块，那么永远无法打开。
_STORE_SOCKET_TIMEOUT_SECONDS = 5.0

# 收购。 会话转弯已经到此为止了——
# 但拒绝在进行中拆卸，这就是阻止我们分
# 发一个容器的同级车即将停止的原因。
_TAKE_SCRIPT = """
local current = redis.call('GET', KEYS[1])
if current ~= false and string.sub(current, 1, 4) == 'del:' then
    return 0
end
redis.call('SET', KEYS[1], 'own:' .. ARGV[1], 'PX', ARGV[2])
return 1
"""

# 收养/收回大门:只有在没有所有权或已经属于我们时(在两个州中都如此)。
# ARGV [3]选择所写状态:"一"标志着正在撕裂。
#
# 不可毁坏的主张永远不会解除我们的“自有”的撕裂:停站已经在飞行
# 中，无法召回，因此将标记降为 `own:` 会使一个 `take()`
# 容器被送出即将死亡。 今天没有呼叫者
# `for_destroy=false` 的呼叫者会用没有的钥匙或未拥有的钥匙来
# 进行这种操作，但合同必须禁止它，而不是依赖这种停留 true。
_CLAIM_SCRIPT = """
local current = redis.call('GET', KEYS[1])
local mine_own = 'own:' .. ARGV[1]
local mine_del = 'del:' .. ARGV[1]
if ARGV[3] == '0' and current == mine_del then
    return 0
end
if current == false or current == mine_own or current == mine_del then
    local value = mine_own
    if ARGV[3] == '1' then
        value = mine_del
    end
    redis.call('SET', KEYS[1], value, 'PX', ARGV[2])
    return 1
end
return 0
"""

# 3: 将对方的租借权(重新使用它就是#4206 ), 从而让被呼
# 叫者从同伴那里分辨出一个缺席的租借(安全地重新建立)。 将他们
# 折叠是让 Redis 重新启用的每起活地沙箱， 整个舰队都下降。
#    1=续约,-1=失效/缺席,0=被同行持有或被撕毁。
_RENEW_SCRIPT = """
local current = redis.call('GET', KEYS[1])
if current == false then
    return -1
end
if current == 'own:' .. ARGV[1] then
    redis.call('PEXPIRE', KEYS[1], ARGV[2])
    return 1
end
return 0
"""

# 放弃我们自己的租约，在任何一种状态， 所以同伴's永远没有被清除。
_RELEASE_SCRIPT = """
local current = redis.call('GET', KEYS[1])
if current == 'own:' .. ARGV[1] or current == 'del:' .. ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class RedisOwnershipStore(SandboxOwnershipStore):
    """Ownership leases shared across gateway instances via Redis."""

    supports_cross_process = True

    def __init__(
        self,
        *,
        owner_id: str,
        redis_url: str,
        ttl_seconds: float,
        key_prefix: str = "deerflow:sandbox:owner",
        client: Redis | None = None,
    ) -> None:
        self._owner_id = owner_id
        # Redis 接受整数毫秒。圆形
        # 后，转换永远不缩短所配置的租赁。
        self._ttl_ms = max(1, math.ceil(float(ttl_seconds) * 1000))
        self._key_prefix = key_prefix.rstrip(":")
        # Redis.from_url 是懒惰的，所以无法到达的 Redis 不会
        # 阻碍提供方建造。而第一个索赔要求则会提高。 socket_timeout
        # 限定了每回往返(参见_STORE_SOCKET_TIMEOUT_SECONDS)
        # ,因此没有商店呼叫——特别是一通倒地-心地刷新——无法阻挡。
        self._redis = (
            client
            if client is not None
            else Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=_STORE_SOCKET_TIMEOUT_SECONDS,
                socket_connect_timeout=_STORE_SOCKET_TIMEOUT_SECONDS,
            )
        )
        self._owns_client = client is None
        self._take = self._redis.register_script(_TAKE_SCRIPT)
        self._claim = self._redis.register_script(_CLAIM_SCRIPT)
        self._renew = self._redis.register_script(_RENEW_SCRIPT)
        self._release = self._redis.register_script(_RELEASE_SCRIPT)

    @property
    def owner_id(self) -> str:
        return self._owner_id

    def _key(self, sandbox_id: str) -> str:
        return f"{self._key_prefix}:{sandbox_id}"

    def take(self, sandbox_id: str) -> bool:
        try:
            result = self._take(keys=[self._key(sandbox_id)], args=[self._owner_id, self._ttl_ms])
        except RedisError as e:
            raise OwnershipBackendError(f"failed to publish sandbox ownership for {sandbox_id}: {e}") from e
        return bool(result)

    def claim(self, sandbox_id: str, *, for_destroy: bool = False) -> bool:
        try:
            result = self._claim(keys=[self._key(sandbox_id)], args=[self._owner_id, self._ttl_ms, "1" if for_destroy else "0"])
        except RedisError as e:
            raise OwnershipBackendError(f"failed to claim sandbox ownership for {sandbox_id}: {e}") from e
        return bool(result)

    def renew(self, sandbox_id: str) -> RenewOutcome:
        try:
            result = int(self._renew(keys=[self._key(sandbox_id)], args=[self._owner_id, self._ttl_ms]))
        except RedisError as e:
            raise OwnershipBackendError(f"failed to renew sandbox ownership for {sandbox_id}: {e}") from e
        if result == 1:
            return RenewOutcome.RENEWED
        if result == -1:
            return RenewOutcome.LAPSED
        return RenewOutcome.LOST

    def release(self, sandbox_id: str) -> None:
        try:
            self._release(keys=[self._key(sandbox_id)], args=[self._owner_id])
        except RedisError as e:
            raise OwnershipBackendError(f"failed to release sandbox ownership for {sandbox_id}: {e}") from e

    def owner(self, sandbox_id: str) -> str | None:
        try:
            value = self._redis.get(self._key(sandbox_id))
        except RedisError as e:
            raise OwnershipBackendError(f"failed to read sandbox ownership for {sandbox_id}: {e}") from e
        if value is None:
            return None
        # 注入客户端可能不设置 decode_responses。
        text = value.decode("utf-8") if isinstance(value, bytes) else value
        if text.startswith(_OWN) or text.startswith(_DEL):
            return text[4:]
        return text

    def close(self) -> None:
        if not self._owns_client:
            return
        try:
            self._redis.close()
        except Exception as e:  # pragma: no cover - teardown best effort
            logger.warning("Error closing sandbox ownership redis client: %s", e)
