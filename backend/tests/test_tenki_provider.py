"""Unit tests for the Tenki community sandbox provider.

These run in CI without ``tenki`` installed: they cover the lazy-import
error path, provider lifecycle, path-safety guards, the native ``fs`` file
round-trip, warm-pool mechanics, and scope resolution — none of which need a live
sandbox. A single opt-in integration test (``test_integration_real_sandbox``)
exercises a real Tenki microVM end to end when ``TENKI_API_KEY`` is set.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import types

import pytest

from deerflow.community.tenki.provider import _BOOTSTRAP_TIMEOUT, TenkiSandboxProvider, _import_client
from deerflow.community.tenki.sandbox import TenkiSandbox
from deerflow.config.app_config import AppConfig

# 假的天基，你来这干什么? SDK ────────────────────────────────────────────────────


class _FakeResult:
    def __init__(self, exit_code: int = 0, stdout: bytes = b"", stderr: bytes = b"", timed_out: bool = False) -> None:
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode(errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode(errors="replace")


class _FakeSessionTerminatedError(RuntimeError):
    """Stand-in whose class name matches a Tenki terminal error."""


# 重命名为 ``type(e).__name__``,与适配器的终端名集相匹配。
_FakeSessionTerminatedError.__name__ = "SessionTerminatedError"


class _FakeMissingFileError(Exception):
    """Stand-in for ``tenki_sandbox.errors.FileNotFoundError`` (matched by name)."""


_FakeMissingFileError.__name__ = "FileNotFoundError"


class _FakeFileInfo:
    def __init__(self, path: str, size: int) -> None:
        self.path = path
        self.size = size
        self.is_dir = False


class _FakeFS:
    """In-memory stand-in for Tenki's native ``sandbox.fs`` API."""

    _READ_FRAME = 64  # 很小，所以多框读取

    def __init__(self, owner: _FakeSandbox) -> None:
        self._owner = owner

    def _guard(self) -> None:
        if self._owner.fs_error is not None:
            raise self._owner.fs_error

    def mkdir(self, path: str, *, recursive: bool = True, mode: int = 0o755) -> None:
        self._guard()
        self._owner.dirs.add(path)

    def read_bytes(self, path: str) -> bytes:
        self._guard()
        if path not in self._owner.files:
            raise _FakeMissingFileError(f"no such file or directory: {path}")
        return self._owner.files[path]

    def read_text(self, path: str, *, encoding: str = "utf-8") -> str:
        return self.read_bytes(path).decode(encoding, errors="replace")

    def read_stream(self, path: str, *, offset: int = 0, length: int = 0, chunk_bytes: int = 0):
        # 发电机，如真相 SDK:在活取时出错表面。
        data = self.read_bytes(path)
        for i in range(0, len(data), self._READ_FRAME):
            yield data[i : i + self._READ_FRAME]

    def write_stream(self, path: str, chunks, *, mode: int = 0o644, truncate: bool = True, sync: bool = False) -> None:
        self._guard()
        frames = list(chunks)
        self._owner.write_frame_counts.append(len(frames))
        self._owner.files[path] = b"".join(frames)

    def stat(self, path: str) -> _FakeFileInfo:
        self._guard()
        if path not in self._owner.files:
            raise _FakeMissingFileError(f"no such file or directory: {path}")
        return _FakeFileInfo(path, len(self._owner.files[path]))


def _search_inner(script: str) -> str:
    """The grep/find command inside ``remote_search_command``, or ``script`` itself."""
    if "__DF_SEARCH_STATUS__:" not in script:
        return script
    return script[script.index("{ ") + 2 : script.index('; echo $? > "$_st"; }')]


class _FakeSandbox:
    """A fake tenki ``Sandbox``: a native ``fs`` API plus the handful of shell
    commands the adapter still emits for search, backed by one in-memory
    filesystem — so file and search round-trips are exercised for real.
    """

    def __init__(
        self,
        *,
        exec_error: Exception | None = None,
        close_error: Exception | None = None,
        fs_error: Exception | None = None,
        wait_ready_error: Exception | None = None,
    ) -> None:
        self.id = "remote-session-id"
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = set()
        self.write_frame_counts: list[int] = []
        self.exec_calls: list[dict] = []
        self.exec_error = exec_error
        self.close_error = close_error
        self.fs_error = fs_error
        self.wait_ready_error = wait_ready_error
        self.wait_ready_calls = 0
        self.closed = False
        self.fs = _FakeFS(self)

    def wait_ready(self, timeout: float = 180) -> None:
        self.wait_ready_calls += 1
        if self.wait_ready_error is not None:
            raise self.wait_ready_error

    def exec(self, *argv: str, cwd=None, env=None, timeout=None):
        self.exec_calls.append({"argv": argv, "cwd": cwd, "env": env, "timeout": timeout})
        if self.exec_error is not None:
            raise self.exec_error
        if argv[:2] == ("sh", "-lc"):
            return self._run_script(argv[2])
        return _FakeResult()

    def _run_script(self, script: str) -> _FakeResult:
        if script == "echo ok":
            return _FakeResult(stdout=b"ok\n")
        if script == "failing-tests":
            return _FakeResult(exit_code=1, stdout=b"5 passed, 1 error\n")
        if "BOOTSTRAP_OK" in script:  # 提供方创建时的靴子脚本
            return _FakeResult(stdout=b"BOOTSTRAP_OK\n")
        if "__DF_SEARCH_STATUS__:" in script:
            return self._search(script)
        if script.startswith("find ") or "find -H " in script:
            match = re.search(r"(?:^|[\s;{])find(?:\s+-[HLP])*\s+(\S+)", script)
            root = match.group(1).strip("'\"") if match else ""
            hits = [p for p in self.files if p == root or p.startswith(f"{root.rstrip('/')}/")]
            listing = ("\n".join(hits) + "\n") if hits else ""
            if "__DF_FIND_STATUS__:" in script:
                status = 0 if hits else 1
                marker = "0" if hits else "missing"
                return _FakeResult(stdout=f"{listing}\n__DF_FIND_STATUS__:{marker}\n".encode(), exit_code=status)
            return _FakeResult(stdout=listing.encode())
        if script.startswith("grep "):
            # 腺体 < flags > -e <pattern > <root > 2>/dev/null 头-头-恩
            tokens = shlex.split(script)
            needle, root = tokens[tokens.index("-e") + 1], tokens[tokens.index("-e") + 2]
            lines = []
            for path, blob in sorted(self.files.items()):
                if not path.startswith(root):
                    continue
                for n, text in enumerate(blob.decode(errors="replace").splitlines(), start=1):
                    if needle in text:
                        lines.append(f"{path}:{n}:{text}")
            return _FakeResult(stdout=("\n".join(lines) + "\n").encode() if lines else b"")
        return _FakeResult()

    def _search(self, script: str) -> _FakeResult:
        # remote_search_command: 根存在检查，再用被包的搜索及其状态标记。
        root = shlex.split(re.search(r"\[ ! -e (.+?) \]; then", script).group(1))[0].rstrip("/") or "/"
        if not any(p == root or p.startswith(f"{root}/") for p in (*self.files, *self.dirs)):
            return _FakeResult(stdout=b"__DF_SEARCH_STATUS__:missing\n")
        inner = _search_inner(script)
        listing = self._run_script(inner).stdout_text
        status = 0 if listing or inner.startswith("find ") else 1
        return _FakeResult(stdout=f"{listing}\n__DF_SEARCH_STATUS__:{status}\n".encode())

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeWorkspace:
    """Mirrors tenki 1.0.2 ``IdentityWorkspace``: id and name, no ``projects``."""

    def __init__(self, id: str, name: str) -> None:
        self.id = id
        self.name = name


class _FakeIdentity:
    def __init__(self, workspaces: list[_FakeWorkspace]) -> None:
        self.workspaces = workspaces


class _FakeClient:
    def __init__(self, *, workspaces=None, sandbox_factory=None, **kwargs) -> None:
        self.create_count = 0
        self.create_kwargs: list[dict] = []
        self._sandbox_factory = sandbox_factory or (lambda: _FakeSandbox())
        self.last_sandbox: _FakeSandbox | None = None
        self._by_id: dict[str, _FakeSandbox] = {}
        self._workspaces = workspaces if workspaces is not None else [_FakeWorkspace("ws1", "Workspace")]

    def who_am_i(self):
        return _FakeIdentity(self._workspaces)

    # 关键词是专一的，并且是故意的 WITHOUT **克瓦格，反射出
    # tenki 1.0.2' Client.create. 0:0时
    # 代的双人接受**克瓦格，因此它吞并了 project_id 真正
    # 的1.x拒绝和套房，而一个不能产生沙箱的提供方。 一个出乎意料的
    # 克瓦格必须在这里像反对 SDK 一样是一个 TypeError.
    def create(
        self,
        *,
        name=None,
        workspace_id=None,
        sticky=False,
        wait=True,
        max_duration=None,
        image=None,
        cpu_cores=None,
        memory_mb=None,
        env=None,
    ):
        kwargs = {
            "name": name,
            "workspace_id": workspace_id,
            "sticky": sticky,
            "wait": wait,
        }
        for key, value in (
            ("max_duration", max_duration),
            ("image", image),
            ("cpu_cores", cpu_cores),
            ("memory_mb", memory_mb),
            ("env", env),
        ):
            if value is not None:
                kwargs[key] = value
        self.create_count += 1
        self.create_kwargs.append(kwargs)
        sandbox = self._sandbox_factory()
        sandbox.id = f"sb{self.create_count}"
        self._by_id[sandbox.id] = sandbox
        self.last_sandbox = sandbox
        return sandbox

    def get(self, sandbox_id):
        return self._by_id[sandbox_id]


# 配置结巴


def _stub_config(sandbox_attrs=None):
    attrs = sandbox_attrs or {}
    return types.SimpleNamespace(sandbox=types.SimpleNamespace(**attrs))


def _install(monkeypatch, *, client=None, config_attrs=None):
    """Construct a provider with get_app_config + _import_client stubbed."""
    monkeypatch.setattr(
        "deerflow.community.tenki.provider.get_app_config",
        lambda: _stub_config(config_attrs),
    )
    if client is not None:
        monkeypatch.setattr(
            "deerflow.community.tenki.provider._import_client",
            lambda: lambda **kw: client,
        )
    provider = TenkiSandboxProvider()
    return provider


def _no_tenki(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "tenki_sandbox", None)


# 懒惰导入 QQ


def test_import_client_missing_raises_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tenki(monkeypatch)
    with pytest.raises(ImportError, match=r"deerflow-harness\[tenki\]"):
        _import_client()


def test_acquire_without_tenki_raises_and_shuts_down_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deerflow.community.tenki.provider.get_app_config", lambda: _stub_config())
    _no_tenki(monkeypatch)
    provider = TenkiSandboxProvider()
    try:
        with pytest.raises(ImportError, match=r"deerflow-harness\[tenki\]"):
            provider.acquire("thread-1", user_id="u")
    finally:
        provider.shutdown()
    provider.shutdown()  # idempotent


# 适配器:卫兵，入室，输出，终端检测 QQ


def test_guard_traversal() -> None:
    assert TenkiSandbox._guard_traversal("/mnt/user-data/workspace/a.txt") == "/mnt/user-data/workspace/a.txt"
    assert TenkiSandbox._guard_traversal("relative/ok.txt") == "relative/ok.txt"
    with pytest.raises(PermissionError):
        TenkiSandbox._guard_traversal("/mnt/user-data/../etc/passwd")
    with pytest.raises(ValueError):
        TenkiSandbox._guard_traversal("")


def test_resolve_path_remaps_virtual_prefix_to_home() -> None:
    box = TenkiSandbox("sb", _FakeSandbox(), home_dir="/home/tenki")
    assert box._resolve_path("/mnt/user-data") == "/home/tenki"
    assert box._resolve_path("/mnt/user-data/workspace/a.txt") == "/home/tenki/workspace/a.txt"
    # 非虚拟绝对路径通过不变。
    assert box._resolve_path("/etc/hostname") == "/etc/hostname"
    with pytest.raises(PermissionError):
        box._resolve_path("/mnt/user-data/../etc/passwd")


def test_download_file_guards_reject_before_touching_sandbox() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    with pytest.raises(PermissionError):
        box.download_file("/etc/passwd")  # 虚拟前缀外
    with pytest.raises(PermissionError):
        box.download_file("/mnt/user-data/../etc/passwd")  # traversal
    assert fake.exec_calls == []  # 警卫在任何执行官面前长大


def test_execute_command_rejects_invalid_env_key() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    with pytest.raises(ValueError, match=r"POSIX"):
        box.execute_command("echo hi", env={"BAD KEY": "x"})


def test_execute_command_formats_stdout_and_forwards_env_timeout() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake, default_env={"BASE": "1"})
    out = box.execute_command("echo ok", env={"EXTRA": "2"}, timeout=5)
    assert out == "ok\n"  # 合并输出为逐字记录(boxlite/e2b)
    call = fake.exec_calls[-1]
    assert call["argv"] == ("sh", "-lc", "echo ok")
    assert call["env"] == {"BASE": "1", "EXTRA": "2"}
    assert call["timeout"] == 5
    assert call["cwd"] is None  # 没有强制 cwd; 运行于沙箱默认目录


def test_execute_command_appends_exit_marker_when_failure_has_output() -> None:
    """LocalSandbox parity: a nonzero exit survives in the output text even
    when the command produced output (acceptance-checklist evidence)."""
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    assert box.execute_command("failing-tests") == "5 passed, 1 error\n\nExit Code: 1"


def test_execute_command_returns_error_as_text() -> None:
    box = TenkiSandbox("sb", _FakeSandbox(exec_error=RuntimeError("boom")))
    assert box.execute_command("echo hi") == "Error: boom"


@pytest.mark.parametrize("exit_code", [0, 143])
@pytest.mark.parametrize("stdout,stderr", [(b"partial output", b"diagnostic"), (b"", b"")])
def test_execute_command_reports_timeout_and_preserves_output(monkeypatch, exit_code, stdout, stderr) -> None:
    fake = _FakeSandbox()
    monkeypatch.setattr(fake, "_run_script", lambda script: _FakeResult(exit_code=exit_code, stdout=stdout, stderr=stderr, timed_out=True))
    invalidated = []
    box = TenkiSandbox("sb", fake, on_terminal_failure=lambda *args: invalidated.append(args))

    output = box.execute_command("sleep 10", timeout=1)

    assert "Error: command timed out" in output
    assert output.endswith("Exit Code: 124")
    assert stdout.decode() in output
    assert stderr.decode() in output
    assert len(fake.exec_calls) == 1
    assert fake.exec_calls[0]["timeout"] == 1
    assert not invalidated
    assert not box.is_closed


def test_execute_command_closed_returns_error() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.close()
    assert box.execute_command("echo hi") == "Error: sandbox has been closed"


def test_terminal_failure_triggers_callback() -> None:
    invalidated: list[tuple[str, str]] = []
    box = TenkiSandbox(
        "sb",
        _FakeSandbox(exec_error=_FakeSessionTerminatedError("session gone")),
        on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)),
    )
    out = box.execute_command("echo hi")
    assert out == "Error: session gone"
    assert invalidated == [("sb", "session gone")]


def test_regular_error_does_not_trigger_terminal_callback() -> None:
    invalidated: list[tuple[str, str]] = []
    box = TenkiSandbox(
        "sb",
        _FakeSandbox(exec_error=RuntimeError("user command failed")),
        on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)),
    )
    box.execute_command("echo hi")
    assert invalidated == []


def test_transient_transport_error_is_not_retried_and_not_evicted() -> None:
    # exec不是幂等，所以一个瞬态的运输错误 NOT
    # 必须重新测试(再运行可以使命令的副作用翻
    # 倍或重复一个基数64写块),它会以文字出场，并
    # 且——而不是作为终端会话错误——不会驱逐沙箱。
    invalidated: list[tuple[str, str]] = []
    fake = _FakeSandbox(exec_error=RuntimeError("UNAVAILABLE: Socket closed"))
    box = TenkiSandbox("sb", fake, on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)))
    out = box.execute_command("echo ok")
    assert out.startswith("Error:")
    assert len(fake.exec_calls) == 1  # 完全执行一次——不重试
    assert invalidated == []  # 临时，不是终点站 ——沙箱没有被逐出


def test_connection_error_is_terminal() -> None:
    invalidated: list[tuple[str, str]] = []
    box = TenkiSandbox(
        "sb",
        _FakeSandbox(exec_error=ConnectionError("reset")),
        on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)),
    )
    box.execute_command("echo hi")
    assert invalidated == [("sb", "reset")]


def test_close_is_idempotent() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.close()
    box.close()  # idempotent
    assert box.is_closed is True
    assert fake.closed is True


def test_close_failure_leaves_sandbox_retryable() -> None:
    # 在失败终止前标记关闭的适配器会拖住一个运行(拨号)
    # microVM,没有可用的手柄来重新测试它。
    fake = _FakeSandbox(close_error=RuntimeError("terminate rejected"))
    box = TenkiSandbox("sb", fake)
    with pytest.raises(RuntimeError, match="terminate rejected"):
        box.close()
    assert box.is_closed is False  # 仍然要结束

    fake.close_error = None
    box.close()
    assert box.is_closed is True


def test_close_treats_terminal_error_as_already_gone() -> None:
    fake = _FakeSandbox(close_error=_FakeSessionTerminatedError("session gone"))
    box = TenkiSandbox("sb", fake)
    box.close()  # 终止时无所剩 —— 不是错误
    assert box.is_closed is True


# 适应器:本地 fs 文件来回 QQ


def test_file_round_trip_text() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/note.txt", "hello world")
    assert box.read_file("/mnt/user-data/workspace/note.txt") == "hello world"


def test_write_creates_parent_directory() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/nested/note.txt", "hi")
    assert "/home/tenki/workspace/nested" in fake.dirs


def test_file_round_trip_large_binary_streams_in_frames() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    data = bytes(range(256)) * 8192  # 2 MB → 1个以上 MiB 上传框架
    box.update_file("/mnt/user-data/outputs/blob.bin", data)
    assert fake.write_frame_counts[-1] > 1
    assert box.download_file("/mnt/user-data/outputs/blob.bin") == data


def test_append_accumulates() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/log.txt", "a")
    box.write_file("/mnt/user-data/workspace/log.txt", "b", append=True)
    assert box.read_file("/mnt/user-data/workspace/log.txt") == "ab"


def test_append_to_missing_file_creates_it() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/new.txt", "first", append=True)
    assert box.read_file("/mnt/user-data/workspace/new.txt") == "first"


def test_read_missing_file_returns_error() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    assert box.read_file("/mnt/user-data/workspace/nope.txt").startswith("Error:")


def test_read_file_supports_bounded_ranges() -> None:
    """The tools layer passes ``start_line``/``end_line`` on every ranged read."""
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/range.txt", "line 1\nline 2\nline 3\nline 4\nline 5")
    assert box.read_file("/mnt/user-data/workspace/range.txt") == "line 1\nline 2\nline 3\nline 4\nline 5"
    assert box.read_file("/mnt/user-data/workspace/range.txt", start_line=2, end_line=4) == "line 2\nline 3\nline 4"
    assert box.read_file("/mnt/user-data/workspace/range.txt", start_line=4) == "line 4\nline 5"
    assert box.read_file("/mnt/user-data/workspace/range.txt", end_line=2) == "line 1\nline 2"
    # 起步过去 EOF 会空出而不会升起:工具层
    # 的" start_line 超过文件长度"
    # 消息和被截取的读取续作路径都取决于该合同。
    assert box.read_file("/mnt/user-data/workspace/range.txt", start_line=99) == ""
    # 负边夹口如 LocalSandbox 而不用被包住。
    assert box.read_file("/mnt/user-data/workspace/range.txt", start_line=-1) == ("line 1\nline 2\nline 3\nline 4\nline 5")
    assert box.read_file("/mnt/user-data/workspace/range.txt", end_line=-1) == ""


def test_download_missing_file_raises_oserror() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    with pytest.raises(OSError):
        box.download_file("/mnt/user-data/outputs/nope.bin")


def test_download_cap_counts_bytes_actually_received(monkeypatch) -> None:
    # 盖子不得依赖单独的大小探测器:在探
    # 测器与读取器之间生长出的文件会滑过。
    monkeypatch.setattr("deerflow.community.tenki.sandbox._MAX_DOWNLOAD_SIZE", 100)
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    fake.files["/home/tenki/outputs/big.bin"] = b"x" * 500
    with pytest.raises(OSError) as excinfo:
        box.download_file("/mnt/user-data/outputs/big.bin")
    assert excinfo.value.errno == errno.EFBIG


def test_download_size_cap_does_not_evict_sandbox(monkeypatch) -> None:
    # 击打"尺寸"上限是客户端的极限，
    # 而不是一个死会话——沙箱必须活住。
    monkeypatch.setattr("deerflow.community.tenki.sandbox._MAX_DOWNLOAD_SIZE", 100)
    invalidated: list[tuple[str, str]] = []
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake, on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)))
    fake.files["/home/tenki/outputs/big.bin"] = b"x" * 500
    with pytest.raises(OSError):
        box.download_file("/mnt/user-data/outputs/big.bin")
    assert invalidated == []


def test_download_terminal_transport_error_evicts_sandbox() -> None:
    # A ConnectionError 中流是OSError子类和终端。
    # 旧的 `except OSError: raise` 在
    # _note_failure之前重新提出，因此一个中下行刑而死的会话从未被逐出。
    invalidated: list[tuple[str, str]] = []
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake, on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)))
    box.write_file("/mnt/user-data/outputs/f.bin", "payload")
    fake.fs_error = ConnectionError("connection reset mid-stream")
    with pytest.raises(ConnectionError):
        box.download_file("/mnt/user-data/outputs/f.bin")
    assert invalidated == [("sb", "connection reset mid-stream")]


def test_fs_terminal_failure_evicts_sandbox() -> None:
    invalidated: list[tuple[str, str]] = []
    fake = _FakeSandbox(fs_error=_FakeSessionTerminatedError("session gone"))
    box = TenkiSandbox("sb", fake, on_terminal_failure=lambda sid, reason: invalidated.append((sid, reason)))
    with pytest.raises(Exception, match="session gone"):
        box.write_file("/mnt/user-data/workspace/a.txt", "x")
    assert invalidated == [("sb", "session gone")]


# QQ适配器:回路保持呼叫者视线。 QQ


def test_search_results_use_virtual_paths() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/pkg/mod.py", "def foo():\n    return 42\n")

    assert box.list_dir("/mnt/user-data/workspace") == ["/mnt/user-data/workspace/pkg/mod.py"]

    found, truncated = box.glob("/mnt/user-data/workspace", "**/*.py")
    assert found == ["/mnt/user-data/workspace/pkg/mod.py"] and not truncated

    matches, _ = box.grep("/mnt/user-data/workspace", "return")
    assert [m.path for m in matches] == ["/mnt/user-data/workspace/pkg/mod.py"]
    assert matches[0].line_number == 2

    # 结果直接反馈到文件 API 中。
    assert box.read_file(found[0]).startswith("def foo()")


def test_grep_glob_keeps_its_directory_prefix() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/src/a.js", "const x = 1;\n")
    box.write_file("/mnt/user-data/workspace/vendor/b.js", "const x = 2;\n")

    matches, _ = box.grep("/mnt/user-data/workspace", "const x", glob="src/*.js")
    assert [m.path for m in matches] == ["/mnt/user-data/workspace/src/a.js"]


def test_grep_passes_capital_h_so_single_file_matches_parse() -> None:
    # 缺少 -H, `grep -r` 在一条路径上， 解决到
    # 一个文件打印出“ 行: 文本”, 文件: 线: 文本解开
    # 会丢掉每个匹配。 无论其他选项如何， 旗帜必须始终存在。
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/a.txt", "needle here\n")
    box.grep("/mnt/user-data/workspace", "needle")
    grep_scripts = [_search_inner(c["argv"][2]) for c in fake.exec_calls if c["argv"][:2] == ("sh", "-lc") and _search_inner(c["argv"][2]).startswith("grep ")]
    assert grep_scripts and "-H" in shlex.split(grep_scripts[0])


def test_grep_single_file_path_with_matching_glob() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/a.txt", "needle here\n")

    matches, truncated = box.grep("/mnt/user-data/workspace/a.txt", "needle", glob="*.txt")

    assert [m.path for m in matches] == ["/mnt/user-data/workspace/a.txt"]
    assert truncated is False


def _grep_script(fake: _FakeSandbox) -> list[str]:
    scripts = [_search_inner(c["argv"][2]) for c in fake.exec_calls if c["argv"][:2] == ("sh", "-lc") and _search_inner(c["argv"][2]).startswith("grep ")]
    assert scripts, "no grep command was issued"
    return shlex.split(scripts[0])


def test_grep_literal_uses_fixed_string_flag() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/a.txt", "a.b\n")
    box.grep("/mnt/user-data/workspace", "a.b", literal=True)
    tokens = _grep_script(fake)
    assert "-F" in tokens and "-E" not in tokens  # -F和图案字面相符
    assert "-i" in tokens  # 大小写不敏感仍然是默认值


def test_grep_case_sensitive_omits_ignore_case_flag() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/a.txt", "Needle\n")
    box.grep("/mnt/user-data/workspace", "Needle", case_sensitive=True)
    tokens = _grep_script(fake)
    assert "-i" not in tokens  # 大小写敏感 + 无 -i
    assert "-E" in tokens


def test_glob_include_dirs_adds_directory_type_to_find() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/a.txt", "x")  # glob 搜索已有的根
    box.glob("/mnt/user-data/workspace", "*", include_dirs=True)
    find_scripts = [_search_inner(c["argv"][2]) for c in fake.exec_calls if c["argv"][:2] == ("sh", "-lc") and _search_inner(c["argv"][2]).startswith("find ")]
    assert find_scripts and "-type d" in find_scripts[-1]  # 请求的 Dirs, 不仅仅是文件


def test_list_dir_forwards_max_depth() -> None:
    fake = _FakeSandbox()
    box = TenkiSandbox("sb", fake)
    box.write_file("/mnt/user-data/workspace/a.txt", "x")
    box.list_dir("/mnt/user-data/workspace", max_depth=4)
    find_scripts = [c["argv"][2] for c in fake.exec_calls if c["argv"][:2] == ("sh", "-lc") and "find " in c["argv"][2]]
    assert find_scripts and "-maxdepth 4" in find_scripts[-1]


def test_paths_outside_the_virtual_prefix_are_reported_as_is() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())
    assert box._virtual_path("/etc/hostname") == "/etc/hostname"
    assert box._virtual_path("/home/tenki") == "/mnt/user-data"


# ── 提供方: id 衍生词 QQ


def test_sandbox_id_deterministic(monkeypatch):
    provider = _install(monkeypatch)
    assert provider._sandbox_id("t1", "u1") == provider._sandbox_id("t1", "u1")
    assert len(provider._sandbox_id("t1", "u1")) == 16  # 64位， 如群落/ e2b_sandbox


def test_sandbox_id_distinct_users_and_threads(monkeypatch):
    provider = _install(monkeypatch)
    assert provider._sandbox_id("t1", "u1") != provider._sandbox_id("t1", "u2")
    assert provider._sandbox_id("t1", "u1") != provider._sandbox_id("t2", "u1")


def test_idle_timeout_zero_disables_reaper(monkeypatch):
    provider = _install(monkeypatch, config_attrs={"idle_timeout": 0})
    assert provider._config["idle_timeout"] == 0
    assert provider._idle_checker_thread is None
    provider.shutdown()


def test_load_config_rejects_invalid_environment_key(monkeypatch):
    # 配置 `environment` 被合并到每个命令。一个坏键必须
    # 在负载时间快速失败，就像 execute_command 中的每
    # 发调用内装，而不是表面在创建/执行时间中作为混淆 SDK 出错。
    monkeypatch.setattr("deerflow.community.tenki.provider.get_app_config", lambda: _stub_config({"environment": {"bad-key": "1"}}))
    with pytest.raises(ValueError, match=r"POSIX"):
        TenkiSandboxProvider()


def test_load_config_accepts_valid_environment_key(monkeypatch):
    provider = _install(monkeypatch, config_attrs={"environment": {"PYTHONUNBUFFERED": "1"}})
    assert provider._config["environment"] == {"PYTHONUNBUFFERED": "1"}
    provider.shutdown()


# ── 提供方: 获取/ 创建/ 温暖池 * * @ info


def test_create_passes_prefixed_name_and_scope(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid = provider.acquire("thread-1", user_id="u1")
    assert sid in provider._sandboxes
    kwargs = client.create_kwargs[0]
    assert kwargs["name"].startswith("deer-flow-tenki-")
    assert kwargs["workspace_id"] == "ws1"
    # Tenki 1.x 没有工程层。通过一个是一 TypeError,对 SDK.
    assert "project_id" not in kwargs
    provider.shutdown()


def test_create_waits_client_side_and_configures_lifetime(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client, config_attrs={"max_duration": 7200})
    provider.acquire("thread-1", user_id="u1")
    kwargs = client.create_kwargs[0]
    # 等= False 将控件放在我们一边的创建()
    # 上，所以准备失败仍然可以终止(见下个测试).
    assert kwargs["wait"] is False
    assert client.last_sandbox.wait_ready_calls == 1
    # 没有明确的寿命，滕基在默认~30分)
    # 时从长寿会话分)下取出沙箱分).
    assert kwargs["max_duration"] == 7200
    assert kwargs["sticky"] is False
    provider.shutdown()


@pytest.mark.parametrize(
    ("value", "expected"),
    [("false", False), ("0", False), ("off", False), ("no", False), ("FALSE", False), ("true", True), ("1", True), ("on", True), ("yes", True)],
)
def test_create_sticky_from_environment(monkeypatch, tmp_path, value, expected):
    monkeypatch.setenv("TEST_TENKI_STICKY", value)
    config_path = tmp_path / "config.yaml"
    config_path.write_text("models: []\nsandbox:\n  use: deerflow.community.tenki:TenkiSandboxProvider\n  sticky: $TEST_TENKI_STICKY\n  idle_timeout: 0\n", encoding="utf-8")
    config = AppConfig.from_file(config_path)
    client = _FakeClient()
    monkeypatch.setattr("deerflow.community.tenki.provider.get_app_config", lambda: config)
    monkeypatch.setattr("deerflow.community.tenki.provider._import_client", lambda: lambda **kw: client)
    provider = TenkiSandboxProvider()
    try:
        provider.acquire("thread-1", user_id="u1")
        assert client.create_kwargs[0]["sticky"] is expected
    finally:
        provider.shutdown()


@pytest.mark.parametrize("value", [False, True, None])
def test_create_sticky_native_value(monkeypatch, value):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client, config_attrs={"sticky": value, "idle_timeout": 0})
    try:
        provider.acquire("thread-1", user_id="u1")
        assert client.create_kwargs[0]["sticky"] is bool(value)
    finally:
        provider.shutdown()


def test_sticky_rejects_invalid_boolean(monkeypatch):
    with pytest.raises(ValueError, match="valid boolean"):
        _install(monkeypatch, config_attrs={"sticky": "not-a-boolean"})


def test_create_default_lifetime_is_explicit(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    provider.acquire("thread-1", user_id="u1")
    assert client.create_kwargs[0]["max_duration"] == pytest.approx(4 * 60 * 60)
    provider.shutdown()


def test_create_terminates_the_microvm_when_readiness_fails(monkeypatch):
    client = _FakeClient(sandbox_factory=lambda: _FakeSandbox(wait_ready_error=RuntimeError("never became ready")))
    provider = _install(monkeypatch, client=client)
    with pytest.raises(RuntimeError, match="never became ready"):
        provider.acquire("thread-1", user_id="u1")
    # 届会即使创建失败， 也仍然遥不可及—— 它不能漏出。
    assert client.last_sandbox.closed is True
    assert provider._sandboxes == {}
    provider.shutdown()


def test_create_survives_bootstrap_failure(monkeypatch, caplog):
    # 靴子是最佳的:文件API仍然通过家用回图工
    # 作，因此非零的靴子必须警告，不能让获取失败。
    class _BootstrapFailSandbox(_FakeSandbox):
        def _run_script(self, script: str) -> _FakeResult:
            if "BOOTSTRAP_OK" in script:
                return _FakeResult(exit_code=1, stderr=b"permission denied")
            return super()._run_script(script)

    client = _FakeClient(sandbox_factory=lambda: _BootstrapFailSandbox())
    provider = _install(monkeypatch, client=client)
    with caplog.at_level("WARNING"):
        sid = provider.acquire("thread-1", user_id="u1")
    box = provider.get(sid)
    assert box is not None and not box.is_closed  # 尽管靴子夹失效，但仍可用
    assert any("bootstrap" in r.message.lower() for r in caplog.records)
    provider.shutdown()


def test_bootstrap_is_non_interactive_and_time_bounded(monkeypatch):
    # 靴子在被子下方获得锁，所以它不能挂:
    # `sudo -n` 快速失败， 而不是在密码提示上被封杀，
    # 而执行器带有超时， 所以其他的拖放都掉入了警告路径。
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    provider.acquire("thread-1", user_id="u1")
    bootstrap = next(c for c in client.last_sandbox.exec_calls if "BOOTSTRAP_OK" in (c["argv"][2] if len(c["argv"]) > 2 else ""))
    assert "sudo -n ln -sfn" in bootstrap["argv"][2]
    # 将实际的限定值， 而不仅仅是“ 有超时”: 返回到超时=0( 有些
    # SDKs 中没有超时) 会滑过一个 `is not None` 的检查。
    assert bootstrap["timeout"] == _BOOTSTRAP_TIMEOUT
    provider.shutdown()


def test_timed_out_bootstrap_warns_even_with_success_marker(monkeypatch, caplog):
    class _TimedOutBootstrap(_FakeSandbox):
        def _run_script(self, script: str) -> _FakeResult:
            if "BOOTSTRAP_OK" in script:
                return _FakeResult(stdout=b"BOOTSTRAP_OK\n", timed_out=True)
            return super()._run_script(script)

    provider = _install(monkeypatch, client=_FakeClient(sandbox_factory=_TimedOutBootstrap))
    try:
        with caplog.at_level("WARNING"):
            sid = provider.acquire("thread-1", user_id="u1")
        assert provider.get(sid) is not None
        assert any("bootstrap" in r.message and "timed_out=True" in r.message for r in caplog.records)
    finally:
        provider.shutdown()


@pytest.mark.parametrize("timed_out,exit_code", [(True, 0), (False, 1)])
def test_warm_pool_rejects_unsuccessful_probe_with_ok_output(monkeypatch, caplog, timed_out, exit_code):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    try:
        sid = provider.acquire("thread-1", user_id="u1")
        first = client.last_sandbox
        provider.release(sid)
        monkeypatch.setattr(
            first,
            "_run_script",
            lambda script: _FakeResult(stdout=b"ok\n", exit_code=exit_code, timed_out=timed_out),
        )

        with caplog.at_level(logging.WARNING):
            assert provider.acquire("thread-1", user_id="u1") == sid
        assert client.last_sandbox is not first
        assert first.closed
        failure = next(record.message for record in caplog.records if "health check failed" in record.message)
        assert sid in failure
        assert "ok\n" in failure
        assert f"Exit Code: {124 if timed_out else exit_code}" in failure
    finally:
        provider.shutdown()


@pytest.mark.parametrize(
    "stdout,stderr",
    [
        (b"ok\n", b"sh: warning: setlocale: LC_ALL: cannot change locale\n"),
        (b"profile loaded\nok\n", b""),
        (
            b"profile loaded\nok\n",
            b"sh: warning: setlocale: LC_ALL: cannot change locale\n",
        ),
    ],
)
def test_warm_pool_reclaims_healthy_probe_with_shell_noise(monkeypatch, caplog, stdout, stderr):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    try:
        sid = provider.acquire("thread-1", user_id="u1")
        first = client.last_sandbox
        provider.release(sid)
        monkeypatch.setattr(
            first,
            "_run_script",
            lambda script: _FakeResult(stdout=stdout, stderr=stderr),
        )
        calls_before = len(first.exec_calls)

        with caplog.at_level(logging.WARNING):
            assert provider.acquire("thread-1", user_id="u1") == sid
        assert client.create_count == 1
        assert client.last_sandbox is first
        assert not first.closed
        assert len(first.exec_calls) == calls_before + 1
        assert first.exec_calls[-1]["argv"] == ("sh", "-lc", "echo ok")
        assert first.exec_calls[-1]["timeout"] == 10
        assert not any("health check" in record.message for record in caplog.records)
    finally:
        provider.shutdown()


@pytest.mark.parametrize("stdout", [b"not ok\n", b"ok-ish\n", b""])
def test_warm_pool_logs_probe_without_exact_success_line(monkeypatch, caplog, stdout):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    try:
        sid = provider.acquire("thread-1", user_id="u1")
        first = client.last_sandbox
        provider.release(sid)
        monkeypatch.setattr(first, "_run_script", lambda script: _FakeResult(stdout=stdout))

        with caplog.at_level(logging.WARNING):
            assert provider.acquire("thread-1", user_id="u1") == sid
        assert client.create_count == 2
        assert client.last_sandbox is not first
        assert first.closed
        output = stdout.decode() if stdout else "(no output)"
        assert any(f"Tenki warm-pool sandbox {sid} health check failed: {output}" == record.message for record in caplog.records)
    finally:
        provider.shutdown()


def test_warm_pool_rejects_probe_error_containing_success_line(monkeypatch, caplog):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    try:
        sid = provider.acquire("thread-1", user_id="u1")
        first = client.last_sandbox
        provider.release(sid)
        first.exec_error = RuntimeError("probe transport failed\nok")

        with caplog.at_level(logging.WARNING):
            assert provider.acquire("thread-1", user_id="u1") == sid
        assert client.create_count == 2
        assert client.last_sandbox is not first
        assert first.closed
        assert any(f"Tenki warm-pool sandbox {sid} health check failed: Error: probe transport failed\nok" == record.message for record in caplog.records)
    finally:
        provider.shutdown()


def test_release_parks_in_warm_pool(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid = provider.acquire("thread-1", user_id="u1")
    provider.release(sid)
    assert sid not in provider._sandboxes
    assert sid in provider._warm_pool
    sandbox, _ = provider._warm_pool[sid]
    assert not sandbox.is_closed  # microVM 没有终止
    provider.shutdown()


def test_acquire_reclaims_from_warm_pool(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid1 = provider.acquire("thread-1", user_id="u1")
    provider.release(sid1)
    sid2 = provider.acquire("thread-1", user_id="u1")
    assert sid1 == sid2
    assert client.create_count == 1  # 重新使用， 不重现
    assert sid2 in provider._sandboxes
    provider.shutdown()


def test_different_threads_dont_reclaim_each_other(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid_a = provider.acquire("thread-a", user_id="u1")
    provider.release(sid_a)
    sid_b = provider.acquire("thread-b", user_id="u1")
    assert sid_b != sid_a
    assert sid_a in provider._warm_pool
    assert sid_b in provider._sandboxes
    provider.shutdown()


def test_warm_pool_reclaim_failed_health_check_creates_new(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid1 = provider.acquire("thread-1", user_id="u1")
    provider.release(sid1)
    # 杀死暖气沙箱，所以健康检查失败。
    sandbox, _ = provider._warm_pool[sid1]
    sandbox.close()
    sid2 = provider.acquire("thread-1", user_id="u1")
    assert sid2 == sid1  # 同一确定性编号
    assert client.create_count == 2  # 创建了新产品沙箱
    replacement = provider.get(sid2)
    assert replacement is not None and not replacement.is_closed
    provider.shutdown()


def test_terminal_failure_evicts_active_sandbox(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid = provider.acquire("thread-1", user_id="u1")
    box = provider.get(sid)
    assert box is not None
    # 只有命令时间失败， 而不是创建时间 mkdir 拖曳。
    client.last_sandbox.exec_error = _FakeSessionTerminatedError("gone")
    box.execute_command("echo hi")  # 终端故障 – 无效
    assert provider.get(sid) is None
    provider.shutdown()


def test_concurrent_same_thread_acquire_creates_one_sandbox(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    original_create = provider._create_sandbox
    create_started = threading.Event()

    def slow_create(sandbox_id: str):
        create_started.set()
        time.sleep(0.1)
        return original_create(sandbox_id)

    provider._create_sandbox = slow_create  # type: ignore[method-assign]
    results: list[str] = []

    def worker():
        results.append(provider.acquire("thread-1", user_id="u1"))

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)
    first.start()
    assert create_started.wait(timeout=2)
    second.start()
    first.join(timeout=2)
    second.join(timeout=2)

    assert len(results) == 2
    assert results[0] == results[1]
    assert client.create_count == 1
    provider.shutdown()


def test_release_during_shutdown_closes_instead_of_reparking(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid = provider.acquire("thread-1", user_id="u1")
    box = provider._sandboxes[sid]
    with provider._lock:
        provider._shutdown_called = True
    provider.release(sid)
    assert sid not in provider._sandboxes
    assert sid not in provider._warm_pool
    assert box.is_closed


def test_reset_parks_running_for_later_cleanup(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid_active = provider.acquire("thread-active", user_id="u1")
    sid_warm = provider.acquire("thread-warm", user_id="u1")
    provider.release(sid_warm)
    active_box = provider._sandboxes[sid_active]
    provider.reset()
    assert provider._sandboxes == {}
    assert provider._warm_pool[sid_active][0] is active_box
    assert provider._thread_sandboxes == {}
    assert not active_box.is_closed
    provider.shutdown()
    assert active_box.is_closed


def test_reset_parks_running_with_monotonic_timestamp_for_idle_cleanup(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid_active = provider.acquire("thread-active", user_id="u1")
    active_box = provider._sandboxes[sid_active]
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(time, "time", lambda: 1_000_000.0)

    provider.reset()
    assert provider._sandboxes == {}
    assert provider._warm_pool[sid_active] == (active_box, 100.0)

    # 10 个已过期的单音秒超过所配置的超时， 即使墙上时
    # 钟向后移动。 这是重置的被 #6996 错过的写入器。
    monkeypatch.setattr(time, "monotonic", lambda: 110.0)
    monkeypatch.setattr(time, "time", lambda: -1_000_000.0)
    provider._reap_expired_warm(idle_timeout=5)

    assert sid_active not in provider._warm_pool
    assert active_box.is_closed
    provider.shutdown()


def test_idle_reaper_destroys_expired_warm(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(TenkiSandboxProvider, "IDLE_CHECK_INTERVAL", 0.1)
    provider = _install(monkeypatch, client=client)
    sid = provider.acquire("thread-1", user_id="u1")
    provider.release(sid)
    warm_box = provider._warm_pool[sid][0]
    provider._warm_pool[sid] = (warm_box, time.monotonic() - 9999)
    time.sleep(0.3)
    assert sid not in provider._warm_pool
    assert warm_box.is_closed
    provider.shutdown()


def test_replica_enforcement_evicts_oldest_warm(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client, config_attrs={"replicas": 2})
    sid_a = provider.acquire("thread-a", user_id="u1")
    provider.release(sid_a)
    sid_b = provider.acquire("thread-b", user_id="u1")
    provider.release(sid_b)
    box_a = provider._warm_pool[sid_a][0]
    provider._warm_pool[sid_a] = (box_a, time.monotonic() - 100)
    provider._warm_pool[sid_b] = (provider._warm_pool[sid_b][0], time.monotonic())
    provider.acquire("thread-c", user_id="u1")
    assert sid_a not in provider._warm_pool
    assert box_a.is_closed
    assert sid_b in provider._warm_pool
    provider.shutdown()


def test_shutdown_destroys_all_and_stops_reaper(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    sid_active = provider.acquire("thread-1", user_id="u1")
    sid_warm = provider.acquire("thread-2", user_id="u1")
    provider.release(sid_warm)
    box_active = provider._sandboxes[sid_active]
    box_warm = provider._warm_pool[sid_warm][0]
    checker = provider._idle_checker_thread
    provider.shutdown()
    assert provider._idle_checker_stop.is_set()
    assert checker is not None and not checker.is_alive()
    assert box_active.is_closed and box_warm.is_closed
    assert provider._sandboxes == {} and provider._warm_pool == {}


# ── 提供方作用域解析 ──


def test_scope_auto_resolves_single_workspace(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client)
    provider.acquire("thread-1", user_id="u1")
    assert client.create_kwargs[0]["workspace_id"] == "ws1"
    provider.shutdown()


def test_explicit_workspace_id_skips_lookup(monkeypatch):
    client = _FakeClient()
    provider = _install(monkeypatch, client=client, config_attrs={"workspace_id": "explicit"})
    provider.acquire("thread-1", user_id="u1")
    assert client.create_kwargs[0]["workspace_id"] == "explicit"
    provider.shutdown()


def test_ambiguous_workspace_raises(monkeypatch):
    client = _FakeClient(workspaces=[_FakeWorkspace("ws1", "A"), _FakeWorkspace("ws2", "B")])
    provider = _install(monkeypatch, client=client)
    with pytest.raises(ValueError, match="workspace_id"):
        provider.acquire("thread-1", user_id="u1")
    provider.shutdown()


def test_stale_project_id_is_ignored_with_a_warning(monkeypatch, caplog):
    """A 0.4.0-era config keeps booting; the dead key says so instead of going quiet.

    SandboxConfig is ``extra="allow"``, so an unread project_id would sit in
    config.yaml scoping nothing. It also used to short-circuit the identity
    lookup, so silently dropping it changes how scope resolves.
    """
    client = _FakeClient()
    with caplog.at_level(logging.WARNING, logger="deerflow.community.tenki.provider"):
        provider = _install(monkeypatch, client=client, config_attrs={"project_id": "proj_legacy"})
    assert "sandbox.project_id is ignored" in caplog.text
    provider.acquire("thread-1", user_id="u1")
    assert "project_id" not in client.create_kwargs[0]
    assert client.create_kwargs[0]["workspace_id"] == "ws1"
    provider.shutdown()


def test_create_rejects_project_id_like_the_real_sdk(monkeypatch):
    """Guards the hole that let the 1.x break through: the old double took **kwargs.

    tenki 1.0.2's Client.create is keyword-only with no **kwargs, so a stray
    project_id raises TypeError. The double must do the same or a provider that
    cannot create a sandbox goes on passing its tests.
    """
    client = _FakeClient()
    with pytest.raises(TypeError, match="project_id"):
        client.create(name="n", workspace_id="ws1", project_id="proj1")


# 现场融合(选择入场)


@pytest.mark.skipif(
    not os.getenv("TENKI_API_KEY") and not os.getenv("TENKI_AUTH_TOKEN"),
    reason="requires a real Tenki API key (TENKI_API_KEY); network integration test",
)
def test_integration_real_sandbox(monkeypatch):
    monkeypatch.setattr("deerflow.community.tenki.provider.get_app_config", lambda: _stub_config())
    provider = TenkiSandboxProvider()
    try:
        sid = provider.acquire("it-thread", user_id="it-user")
        box = provider.get(sid)
        assert box is not None
        assert "42" in box.execute_command("python3 -c 'print(6 * 7)'")
        box.write_file("/mnt/user-data/workspace/it.txt", "tenki-e2e")
        assert box.read_file("/mnt/user-data/workspace/it.txt") == "tenki-e2e"
    finally:
        provider.shutdown()


def test_sandbox_id_matches_shared_identity():
    from deerflow.sandbox.identity import derive_sandbox_scope_token

    assert TenkiSandboxProvider._sandbox_id("t-1", "u-1") == derive_sandbox_scope_token(user_id="u-1", thread_id="t-1")
    assert TenkiSandboxProvider._sandbox_id("t-1", "") == derive_sandbox_scope_token(user_id="", thread_id="t-1")


def test_list_dir_raises_when_find_returns_no_entries() -> None:
    box = TenkiSandbox("sb", _FakeSandbox())

    with pytest.raises(FileNotFoundError):
        box.list_dir("/mnt/user-data/missing")


def test_list_dir_raises_oserror_when_find_exit_is_not_missing_path() -> None:
    # 查找出处 1 是“ 缺少起始点 ”; 127 (没有二进制) 绝不能看起来缺少。
    box = TenkiSandbox("sb", _FakeSandbox())
    box._sh = lambda *args, **kwargs: _FakeResult(exit_code=127)

    with pytest.raises(OSError, match="exited with code 127"):
        box.list_dir("/mnt/user-data/workspace")


def test_list_dir_and_glob_preserve_trailing_space_in_filename() -> None:
    # " notes.txt "(training space)是一个合法的
    # Linux文件名。查找打印它逐字，每行一个条目，所以每行条()会腐蚀名称。
    box = TenkiSandbox("sb", _FakeSandbox())
    box.write_file("/mnt/user-data/workspace/notes.txt ", "payload\n")

    assert box.list_dir("/mnt/user-data/workspace") == ["/mnt/user-data/workspace/notes.txt "]

    found, truncated = box.glob("/mnt/user-data/workspace", "notes*")
    assert found == ["/mnt/user-data/workspace/notes.txt "]
    assert truncated is False


# 远地grep/glob 失败合同对真假 POSIX sh( 简洁的)#5376) ─────────

_RS_POSIX = pytest.mark.skipif(
    os.name == "nt" or any(shutil.which(tool) is None for tool in ("sh", "head", "grep", "find")),
    reason="POSIX sh, head, grep and find required",
)


def _rs_env(tmp_path, failing: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if failing is not None:
        bin_dir = tmp_path / "fake-bin"
        bin_dir.mkdir()
        fake = bin_dir / failing
        fake.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
        fake.chmod(0o755)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def _rs_box(tmp_path, monkeypatch, failing: str | None = None) -> TenkiSandbox:
    box = TenkiSandbox("sb", _FakeSandbox())
    shell_env = _rs_env(tmp_path, failing)

    def sh(script: str, env=None, timeout=None) -> _FakeResult:
        # ``sh -c`` (不是 ``-lc`` )保持登录配置，防止凌驾于假人 PATH.
        proc = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=shell_env, check=False)
        return _FakeResult(exit_code=proc.returncode, stdout=proc.stdout.encode(), stderr=proc.stderr.encode())

    monkeypatch.setattr(box, "_sh", sh)
    return box


def _rs_search(box, op: str, root: str):
    return box.grep(root, "needle") if op == "grep" else box.glob(root, "**/*.py")


@_RS_POSIX
@pytest.mark.parametrize("op", ["grep", "glob"])
def test_remote_search_missing_root_raises_file_not_found(tmp_path, monkeypatch, op) -> None:
    with pytest.raises(FileNotFoundError):
        _rs_search(_rs_box(tmp_path, monkeypatch), op, str(tmp_path / "missing"))


@_RS_POSIX
@pytest.mark.parametrize(("op", "binary"), [("grep", "grep"), ("glob", "find")])
def test_remote_search_missing_binary_raises_instead_of_no_matches(tmp_path, monkeypatch, op, binary) -> None:
    with pytest.raises(OSError, match="exited with code 127"):
        _rs_search(_rs_box(tmp_path, monkeypatch, failing=binary), op, str(tmp_path))


@_RS_POSIX
def test_remote_search_keeps_real_matches_and_genuine_no_match(tmp_path, monkeypatch) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def needle():\n", encoding="utf-8")
    box = _rs_box(tmp_path, monkeypatch)

    matches, _ = box.grep(str(tmp_path), "needle")
    assert [(os.path.basename(m.path), m.line_number) for m in matches] == [("app.py", 1)]
    assert box.grep(str(tmp_path), "zzz_nothing") == ([], False)
    found, _ = box.glob(str(tmp_path), "**/*.py")
    assert [os.path.basename(path) for path in found] == ["app.py"]
    assert box.glob(str(tmp_path), "*.md") == ([], False)


@_RS_POSIX
@pytest.mark.parametrize(("op", "entries", "truncated"), [("grep", 51, False), ("grep", 52, True), ("glob", 51, False), ("glob", 52, True)])
def test_remote_search_reports_truncation_when_the_cap_hides_filtered_results(tmp_path, monkeypatch, op, entries, truncated) -> None:
    # max_results =1 将生流封入51
    # 行，每行都掉入克格布外，因此没有活出平通
    # 侧滤波器。 只有盖来决定空出结果是否完整。报
    # 告时这样读作"无相"而镜内文件可能坐过盖。
    (tmp_path / "other").mkdir()
    for index in range(entries):
        (tmp_path / "other" / f"f{index}.js").write_text("needle\n", encoding="utf-8")
    box = _rs_box(tmp_path, monkeypatch)

    if op == "grep":
        result = box.grep(str(tmp_path), "needle", glob="src/*.js", max_results=1)
    else:
        result = box.glob(str(tmp_path), "src/*.js", max_results=1)

    assert result == ([], truncated)


@_RS_POSIX
@pytest.mark.parametrize(("op", "entries", "truncated"), [("grep", 1, False), ("grep", 2, True), ("glob", 1, False), ("glob", 2, True)])
def test_remote_search_exactly_full_is_not_truncated(tmp_path, monkeypatch, op, entries, truncated) -> None:
    # max_results =1 过一棵树持有一相机在镜中匹配是完全的结果:
    # Python- side 循环用于返回最大匹配，
    # 而无需再寻找一个， 因此对一对被读取为被切除
    # 的树进行疲惫的搜索。 第二对匹配保持了报告诚实。
    (tmp_path / "src").mkdir()
    for index in range(entries):
        (tmp_path / "src" / f"f{index}.js").write_text("needle\n", encoding="utf-8")
    box = _rs_box(tmp_path, monkeypatch)

    if op == "grep":
        matches, reported = box.grep(str(tmp_path), "needle", glob="src/*.js", max_results=1)
    else:
        matches, reported = box.glob(str(tmp_path), "src/*.js", max_results=1)

    assert len(matches) == 1
    assert reported is truncated
