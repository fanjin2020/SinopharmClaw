from __future__ import annotations

import errno
import logging
import re
import shlex
import threading
from typing import TYPE_CHECKING

try:
    from e2b import CommandExitException, FileNotFoundException, TimeoutException
    from e2b_code_interpreter import Sandbox as E2BClientSandbox
except ImportError:  # pragma: no cover - optional extra `e2b`

    class CommandExitException(Exception):  # type: ignore[no-redef]
        exit_code: int = 1
        stdout: str = ""
        stderr: str = ""

    class FileNotFoundException(Exception):  # type: ignore[no-redef]
        pass

    class TimeoutException(Exception):  # type: ignore[no-redef]
        pass

    E2BClientSandbox = object  # type: ignore[misc,assignment]

from sinopharm.config.paths import VIRTUAL_PATH_PREFIX
from sinopharm.sandbox.download import DEFAULT_DOWNLOAD_LIMIT as _MAX_DOWNLOAD_SIZE
from sinopharm.sandbox.download import download_limit, read_download_stream
from sinopharm.sandbox.read_file_contract import split_file_lines
from sinopharm.sandbox.remote_list_dir import parse_remote_list_dir_output, remote_list_dir_command
from sinopharm.sandbox.remote_search import parse_remote_search_output, remote_search_command
from sinopharm.sandbox.sandbox import Sandbox, _validate_extra_env
from sinopharm.sandbox.search import GrepMatch, path_matches, should_ignore_path_under_root, truncate_line

if TYPE_CHECKING:
    from sinopharm.community.e2b_sandbox.e2b_sandbox_provider import MountUploadResult

logger = logging.getLogger(__name__)


# 何地 Sinopharm 's ``/mnt/user-data``
# 虚拟前缀被实现在e2b 沙箱。 e2b代码解释
# 模板默认为 ``/home/user`` 作为工作目录。
DEFAULT_E2B_HOME_DIR = "/home/user"

_E2B_NOT_FOUND_SIGNATURES = (
    "sandbox was not found",
    "sandbox not found",
    "paused sandbox",
)


def _is_sandbox_gone_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(sig in msg for sig in _E2B_NOT_FOUND_SIGNATURES)


class E2BSandbox(Sandbox):
    """Sinopharm Sandbox adapter that delegates to an e2b cloud sandbox.

    Args:
        id: Sinopharm-side sandbox id (used as cache key in the provider).
        client: A live ``e2b_code_interpreter.Sandbox`` (sync) instance.
            The caller owns the connection and is responsible for ``kill()``;
            this wrapper only calls ``close()`` on its host-side HTTP client
            during release.
        home_dir: Directory inside the sandbox that backs the
            ``VIRTUAL_PATH_PREFIX`` (``/mnt/user-data``) prefix.  Defaults to
            :data:`DEFAULT_E2B_HOME_DIR`.
    """

    #:每通呼叫都是新鲜 ``sandbox.commands.run``
    # 的处决——没有外壳:状态活到下一个命令。
    persistent_shell_sessions = False

    def __init__(
        self,
        id: str,
        client: E2BClientSandbox,
        *,
        home_dir: str = DEFAULT_E2B_HOME_DIR,
    ) -> None:
        super().__init__(id)
        self._client = client
        self._home_dir = home_dir.rstrip("/") or "/"
        self._lock = threading.Lock()
        self._closed = False
        self._dead = False
        self.mount_upload_result: MountUploadResult | None = None

    # 属性/生命周期 {}

    @property
    def client(self) -> E2BClientSandbox:
        return self._client

    @property
    def home_dir(self) -> str:
        return self._home_dir

    @property
    def sandbox_id(self) -> str:
        """e2b-side sandbox id (different from Sinopharm's ``self.id`` cache key)."""
        return getattr(self._client, "sandbox_id", None) or self.id

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            client = self._client
            self._client = None

        if client is None:
            return

        for closer in (
            getattr(client, "close", None),
            getattr(getattr(client, "_transport", None), "close", None),
        ):
            if callable(closer):
                try:
                    closer()
                except Exception as e:
                    logger.warning("Error closing E2BSandbox %s: %s", self.id, e)
                return

    def _resolve_path(self, path: str) -> str:
        """Map Sinopharm virtual paths into the e2b sandbox filesystem.

        ``VIRTUAL_PATH_PREFIX`` (``/mnt/user-data``) is rewritten under
        :attr:`home_dir`, mirroring how ``LocalContainerBackend`` bind-mounts
        the host workspace into the AIO container at ``/mnt/user-data``.
        Other absolute paths are returned verbatim so the sandbox can reach
        system directories (``/tmp``, ``/etc``, …) when needed.
        """
        if not path:
            raise ValueError("path must be a non-empty string")
        normalised = path.replace("\\", "/")
        for segment in normalised.split("/"):
            if segment == "..":
                raise PermissionError(f"Access denied: path traversal detected in '{path}'")
        if normalised == VIRTUAL_PATH_PREFIX or normalised.startswith(f"{VIRTUAL_PATH_PREFIX}/"):
            tail = normalised[len(VIRTUAL_PATH_PREFIX) :].lstrip("/")
            return f"{self._home_dir}/{tail}".rstrip("/") if tail else self._home_dir
        return normalised

    def execute_command(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Execute a shell command via ``sandbox.commands.run``.

        Returns the combined stdout/stderr.
        The lock serialises concurrent calls on the same instance
        because the e2b SDK shares a single HTTP/2 connection per sandbox.

        Args:
            command: The command to execute.
            env: Optional per-call environment variables (request-scoped secrets,
                issue #3861). Validated against the POSIX env-var name rule
                (shared with the local and AIO sandboxes) and passed through to
                e2b as ``envs``, which are scoped to this command only and never
                placed in the command string.
            timeout: Optional per-call command timeout in seconds. ``None`` keeps
                the e2b SDK default (60s).
        """
        _validate_extra_env(env)
        with self._lock:
            client = self._client
            if client is None:
                return "Error: sandbox client has been closed"
            if self._dead:
                return "Error: e2b sandbox has been reaped by the control plane (idle timeout or explicit pause). The provider will rebuild a fresh sandbox on the next tool call."
            try:
                kwargs: dict[str, object] = {}
                if env is not None:
                    kwargs["envs"] = env
                if timeout is not None:
                    kwargs["timeout"] = timeout
                try:
                    result = client.commands.run(command, **kwargs)
                except CommandExitException as exc:
                    # SDK 在非零退出上而不是返回结果上上升。例外
                    # 本身是 ``CommandResult``,所
                    # 以格式化为 stdout 保留一个和退出标记。
                    result = exc
                stdout = getattr(result, "stdout", "") or ""
                stderr = getattr(result, "stderr", "") or ""
                exit_code = getattr(result, "exit_code", 0)
                if stdout and stderr:
                    output = f"{stdout}\n{stderr}"
                else:
                    output = stdout or stderr
                if exit_code not in (0, None):
                    # 镜像 LocalSandbox:
                    # 即使命令输出时，输出文本中也必须存
                    # 在一个非零退出，因此证据消费者(
                    # 接受清单)可以恢复实际的外壳状态。
                    output = f"{output}\nExit Code: {exit_code}" if output else f"Command exited with code {exit_code}"
                return output if output else "(no output)"
            except TimeoutException:
                # 命令截止日期是 shell 结果，而不是 a提供方接字:
                # 结束于同一退出代码:124标记 local/ AIO
                # /Tenki 出时出出出，以证明消费者恢复真实状态。
                return "Error: command timed out\nExit Code: 124"
            except Exception as e:
                if _is_sandbox_gone_error(e):
                    self._dead = True
                logger.error("Failed to execute command in e2b sandbox: %s", e)
                return f"Error: {e}"

    @property
    def is_dead(self) -> bool:
        """Whether the underlying e2b VM is known to be reaped.

        Updated lazily by ``execute_command`` and the provider's ``ping`` /
        bootstrap calls — there is no proactive heartbeat. Reading the value
        does *not* round-trip to the API.
        """
        with self._lock:
            return self._dead

    def ping(self) -> bool:
        """Cheap health check: returns False if the e2b VM has been reaped.

        Run as ``commands.run("true")`` so successful execution implies the
        full HTTP path (auth + control plane + envd) is alive.  Sets
        ``_dead = True`` on the same "sandbox not found" signature
        :func:`_is_sandbox_gone_error` recognises so subsequent calls
        short-circuit.
        """
        with self._lock:
            if self._dead or self._client is None:
                return False
            client = self._client
        try:
            client.commands.run("true")
            return True
        except Exception as e:
            if _is_sandbox_gone_error(e):
                with self._lock:
                    self._dead = True
                return False
            logger.warning("e2b sandbox ping raised non-fatal error: %s", e)
            return True

    def read_file(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        resolved = self._resolve_path(path)
        try:
            content = self._client.files.read(resolved)
            if start_line is None and end_line is None:
                return content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content or ""
            text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content or ""
            lines = split_file_lines(text)
            # 类似 LocalSandbox. read_file:
            # 负起动会被包绕到 Python 的负指数切片上。
            start = max(start_line or 1, 1)
            end = max(end_line, 0) if end_line is not None else len(lines)
            content = "\n".join(lines[start - 1 : end])
            return content
        except Exception as e:
            logger.error("Failed to read file %s in e2b sandbox: %s", resolved, e)
            return f"Error: {e}"

    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        limit = download_limit(max_bytes, _MAX_DOWNLOAD_SIZE)
        normalised = path.replace("\\", "/")
        for segment in normalised.split("/"):
            if segment == "..":
                logger.error("Refused download due to path traversal: %s", path)
                raise PermissionError(f"Access denied: path traversal detected in '{path}'")

        stripped_path = normalised.lstrip("/")
        allowed_prefix = VIRTUAL_PATH_PREFIX.lstrip("/")
        if stripped_path != allowed_prefix and not stripped_path.startswith(f"{allowed_prefix}/"):
            logger.error(
                "Refused download outside allowed directory: path=%s, allowed_prefix=%s",
                path,
                VIRTUAL_PATH_PREFIX,
            )
            raise PermissionError(f"Access denied: path must be under '{VIRTUAL_PATH_PREFIX}': '{path}'")

        resolved = self._resolve_path(path)
        # 更喜欢流出 API,所以100( MB 的封顶被执行 * 之前，
        # 整个请求数据被缓冲网关过程。 ``format="bytes"``
        # 由e2b SDK 作为 ``bytearray(r.content)``
        # —— i.e 执行。 整个档案在返回前被化为
        # 记忆——它让一个多 GB 产物 OOM,在托管部署上共享网关。
        # ``format="stream"`` 返回拥有其 HTTP 响应的
        # a ``FileStreamReader`` (一个
        # ``Iterator[bytes]`` ),并释放了已耗尽/已关闭/出错的集合连接。
        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            try:
                data = client.files.read(resolved, format="stream")
            except TypeError as error:
                if max_bytes is not None:
                    raise OSError("Bounded downloads require E2B streaming support") from error
                try:
                    data = client.files.read(resolved, format="bytes")
                except Exception as e:
                    logger.error("Failed to download file %s from e2b sandbox: %s", resolved, e)
                    raise OSError(f"Failed to download file '{path}' from sandbox: {e}") from e
            except Exception as e:
                logger.error("Failed to download file %s from e2b sandbox: %s", resolved, e)
                raise OSError(f"Failed to download file '{path}' from sandbox: {e}") from e

        if max_bytes is not None and isinstance(data, (bytes, bytearray, str)):
            raise OSError("Bounded downloads require an E2B byte stream")

        if data is None:
            return b""

        # 缓冲后退(字节/字节/字符串):在前方应用盖子，
        # 这样即使在这条道上我们仍然拒绝过大的有效载荷。
        if isinstance(data, (bytes, bytearray)):
            if len(data) > limit:
                raise OSError(
                    errno.EFBIG,
                    f"File exceeds maximum download size of {limit} bytes",
                    path,
                )
            return bytes(data)
        if isinstance(data, str):
            encoded = data.encode("utf-8")
            if len(encoded) > limit:
                raise OSError(
                    errno.EFBIG,
                    f"File exceeds maximum download size of {limit} bytes",
                    path,
                )
            return encoded

        try:
            return read_download_stream(data, limit, path)
        except OSError:
            raise
        except Exception as e:
            logger.error("Failed to stream file %s from e2b sandbox: %s", resolved, e)
            raise OSError(f"Failed to download file '{path}' from sandbox: {e}") from e

    def list_dir(self, path: str, max_depth: int = 2) -> list[str]:
        resolved = self._resolve_path(path)
        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            try:
                result = client.commands.run(remote_list_dir_command(resolved, max_depth))
            except CommandExitException as exc:
                # 上市脚本在可达到的结果上退出了非零(缺失根:1;
                # 头切出一个大上市: SIGPIPE 141.
                # ) SDK 为这些上市者提高了，但例外带入了
                # stdout,其状态标记解析器信任退出代码。
                result = exc
            except Exception as e:
                logger.error("Failed to list_dir %s in e2b sandbox: %s", resolved, e)
                raise OSError(f"Failed to list_dir {resolved} in e2b sandbox: {e}") from e
            return parse_remote_list_dir_output(
                getattr(result, "stdout", "") or "",
                resolved,
                pipeline_exit_code=getattr(result, "exit_code", None),
            )

    def write_file(self, path: str, content: str, append: bool = False) -> None:
        resolved = self._resolve_path(path)
        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            if append:
                # E2B 没有附加书写。 Read-modify-write
                # 只能将未找到的明文视为空。
                # 任何其他读取失败都会以仅尾部来覆盖原始文件。
                try:
                    existing = client.files.read(resolved) or ""
                except (FileNotFoundException, FileNotFoundError):
                    existing = ""
                except Exception:
                    logger.error(
                        "Append pre-read failed for %s; refusing to overwrite",
                        resolved,
                    )
                    raise
                if isinstance(existing, bytes):
                    existing = existing.decode("utf-8", errors="replace")
                content = existing + content
            try:
                client.files.write(resolved, content)
            except Exception as e:
                logger.error("Failed to write file %s in e2b sandbox: %s", resolved, e)
                raise

    def update_file(self, path: str, content: bytes) -> None:
        resolved = self._resolve_path(path)
        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            try:
                # e2b's ``files.write`` 接受或 ``str``
                # 或 ``bytes`` ——通过字节保存了二进制内容的无所不失。
                client.files.write(resolved, content)
            except Exception as e:
                logger.error("Failed to update file %s in e2b sandbox: %s", resolved, e)
                raise

    def glob(
        self,
        path: str,
        pattern: str,
        *,
        include_dirs: bool = False,
        max_results: int = 200,
    ) -> tuple[list[str], bool]:
        resolved = self._resolve_path(path)
        types = "f,d" if include_dirs else "f"
        hard_limit = max(max_results * 4, max_results + 50)
        # -H 遵循一个连通的搜索根 e.g. /mnt/acp-workspace ),和 list_dir 一样。
        search = f"find -H {shlex.quote(resolved)} \\( " + " -o ".join(f"-type {t}" for t in types.split(",")) + " \\) -print 2>/dev/null"
        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            try:
                result = client.commands.run(remote_search_command(search, resolved, limit=hard_limit))
            except Exception as e:
                logger.error("Failed to glob in e2b sandbox: %s", e)
                raise OSError(f"Failed to glob {resolved} in e2b sandbox: {e}") from e
        # 缺少根或找不到的查找不能读取为"没有匹配的文件"#5376.
        output = parse_remote_search_output(getattr(result, "stdout", "") or "", resolved, tool="find", limit=hard_limit)

        matches: list[str] = []
        root = resolved.rstrip("/") or "/"
        root_prefix = root if root == "/" else f"{root}/"
        # 记录为 LF - 已限定。其他分行()边界可以是路径字符。
        for entry in output.text.split("\n"):
            # do NOT 条: 后行白空间可以是文件名的一部分。
            if not entry:
                continue
            if entry != root and not entry.startswith(root_prefix):
                continue
            if should_ignore_path_under_root(entry, root):
                continue
            rel_path = entry[len(root) :].lstrip("/")
            if not rel_path:
                continue
            if path_matches(pattern, rel_path):
                matches.append(entry)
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
        # Sanity-检查一个正则克 Python 的图案作为边界上的一个正则克(
        # grep用法 POSIX ERE,但这个数据捕获出总错误);一个字形不需要验证。
        # grep接收到 RAW 模式:-F与它字面匹配,-E作为正格克。
        # 首先逃脱会双向逃生——固定字符串起的grep会再搜索所添加的后鞭作为文本 ``alpha\.beta``, 永远不匹配准确行#5626.
        if not literal:
            re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)

        resolved = self._resolve_path(path)
        # 构建一个可移植 ``grep`` 引用:
        # -r递归式,-n行号,-H总是打印文件名,-我跳过二进
        # 制文件,-E扩展正则ex(或-F用于字元/固定字符串).
        # --null即使路径含有冒号，文件名也会与行号相分离。
        flags = ["-r", "-n", "-H", "-I", "--null"]
        if not case_sensitive:
            flags.append("-i")
        if literal:
            flags.append("-F")
        else:
            flags.append("-E")
        if glob is not None:
            # ``grep --include`` 仅按基名匹配，
            # 任何深度 - 它不能表达目录范围前缀类似 ``src/``
            # ``src/*.js``. 仅通过基名部分作
            # 为粗糙的预过滤器 true 匹配集的超级集: 每个文件
            # ``path_matches`` 也可以接受此基名
            # ),并强制执行下方的真目录范围通过 ``path_matches``,
            # 同名帮助者 ``glob()`` 使用。
            include_pattern = glob.split("/")[-1] or glob
            flags.append(shlex.quote(f"--include={include_pattern}"))

        per_file_cap = max(max_results + 1, 50)
        total_cap = max(max_results * 4, max_results + 50)
        flags.append(f"-m{per_file_cap}")

        search = "grep " + " ".join(flags) + f" -- {shlex.quote(pattern)} {shlex.quote(resolved)} 2>/dev/null"

        with self._lock:
            client = self._client
            if client is None:
                raise RuntimeError("sandbox client has been closed")
            try:
                result = client.commands.run(remote_search_command(search, resolved, limit=total_cap))
            except Exception as e:
                logger.error("Failed to grep in e2b sandbox: %s", e)
                raise OSError(f"Failed to grep {resolved} in e2b sandbox: {e}") from e
        # 缺少根，缺失的grep或无法读取的树不得读取为"没有匹配"#5376.
        output = parse_remote_search_output(getattr(result, "stdout", "") or "", resolved, tool="grep", limit=total_cap)

        root = resolved.rstrip("/") or "/"
        root_prefix = root if root == "/" else f"{root}/"

        matches: list[GrepMatch] = []
        truncated = output.truncated
        # 将非 LF 分隔器保存在文件名内，匹配的文本完整无缺。
        for raw in output.text.split("\n"):
            try:
                file_path, match_text = raw.split("\0", 1)
                line_no_str, line_text = match_text.split(":", 1)
            except ValueError:
                continue
            try:
                line_number = int(line_no_str)
            except ValueError:
                continue
            if should_ignore_path_under_root(file_path, root):
                continue
            if glob is not None:
                # 被限制在调用方真实的目录范围——上方的 ``--include`` 旗只被基名预过滤。
                if file_path != root and not file_path.startswith(root_prefix):
                    continue
                rel_path = file_path.rsplit("/", 1)[-1] if file_path == root else file_path[len(root) :].lstrip("/")
                if not path_matches(glob, rel_path):
                    continue
            matches.append(
                GrepMatch(
                    path=file_path,
                    line_number=line_number,
                    line=truncate_line(line_text),
                )
            )
            # 与上面的glob()相同的一相对-后相接-后相接规则。
            if len(matches) > max_results:
                return matches[:max_results], True
        return matches, truncated
