"""Noop memory backend -- functional empty adapter (pluggability proof + template)."""

from .noop_manager import NoopMemoryManager

#: Class: `~sinopharm.agents.memory.manager.MemoryManager`
# 子类此:后端曝光。 被工厂发现
# ``_scan_backends`` 下放:文件夹名下的机制 ``noop``.
MANAGER_CLASS = NoopMemoryManager
