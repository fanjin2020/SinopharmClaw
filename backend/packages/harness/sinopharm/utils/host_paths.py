"""Portability checks for host-visible path segments."""

from __future__ import annotations

import os
from pathlib import Path


def extended_length_path(path: Path) -> Path:
    """Use Windows' extended namespace for local filesystem access.

    Prefix before appending children: even a short root can contain a long
    document filename. Normalize ordinary paths before adding the prefix;
    extended paths bypass Win32's ordinary path normalization. This is lexical
    only: callers must still resolve symlinks and enforce their own confinement.
    Existing extended/device namespaces (including named pipes) are returned
    unchanged, without normalizing their segments.
    POSIX paths are unchanged. Do not use this spelling for Docker mount sources
    or persisted relative paths.
    """
    if os.name != "nt":
        return path
    if str(path).startswith(("\\\\?\\", "\\\\.\\")):
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\"):
        # Win32只接受\\\?\ UNC \server\share\.;
        # 一个没有股份的根 UNC 不是有效的设备路径(\\ server,
        # \\ server\或赤),所以保留其普通拼写而不是伪造无效的。
        server, separator, share = absolute[2:].partition("\\")
        if server and separator and share:
            return Path("\\\\?\\UNC\\" + absolute[2:])
        return Path(absolute)
    return Path("\\\\?\\" + absolute)


# Windows还将 ISO -8859-1上标数字1,2和3作为设备编号处理。
# https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file
# CONIN 美元)和 CONOUT 美元)打开了控制台输入和输出缓冲器，而不是普通文件。
# https://learn.microsoft.com/en-us/windows/console/console-handles
_WINDOWS_RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {f"COM{i}" for i in "123456789¹²³"} | {f"LPT{i}" for i in "123456789¹²³"})


def windows_incompatible_segment(segment: str) -> str | None:
    """Return a reason when *segment* is unsafe to create as a host path component.

    Reserved device names and trailing dots or spaces are rejected on every
    platform when a name is created: uploads, new custom-skill support files,
    and sandbox writes of a path that is not already stored. Reads, deletes of
    an existing support file, and access to a path that already exists on the
    host do not use this check. Those names alias devices or are silently
    stripped on Windows.

    ``.`` and ``..`` are ignored here; callers already reject traversal.
    Do not reject colons, quotes, or control characters here.
    """
    if segment in {"", ".", ".."}:
        return None
    if segment.endswith((" ", ".")):
        return "trailing dot or space"
    # Windows忽略了 ASCII 设备名扩展前的空格 NUL.txt).
    # 仅用于比较的调理。 普通文件名必须保留其空格。
    stem = segment.split(".", 1)[0].rstrip(" ")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        return "reserved Windows device name"
    return None
