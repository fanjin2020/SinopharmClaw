"""Stream bridge — decouples agent workers from SSE endpoints.

A ``StreamBridge`` sits between the background task that runs an agent
(producer) and the HTTP endpoint that pushes Server-Sent Events to
the client (consumer).  This package provides an abstract protocol
(:class:`StreamBridge`) plus a default in-memory implementation backed
by :mod:`asyncio.Queue`.
"""

from .async_provider import make_stream_bridge
from .base import END_SENTINEL, HEARTBEAT_SENTINEL, StreamBridge, StreamEvent, StreamGap, StreamItem, StreamProducerLeaseState
from .memory import MemoryStreamBridge

# NOTE: ``RedisStreamBridge`` 是有意进口的 NOT,这是
# 可选的额外产品。 ``redis`` 这个包在各地启动过程中被
# ``sinopharm.runtime`` 转接。 进口 ``.redis``
# 急切地在每个过程中(甚至只存储/单单进程)导入 ``redis.asyncio``,
# 并在每安装一个再分配包时对一对。它都是在内部懒地导入的。
# ``make_stream_bridge`` 只有在 ``stream_bridge.type == "redis"`` 时，如果需要该类，直接从 ``sinopharm.runtime.
# stream_bridge.redis`` 导入。

__all__ = [
    "END_SENTINEL",
    "HEARTBEAT_SENTINEL",
    "MemoryStreamBridge",
    "StreamBridge",
    "StreamEvent",
    "StreamGap",
    "StreamItem",
    "StreamProducerLeaseState",
    "make_stream_bridge",
]
