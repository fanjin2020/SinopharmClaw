"""Helpers for asserting on paths the codebase spells in host-native style.

The provisioner's ``join_host_path`` deliberately preserves the host
filesystem style (explicit ``PureWindowsPath`` branch), and
``os.path.normpath`` re-spells POSIX inputs with backslashes on Windows, so
hostPath volume strings, docker ``--mount`` args and ``PYTHONPATH`` entries
carry ``\\`` on a Windows host where POSIX CI sees ``/``. Tests that match
segments inside such strings normalize with :func:`posix_path` instead of
hard-coding one separator; the replace is a no-op on POSIX inputs.
"""

import sys
from pathlib import Path


def long_test_path(path: Path) -> Path:
    """保留测试文件名的字节长度，避免 Windows 临时目录前缀占用传统路径限额。"""
    root = str(path)
    if sys.platform != "win32" or root.startswith("\\\\?\\"):
        return path
    return Path("\\\\?\\UNC\\" + root[2:] if root.startswith("\\\\") else "\\\\?\\" + root)


def posix_path(path: str) -> str:
    return path.replace("\\", "/")
