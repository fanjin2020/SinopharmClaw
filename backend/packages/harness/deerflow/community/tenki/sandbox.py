"""``TenkiSandbox`` — DeerFlow :class:`Sandbox` backed by a Tenki cloud sandbox.

Tenki's Python SDK (the ``tenki`` distribution, which ships the
``tenki_sandbox`` module) is synchronous, so — unlike
``community/boxlite`` — this adapter calls the SDK directly with no event-loop
bridge. File transport uses Tenki's native ``sandbox.fs`` API (``read_text`` /
``read_stream`` / ``write_stream`` / ``mkdir`` / ``stat``), which is binary-safe
and streams, so no base64/shell encoding is involved. Directory and content
*search* (``list_dir`` / ``glob`` / ``grep``) still shells out to ``find`` /
``grep`` — the fs API is single-level and has no content search — and is parsed
with the shared ``deerflow.sandbox.search`` helpers, the same approach as
``community/e2b_sandbox``. Those commands use only busybox-portable flags so any
Tenki base image works.

The Tenki SDK is not imported at module load (only its exception *class names*
are matched, as strings), so importing this package never requires
``tenki`` to be installed — it is needed only once the provider is
selected and a sandbox is actually created.
"""

from __future__ import annotations

import errno
import logging
import posixpath
import re
import shlex
import threading
from typing import TYPE_CHECKING, Any, TypeVar

from deerflow.config.paths import VIRTUAL_PATH_PREFIX
from deerflow.sandbox.download import DEFAULT_DOWNLOAD_LIMIT as _MAX_DOWNLOAD_SIZE
from deerflow.sandbox.download import download_limit, read_download_stream
from deerflow.sandbox.read_file_contract import split_file_lines
from deerflow.sandbox.remote_list_dir import parse_remote_list_dir_output, remote_list_dir_command
from deerflow.sandbox.remote_search import parse_remote_search_output, remote_search_command
from deerflow.sandbox.sandbox import Sandbox, _validate_extra_env
from deerflow.sandbox.search import GrepMatch, path_matches, should_ignore_path_under_root, truncate_line

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tenki_sandbox import Sandbox as TenkiClientSandbox
    from tenki_sandbox.fs import SandboxFS

T = TypeVar("T")

logger = logging.getLogger(__name__)

# Tenki沙箱运行为无特权用户 ``tenki`` HOME = /home/tenki
# )和 ``/mnt`` 为root自有，因此 DeerFlow 的虚拟前缀
# ``/mnt/user-data`` 无法直接写出。比如
# ``community/e2b_sandbox``,文件操作被重新刻入到这个主目录提供方之下，同样是最佳的同
# 音节 /mnt/user-data —— 此处是智能体壳命令使用文字路径仍然有效。
DEFAULT_TENKI_HOME_DIR = "/home/tenki"
# 上传 fs.write_stream 的框架大小。
_STREAM_CHUNK = 1024 * 1024

# Tenki SDK 例外 * class name * 表示远程会话已
# 消失为好—— 匹配为字符串， 因此此模块导入时没有 ``tenki``。
# 终止/ 未找到/ 关闭的会话无法恢复。 提供方丢弃，
# 在下一个呼叫中重建。 这只是规则中的名称- 错误的一半:
# _is_terminal_failure ALSO 治所生 ConnectionError / BrokenPipeError
# / EOFError as terminal via isinstance, so a transport reset evicts the sandbox
# 并且冷却启动下一个获得。这是故意的故
# 障安全(重置往往意味着 microVM
# 代价是温暖沙箱单打的片状网络被打出
_TERMINAL_ERROR_NAMES = frozenset(
    {
        "SessionTerminatedError",
        "SessionNotFoundError",
        "InvalidStateError",
        "StreamClosedError",
    }
)


class TenkiSandbox(Sandbox):
    """DeerFlow Sandbox adapter that delegates to a live Tenki cloud sandbox.

    Args:
        id: DeerFlow-side sandbox id (the provider's cache key).
        sandbox: A live, started ``tenki_sandbox.Sandbox``. The provider owns
            its lifecycle; this adapter terminates it on :meth:`close`.
        default_env: Static environment merged into every command, overridden
            per-call by the ``env`` passed to :meth:`execute_command`
            (request-scoped secrets).
        home_dir: Writable directory that backs the ``VIRTUAL_PATH_PREFIX``
            (``/mnt/user-data``) prefix inside the sandbox. Defaults to
            :data:`DEFAULT_TENKI_HOME_DIR`.
        on_terminal_failure: Optional callback ``(sandbox_id, reason)`` invoked
            when an operation fails with a terminal Tenki error, so the provider
            can evict the dead sandbox.
    """

    #:每一次呼叫都是新鲜 ``sh -lc``
    #exec 在沙箱——没有外壳状态:活到下一个指令。
    persistent_shell_sessions = False

    def __init__(
        self,
        id: str,
        sandbox: TenkiClientSandbox,
        *,
        default_env: dict[str, str] | None = None,
        home_dir: str = DEFAULT_TENKI_HOME_DIR,
        on_terminal_failure: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(id)
        self._sandbox = sandbox
        self._default_env = dict(default_env or {})
        self._home_dir = home_dir.rstrip("/") or "/"
        self._on_terminal_failure = on_terminal_failure
        self._lock = threading.Lock()
        # 串行将附件读取-修改-写入其3个 fs 操
        # 作。一个与 _lock 不同的锁， 这样
        # 它就可以将整个序列包起来， 而无需每一次驱
        # 逐回调( 返回到提供方 ) 在它下面运行。
        self._write_lock = threading.Lock()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    @staticmethod
    def _is_terminal_failure(error: Exception) -> bool:
        if isinstance(error, (BrokenPipeError, ConnectionError, EOFError)):
            return True
        return type(error).__name__ in _TERMINAL_ERROR_NAMES

    def close(self) -> None:
        """Terminate the underlying Tenki session (idempotent).

        Mark closed only after the termination RPC is accepted or the service
        confirms the session is already gone. This does not wait for physical
        VM termination. Ambiguous transport failures stay retryable instead of
        silently abandoning a possibly running (billed) sandbox.
        Holding the adapter lock across the RPC serializes close attempts;
        other operations checking this lock wait for that network call too.
        """
        with self._lock:
            if self._closed:
                return
            try:
                self._sandbox.close()
            except Exception as e:
                # 中断的运输方式可以使一个操作性手柄无法
                # 使用，而无需确认终止 RPC 已被接受。
                if type(e).__name__ not in {"SessionTerminatedError", "SessionNotFoundError"}:
                    logger.error("Error terminating Tenki sandbox %s: %s", self.id, e)
                    raise
                logger.info("Tenki sandbox %s was already gone at close: %s", self.id, e)
            self._closed = True

    # 桥上帮手

    def _note_failure(self, error: Exception) -> None:
        """Evict this sandbox when an operation failed with a terminal error."""
        if self._on_terminal_failure is None or not self._is_terminal_failure(error):
            return
        try:
            self._on_terminal_failure(self.id, str(error))
        except Exception:
            logger.exception("Terminal Tenki failure callback errored for %s", self.id)

    def _fs_op(self, op: Callable[[SandboxFS], T]) -> T:
        """Run a native ``sandbox.fs`` call, evicting the sandbox on terminal errors.

        The lock is held across ``op`` (not just the fs lookup) so concurrent
        calls on the same sandbox serialise: the Tenki SDK shares one connection
        per instance, like community/e2b_sandbox. ``_note_failure`` runs *after*
        the lock is released — it reaches back into the provider, which locks in
        the opposite order (provider then sandbox), so holding both at once could
        deadlock.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("sandbox has been closed")
            fs = self._sandbox.fs
            try:
                return op(fs)
            except Exception as e:
                failure = e
        self._note_failure(failure)
        raise failure

    def _exec(self, *argv: str, env: dict[str, str] | None = None, timeout: float | None = None) -> Any:
        # 没有强制 cwd: 命令运行在沙箱默认的工作目录( 如社区/
        # e2b_sandbox 和社区/ boxlite); 文
        # 件操作地址为绝对， 家重铺路径， 因此 cwd 与他们无关。
        #
        # 没有自动重试: exec不是幂等( 命令在运输器起降前可
        # 能已经运行服务器侧), 因此重跑它有双重副作用。 和
        # boxlite 一样， 一个瞬态错误会浮出呼叫器( 以文
        # 本形式由 execute_command 返回); 一个
        # 终端会话错误会进一步驱逐沙箱， 所以下一个获取它来重建。
        with self._lock:
            if self._closed:
                raise RuntimeError("sandbox has been closed")
            sandbox = self._sandbox
        try:
            return sandbox.exec(*argv, env=env, timeout=timeout)
        except Exception as e:
            self._note_failure(e)
            raise

    def _sh(self, script: str, env: dict[str, str] | None = None, timeout: float | None = None) -> Any:
        return self._exec("sh", "-lc", script, env=env, timeout=timeout)

    # · 道路安全(镜像社区/ e2b_sandbox )

    @staticmethod
    def _guard_traversal(path: str) -> str:
        if not path:
            raise ValueError("path must be a non-empty string")
        normalized = path.replace("\\", "/")
        for segment in normalized.split("/"):
            if segment == "..":
                raise PermissionError(f"Access denied: path traversal detected in '{path}'")
        return normalized

    def _resolve_path(self, path: str) -> str:
        """Map DeerFlow virtual paths into the writable sandbox home dir.

        ``VIRTUAL_PATH_PREFIX`` (``/mnt/user-data``) is rewritten under
        :attr:`_home_dir`; other absolute paths pass through so the sandbox can
        reach system directories when needed. Traversal is always rejected.
        """
        normalized = self._guard_traversal(path)
        if normalized == VIRTUAL_PATH_PREFIX or normalized.startswith(f"{VIRTUAL_PATH_PREFIX}/"):
            tail = normalized[len(VIRTUAL_PATH_PREFIX) :].lstrip("/")
            return f"{self._home_dir}/{tail}".rstrip("/") if tail else self._home_dir
        return normalized

    def _virtual_path(self, resolved: str) -> str:
        """Inverse of :meth:`_resolve_path` — the form callers gave us.

        Everything that *returns* paths (``list_dir``/``glob``/``grep``) reports
        them under ``VIRTUAL_PATH_PREFIX``, not the sandbox-internal home dir, so
        results can be fed straight back into the other file APIs.
        """
        if resolved == self._home_dir:
            return VIRTUAL_PATH_PREFIX
        if resolved.startswith(f"{self._home_dir}/"):
            return f"{VIRTUAL_PATH_PREFIX}/{resolved[len(self._home_dir) :].lstrip('/')}"
        return resolved

    # 命令执行 {}

    def execute_command(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Run ``command`` through a shell in the Tenki sandbox and return output.

        DeerFlow passes a bash command *string*; it runs through ``sh -lc``.
        Per-call ``env`` is layered over the static config environment and
        scoped to this command only (request-scoped secrets, issue #3861).
        """
        _validate_extra_env(env)  # POSIX env-var键规则。 在坏键上起 ValueError
        if self.is_closed:
            return "Error: sandbox has been closed"
        merged_env = {**self._default_env, **(env or {})} or None
        try:
            result = self._sh(command, env=merged_env, timeout=timeout)
        except Exception as e:
            logger.error("Failed to execute command in Tenki sandbox %s: %s", self.id, e)
            return f"Error: {e}"

        stdout = result.stdout_text or ""
        stderr = result.stderr_text or ""
        if stdout and stderr:
            output = f"{stdout}\n{stderr}"
        else:
            output = stdout or stderr
        if result.timed_out:
            message = "Error: command timed out\nExit Code: 124"
            return f"{output}\n{message}" if output else message
        if result.exit_code not in (0, None):
            # 镜像 LocalSandbox:即使命令输出时，在输
            # 出文本中保留一个非零退出(见 e2b_sandbox.
            output = f"{output}\nExit Code: {result.exit_code}" if output else f"Command exited with code {result.exit_code}"
        return output if output else "(no output)"

    # QQ 文件操作QQ

    def read_file(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        resolved = self._resolve_path(path)
        try:
            content = self._fs_op(lambda fs: fs.read_text(resolved))
        except Exception as e:
            logger.error("read_file %s failed: %s", resolved, e)
            return f"Error: {e}"
        if start_line is None and end_line is None:
            return content
        lines = split_file_lines(content or "")
        # 类似 LocalSandbox.
        # read_file:负起动会被绕过
        # Python 的负指数切片来代替从一行读取。
        start = max(start_line or 1, 1)
        end = max(end_line, 0) if end_line is not None else len(lines)
        return "\n".join(lines[start - 1 : end])

    def write_file(self, path: str, content: str, append: bool = False) -> None:
        self._write_bytes(self._resolve_path(path), content.encode("utf-8"), append=append)

    def update_file(self, path: str, content: bytes) -> None:
        self._write_bytes(self._resolve_path(path), content, append=False)

    def _write_bytes(self, resolved: str, data: bytes, *, append: bool) -> None:
        parent = posixpath.dirname(resolved)
        if not append:
            if parent:
                self._fs_op(lambda fs: fs.mkdir(parent))
            self._fs_op(lambda fs: fs.write_stream(resolved, _frames(data)))
            return

        # Tenki 的写流没有附加模式(它开始于偏移0),所以我
        # 们读取-修改-写入像社区/ e2b_sandbox 一样。
        # 读取和写作是独立的 fs ops,因此两个并存的附着部
        # 分既可以读取相同的前相片，也可以将第二个相片反射出第一个
        # 相片。 _write_lock 使整个序列成为原子相片。
        with self._write_lock:
            if parent:
                self._fs_op(lambda fs: fs.mkdir(parent))
            try:
                data = self._fs_op(lambda fs: fs.read_bytes(resolved)) + data
            except Exception as e:
                if type(e).__name__ != "FileNotFoundError":
                    raise
            self._fs_op(lambda fs: fs.write_stream(resolved, _frames(data)))

    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        limit = download_limit(max_bytes, _MAX_DOWNLOAD_SIZE)
        normalized = self._guard_traversal(path)
        stripped = normalized.lstrip("/")
        allowed = VIRTUAL_PATH_PREFIX.lstrip("/")
        if stripped != allowed and not stripped.startswith(f"{allowed}/"):
            raise PermissionError(f"Access denied: path must be under '{VIRTUAL_PATH_PREFIX}': '{path}'")
        resolved = self._resolve_path(path)

        with self._lock:
            if self._closed:
                raise RuntimeError("sandbox has been closed")
            fs = self._sandbox.fs

        # 故意:在流出之前，锁被丢弃，与 _fs_op 它
        # 坚持了整个行动。 _fs_op序列化的守护者短而
        # 有限度的呼叫。下载最多可达 _MAX_DOWNLOAD_SIZE
        # (100 MB将所有其它工具都挡
        # 住沙箱全部传输。 Tenki 读取流是安全的运行
        # 与其它行动 SDK 多轴的连接)一起，我们接
        # 受在此间断，以保持耐久性，并且仍然通过下面
        # _note_failure的终端运输出错而驱逐。
        #
        # 封口是在实际收到的字节上执行的，因此一个正在增长的中转文件仍然不能
        # 超过它(一个stat-then-read check could).
        try:
            return read_download_stream(fs.read_stream(resolved), limit, path)
        except OSError as e:
            # 我们自己的 EFBIG 尺寸-盖不是会话死亡——让它通
            # 过而不驱逐。 其它的OSError都是真正的运输失败:
            # ConnectionError / BrokenPipeError /
            # EOFError 是 OSErrOR 的子类 _is_terminal_failure
            # 他们被当成终点站，所以他们必须经过 _note_failure
            # 喜欢 _fs_op/_exec 没有这个， 中下限的会话就永
            # 远不会被拆掉， 智能体一直打OSErrors 直到其他行动碰巧收获它。
            if e.errno == errno.EFBIG:
                raise
            self._note_failure(e)
            raise
        except Exception as e:
            self._note_failure(e)
            raise OSError(f"cannot read '{path}' from sandbox: {e}") from e

    def list_dir(self, path: str, max_depth: int = 2) -> list[str]:
        resolved = self._resolve_path(path)
        r = self._sh(remote_list_dir_command(resolved, max_depth))
        entries = parse_remote_list_dir_output(
            r.stdout_text or "",
            resolved,
            pipeline_exit_code=getattr(r, "exit_code", None),
        )
        return [self._virtual_path(line) for line in entries]

    def glob(
        self,
        path: str,
        pattern: str,
        *,
        include_dirs: bool = False,
        max_results: int = 200,
    ) -> tuple[list[str], bool]:
        resolved = self._resolve_path(path)
        types = ("f", "d") if include_dirs else ("f",)
        type_expr = " -o ".join(f"-type {t}" for t in types)
        hard_limit = max(max_results * 4, max_results + 50)
        # -H跟随同义搜索根，如 list_dir.
        search = f"find -H {shlex.quote(resolved)} \\( {type_expr} \\) -print 2>/dev/null"
        r = self._sh(remote_search_command(search, resolved, limit=hard_limit))
        # 缺少根或找不到的查找不能读取为"没有匹配的文件"#5376.
        output = parse_remote_search_output(r.stdout_text, resolved, tool="find", limit=hard_limit)

        matches: list[str] = []
        root = resolved.rstrip("/") or "/"
        root_prefix = root if root == "/" else f"{root}/"
        # 记录为 LF - 已限定。其他分行()边界可以是路径字符。
        for entry in output.text.split("\n"):
            # do NOT 条: 后行白空间可以是文件名的一部分。
            if not entry or (entry != root and not entry.startswith(root_prefix)):
                continue
            if should_ignore_path_under_root(entry, root):
                continue
            rel_path = entry[len(root) :].lstrip("/")
            if not rel_path:
                continue
            if path_matches(pattern, rel_path):
                matches.append(self._virtual_path(entry))
                # 回到最大值的比赛上， 无法从一个持有
                # 更多数据的人身上得知究竟有多少
                # ``max_results``, 因此，
                # 一条被耗尽的树被报告为被截断了。
                if len(matches) > max_results:
                    return matches[:max_results], True
        return matches, output.truncated

    def grep(
        self,
        path: str,
        pattern: str,
        *,
        glob: str | None = None,
        literal: bool = False,
        case_sensitive: bool = False,
        max_results: int = 100,
    ) -> tuple[list[GrepMatch], bool]:
        # 验证边界上的正则图案(grep uses POSIX ERE,
        # 但这个捕获出总错误);字面上需要零。grep 接收到
        # RAW 的图案: -F 字面上匹配它， -E 作为正则克。
        if not literal:
            re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)

        resolved = self._resolve_path(path)
        # BusyBox 和 GNU 均支持 -r 递归、-H 文
        # 件名、-n 行号、-I 跳过二进制及 -E/-F 匹配方
        # 式。使用 grep -r 读取单个文件时，-H 保证输
        # 出仍为 file:line:text。由 Python
        # 应用 glob 范围和数量上限，以兼容 BusyBox。
        # 载于下文 Python 中。
        flags = ["-r", "-H", "-n", "-I"]
        if not case_sensitive:
            flags.append("-i")
        flags.append("-F" if literal else "-E")
        total_cap = max(max_results * 4, max_results + 50)
        search = "grep " + " ".join(flags) + f" -e {shlex.quote(pattern)} {shlex.quote(resolved)} 2>/dev/null"
        r = self._sh(remote_search_command(search, resolved, limit=total_cap))
        # 缺少根，缺失的grep或无法读取的树不得读取为"没有匹配"#5376.
        output = parse_remote_search_output(r.stdout_text, resolved, tool="grep", limit=total_cap)

        root = resolved.rstrip("/") or "/"
        root_prefix = root if root == "/" else f"{root}/"
        matches: list[GrepMatch] = []
        truncated = output.truncated
        # 将非 LF 分隔器保存在文件名内，匹配的文本完整无缺。
        for raw in output.text.split("\n"):
            try:
                file_path, line_no_str, line_text = raw.split(":", 2)
            except ValueError:
                continue
            try:
                line_number = int(line_no_str)
            except ValueError:
                continue
            if should_ignore_path_under_root(file_path, root):
                continue
            if glob is not None:
                # 匹配呼叫者真实的目录范围: 一定不能将“ src/ *
                # .js” 这样的模式扩展至树上的每一个*.js。 帮助
                # 者相同， 相对根基语义与上面的 glob( ) 相同。
                if file_path != root and not file_path.startswith(root_prefix):
                    continue
                rel_path = posixpath.basename(file_path) if file_path == root else file_path[len(root) :].lstrip("/")
                if not path_matches(glob, rel_path):
                    continue
            matches.append(GrepMatch(path=self._virtual_path(file_path), line_number=line_number, line=truncate_line(line_text)))
            # 与上面的glob()相同的一相对-后相接-后相接规则。
            if len(matches) > max_results:
                return matches[:max_results], True
        return matches, truncated


def _frames(data: bytes) -> Iterator[bytes]:
    """Slice ``data`` into upload frames for ``fs.write_stream``."""
    for i in range(0, len(data), _STREAM_CHUNK):
        yield data[i : i + _STREAM_CHUNK]
