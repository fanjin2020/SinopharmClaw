"""DeerMem backend -- the default memory manager (self-contained).

Holds its own manager class (:mod:`deer_mem`) plus a ``core/`` folder with
the five functional modules (storage / queue / updater / prompt /
message_processing). All DeerMem-private logic lives here; the shared
package top only carries the contract + factory + thin entry points.
"""

from .deer_mem import DeerMem

#: Class: `~sinopharm.agents.memory.manager.MemoryManager`
# 子类此:后端曝光。 被工厂发现
# ``_scan_backends`` 下放:文件夹名下的机制 ``deermem``.
MANAGER_CLASS = DeerMem
