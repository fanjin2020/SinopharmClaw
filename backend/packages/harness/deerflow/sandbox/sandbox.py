import re
from abc import ABC, abstractmethod

from deerflow.sandbox.search import GrepMatch

# POSIX env-var名法:字母或下划线，再用字母/数字/下分数。
# 用于验证 ``env`` 密钥，然后才达到沙箱执行。
# 目前没有执行将一个键切入壳串——本地沙箱将密令传递到
# ``subprocess.run(env=...)`` (无壳), AIO
# 沙箱通过结构化的 ``bash.exec`` 字段
# ``env`` 转发,e2b将其转发到 SDK 's ``envs``.
# 支票是合同的防御性深层:未来的壳喷执行决不能再被重新衍生。
# 自己的规则。
_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_extra_env(extra_env: dict[str, str] | None) -> None:
    """Reject ``env`` keys that are not valid POSIX env-var names.

    The :meth:`Sandbox.execute_command` contract accepts arbitrary ``str``
    keys. Today no implementation splices a key into a shell string — the
    local sandbox passes the dict to ``subprocess.run(env=...)`` (no shell),
    the AIO sandbox forwards it via the ``bash.exec`` structured ``env``
    field (no command-string splice), and e2b forwards it as the SDK's
    ``envs``. Enforcing the POSIX env-name rule in the abstract layer is
    defense-in-depth for the contract: a future implementation that does
    route a key through a shell must not have to re-derive its own
    validation rule, and a caller passing a key derived from config /
    payload / user input fails fast with ``ValueError`` instead of silently
    producing an exploit should a future implementation regress to splicing.

    Raises:
        ValueError: When ``extra_env`` is not None and any key does not
            match ``^[A-Za-z_][A-Za-z0-9_]*$``. ``None`` and empty dicts
            pass through unchanged.
    """
    if not extra_env:
        return
    for key in extra_env:
        if not isinstance(key, str) or not _ENV_NAME_PATTERN.fullmatch(key):
            raise ValueError(f"extra_env key {key!r} is not a valid POSIX environment variable name (must match ^[A-Za-z_][A-Za-z0-9_]*$). This protects shell-using sandbox implementations from command injection via the key.")


class Sandbox(ABC):
    """Abstract base class for sandbox environments"""

    _id: str

    #: 是否 ``execute_command`` 重复使用一个持续 shell
    #会话: 呼叫( shell state- democracy, cwd, 函数)
    #从一个呼叫( existers) 中存活下来: 进入下一个呼叫。 当
    #True 时， 记录的命令环境不能: 仅从命令文本中证明是干净的， 因此， 证据消
    #费者(: 接受清单的 ``tests_passed`` 匹配者) 必须处理记录
    #: 击打证据为无信被贬为 UNVERIFIED.
    #:
    #: 三态， 失败已关闭 : ``None`` (缺省)
    #系指: NOT 宣布其会话语义——自定义 : 提供方以
    #类路径加载， 并可能重复使用持久性: 会话， 所以沉默
    #不能读作新鲜的贝壳。 消费者必须: 只信任一个明确
    #``False`` 并降解为 UNVERIFIED 打开
    #: ``None`` 准确如上 ``True`` 每一项运出的
    #执行:明确宣布 AIO: ``True``; 逐名执行提供方:
    #: ``False``).
    persistent_shell_sessions: bool | None = None

    #: 是否沙箱 ``lark-cli`` 通过持有证书的经纪人:侧车服务(
    #Pattern B, issue #4338): ``True`` 一旦提供方有:
    #证明的经纪人模式， 这一点沙箱， ``False`` 的平话: config/data
    #overlay. Trimate, failation: ``None``
    #表示: 模式未经验证， ``lark-cli`` 执行必须拒绝运行直到
    #: 模式已被验证。 默认是 ``False`` 而不是
    #``None`` : 因为大多数提供方没有经纪人侧车服
    #务，没有证书挂载， 并且没有提供文件证明模式 —— 非
    #经纪人的上覆是: 仅为它们存在的模式。 AIO 沙箱覆盖
    #: 默认 ``None``: 其模式由 Pod 验证
    #:提供者，和未经检验的波德必须失
    #败时拒绝访问而不是:静地起凭据。
    lark_cli_broker: bool | None = False

    def __init__(self, id: str):
        self._id = id

    @property
    def id(self) -> str:
        return self._id

    @abstractmethod
    def execute_command(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Execute bash command in sandbox.

        Args:
            command: The command to execute.
            env: Optional per-call environment variables to inject into the
                command's process. Used to pass request-scoped secrets (e.g. a
                short-lived end-user token for skill scripts, issue #3861, or a
                GitHub App installation token for ``git push`` / ``gh``) without
                placing them in the prompt, tool arguments, or the command
                string. When ``None`` the sandbox uses its default environment.
                Keys must be valid POSIX environment-variable names
                (``^[A-Za-z_][A-Za-z0-9_]*$``); implementations validate
                via :func:`_validate_extra_env` before use. Values are
                arbitrary strings — shell-using implementations
                ``shlex.quote`` them on splice.
            timeout: Optional per-call wall-clock timeout in seconds. Local
                sandboxes use this to bound host bash commands so long-lived
                foreground processes cannot hang a turn indefinitely. Remote/AIO
                implementations may ignore it when their backend does not expose
                an equivalent command-timeout control separate from its own API
                timeouts.

        Returns:
            The standard or error output of the command.

        Raises:
            ValueError: when an ``env`` key is not a valid env-var name.
        """
        pass

    def execute_command_in_scope(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        scope_id: str | None = None,
    ) -> str:
        """Execute a command in an optional agent execution scope.

        Providers without server-side shell sessions inherit the ordinary
        command behavior. Session-aware providers may isolate concurrent agent
        executions while preserving serialization inside one scope.
        """
        del scope_id
        return self.execute_command(command, env=env, timeout=timeout)

    def release_command_scope(self, scope_id: str) -> None:
        """Release provider-specific command state for one execution scope."""
        del scope_id

    @abstractmethod
    def read_file(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """Read the content of a file.

        Args:
            path: The absolute path of the file to read.
            start_line: Optional starting line number (1-indexed, inclusive).
            end_line: Optional ending line number (1-indexed, inclusive).

        Returns:
            The content of the file.
        """
        pass

    @abstractmethod
    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        """Download the binary content of a file.

        Args:
            path: The absolute path of the file to download.
            max_bytes: Optional non-negative byte ceiling, capped by the
                provider's own limit. Enforce it during reading, not after an
                unbounded SDK read. Streaming providers stop on the first
                overflowing chunk and close the stream on every exit; file and
                exec readers may probe one extra byte. Never return a truncated
                prefix as success. None preserves the provider's default cap.
                Custom providers must support this keyword to serve image
                reads; callers must not retry without it on TypeError.

        Returns:
            Raw file bytes.

        Raises:
            ValueError: If max_bytes is not a non-negative integer or None.
            PermissionError: If path traversal is detected or the path is outside
                the allowed virtual prefix.
            OSError: If the file cannot be read or does not exist, or with
                errno.EFBIG if it exceeds the effective byte limit. Both local
                and remote implementations must raise ``OSError`` so callers
                have a single exception type to handle.
        """
        pass

    @abstractmethod
    def list_dir(self, path: str, max_depth=2) -> list[str]:
        """List the contents of a directory.

        Args:
            path: The absolute path of the directory to list.
            max_depth: The maximum depth to traverse. Default is 2.

        Returns:
            The contents of the directory. An existing empty directory may
            return an empty list. A missing path must not.

        Raises:
            FileNotFoundError: If ``path`` does not exist or is not a directory.
            OSError: If the listing cannot be performed (command/client failure).
                Both local and remote implementations must raise rather than
                return ``[]`` for failure or a missing path: ``ls_tool``
                renders an empty list as ``(empty)``.
        """
        pass

    @abstractmethod
    def write_file(self, path: str, content: str, append: bool = False) -> None:
        """Write content to a file.

        Args:
            path: The absolute path of the file to write to.
            content: The text content to write to the file.
            append: Whether to append the content to the file. If False, the file will be created or overwritten.
        """
        pass

    @abstractmethod
    def glob(self, path: str, pattern: str, *, include_dirs: bool = False, max_results: int = 200) -> tuple[list[str], bool]:
        """Find paths that match a glob pattern under a root directory.

        Returns the matches and ``truncated``, which is true whenever the
        matches may be incomplete: the search stopped at an output cap before
        filtering, or an eligible match beyond ``max_results`` was dropped.

        Providers differ in how precisely they can decide the second case. One
        that holds the whole listing can tell an exactly-full result from a
        cut-off one and reports the former as complete; one reading a capped
        stream cannot, and reports it as truncated. Treat the flag as "may be
        incomplete", never as a count.
        """
        pass

    @abstractmethod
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
        """Search for matches inside a text file or files under a directory.

        Returns the matches and ``truncated``, with the same meaning as in
        :meth:`glob`.
        """
        pass

    @abstractmethod
    def update_file(self, path: str, content: bytes) -> None:
        """Update a file with binary content.

        Args:
            path: The absolute path of the file to update.
            content: The binary content to write to the file.
        """
        pass
