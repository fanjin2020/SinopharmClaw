"""Shared classification of skill-package files by name and leading bytes.

The installer, the export guard, and SkillScan must agree on which files are
code and which bytes mark an executable, so both rules live only here.
"""

from __future__ import annotations

from pathlib import PurePath, PurePosixPath

#:填充符字节一个可执行的魔法可能隐藏在后面: ASCII 白相间(空间,
#:table, LF, CR,垂直分出，形式活化)和 NUL 活化。
_EXEC_SNIFF_FILLER = b" \t\n\r\x0b\x0c\x00"
#: UTF -8 BOM 充值器只是整个序列: 它的上个字节
# ``\xbf``:也打开了Mach-O fat64 小后端魔法，所以不能剥去。
#: byte-wise.
_UTF8_BOM = b"\xef\xbb\xbf"
#: 排行榜上排行榜上排行榜: 最多 ``_EXEC_SNIFF_LIMIT - 1``:
# (63) 填入字节被跳出。 64个或更多个报告没有魔法。
_EXEC_SNIFF_LIMIT = 64

CODE_SUFFIXES = frozenset({".bash", ".bat", ".cjs", ".cmd", ".hta", ".js", ".jse", ".mjs", ".php", ".pl", ".ps1", ".psm1", ".py", ".rb", ".sct", ".sh", ".ts", ".vbe", ".vbs", ".wsf", ".zsh"})
# 每个变体的全能魔法——一个更短的共
# 享前缀也会匹配不可执行的数据文件。
_EXECUTABLE_MAGIC_PREFIXES = (
    b"\x7fELF",  # ELF
    b"MZ",  # PE/DOS
    b"\xfe\xed\xfa\xce",  # 马克-O 32 位大后方
    b"\xfe\xed\xfa\xcf",  # 马克-O 64位大调
    b"\xce\xfa\xed\xfe",  # 3 二位小调奏鸣曲
    b"\xcf\xfa\xed\xfe",  # 马克-O 64 位小后端
    b"\xca\xfe\xba\xbe",  # 肥胖的二进制大调
    b"\xbe\xba\xfe\xca",  # 马克 -O胖二进制小仙人
    b"\xca\xfe\xba\xbf",  # 马克-O Fat64 二进制大调
    b"\xbf\xba\xfe\xca",  # 肥胖的一等二等元
)


def _posix(path: str | PurePath) -> PurePosixPath:
    return PurePosixPath(str(path).replace("\\", "/"))


def is_scripts_member(path: str | PurePath) -> bool:
    """Return whether a package-relative path is a member of the top-level ``scripts/`` directory."""
    posix = _posix(path)
    return bool(posix.parts) and posix.parts[0] == "scripts"


def is_code_path(path: str | PurePath) -> bool:
    """Return whether a package-relative path is code by name: a ``scripts/`` member or a code suffix."""
    return is_scripts_member(path) or _posix(path).suffix.lower() in CODE_SUFFIXES


def is_code_file(path: str | PurePath, head: bytes) -> bool:
    """Return whether a package file is code; an extensionless file also counts when ``head`` starts with a shebang."""
    return is_code_path(path) or (not _posix(path).suffix and head.startswith(b"#!"))


# :字节调用方应该交出这样一个被封顶的填充器跑出并加上最长的:魔法总是适合嗅取窗口。
# 最多63个填字节被容忍，所以一个4个字节的魔法在67个字节中相合。
EXEC_SNIFF_BYTES = (_EXEC_SNIFF_LIMIT - 1) + max(len(magic) for magic in _EXECUTABLE_MAGIC_PREFIXES)


def _leading_filler_length(head: bytes) -> int:
    offset = 0
    while offset < len(head):
        if head[offset] in _EXEC_SNIFF_FILLER:
            offset += 1
        elif head.startswith(_UTF8_BOM, offset):
            offset += len(_UTF8_BOM)
        else:
            break
    return offset


def executable_binary_magic(prefix: bytes) -> bytes | None:
    """Return the executable magic after a bounded leading-filler run.

    Native loaders require the magic at offset 0. This extends the existing
    offset-0 probe to catch filler-prefixed payloads and mislabeled files that
    can evade a strict first-byte check. ``_EXEC_SNIFF_LIMIT`` is a
    false-positive bound for short magics such as ``MZ``, not a security limit;
    a run of that many or more filler bytes is outside the sniff.
    """
    offset = _leading_filler_length(prefix[:_EXEC_SNIFF_LIMIT])
    if offset >= _EXEC_SNIFF_LIMIT or offset >= len(prefix):
        return None
    return next((magic for magic in _EXECUTABLE_MAGIC_PREFIXES if prefix.startswith(magic, offset)), None)


def is_executable_binary_prefix(prefix: bytes) -> bool:
    """Detect ELF, PE, and Mach-O executables by magic bytes.

    Tolerates a bounded leading filler run (see
    :func:`executable_binary_magic`); callers passing only a head window
    should provide at least ``EXEC_SNIFF_BYTES`` bytes.
    """
    return executable_binary_magic(prefix) is not None
