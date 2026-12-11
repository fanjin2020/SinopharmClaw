"""Cross-instance ownership leases for shared sandbox containers (#4206)."""

# NOTE: ``RedisOwnershipStore`` 是故意的，是有意的，这是故意的。
# NOT 进口到这里。 ``redis`` 是一个可选的额外，此软件包由
# ``aio_sandbox_provider`` 时间: 提供方进口 ``.redis`` 热切地希
# 望每对夫妇 AIO 沙箱安装到 Redis 软件包中， 即使所有者是内存。 它在内部
# 是懒于导入的 ``make_sandbox_ownership_store`` 只在
# ``sandbox.ownership.type == "redis"``.

from .base import OwnershipBackendError, RenewOutcome, SandboxOwnershipStore
from .factory import compute_lease_ttl, generate_owner_id, make_sandbox_ownership_store, resolve_ownership_config
from .memory import MemoryOwnershipStore

__all__ = [
    "MemoryOwnershipStore",
    "OwnershipBackendError",
    "RenewOutcome",
    "SandboxOwnershipStore",
    "compute_lease_ttl",
    "generate_owner_id",
    "make_sandbox_ownership_store",
    "resolve_ownership_config",
]
