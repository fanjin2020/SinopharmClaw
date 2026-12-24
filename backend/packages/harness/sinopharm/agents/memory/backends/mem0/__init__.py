"""mem0 memory backend -- HTTP client against the mem0 Platform API.

Drop-in contract: folder name == backend name == ``manager_class: mem0``.
"""

from .mem0_manager import Mem0Manager

#:被工厂所发现 ``_scan_backends``,文件夹名下为 ``mem0``.
MANAGER_CLASS = Mem0Manager
