import ctypes
import errno
import locale
import logging
import ntpath
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from deerflow.config.paths import VIRTUAL_PATH_PREFIX
from deerflow.sandbox.download import DEFAULT_DOWNLOAD_LIMIT, download_limit
from deerflow.sandbox.env_policy import build_sandbox_env
from deerflow.sandbox.local.list_dir import list_dir
from deerflow.sandbox.path_patterns import PATH_START_BOUNDARY, replace_output_path_matches
from deerflow.sandbox.sandbox import Sandbox, _validate_extra_env
from deerflow.sandbox.search import GrepMatch, find_glob_matches, find_grep_matches, path_matches
from deerflow.utils.atomic_write import publish_bytes_atomically

logger = logging.getLogger(__name__)

# 默认的墙钟超时( 秒), 用于单个主机 bash 命令。 隔断前端命令
# ( 例如服务器启动时没有背景) 将在这段长的时间内终止。 智能体转弯不能
# 无限期地挂起。每个呼叫通过 ``execute_command(timeout=...)``
# 和，对于击打工具，通过
# ``sandbox.bash_command_timeout`` 内 config.yaml.
DEFAULT_COMMAND_TIMEOUT_SECONDS = 600
_COMMAND_CAPTURE_LIMIT_BYTES = 10 * 1024 * 1024
_PIPE_DRAIN_JOIN_TIMEOUT_SECONDS = 0.2


#:脚本后缀由路径打开主机解释器，但共享技能包: 分类器不列出。
#``awk -f``, ``sed -f``, ``lua``, ``Rscript``,
#和: ``tclsh`` 全部读取命令行上命名的文件， 所以容
#器路径: 内部需要与 ``.py`` / ``.sh`` 相同的翻译。 共
#享的集是: 单独地: 也决定了 SkillScan,安装器处理什么作为。
#:包码，是和主机外壳运行的相隔的合同。
_INTERPRETER_SCRIPT_SUFFIXES = frozenset({".awk", ".lua", ".r", ".sed", ".tcl"})


def _existing_regular_file_head(path: str) -> bytes:
    """Return the first two bytes of an existing regular file, else ``b""``.

    ``write_file(append=True)`` asks this for the interpreter line of an
    extensionless destination. Only a regular file may be opened: opening a
    FIFO for reading blocks until the other end connects, which would turn an
    append that used to complete into a hang. ``O_NONBLOCK`` keeps the open
    itself from waiting, and the ``fstat`` check rejects the handle before any
    read.
    """
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b""
        return os.read(fd, 2)
    except OSError:
        return b""
    finally:
        with suppress(OSError):
            os.close(fd)


def _content_path_translation_applies(path: str, content: str, *, append: bool, resolved_path: str) -> bool:
    """Whether container paths inside ``content`` are translated to host paths.

    The translation exists so a script the agent wrote can run under a host
    interpreter (PR #1935). Documents, data files, and configs are not
    executed, so their bytes are stored verbatim: rewriting them put host
    paths into deliverables while ``read_file`` masked the rewrite back to
    virtual paths (#7461).

    A suffix settles the classification by itself, so only an extensionless
    destination is inspected for a shebang. That keeps named files free of
    I/O and leaves an append to a pipe or device untouched.
    """
    from deerflow.skills.package_files import is_code_file, is_code_path

    posix = PurePosixPath(path.replace("\\", "/"))
    if is_code_path(path) or posix.suffix.lower() in _INTERPRETER_SCRIPT_SUFFIXES:
        return True
    if posix.suffix:
        # 非标注后缀解决:一个shebang不能制作 ``.md`` 一个程序。
        return False
    head = content[:2].encode("utf-8", "surrogatepass")
    if append and not head.startswith(b"#!"):
        # 无扩展脚本的解说行坐落在已存在的
        # 文件的顶端，而不是被附加的文本中。
        head = _existing_regular_file_head(resolved_path) or head
    return is_code_file(path, head)


def _publish_file_revision(path: str, content: str) -> None:
    target = Path(os.path.realpath(path))
    # 重命名检查父文件， 而不是目标写入权限。 在启
    # 动替换inode前， 检查现有文件而不切换它。
    try:
        fd = os.open(target, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        fd = None
    try:
        if fd is not None:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "Text revisions require a regular file", path)
        publish_bytes_atomically(target, content.encode("utf-8"), temporary_prefix=".deerflow-write-", preserve_metadata_from=fd)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                with suppress(Exception):
                    logger.warning("Failed to close file revision source descriptor for %s", target, exc_info=True)


class _BoundedPipeCapture:
    """Drain a subprocess pipe while keeping only bounded output in memory."""

    def __init__(
        self,
        *,
        limit_bytes: int = _COMMAND_CAPTURE_LIMIT_BYTES,
        encoding: str = "utf-8",
        fallback_encoding: str | None = None,
        normalize_newlines: bool = False,
    ) -> None:
        self._limit_bytes = limit_bytes
        self._encoding = encoding
        self._fallback_encoding = fallback_encoding
        self._normalize_newlines = normalize_newlines
        self._chunks: list[bytes] = []
        self._kept_bytes = 0
        self._total_bytes = 0
        # 设定当孩子可能已被杀死中写(出时路径): 捕获可能以部
        # 分多字节顺序结束， 严格重试被允许修剪。 一个完整的缓
        # 冲器—— 不字节剪接， 不杀 —— 永远不修剪， 因
        # 此有效的本地编码尾巴( e.g. cp1252
        # ``b'caf\xe9'`` ) 到达了每个字节完整的回退。
        self._split_tail = False
        self._lock = threading.Lock()

    def mark_split_tail(self) -> None:
        """Authorize the trim retry because the child may have been killed
        mid-write, leaving a partial multi-byte sequence at the buffer end."""
        with self._lock:
            self._split_tail = True

    def _decode(self, data: bytes, *, allow_trim: bool) -> str:
        """Decode captured bytes, preferring the primary encoding when valid.

        A forced ``encoding`` describes the shell's *own* output. Windows-native
        children (``python.exe``, CLI shims) inherit the pipe and keep writing the
        host code page, which is not valid in the forced encoding. Rather than
        replacing every such byte with U+FFFD, retry the whole buffer with
        ``fallback_encoding`` (the locale) when the primary decode fails. Only a
        capture that may have been cut mid-character (a byte-cap cut or a
        timeout kill, signalled via ``allow_trim``) retries the strict attempt
        without the trailing partial sequence; a complete buffer — even one
        that merely *ends* in a byte shaped like a bare UTF-8 lead — goes to
        the fallback untouched so no locale-encoded tail byte is dropped.
        """
        if self._fallback_encoding is None:
            return data.decode(self._encoding, errors="replace")
        try:
            return data.decode(self._encoding)
        except UnicodeDecodeError:
            pass
        if allow_trim and self._encoding.replace("_", "-").lower() == "utf-8":
            # 捕获可能已被切除为中性(抓取-封口
            # 边界或超时杀)。 在没有尾巴的情况
            # 下重试严格的尝试， 因此一个分裂字
            # 符无法将整个缓冲级级为回退。 幸存
            # 到修剪后仍然会失败重试并到达回退。
            trimmed = _trim_trailing_partial_utf8(data)
            if len(trimmed) != len(data):
                try:
                    return trimmed.decode(self._encoding)
                except UnicodeDecodeError:
                    pass
        return data.decode(self._fallback_encoding, errors="replace")

    def append(self, chunk: bytes) -> None:
        with self._lock:
            self._total_bytes += len(chunk)
            if self._kept_bytes >= self._limit_bytes:
                return
            remaining = self._limit_bytes - self._kept_bytes
            kept = chunk[:remaining]
            self._chunks.append(kept)
            self._kept_bytes += len(kept)

    def read(self) -> str:
        with self._lock:
            data = b"".join(self._chunks)
            truncated = self._total_bytes > self._kept_bytes
            split_tail = self._split_tail
            total_bytes = self._total_bytes
            kept_bytes = self._kept_bytes

        # 三分法只有在可能已被切入中字符的捕获上才
        # 有道理——一字节盖被切入或超时杀出。 一个
        # 完整的缓冲器会与每个字节完整地通向回退。
        output = self._decode(data, allow_trim=truncated or split_tail)
        if self._normalize_newlines:
            # Match ``subprocess.run(..., text=True)``:
            # 文本流使用通用新行，将两者翻译为 CRLF 和 CR 并发翻译为 LF.
            output = output.replace("\r\n", "\n").replace("\r", "\n")
        if truncated:
            notice = f"\n... [output truncated after {kept_bytes} of {total_bytes} bytes; remaining output discarded] ..."
            output += notice
        return output


def _trim_trailing_partial_utf8(data: bytes) -> bytes:
    """Strip an incomplete multi-byte UTF-8 sequence from the end of ``data``.

    A bounded capture can stop mid-character: the byte cap may cut between a
    lead byte and its continuations, and a timeout kill can interrupt the
    child mid-write. Only invoked when the caller has signalled such a cut
    (``allow_trim``) — a complete buffer is never trimmed, so a locale-encoded
    tail that merely *looks* like a bare UTF-8 lead (for example the ``E9``
    byte of a cp1252 ``café``) reaches the locale fallback with every byte
    intact instead of being dropped as an incomplete sequence.
    """
    for offset in range(min(len(data), 4)):
        byte = data[len(data) - 1 - offset]
        if byte < 0x80 or 0xC0 <= byte <= 0xC1 or byte > 0xF4:
            # ASCII 或无效字节:无论前面的字
            # 节是完整还是无法恢复的。停止而不修剪。
            break
        if byte >= 0xC2:  # 找到主字节
            expected = 2 if byte < 0xE0 else (3 if byte < 0xF0 else 4)
            if offset + 1 < expected:
                return data[: len(data) - 1 - offset]
            break
    return data


def _match_ends_before_a_colon(match: re.Match) -> bool:
    """Whether the subject continues with a ``:`` right after ``match``.

    The forward path-tail patterns stop at ``:`` so substitution resumes at
    every entry of a colon-joined list, but such a match can also be a
    truncated component of one POSIX filename (``cache:old.txt``) — the
    caller must not canonicalize the truncated prefix, because it can be an
    unrelated symlink (``cache -> data``) and the reassembled path would name
    a different file (``data:old.txt``).
    """
    return match.end() < len(match.string) and match.string[match.end()] == ":"


@dataclass(frozen=True)
class PathMapping:
    """A path mapping from a container path to a local path with optional read-only flag."""

    container_path: str
    local_path: str
    read_only: bool = False


class ResolvedPath(NamedTuple):
    path: str
    mapping: PathMapping | None


_POWERSHELL_QUOTE_TRANSLATION = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")


def escape_powershell_path(match: re.Match[str], path: str) -> str:
    """Keep mapped paths literal in the caller's quote context, preserving wildcards."""
    quote = None
    escaped = False
    subexpressions: list[str | None] = []
    prefix = match.string[: match.start()]
    index = 0
    while index < len(prefix):
        char = prefix[index].translate(_POWERSHELL_QUOTE_TRANSLATION)
        if escaped:
            escaped = False
        elif char == "`" and quote != "'":
            escaped = True
        elif quote is None and prefix[index : index + 2] == "<#":
            end = prefix.find("#>", index + 2)
            index = len(prefix) if end < 0 else end + 1
        elif quote is None and char == "#" and (index == 0 or prefix[index - 1].isspace() or prefix[index - 1] in ";|&(){}="):
            end = prefix.find("\n", index)
            index = len(prefix) if end < 0 else end
        elif quote is None and prefix[index : index + 2] in ("@'", '@"'):
            delimiter = prefix[index + 1]
            end = re.search(rf"(?m)^{delimiter}@", prefix[index + 2 :])
            if end is None:
                if delimiter == "'":
                    return path
                quote = '@"'
                index += 1
            else:
                index += end.end() + 1
        elif char == "$" and prefix[index : index + 2] == "$(" and quote != "'":
            subexpressions.append(quote)
            quote = None
            index += 1
        elif char in "\"'" and quote in (None, char):
            quote = None if quote else char
        elif quote is None and char == "(":
            subexpressions.append(None)
        elif quote is None and char == ")" and subexpressions:
            quote = subexpressions.pop()
        index += 1
    # 路径匹配器在其尾部包括了一位呼叫者关闭的智能引文。
    closing_quote = path[-1:] if quote in ("'", '"') and match.group()[-1:].translate(_POWERSHELL_QUOTE_TRANSLATION) == quote else ""
    if closing_quote:
        path = path[:-1]
    if quote == "'":
        return re.sub(r"['\u2018\u2019]", lambda char: char.group() * 2, path) + closing_quote
    characters = r'[`$"\u201c\u201d]' if quote is not None else r"[ \t`$'\";&,()@{}#\u2018\u2019\u201c\u201d]"
    return re.sub(characters, lambda char: "`" + char.group(), path) + closing_quote


class LocalSandbox(Sandbox):
    #:每一次呼叫都是新鲜 ``subprocess.run([shell, "-c",...])``
    #的过程——:没有贝壳状态能活到下一个指令。
    persistent_shell_sessions = False

    @staticmethod
    def _shell_name(shell: str) -> str:
        """Return the executable name for a shell path or command."""
        return shell.replace("\\", "/").rsplit("/", 1)[-1].lower()

    @staticmethod
    def _is_powershell(shell: str) -> bool:
        """Return whether the selected shell is a PowerShell executable."""
        return LocalSandbox._shell_name(shell) in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}

    @staticmethod
    def _is_cmd_shell(shell: str) -> bool:
        """Return whether the selected shell is cmd.exe."""
        return LocalSandbox._shell_name(shell) in {"cmd", "cmd.exe"}

    @staticmethod
    def _is_msys_shell(shell: str) -> bool:
        """Return whether the selected shell is a Git Bash/MSYS shell."""
        normalized = shell.replace("\\", "/").lower()
        shell_name = LocalSandbox._shell_name(shell)
        return shell_name in {"sh.exe", "bash.exe"} and any(part in normalized for part in ("/git/", "/mingw", "/msys"))

    def _msys_path_conversion_exclusions(self) -> str:
        """Return the MSYS argument prefixes owned by this sandbox.

        The blanket conversion disable introduced for #2765 also affects child
        processes launched by Git Bash, including Windows-native CLI shims that
        need normal MSYS path conversion for their own installation paths.
        Excluding only the configured virtual roots preserves DeerFlow path
        arguments without changing unrelated child-process behavior. Root and
        values containing MSYS exclusion syntax are omitted because they would
        broaden the exclusion beyond one virtual path prefix.
        """
        safe_roots: dict[str, None] = {}
        for mapping in self.path_mappings:
            root = mapping.container_path.rstrip("/")
            if not root or not root.startswith("/") or ";" in root or "*" in root:
                continue
            safe_roots[root] = None
        return ";".join(safe_roots)

    @staticmethod
    def _find_first_available_shell(candidates: tuple[str, ...]) -> str | None:
        """Return the first executable shell path or command found from candidates."""
        for shell in candidates:
            if os.path.isabs(shell):
                if os.path.isfile(shell) and os.access(shell, os.X_OK):
                    return shell
                continue

            shell_from_path = shutil.which(shell)
            if shell_from_path is not None:
                return shell_from_path

        return None

    @staticmethod
    def _format_timeout_duration(timeout: float) -> str:
        seconds = float(timeout)
        if seconds.is_integer():
            amount = str(int(seconds))
        else:
            amount = f"{seconds:g}"
        unit = "second" if seconds == 1 else "seconds"
        return f"{amount} {unit}"

    @staticmethod
    def _format_timeout_notice(timeout: float) -> str:
        return (
            f"Command timed out after {LocalSandbox._format_timeout_duration(timeout)} and was terminated. "
            "To run a long-lived process such as a web server, start it in the background "
            "and redirect its output, e.g. `your-command > /mnt/user-data/workspace/server.log 2>&1 &`."
        )

    @staticmethod
    def _drain_pipe(fd: int, capture: _BoundedPipeCapture) -> None:
        try:
            while chunk := os.read(fd, 8192):
                capture.append(chunk)
        except OSError:
            logger.debug("Subprocess output pipe closed while draining", exc_info=True)
        finally:
            try:
                os.close(fd)
            except OSError:
                # 管道被撕毁时， fd 可能已经关闭。 清理是最佳的。
                pass

    @staticmethod
    def _start_pipe_drain(
        fd: int,
        name: str,
        *,
        encoding: str = "utf-8",
        fallback_encoding: str | None = None,
        normalize_newlines: bool = False,
    ) -> tuple[_BoundedPipeCapture, threading.Thread]:
        capture = _BoundedPipeCapture(encoding=encoding, fallback_encoding=fallback_encoding, normalize_newlines=normalize_newlines)
        thread = threading.Thread(target=LocalSandbox._drain_pipe, args=(fd, capture), name=name, daemon=True)
        thread.start()
        return capture, thread

    @staticmethod
    def _process_group_exists(pgid: int | None) -> bool:
        if pgid is None:
            return False
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def __init__(
        self,
        id: str,
        path_mappings: list[PathMapping] | None = None,
        environment: dict[str, str] | None = None,
    ):
        """
        Initialize local sandbox with optional path mappings.

        Args:
            id: Sandbox identifier
            path_mappings: List of path mappings with optional read-only flag.
                          Skills directory is read-only by default.
            environment: Operator-authorized variables (``sandbox.environment``
                          in config.yaml, ``$VAR`` refs already resolved) layered
                          into every subprocess even when the env-policy scrubber
                          would drop them from inherited ``os.environ`` — the
                          same injection channel as request-scoped secrets, so
                          an entry here is trusted like a declared
                          ``required-secrets`` value.
        """
        super().__init__(id)
        self.path_mappings = path_mappings or []
        environment = dict(environment) if environment else {}
        # 配置出自的密钥会流入每个子进程的 Popen(env=.)
        # ;一个坏名 ``"MY=KEY"``,空出)在构造时必须
        # 失败——一个明显的启动错误——而不是在第一个命令执行上。
        _validate_extra_env(environment)
        self.environment: dict[str, str] = environment
        # 跟踪通过 write_file 所写的文件，所以
        # read_file 只用代理作者内容的倒置解析路径。
        self._agent_written_paths: set[str] = set()

    # ``path_mappings`` 设定在 ``__init__`` 中
    # 一次，从未变异，所以下面的排序视图和已解析的根对于沙箱人的一生是稳定的。
    # Caching them避免了重复的文件系统解析，并排序在每一次bash/
    # read_file / write_file 调用(即智能体的热道上。

    @cached_property
    def _command_pattern(self) -> re.Pattern[str] | None:
        """Compiled matcher for container paths in shell commands (shell-aware boundaries)."""
        mappings = sorted(self.path_mappings, key=lambda m: len(m.container_path), reverse=True)
        if not mappings:
            return None
        # 前瞻 (?=/|$|...) 将匹配限制在路径段边界，避免在
        # /mnt/skills-extra 中误匹配 /mnt/skills。
        #
        # 尾端为":"也(mirroring path_patterns._PATH_TAIL):
        # 替换在匹配后恢复，因此一尾跑出":"-joined
        # 列表 $PATH, $PYTHONPATH )
        # 后会吞噬后每入一入，而使这些容器路径未解决。
        patterns = [PATH_START_BOUNDARY + re.escape(m.container_path) + r"(?=/|$|[\s\"';&|<>()])(?:/[^\s\"';&|<>():]*)?" for m in mappings]
        return re.compile("|".join(f"({p})" for p in patterns))

    @cached_property
    def _content_pattern(self) -> re.Pattern[str] | None:
        """Compiled matcher for container paths in plain file content (text boundaries)."""
        mappings = sorted(self.path_mappings, key=lambda m: len(m.container_path), reverse=True)
        if not mappings:
            return None
        # 尾端为":",原因与上方的_command_pattern相同:
        # write_file 内容经常存储 PATH -型号出品，并
        # 有一条尾巴贯穿":"在主机文件 read_file 中将后期
        # 的列表条目虚拟地保留了下来，掩盖了它们回放，因此腐败被隐藏。
        patterns = [PATH_START_BOUNDARY + re.escape(m.container_path) + r"(?=/|$|[^\w./-])(?:/[^\s\"';&|<>():]*)?" for m in mappings]
        return re.compile("|".join(f"({p})" for p in patterns))

    @cached_property
    def _resolved_local_paths(self) -> dict[PathMapping, str]:
        """Filesystem-resolved local root per mapping, computed once."""
        return {m: os.path.realpath(m.local_path) for m in self.path_mappings}

    @cached_property
    def _mappings_by_container_specificity(self) -> list[PathMapping]:
        """Mappings ordered most-specific-container-first (for forward resolution)."""
        return sorted(self.path_mappings, key=lambda m: len(m.container_path.rstrip("/") or "/"), reverse=True)

    @cached_property
    def _mappings_by_local_specificity(self) -> list[PathMapping]:
        """Mappings ordered longest-local-path-first (for reverse resolution)."""
        return sorted(self.path_mappings, key=lambda m: len(m.local_path), reverse=True)

    def _is_read_only_path(self, resolved_path: str) -> bool:
        """Check if a resolved path is under a read-only mount.

        When multiple mappings match (nested mounts), prefer the most specific
        mapping (i.e. the one whose local_path is the longest prefix of the
        resolved path), similar to how ``_resolve_path`` handles container paths.
        """
        resolved = os.path.realpath(resolved_path)

        best_mapping: PathMapping | None = None
        best_prefix_len = -1

        for mapping in self.path_mappings:
            local_resolved = self._resolved_local_paths[mapping]
            if resolved == local_resolved or resolved.startswith(local_resolved + os.sep):
                prefix_len = len(local_resolved)
                if prefix_len > best_prefix_len:
                    best_prefix_len = prefix_len
                    best_mapping = mapping

        if best_mapping is None:
            return False

        return best_mapping.read_only

    def _find_path_mapping(self, path: str) -> tuple[PathMapping, str] | None:
        path_str = str(path)

        for mapping in self._mappings_by_container_specificity:
            container_path = mapping.container_path.rstrip("/") or "/"
            if container_path == "/":
                if path_str.startswith("/"):
                    return mapping, path_str.lstrip("/")
                continue

            if path_str == container_path or path_str.startswith(container_path + "/"):
                relative = path_str[len(container_path) :].lstrip("/")
                return mapping, relative

        return None

    def _resolve_path_with_mapping(self, path: str) -> ResolvedPath:
        """
        Resolve container path to actual local path using mappings.

        Args:
            path: Path that might be a container path

        Returns:
            Resolved local path and the matched mapping, if any
        """
        path_str = str(path)

        mapping_match = self._find_path_mapping(path_str)
        if mapping_match is None:
            return ResolvedPath(path_str, None)

        mapping, relative = mapping_match
        local_root = self._resolved_local_paths[mapping]
        resolved_path = os.path.realpath(os.path.join(local_root, relative)) if relative else local_root
        try:
            inside_root = os.path.normcase(os.path.commonpath([local_root, resolved_path])) == os.path.normcase(local_root)
        except ValueError:
            inside_root = False
        if not inside_root:
            raise PermissionError(errno.EACCES, "Access denied: path escapes mounted directory", path_str)

        return ResolvedPath(resolved_path, mapping)

    def _resolve_path(self, path: str) -> str:
        return self._resolve_path_with_mapping(path).path

    def _resolve_path_textually(self, path: str) -> str:
        """Resolve ``path``'s mapped root while keeping its original tail spelling.

        ``_resolve_path`` canonicalizes the joined path, which is right for a
        complete path but wrong for one truncated right before a ``:`` that
        belongs to a single POSIX filename (``cache:old.txt``): following an
        unrelated symlink at the truncated prefix (``cache -> data``)
        reassembles a path that names a different file (``data:old.txt``).
        Substitute only the mapped root and keep the matched tail verbatim.
        """
        # 犬科解析度仍然在运行，所以它的封存检查一直拒绝
        # ``..``,完全像 ``_resolve_path``
        # 一样逃脱。只有它的拼写被抛弃了。
        self._resolve_path(path)
        mapping_match = self._find_path_mapping(path)
        if mapping_match is None:
            return path
        mapping, relative = mapping_match
        root = self._resolved_local_paths[mapping]
        return f"{root}/{relative}" if relative else root

    def _is_resolved_path_read_only(self, resolved: ResolvedPath) -> bool:
        return bool(resolved.mapping and resolved.mapping.read_only) or self._is_read_only_path(resolved.path)

    def _reverse_resolve_path(self, path: str) -> str:
        """
        Reverse resolve local path back to container path using mappings.

        Args:
            path: Local path that might need to be mapped to container path

        Returns:
            Container path if mapping exists, otherwise original path
        """
        normalized_path = path.replace("\\", "/")
        path_str = os.path.realpath(normalized_path)

        container_path = self._container_path_for_local(path_str)
        if container_path is None:
            # 挂载下的连锁符可以在每个挂载外解决。 它的拼写
            # 仍然命名挂载内路径， 所以翻译为而不是将挂载目标
            # 的主机路径交给模型。 ``normpath``
            # 防止挂载内路径 ``mount/../x``。
            container_path = self._container_path_for_local(os.path.normpath(normalized_path))
        if container_path is not None:
            return container_path

        # 找不到映射， 返回原始路径
        return path_str

    def _container_path_for_local(self, local_path: str) -> str | None:
        """Translate a native-separated host path under a mount, or return ``None``."""
        # 尝试每次映射( 最长的本地路径， 用于更具体的匹配)
        for mapping in self._mappings_by_local_specificity:
            local_path_resolved = self._resolved_local_paths[mapping]
            # ``Path.resolve()`` 总是用原生分隔符
            # 来制取(回击Windows),无论呼叫器的前向斜拉平，所
            # 以封装检查也必须与这里的 ``os.sep`` 相比较
            # ——镜像 ``_is_read_only_path``
            # ——而不是硬码"/". 硬码"/"永远无法匹配一个".
            # 后斜拉-接通了Windows上的嵌入式路由，因
            # 此每个嵌入式路由都默默地掉入"找不到映射"回退并
            # 泄露出原始主机路由(真实用户名，完整目录树).
            if local_path == local_path_resolved or local_path.startswith(local_path_resolved + os.sep):
                # 将本地路径前缀替换为容器路径。 容器路径
                # 总是 POSIX - 样式， 因此提取的相
                # 对部分( 内存分离在 Windows 上)
                # 已恢复正常， 在被切入之前先向前斜线。
                relative = local_path[len(local_path_resolved) :].lstrip(os.sep).replace(os.sep, "/")
                return f"{mapping.container_path}/{relative}" if relative else mapping.container_path
        return None

    def _reverse_resolve_paths_in_output(self, output: str) -> str:
        """
        Reverse resolve local paths back to container paths in output string.

        Args:
            output: Output string that may contain local paths

        Returns:
            Output with local paths resolved to container paths
        """
        # 扫描，而不是每集编译一个正则会话根切开后，
        # Python整个正则ex缓存的寿命超过被拆迁者
        # LocalSandbox 并且保持高心率会话道路居住。
        #
        # 基础用本土分隔器解决，但前向分辨率在命令和
        # 文件内容中发出前向斜拼(参见
        # ``_resolve_paths_in_command``
        # ),因此匹配必须接受两个分隔器或者
        # 模型看到没有容器路径图回放的原始主机路径。
        result = output
        for mapping in self._mappings_by_local_specificity:
            result = replace_output_path_matches(
                result,
                self._resolved_local_paths[mapping],
                self._reverse_resolve_path,
                separator_agnostic=True,
            )

        return result

    def _resolve_paths_in_command(self, command: str, *, shell: str | None = None) -> str:
        """
        Resolve container paths to local paths in a command string.

        Args:
            command: Command string that may contain container paths
            shell: Execution shell, or None for unescaped path resolution

        Returns:
            Command with container paths resolved to local paths
        """
        pattern = self._command_pattern
        if pattern is None:
            return command

        def replace_match(match: re.Match) -> str:
            matched_path = match.group(0)
            if _match_ends_before_a_colon(match):
                # 匹配可能是一个 POSIX 文件名
                # ``cache:old.txt`` 的切入组件，而不是完整的列表条目:
                # 将切换前缀的语句切入到一个不相干同义
                # 链接之后，然后重新组装一条路径到另
                # 一个文件，所以可以在那里替换出文字。
                resolved = self._resolve_path_textually(matched_path).replace("\\", "/")
            else:
                resolved = self._resolve_path(matched_path).replace("\\", "/")
            # 正常化为前向鞭打， 这样一击就不会将 Windows 反斜率序列(
            # \\ U,\\ a,\ d,\\ s,\\ n,\ t) 解释为越狱。
            if self._is_powershell(shell or ""):
                return escape_powershell_path(match, resolved)
            return resolved

        return pattern.sub(replace_match, command)

    def _resolve_paths_in_content(self, content: str) -> str:
        """Resolve container paths to local paths in arbitrary file content.

        Unlike ``_resolve_paths_in_command`` which uses shell-aware boundary
        characters, this method treats the content as plain text and resolves
        every occurrence of a container path prefix.  Resolved paths are
        normalized to forward slashes to avoid backslash-escape issues on
        Windows hosts (e.g. ``C:\\Users\\..`` breaking Python string literals).

        Args:
            content: File content that may contain container paths.

        Returns:
            Content with container paths resolved to local paths (forward slashes).
        """
        pattern = self._content_pattern
        if pattern is None:
            return content

        def replace_match(match: re.Match) -> str:
            matched_path = match.group(0)
            if _match_ends_before_a_colon(match):
                # 与 ``_resolve_paths_in_command`` 相同的截断组件大小写:
                # a ``:`` 可以坐在一个 POSIX 文件名
                # ``cache:old.txt`` 内，并可以按照不相干
                # 同名链接来对截取前缀，因此被存储的文件会指向另一个。
                return self._resolve_path_textually(matched_path).replace("\\", "/")
            resolved = self._resolve_path(matched_path)
            # 将前向斜线调整为正常化，这样Windows
            # 回斜路径就不会在源文件中创建无效的逃生序列。
            return resolved.replace("\\", "/")

        return pattern.sub(replace_match, content)

    @staticmethod
    def _get_cmd_output_encoding() -> str:
        """Select cmd builtins' console page, or the OEM default without a console."""
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            for name in ("GetConsoleOutputCP", "GetOEMCP"):
                get_code_page = getattr(kernel32, name)
                get_code_page.argtypes = []
                get_code_page.restype = ctypes.c_uint
                code_page = get_code_page()
                if code_page:
                    return f"cp{code_page}"
        except (AttributeError, OSError):
            pass
        # 当 Windows API 无法使用时， 不得已。 与优先编码(
        # G) 不同， 这仍然独立于 Python UTF - 8 模式。
        return locale.getencoding()

    @staticmethod
    def _get_shell() -> str:
        """Detect available shell executable with fallback."""
        shell = LocalSandbox._find_first_available_shell(("/bin/zsh", "/bin/bash", "/bin/sh", "sh"))
        if shell is not None:
            return shell

        if os.name == "nt":
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            shell = LocalSandbox._find_first_available_shell(
                (
                    "pwsh",
                    "pwsh.exe",
                    "powershell",
                    "powershell.exe",
                    ntpath.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
                    "cmd.exe",
                )
            )
            if shell is not None:
                return shell

            raise RuntimeError("No suitable shell executable found. Tried /bin/zsh, /bin/bash, /bin/sh, `sh` on PATH, then PowerShell and cmd.exe fallbacks for Windows.")

        raise RuntimeError("No suitable shell executable found. Tried /bin/zsh, /bin/bash, /bin/sh, and `sh` on PATH.")

    def execute_command(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> str:
        # 验证 ``env`` 键与 POSIX env-var规则相抗衡。 防御深
        # 度: ``subprocess.run(env=...)`` 不是穿透一外
        # 壳，所以这里的密钥中的元元不会实际注入——而是公用
        # ``Sandbox.execute_command`` 合同与 AIO 沙箱共享，后者 DOES
        # 将密钥相接而入 ``export <k>=<v>``. 执行相同的密钥。
        # 规则是，两条执行都保持合同的一致性，并
        # 迫使任何新的呼叫者使用安全的关键名称。
        _validate_extra_env(env)
        # 执行前先解析命令中的容器路径
        shell = self._get_shell()
        resolved_command = self._resolve_paths_in_command(command, shell=shell)
        if timeout is None:
            timeout = DEFAULT_COMMAND_TIMEOUT_SECONDS

        # 继承 os.environ 减去平台机密后再在上层
        # #3861注入请求-范围机密。 操作员-配置
        # ``sandbox.environment`` 条目
        # 会搭乘同一授权的注入通道(并在关键相撞上输给请求
        # -范围值),因此平台凭据仍然从未泄露入技能子进程。
        injected = {**self.environment, **(env or {})}
        sandbox_env = build_sandbox_env(injected)
        timed_out = False
        if os.name == "nt":
            if self._is_powershell(shell):
                # Pair PowerShell 输出编码与管解码器。
                # 控制台设置器没有附加控制台可以失败。独立
                # 守护它们，因此设置错误不会污染工具输出。
                utf8_preamble = "try{[Console]::InputEncoding=[System.Text.Encoding]::UTF8}catch{};try{[Console]::OutputEncoding=[System.Text.Encoding]::UTF8}catch{};$OutputEncoding=[System.Text.Encoding]::UTF8;"
                args = [shell, "-NoProfile", "-Command", utf8_preamble + resolved_command]
            elif self._is_cmd_shell(shell):
                args = [shell, "/c", resolved_command]
            else:
                args = [shell, "-c", resolved_command]
                if self._is_msys_shell(shell):
                    exclusions = self._msys_path_conversion_exclusions()
                    if exclusions:
                        sandbox_env = {
                            **sandbox_env,
                            "MSYS2_ARG_CONV_EXCL": exclusions,
                        }

            if self._is_msys_shell(shell):
                # Git Bash/ MSYS 将自己的出品写作 UTF -8)
                # ,因此zh- CN 上的主机代码页 GBK 不得解码。 它所
                # 产的Windows-native儿童 python.exe,
                # CLI shims) 继承了管子并不断写出主机代码页，因此一
                # 个无效的缓冲器 UTF -8会倒回地来，而不是被替换为批发。
                stdout, stderr, returncode, timed_out = self._run_windows_command(
                    args,
                    timeout,
                    sandbox_env,
                    encoding="utf-8",
                    # ``locale.getencoding()`` (3.11+,
                    # 仓库地板是3.12 故意忽略 Python UTF-8模式并返回
                    # 孩子的代码页 CRT 实际使用 -- ``getpreferredencoding``
                    # 将报告 ``"utf-8"`` 运行在下面
                    # 的主机上 ``PYTHONUTF8=1``默默地制造这个回退不许动
                    fallback_encoding=locale.getencoding(),
                )
            elif self._is_powershell(shell):
                # PowerShell 被钉入 UTF-8 由上文序言所
                # 解释，因此，它自己的输出必须被解码为 UTF-8:任何
                # 其他密码页(GBK 日语CN) 调头-ASCII 输
                # 出，因为管道解码器代替了养育。 PowerShell
                # 运行( R)python.exe, CLI 继续写作。
                # 主机代码页，所以一个无效的缓冲器 UTF
                # -8)会倒回地块而不是被替换为批发——上
                # 面的 MSYS 分支已经适用了同样的后卫。
                stdout, stderr, returncode, timed_out = self._run_windows_command(
                    args,
                    timeout,
                    sandbox_env,
                    encoding="utf-8",
                    # ``locale.getencoding()`` (3.11+,
                    # 仓库地板是3.12 故意忽略 Python UTF-8模式并返回
                    # 孩子的代码页 CRT 实际使用 -- ``getpreferredencoding``
                    # 将报告 ``"utf-8"`` 运行在下面
                    # 的主机上 ``PYTHONUTF8=1``默默地制造这个回退不许动
                    fallback_encoding=locale.getencoding(),
                )
            elif self._is_cmd_shell(shell):
                # cmd内建使用控制台输出页，可与 ANSI e.g. cp437
                # vs cp1252相差，或为 UTF -8)chcp65001后。
                # 土著儿童可以选择自己的编码。当这些工
                # 具与控制台不同时，明确配置这些工具。
                # 将编码= None 默认的 Python
                # 文本-模式合同保持不变，并仅为本外壳而上覆。
                stdout, stderr, returncode, timed_out = self._run_windows_command(
                    args,
                    timeout,
                    sandbox_env,
                    encoding=self._get_cmd_output_encoding(),
                )
            else:
                stdout, stderr, returncode, timed_out = self._run_windows_command(args, timeout, sandbox_env)
        else:
            args = [shell, "-c", resolved_command]
            stdout, stderr, returncode, timed_out = self._run_posix_command(args, timeout, sandbox_env)

        output = stdout
        if stderr:
            output += f"\nStd Error:\n{stderr}" if output else stderr
        if timed_out:
            notice = self._format_timeout_notice(timeout)
            output += f"\n{notice}" if output else notice
            # 超时是一次失败的执行:权威地标记它(creautils
            # ``timeout`` ) 常规，所
            # 以退出状态的证据消费者不能将部分输出读作成功。
            output += "\nExit Code: 124"
        elif returncode != 0:
            output += f"\nExit Code: {returncode}"

        final_output = output if output else "(no output)"
        # 将本地路径解析回输出中的容器路径
        return self._reverse_resolve_paths_in_output(final_output)

    @staticmethod
    def _run_windows_command(
        args: list[str],
        timeout: float,
        env: dict[str, str] | None = None,
        *,
        encoding: str | None = None,
        fallback_encoding: str | None = None,
    ) -> tuple[str, str, int, bool]:
        """Run with bounded capture, a process-tree timeout, and locale decoding unless overridden."""
        timed_out = False
        stdout_read_fd, stdout_write_fd = os.pipe()
        stderr_read_fd, stderr_write_fd = os.pipe()
        process = None
        try:
            process = subprocess.Popen(
                args,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=stdout_write_fd,
                stderr=stderr_write_fd,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                env=env,
            )
        except BaseException:
            # 包含 Popen 期间和之后的中断。 读取的结
            # 尾还没有排出行脚的拥有者。 最后块拥有写结束。
            for fd in (stdout_read_fd, stderr_read_fd):
                try:
                    os.close(fd)
                except OSError:
                    # 保留原始启动失败。 fd 清理是最佳操作。
                    pass
            if process is not None:
                # 清除不能替换启动错误， 即使是在另一次中
                # 断时。 如果杀死孩子失败， 则独立重排。
                with suppress(BaseException):
                    process.kill()
                with suppress(BaseException):
                    process.wait(timeout=10)
            raise
        finally:
            # 单人拥有者防止了第二次接近，无法击中被回收的fd.
            for fd in (stdout_write_fd, stderr_write_fd):
                try:
                    os.close(fd)
                except OSError:
                    # 关闭是最佳效果。 保存命令的结果或启动错误。
                    pass

        if encoding is None:
            encoding = locale.getpreferredencoding(False)
        stdout_capture, stdout_thread = LocalSandbox._start_pipe_drain(
            stdout_read_fd,
            "deerflow-bash-stdout-drain",
            encoding=encoding,
            fallback_encoding=fallback_encoding,
            normalize_newlines=True,
        )
        stderr_capture, stderr_thread = LocalSandbox._start_pipe_drain(
            stderr_read_fd,
            "deerflow-bash-stderr-drain",
            encoding=encoding,
            fallback_encoding=fallback_encoding,
            normalize_newlines=True,
        )

        try:
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                LocalSandbox._terminate_windows_process_tree(process)
                # 杀能打断孩子中写出，在捕捉端留下
                # 部分多字节序列。授权三分音重试，
                # 使有效的前缀能活过严格的解码。
                stdout_capture.mark_split_tail()
                stderr_capture.mark_split_tail()
            returncode = process.returncode if process.returncode is not None else 0
        finally:
            join_timeout = 10 if timed_out else _PIPE_DRAIN_JOIN_TIMEOUT_SECONDS
            for thread in (stdout_thread, stderr_thread):
                thread.join(timeout=join_timeout)
                if thread.is_alive():
                    logger.debug("Subprocess output drain thread still active after command returned")

        return stdout_capture.read(), stderr_capture.read(), returncode, timed_out

    @staticmethod
    def _terminate_windows_process_tree(process: subprocess.Popen) -> None:
        """Terminate a Windows shell and all descendants, then reap it."""
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        taskkill = ntpath.join(system_root, "System32", "taskkill.exe")
        try:
            result = subprocess.run(
                [taskkill, "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if result.returncode != 0 and process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    logger.debug("Windows process %s exited before fallback kill", process.pid)
        except (OSError, subprocess.TimeoutExpired):
            logger.debug("Failed to terminate Windows process tree for pid %s", process.pid, exc_info=True)
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    logger.debug("Windows process %s exited before fallback kill", process.pid)

        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            logger.warning("Process tree for pid %s did not exit after taskkill", process.pid)

    @staticmethod
    def _run_posix_command(
        args: list[str],
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> tuple[str, str, int, bool]:
        """Run a command on POSIX with bounded pipe capture.

        ``subprocess.communicate()`` cannot be used here: a backgrounded
        long-lived process (``server &``) inherits stdout/stderr and keeps the
        pipes open, so ``communicate()`` would block until timeout even though
        the foreground shell already returned. Instead, daemon drain threads
        keep the pipes flowing while retaining only bounded output in memory.
        This lets the call return as soon as the foreground shell exits without
        handing backgrounded processes anonymous temp files that can grow
        invisibly. ``stdin`` is taken from ``/dev/null`` so commands that read
        stdin get immediate EOF, and ``start_new_session`` puts the command in
        its own process group so a genuinely blocking foreground command can be
        killed in full (children included) when it times out.

        ``env`` is forwarded to :class:`subprocess.Popen`; ``None`` means
        inherit the current process environment (the common case).

        Returns ``(stdout, stderr, returncode, timed_out)``.
        """
        timed_out = False
        stdout_read_fd, stdout_write_fd = os.pipe()
        stderr_read_fd, stderr_write_fd = os.pipe()
        process = None
        try:
            process = subprocess.Popen(
                args,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=stdout_write_fd,
                stderr=stderr_write_fd,
                start_new_session=True,
                env=env,
            )
            # 以 start_new_session = True 为单
            # 位，新流程也为流程组领导，因此其 PID 为稳定的组识别符。
            process_group_id = process.pid
        except BaseException:
            # 包含 Popen 期间和之后的中断。 读取的结
            # 尾还没有排出行脚的拥有者。 最后块拥有写结束。
            for fd in (stdout_read_fd, stderr_read_fd):
                try:
                    os.close(fd)
                except OSError:
                    # 保留原始启动失败。 fd 清理是最佳操作。
                    pass
            if process is not None:
                # 清除不能替换启动错误， 即使是在另一次中
                # 断时。 如果杀死孩子失败， 则独立重排。
                with suppress(BaseException):
                    process.kill()
                with suppress(BaseException):
                    process.wait(timeout=10)
            raise
        finally:
            # 单人拥有者防止了第二次接近，无法击中被回收的fd.
            for fd in (stdout_write_fd, stderr_write_fd):
                try:
                    os.close(fd)
                except OSError:
                    # 关闭是最佳效果。 保存命令的结果或启动错误。
                    pass

        stdout_capture, stdout_thread = LocalSandbox._start_pipe_drain(stdout_read_fd, "deerflow-bash-stdout-drain")
        stderr_capture, stderr_thread = LocalSandbox._start_pipe_drain(stderr_read_fd, "deerflow-bash-stderr-drain")
        try:
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                LocalSandbox._terminate_process_group(process, process_group_id)
            returncode = process.returncode if process.returncode is not None else 0
        finally:
            join_timeout = 10 if timed_out or not LocalSandbox._process_group_exists(process_group_id) else _PIPE_DRAIN_JOIN_TIMEOUT_SECONDS
            for thread in (stdout_thread, stderr_thread):
                thread.join(timeout=join_timeout)
                if thread.is_alive():
                    logger.debug("Subprocess output drain thread still active after command returned")

        stdout = stdout_capture.read()
        stderr = stderr_capture.read()
        return stdout, stderr, returncode, timed_out

    @staticmethod
    def _terminate_process_group(process: subprocess.Popen, process_group_id: int) -> None:
        """Kill the command's whole process group, then reap it.

        Falls back to killing just the direct child if the group is already
        gone (e.g. the command exited between the timeout and this call).
        """
        try:
            os.killpg(process_group_id, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            # 过程组已经消失(命令在超时
            # 到此呼叫之间的比赛中退出);
            # 回到只杀死直接的孩子。
            try:
                process.kill()
            except OSError:
                # 直接的孩子也已经收获了，没有东西可以杀死。
                logger.debug("Process %s already exited before fallback kill", process.pid)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            logger.warning("Process group for pid %s did not exit after SIGKILL", process.pid)

    def list_dir(self, path: str, max_depth=2) -> list[str]:
        resolved_path = self._resolve_path(path)
        container_path = path.rstrip("/")
        virtual_children: list[PathMapping] = []
        for mapping in self.path_mappings:
            if not mapping.container_path.startswith(container_path + "/"):
                continue
            child_rel = mapping.container_path[len(container_path) + 1 :]
            if "/" in child_rel:
                continue
            try:
                if os.path.isdir(self._resolved_local_paths[mapping]):
                    virtual_children.append(mapping)
            except OSError:
                pass

        try:
            entries = list_dir(resolved_path, max_depth)
        except FileNotFoundError:
            # 请求的路径可能只存在于容器中， 因为挂载子目
            # 录的母目录 e.g /mnt/skills,
            # 仅包含每个类别挂载， 没有集合根映射。
            # 只有在解析主目录缺失时， 才继续使用虚拟子
            # 目录。 已有文件不是一个目录， 仍必须使用。
            # 培养，同样必须有一个没有直接虚拟儿童的道路。
            if not virtual_children or os.path.exists(resolved_path):
                raise
            entries = []
        except OSError as e:
            if e.filename is None:
                raise
            # 将自定义挂载主机路径从公开上市错误中保存出。
            filename = self._reverse_resolve_path(os.fsdecode(e.filename))
            filename2 = self._reverse_resolve_path(os.fsdecode(e.filename2)) if e.filename2 is not None else None
            raise type(e)(e.errno, e.strerror, filename, getattr(e, "winerror", None), filename2) from None
        # 将本地路径解回容器路径并保存
        # list_dir 跟踪目录的"/"标记。
        result: list[str] = []
        for entry in entries:
            is_dir = entry.endswith(("/", "\\"))
            reversed_entry = self._reverse_resolve_path(entry.rstrip("/\\")) if is_dir else self._reverse_resolve_path(entry)
            result.append(f"{reversed_entry}/" if is_dir and not reversed_entry.endswith("/") else reversed_entry)

        # 虚拟子目录上覆:当一个容器路径像 /mnt/skills
        # 有儿童映射(公有，自定义，遗留),而其目标 local_path
        # 在已解析的主机目录(同义链接或绑定-山体样式)之外，
        # ``list_dir`` 的公用工具会跳过它们以进行安全。
        # 我们把那些缺失的虚拟儿童补上，以便智能体能够通过它们发现。
        # ``ls /mnt/skills``.
        existing_dirs = {e.rstrip("/") for e in result if e.endswith("/")}
        for mapping in virtual_children:
            # 比较地图的全容器路径，而不是赤裸的子名，与
            # existing_dirs,即所持全道 e.g 相比。
            # "/mnt/user-data/workspace" )
            # 比较这里的赤名是永远不匹配的，因此一个已经列出的挂载(
            # 常见情况: 真正的嵌入式工作空间/上载/输出子目录下)
            # /mnt/user-data) would be appended a second time.
            if mapping.container_path.rstrip("/") not in existing_dirs:
                result.append(f"{mapping.container_path}/")

        return sorted(result)

    def read_file(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        resolved_path = self._resolve_path(path)
        should_slice = start_line is not None or end_line is not None
        try:
            # 新行="\n"返回行尾为存储，如远端提供方(被译为隐藏
            # CRLF 从 str_replace 读取后将整个文件写回 LF
            # ),而结尾行仅以"\n","规则" count_file_lines
            # 和" read_file "的去向标记计数为。
            with open(resolved_path, encoding="utf-8", newline="\n") as f:
                if not should_slice:
                    content = f.read()

                start = max(start_line or 1, 1)
                if should_slice:
                    selected: list[str] = []
                    for line_number, line in enumerate(f, start=1):
                        if line_number < start:
                            continue
                        if end_line is not None and line_number > end_line:
                            break
                        selected.append(line.rstrip("\r\n"))
                    content = "\n".join(selected)
            # 仅由先前由 write_file (代理作者
            # 内容) 所撰写的文件中的倒向解路。 用户上
            # 载的文件，外部工具输出，以及其他非代理内容不
            # 应默地被重写——参见讨论 PR #1935.
            if resolved_path in self._agent_written_paths:
                content = self._reverse_resolve_paths_in_output(content)
            return content
        except OSError as e:
            # 重新提出更清晰错误消息的原始路径， 隐藏内部已解析路径
            raise type(e)(e.errno, e.strerror, path) from None

    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        max_download_size = download_limit(max_bytes, DEFAULT_DOWNLOAD_LIMIT)
        normalised = path.replace("\\", "/")
        stripped_path = normalised.lstrip("/")
        allowed_prefix = VIRTUAL_PATH_PREFIX.lstrip("/")
        if stripped_path != allowed_prefix and not stripped_path.startswith(f"{allowed_prefix}/"):
            logger.error("Refused download outside allowed directory: path=%s, allowed_prefix=%s", path, VIRTUAL_PATH_PREFIX)
            raise PermissionError(errno.EACCES, f"Access denied: path must be under '{VIRTUAL_PATH_PREFIX}'", path)

        resolved_path = self._resolve_path(path)
        try:
            file_size = os.path.getsize(resolved_path)
            if file_size > max_download_size:
                raise OSError(errno.EFBIG, f"File exceeds maximum download size of {max_download_size} bytes", path)
            with open(resolved_path, "rb") as f:
                data = f.read(max_download_size + 1)
            if len(data) > max_download_size:
                raise OSError(errno.EFBIG, f"File exceeds maximum download size of {max_download_size} bytes", path)
            return data
        except OSError as e:
            # 重新提出更清晰错误消息的原始路径， 隐藏内部已解析路径
            raise type(e)(e.errno, e.strerror, path) from None

    def write_file(self, path: str, content: str, append: bool = False) -> None:
        resolved = self._resolve_path_with_mapping(path)
        resolved_path = resolved.path
        if self._is_resolved_path_read_only(resolved):
            raise OSError(errno.EROFS, "Read-only file system", path)
        try:
            dir_path = os.path.dirname(resolved_path)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)
            # 将容器路径在内容中解析到本地路径， 但只针
            # 对可执行内容 : 脚本在被击出时需要主机可
            # 解的路径， 而文档的字节必须在写入后幸存。
            translate_paths = _content_path_translation_applies(path, content, append=append, resolved_path=resolved_path)
            resolved_content = self._resolve_paths_in_content(content) if translate_paths else content
            if append or sys.platform not in {"darwin", "linux"}:
                # 其他主机保留了现有的写作/ ACL 语义。
                with open(resolved_path, "a" if append else "w", encoding="utf-8", newline="") as f:
                    f.write(resolved_content)
            else:
                _publish_file_revision(resolved_path, resolved_content)
            # 追踪这条路径，这样 read_file 就会在读取时逆向解析。
            # 只有代理写文件才能被反解。用户
            # 上传和外部工具输出都未受影响。
            self._agent_written_paths.add(resolved_path)
        except OSError as e:
            # 重新提出更清晰错误消息的原始路径， 隐藏内部已解析路径
            raise type(e)(e.errno, e.strerror, path) from None

    def _virtual_search_mounts(self, path: str) -> list[tuple[str, Path]] | None:
        """Search only mounted children of an unmapped virtual parent.

        Default skills have four category mounts, not an aggregate host root.
        Never substitute an incidental host directory for that virtual view.
        Mapped roots (including policy-scoped skill views) keep their normal walk.
        """
        if self._find_path_mapping(path) is not None:
            return None
        prefix = path.rstrip("/") + "/"
        mounts = None
        for mapping in self.path_mappings:
            if not mapping.container_path.startswith(prefix):
                continue
            child = mapping.container_path[len(prefix) :]
            if not child or "/" in child:
                continue
            if mounts is None:
                mounts = []
            # 明确挂载保持可见。每个挂载中适用忽略规则。
            root = Path(self._resolved_local_paths[mapping])
            # 损坏的挂载是一个错误， 而不是允许走主机父程序。
            try:
                if not stat.S_ISDIR(root.stat().st_mode):
                    raise NotADirectoryError(mapping.container_path)
            except OSError:
                logger.warning("Could not search virtual mount %s", mapping.container_path, exc_info=True)
                raise
            mounts.append((child, root))
        if mounts is not None:
            # 和 list_dir 一样，一个已存在的主机文件不是虚拟目录。
            try:
                mode = Path(path).stat().st_mode
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISDIR(mode):
                    raise NotADirectoryError(path)
        return mounts

    def glob(self, path: str, pattern: str, *, include_dirs: bool = False, max_results: int = 200) -> tuple[list[str], bool]:
        try:
            mounts = self._virtual_search_mounts(path)
            if mounts is not None:
                results = []
                for child, root in mounts:
                    virtual_dir = f"{path.rstrip('/')}/{child}"
                    if include_dirs and path_matches(pattern, child):
                        results.append(virtual_dir)
                    if len(results) <= max_results:
                        # 一个外观前方的相配证明合并视图是否
                        # 超过上限，而不收集每个挂载的上限。
                        matches, _ = find_glob_matches(root, pattern, include_dirs=include_dirs, max_results=max_results - len(results) + 1, relative_prefix=child)
                        results.extend(f"{virtual_dir}/{Path(match).relative_to(root).as_posix()}" for match in matches)
                    if len(results) > max_results:
                        return results[:max_results], True
                return results, False
            resolved_path = Path(self._resolve_path(path))
            matches, truncated = find_glob_matches(resolved_path, pattern, include_dirs=include_dirs, max_results=max_results)
        except OSError as e:
            if e.filename is None:
                raise
            # 将自定义挂载主机路径从公共搜索错误中排除出。
            filename = self._reverse_resolve_path(os.fsdecode(e.filename))
            filename2 = self._reverse_resolve_path(os.fsdecode(e.filename2)) if e.filename2 is not None else None
            raise type(e)(e.errno, e.strerror, filename, getattr(e, "winerror", None), filename2) from None
        return [self._reverse_resolve_path(match) for match in matches], truncated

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
        try:
            mounts = self._virtual_search_mounts(path)
            if mounts is not None:
                results = []
                for child, root in mounts:
                    matches, _ = find_grep_matches(
                        root,
                        pattern,
                        glob_pattern=glob,
                        literal=literal,
                        case_sensitive=case_sensitive,
                        max_results=max_results - len(results) + 1,
                        relative_prefix=child,
                    )
                    results.extend(GrepMatch(path=f"{path.rstrip('/')}/{child}/{Path(match.path).relative_to(root).as_posix()}", line_number=match.line_number, line=match.line) for match in matches)
                    if len(results) > max_results:
                        return results[:max_results], True
                return results, False
            resolved_path = Path(self._resolve_path(path))
            matches, truncated = find_grep_matches(
                resolved_path,
                pattern,
                glob_pattern=glob,
                literal=literal,
                case_sensitive=case_sensitive,
                max_results=max_results,
            )
        except OSError as e:
            if e.filename is None:
                raise
            # 将自定义挂载主机路径从公共搜索错误中排除出。
            filename = self._reverse_resolve_path(os.fsdecode(e.filename))
            filename2 = self._reverse_resolve_path(os.fsdecode(e.filename2)) if e.filename2 is not None else None
            raise type(e)(e.errno, e.strerror, filename, getattr(e, "winerror", None), filename2) from None
        return [
            GrepMatch(
                path=self._reverse_resolve_path(match.path),
                line_number=match.line_number,
                line=match.line,
            )
            for match in matches
        ], truncated

    def update_file(self, path: str, content: bytes) -> None:
        resolved = self._resolve_path_with_mapping(path)
        resolved_path = resolved.path
        if self._is_resolved_path_read_only(resolved):
            raise OSError(errno.EROFS, "Read-only file system", path)
        try:
            dir_path = os.path.dirname(resolved_path)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)
            with open(resolved_path, "wb") as f:
                f.write(content)
        except OSError as e:
            # 重新提出更清晰错误消息的原始路径， 隐藏内部已解析路径
            raise type(e)(e.errno, e.strerror, path) from None
