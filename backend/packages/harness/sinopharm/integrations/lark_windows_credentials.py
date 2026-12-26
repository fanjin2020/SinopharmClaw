"""在 Windows 下通过已打开的句柄检查并收紧凭据目录权限。"""

from __future__ import annotations

import csv
import ctypes
import stat
import struct
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path


def _resolve_current_user_sid() -> str:
    """Return the current process user's Windows SID, e.g. ``S-1-5-21-...``.

    ``whoami /user /fo csv /nh`` prints ``"<domain>\\<user>","<sid>"`` — the SID
    is the *second* CSV field — so we parse it with ``csv.reader`` rather than
    guessing a field position. SIDs are locale/display-name independent and
    are the single principal granted in the Windows allowlist below.
    """
    result = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"failed to resolve current Windows user SID: {result.stderr.strip() or result.stdout.strip()}")
    try:
        fields = next(csv.reader([result.stdout.strip()]))
    except (csv.Error, StopIteration) as exc:
        raise RuntimeError(f"unexpected whoami /user output: {result.stdout.strip()!r}") from exc
    if len(fields) < 2 or not fields[1].startswith("S-"):
        raise RuntimeError(f"unexpected whoami /user output: {result.stdout.strip()!r}")
    return fields[1]


def _windows_private_sddl(owner_sid: str, *, inheritable_full: bool) -> str:
    """SDDL for a protected owner-only descriptor that also transfers ownership.

    ``O:<owner SID>D:P(A;...;FA;;;<owner SID>)`` sets the security descriptor's
    owner to *owner_sid* and installs a protected DACL granting only *owner_sid*
    Full Access. The ``O:`` prefix is what lets the successor (attacker) lose
    implicit ``WRITE_DAC``.
    """
    ace = "(A;OICI;FA;;;" if inheritable_full else "(A;;FA;;;"
    return f"O:{owner_sid}D:P{ace}{owner_sid})"


def _windows_private_security_information() -> int:
    """Security-information flags: OWNER | DACL | PROTECTED_DACL."""
    return 0x00000001 | 0x00000004 | 0x80000000


# --- 手接相接的Windows认证- 树行走者- --
# 密生的拉克 CLI 树被硬化为"手相相相通"*原始种。
# A ``no-FILE_SHARE_DELETE`` 手柄本身不是重命名屏障( Name``os.rename`` 对象的目录授权 DELETE 或父目录的
# DELETE_CHILD,并且不需要重新打开目录。 DELETE。所以行者永远不重解路径名: 它打开了树一次，然后列举并打开/创建每个子目录 * 关系 * 已经打开的父目录
# 手柄 ``RootDirectory``,以及检查/从手柄上硬化。
# 因此，路径名交换不能重定向行走者的验证， ACL 更新，或转弯。

_FILE_LIST_DIRECTORY = 0x0001  # === FILE_READ_DATA 当目标为文件时
_FILE_READ_ATTRIBUTES = 0x0080
_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_WRITE_OWNER = 0x00080000
_SYNCHRONIZE = 0x00100000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_WINDOWS_NORMAL_SHARE = _FILE_SHARE_READ | _FILE_SHARE_WRITE
# 独家(共享=0)目录手柄使 ``SetSecurityInfo`` 自动
# 将可继承 ACE 的自动传播给现有子女，因此我们可以将最终的独家 OI
# - CI DACL 应用到目录 * 之前* 正在行走其(尚未确认)子女。
_WINDOWS_EXCLUSIVE_SHARE = 0
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# 祖先被携带只是为了保留所打开物体的身份，这样子目录们可以通过 ``RootDirectory`` 来被打开*相亲*; 他们从不被硬化，因此一个只读手柄(属性+同步)就足够了。
_WINDOWS_PIN_ACCESS = _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
# 证书根及其后人得到 ``SetSecurityInfo`` 开
# 口的手柄，所以他们还需要读取控制加写- DAC /写出所有者。
# 需要原始窗口 READ_CONTROL 特别是这个 SetSecurityInfo 路
# 径外加 WRITE_DAC / WRITE_OWNER ——经经验核实:省去产量
# ERROR_ACCESS_DENIED (WinError 5).
# ``FILE_LIST_DIRECTORY`` 需要目录控件， 所以 ``GetFileInformationByHandleEx``
# 说不定我们是故意的 ``FILE_READ_EA``.
_WINDOWS_HARDEN_ACCESS = _WINDOWS_PIN_ACCESS | _READ_CONTROL | _WRITE_DAC | _WRITE_OWNER | _FILE_LIST_DIRECTORY


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


class _WindowsFileInfo:
    """Attribute snapshot taken from an already-open handle."""

    def __init__(self, attributes: int, link_count: int) -> None:
        self.attributes = attributes
        self.link_count = link_count

    @property
    def reparse(self) -> bool:
        return bool(self.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    @property
    def is_dir(self) -> bool:
        return bool(self.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)


def _create_windows_handle_no_follow(
    path: Path,
    *,
    access: int,
    share: int = _WINDOWS_NORMAL_SHARE,
) -> int:
    """Open *path* by name, never following a reparse point.

    ``FILE_FLAG_OPEN_REPARSE_POINT`` opens the reparse point itself rather than
    following it; ``FILE_FLAG_BACKUP_SEMANTICS`` lets a directory be opened as a
    handle. This is used only to open the trusted base; every descendant is opened
    relative to an already-open parent handle, so the walker does not depend on the
    pathname remaining stable.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    handle = kernel32.CreateFileW(
        str(path),
        access,
        share,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _close_windows_handle(handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    if not kernel32.CloseHandle(handle):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_file_info_from_handle(handle: int) -> _WindowsFileInfo:
    """Read attributes of an already-open handle (never follows the pathname)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    info = _BY_HANDLE_FILE_INFORMATION()
    if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return _WindowsFileInfo(info.dwFileAttributes, info.nNumberOfLinks)


@contextmanager
def _windows_private_security_parts(owner_sid: str, *, inheritable_full: bool) -> Iterator[tuple[ctypes.c_void_p, ctypes.c_void_p]]:
    """Build an owner + protected owner-only descriptor and yield ``(owner, dacl)``.

    *owner* and *dacl* point into the descriptor; the caller applies the security within
    this context, which releases the descriptor on exit.
    """
    sddl = _windows_private_sddl(owner_sid, inheritable_full=inheritable_full)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    descriptor = ctypes.c_void_p()
    size = wintypes.DWORD()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        dacl_present = wintypes.BOOL()
        dacl_defaulted = wintypes.BOOL()
        dacl = ctypes.c_void_p()
        advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        advapi32.GetSecurityDescriptorDacl.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.BOOL),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.BOOL),
        ]
        if not advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(dacl_present), ctypes.byref(dacl), ctypes.byref(dacl_defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not dacl_present.value or not dacl.value:
            raise RuntimeError("private security descriptor has no DACL")

        owner_defaulted = wintypes.BOOL()
        owner = ctypes.c_void_p()
        advapi32.GetSecurityDescriptorOwner.restype = wintypes.BOOL
        advapi32.GetSecurityDescriptorOwner.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.BOOL),
        ]
        if not advapi32.GetSecurityDescriptorOwner(descriptor, ctypes.byref(owner), ctypes.byref(owner_defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not owner.value:
            raise RuntimeError("private security descriptor has no owner")
        yield owner, dacl
    finally:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(descriptor)


def _set_windows_security_info_handle(handle: int, owner_sid: str, *, inheritable_full: bool) -> None:
    """Apply an owner + protected owner-only DACL to an open object handle.

    This is the handle variant of ``SetNamedSecurityInfoW``: it acts on the
    already-open object, so it cannot be redirected by a concurrent pathname
    replacement. No intermediate parent-inherited DACL is written before this final
    handle-bound call, so a failure is surfaced to the caller rather than leaving a
    broadened intermediate ACL in place.
    """
    with _windows_private_security_parts(owner_sid, inheritable_full=inheritable_full) as (owner, dacl):
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.SetSecurityInfo.restype = wintypes.DWORD
        advapi32.SetSecurityInfo.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        result = advapi32.SetSecurityInfo(
            handle,
            1,  # SE_FILE_OBJECT
            _windows_private_security_information(),
            owner,
            None,
            dacl,
            None,
        )
        if result != 0:
            raise ctypes.WinError(result)


_FILE_DIRECTORY_FILE = 0x00000001
_FILE_OPEN_REPARSE_POINT = 0x00200000
_FILE_OPEN_FOR_BACKUP_INTENT = 0x00004000
_FILE_OPEN_IF = 3
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_OBJ_CASE_INSENSITIVE = 0x00000040
_FILE_FULL_DIRECTORY_RESTART_INFO = 0x0F
_FILE_FULL_DIRECTORY_INFO = 0x0E
_ERROR_NO_MORE_FILES = 18


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", wintypes.LPWSTR)]


class _OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IO_STATUS_BLOCK(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_long), ("Information", ctypes.c_void_p)]


def _windows_unicode_string(name: str) -> tuple[_UNICODE_STRING, ctypes.Array]:
    """Build a ``UNICODE_STRING`` over *name*, sized in bytes (UTF-16 code units).

    ``create_unicode_buffer`` allocates for the UTF-16 representation, so non-BMP
    characters (surrogate pairs) are sized correctly; ``Length`` excludes the
    terminating NUL while ``MaximumLength`` includes it. The caller must keep the
    returned buffer alive for the duration of the Win32 call.
    """
    buf = ctypes.create_unicode_buffer(name)
    us = _UNICODE_STRING()
    us.Buffer = ctypes.cast(buf, wintypes.LPWSTR)
    us.Length = ctypes.sizeof(buf) - ctypes.sizeof(ctypes.c_wchar)
    us.MaximumLength = ctypes.sizeof(buf)
    return us, buf


def _object_attributes(parent_handle: int, name: str) -> tuple[_OBJECT_ATTRIBUTES, ctypes.Array]:
    """Build ``OBJECT_ATTRIBUTES`` for *name* relative to *parent_handle*."""
    us, buf = _windows_unicode_string(name)
    oa = _OBJECT_ATTRIBUTES()
    oa.Length = ctypes.sizeof(_OBJECT_ATTRIBUTES)
    oa.RootDirectory = parent_handle
    oa.ObjectName = ctypes.pointer(us)
    oa.Attributes = _OBJ_CASE_INSENSITIVE
    return oa, buf


def _nt_open_relative(
    parent_handle: int,
    name: str,
    *,
    access: int,
    directory: bool,
    share: int = _WINDOWS_NORMAL_SHARE,
) -> int:
    """Open *name* relative to *parent_handle*, no-follow (never follows a junction)."""
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.NtOpenFile.restype = ctypes.c_long
    ntdll.NtOpenFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        ctypes.POINTER(_OBJECT_ATTRIBUTES),
        ctypes.POINTER(_IO_STATUS_BLOCK),
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    oa, _buf = _object_attributes(parent_handle, name)
    io = _IO_STATUS_BLOCK()
    handle = wintypes.HANDLE()
    options = _FILE_OPEN_REPARSE_POINT | _FILE_OPEN_FOR_BACKUP_INTENT | (_FILE_DIRECTORY_FILE if directory else 0)
    status = ntdll.NtOpenFile(
        ctypes.byref(handle),
        access,
        ctypes.byref(oa),
        ctypes.byref(io),
        share,
        options,
    )
    if status != 0:
        raise ctypes.WinError(_ntstatus_to_dos(status))
    return handle.value


def _nt_create_dir_relative(
    parent_handle: int,
    name: str,
    *,
    access: int,
    share: int = _WINDOWS_NORMAL_SHARE,
) -> int:
    """Create *name* as a directory relative to *parent_handle* and open it."""
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.NtCreateFile.restype = ctypes.c_long
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        ctypes.POINTER(_OBJECT_ATTRIBUTES),
        ctypes.POINTER(_IO_STATUS_BLOCK),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
    ]
    oa, _buf = _object_attributes(parent_handle, name)
    io = _IO_STATUS_BLOCK()
    handle = wintypes.HANDLE()
    options = _FILE_DIRECTORY_FILE | _FILE_OPEN_REPARSE_POINT | _FILE_OPEN_FOR_BACKUP_INTENT
    status = ntdll.NtCreateFile(
        ctypes.byref(handle),
        access,
        ctypes.byref(oa),
        ctypes.byref(io),
        None,
        _FILE_ATTRIBUTE_DIRECTORY,
        share,
        _FILE_OPEN_IF,
        options,
        None,
        0,
    )
    if status != 0:
        raise ctypes.WinError(_ntstatus_to_dos(status))
    return handle.value


def _ntstatus_to_dos(status: int) -> int:
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_long]
    return ntdll.RtlNtStatusToDosError(status)


def _enumerate_directory_handle(handle: int) -> Iterator[str]:
    """Yield entry names directly from a directory handle (no pathname re-resolution)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    info_class = _FILE_FULL_DIRECTORY_RESTART_INFO
    buffer = ctypes.create_string_buffer(65536)
    while True:
        ok = kernel32.GetFileInformationByHandleEx(handle, info_class, ctypes.byref(buffer), ctypes.sizeof(buffer))
        if not ok:
            err = ctypes.get_last_error()
            if err == _ERROR_NO_MORE_FILES:
                return
            raise ctypes.WinError(err)
        info_class = _FILE_FULL_DIRECTORY_INFO
        data = buffer.raw
        offset = 0
        while True:
            (next_offset,) = struct.unpack_from("<I", data, offset)
            (name_len,) = struct.unpack_from("<I", data, offset + 60)
            name = data[offset + 68 : offset + 68 + name_len].decode("utf-16-le")
            if name not in (".", ".."):
                yield name
            if next_offset == 0:
                break
            offset += next_offset


class _WindowsTreeHandle:
    """A no-follow handle to one credential-tree object.

    Attribute inspection, the security update, enumeration, and child open/create
    all operate through this single handle. Children are opened/created *relative*
    to this handle (``RootDirectory``) rather than by re-resolving a pathname, so
    a pathname swap cannot redirect validation, the ACL update, or traversal.
    """

    def __init__(self, path: Path, handle: int, info: _WindowsFileInfo) -> None:
        self.path = path
        self._handle = handle
        self.info = info

    def set_security(self, owner_sid: str, *, inheritable_full: bool) -> None:
        _set_windows_security_info_handle(self._handle, owner_sid, inheritable_full=inheritable_full)

    def enumerate(self) -> Iterator[str]:
        yield from _enumerate_directory_handle(self._handle)

    def open_child(self, name: str) -> _WindowsTreeHandle:
        handle = _nt_open_relative(
            self._handle,
            name,
            access=_WINDOWS_HARDEN_ACCESS,
            directory=False,
            share=_WINDOWS_EXCLUSIVE_SHARE,
        )
        return _wrap_windows_handle(self.path / name, handle)

    def open_or_create_child_dir(self, name: str) -> _WindowsTreeHandle:
        """Open (or create) a child directory relative to this handle, exclusively."""
        try:
            handle = _nt_open_relative(
                self._handle,
                name,
                access=_WINDOWS_HARDEN_ACCESS,
                directory=True,
                share=_WINDOWS_EXCLUSIVE_SHARE,
            )
        except FileNotFoundError:
            handle = _nt_create_dir_relative(
                self._handle,
                name,
                access=_WINDOWS_HARDEN_ACCESS,
                share=_WINDOWS_EXCLUSIVE_SHARE,
            )
        return _wrap_windows_handle(self.path / name, handle)

    def close(self) -> None:
        _close_windows_handle(self._handle)

    def __enter__(self) -> _WindowsTreeHandle:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _wrap_windows_handle(
    path: Path,
    handle: int,
    *,
    reject_reparse: bool = True,
    full_path: Path | None = None,
) -> _WindowsTreeHandle:
    """Read handle info, reject a reparse point, and wrap the handle (closing on error)."""
    try:
        info = _windows_file_info_from_handle(handle)
        target = full_path or path
        if reject_reparse and info.reparse:
            raise ValueError(f"Lark CLI credential path must not be a reparse point: {target}")
        return _WindowsTreeHandle(target, handle, info)
    except BaseException:
        _close_windows_handle(handle)
        raise


def _open_windows_pinned(
    path: Path,
    *,
    access: int,
    reject_reparse: bool = True,
    share: int = _WINDOWS_NORMAL_SHARE,
) -> _WindowsTreeHandle:
    """Open *path* by name, no-follow and pin it (used only for the trusted base)."""
    handle = _create_windows_handle_no_follow(path, access=access, share=share)
    return _wrap_windows_handle(path, handle, reject_reparse=reject_reparse)


def _open_or_create_dir_relative(
    parent: _WindowsTreeHandle,
    name: str,
    *,
    full_path: Path,
    access: int,
    share: int = _WINDOWS_NORMAL_SHARE,
) -> _WindowsTreeHandle:
    """Open a child directory relative to *parent*, creating it if absent."""
    try:
        handle = _nt_open_relative(parent._handle, name, access=access, directory=True, share=share)
    except FileNotFoundError:
        handle = _nt_create_dir_relative(parent._handle, name, access=access, share=share)
    return _wrap_windows_handle(full_path, handle)


def _required_credential_child_dirs(path: Path, root: Path) -> tuple[str, ...]:
    """Return the required sub-directories to ensure beneath *path* before enumerating."""
    if path == root:
        return ("config", "data")
    if path == root / "config":
        return ("locks",)
    return ()


class _WindowsWalkFrame:
    """One active directory frame in the iterative hardening walk.

    An ancestor frame keeps its exclusive directory handle open while deeper frames process
    descendants, which preserves the object-identity/exclusive-share invariant without
    Python recursion (an unbounded tree depth).
    """

    __slots__ = ("path", "handle", "iterator", "close_when_done")

    def __init__(self, path: Path, handle: _WindowsTreeHandle, *, close_when_done: bool) -> None:
        self.path = path
        self.handle = handle
        self.iterator = None
        self.close_when_done = close_when_done


def _walk_and_harden_windows_handle(root_path: Path, root_handle: _WindowsTreeHandle, owner_sid: str, root: Path) -> None:
    """Iteratively validate + harden a credential-tree object using handle-relative traversal.

    A file is only hardened if it has exactly one link: an NTFS hard link shares the
    underlying file object, so changing its security descriptor would also change the
    owner/DACL of every other hard-link path. Directories are opened exclusively (share=0):
    ``SetSecurityInfo`` therefore does not propagate the final inheritable OI|CI ACE into
    as-yet-unvalidated children, and the namespace is locked while it is enumerated. This is a
    plain DFS over a stack rather than recursion, so an unbounded tree depth cannot hit the
    Python recursion limit.
    """
    stack: list[_WindowsWalkFrame] = [_WindowsWalkFrame(root_path, root_handle, close_when_done=False)]
    try:
        while stack:
            frame = stack[-1]
            if frame.iterator is None:
                info = frame.handle.info
                if info.reparse:
                    raise ValueError(f"Lark CLI credential path must not be a reparse point: {frame.path}")
                if not info.is_dir:
                    if info.link_count != 1:
                        raise ValueError(f"Lark CLI credential file must not be hard-linked: {frame.path}")
                    frame.handle.set_security(owner_sid, inheritable_full=False)
                    stack.pop()
                    if frame.close_when_done:
                        frame.handle.close()
                    continue
                frame.handle.set_security(owner_sid, inheritable_full=True)
                for name in _required_credential_child_dirs(frame.path, root):
                    with frame.handle.open_or_create_child_dir(name):
                        pass
                frame.iterator = frame.handle.enumerate()
            try:
                name = next(frame.iterator)
            except StopIteration:
                stack.pop()
                if frame.close_when_done:
                    frame.handle.close()
                continue
            child = frame.handle.open_child(name)
            stack.append(_WindowsWalkFrame(frame.path / name, child, close_when_done=True))
    except BaseException:
        # 一个硬链接/复发后人会提高中行。关闭每个开口的小孩帧的手柄，所以不会漏出(调用方拥有根柄并单独关闭).
        for frame in reversed(stack):
            if frame.close_when_done:
                frame.handle.close()
        raise
