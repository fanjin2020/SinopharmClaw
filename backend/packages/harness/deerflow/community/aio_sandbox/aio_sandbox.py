import base64
import logging
import math
import threading
import uuid
from dataclasses import dataclass, field

import httpx
from agent_sandbox import Sandbox as AioSandboxClient
from agent_sandbox.core.api_error import ApiError
from pydantic import ValidationError

from deerflow.config.paths import VIRTUAL_PATH_PREFIX
from deerflow.sandbox.download import DEFAULT_DOWNLOAD_LIMIT as _MAX_DOWNLOAD_SIZE
from deerflow.sandbox.download import download_limit, read_download_stream
from deerflow.sandbox.remote_list_dir import parse_remote_list_dir_output, remote_list_dir_command
from deerflow.sandbox.sandbox import Sandbox, _validate_extra_env
from deerflow.sandbox.search import GrepMatch, path_matches, should_ignore_path_under_root, truncate_line

from .backend import sandbox_http_trust_env

logger = logging.getLogger(__name__)

_ERROR_OBSERVATION_SIGNATURE = "'ErrorObservation' object has no attribute 'exit_code'"

# 包含命令需要 bash.exec API (POST /v1/bash/exec)
# ,自1.9.x起，全相机图像只被装入一放箱的船。 ),而自1.9.x起，
# 旧相机图像(包括任何相机图像) ``latest`` 标记被冻结在 1.
# 0.0.x 线上) 回答 404 整个 /v1/bash/原型404对模型
# 毫无用处(只是重复),所以沙箱以此操作员的快取信件失败( N)#3921).
_BASH_EXEC_UNSUPPORTED_ERROR = (
    "Error: this sandbox image does not support per-command environment injection "
    "(POST /v1/bash/exec returned 404), which is required to run skills that declare "
    "required-secrets. This is a deployment issue that retrying cannot fix: upgrade the "
    "sandbox image to all-in-one-sandbox >= 1.9.3 (set `sandbox.image` in config.yaml, "
    "e.g. pin the tag `1.11.0`) and recreate the sandbox container, then try again."
)


@dataclass
class _ScopedShellSession:
    """One server-side shell session serialized within an agent execution."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    session_id: str | None = None


@dataclass
class _SessionCreationState:
    """Process-local ownership state for one server-side session plane."""

    pending: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)


class AioSandbox(Sandbox):
    """Sandbox implementation using the agent-infra/sandbox Docker container.

    This sandbox connects to a running AIO sandbox container via HTTP API.
    Lead/direct calls retain the legacy serialized shell. Delegated executions
    receive separate server-side sessions, with commands serialized only inside
    the same execution scope, so parallel subagents cannot corrupt one another's
    shell state (see #1433 and #5128).
    """

    #: 遗留的Exec路径重复使用一个恒定的 shell会话， 跨越呼
    #叫， : 所以 shell状态(导出， cwd,函数)从一个命令带
    #入: 下一个命令—— 记录的bash 证据不能证明一个干净的环境。
    persistent_shell_sessions = True

    def __init__(
        self,
        id: str,
        base_url: str,
        home_dir: str | None = None,
        request_headers: dict[str, str] | None = None,
        default_command_timeout: float | None = None,
        lark_cli_broker: bool | None = None,
    ):
        """Initialize the AIO sandbox.

        Args:
            id: Unique identifier for this sandbox instance.
            base_url: URL of the sandbox API (e.g., http://localhost:8080).
            home_dir: Home directory inside the sandbox. If None, will be fetched from the sandbox.
            request_headers: Trusted control-plane headers required by a local
                relay. These are never injected into sandbox commands.
            default_command_timeout: Provider-configured command deadline used
                when a command does not provide an explicit timeout.
            lark_cli_broker: Pod-attested Lark broker mode. ``True``/``False``
                are attested states; the ``None`` default keeps an unattested
                sandbox fail-closed, so a construction site that forgets to
                thread the attested value cannot silently authorize the
                plaintext credential-mount overlay.
        """
        super().__init__(id)
        self.lark_cli_broker = lark_cli_broker
        if default_command_timeout is None:
            self._default_command_timeout = self._DEFAULT_HARD_TIMEOUT
        else:
            try:
                resolved_default_timeout = float(default_command_timeout)
            except (TypeError, ValueError) as exc:
                raise ValueError("default_command_timeout must be positive") from exc
            if not math.isfinite(resolved_default_timeout) or resolved_default_timeout <= 0:
                raise ValueError("default_command_timeout must be positive")
            self._default_command_timeout = resolved_default_timeout
        self._base_url = base_url
        client_kwargs = {
            "base_url": base_url,
            "timeout": 600,
        }
        if request_headers:
            client_kwargs["headers"] = dict(request_headers)
        if sandbox_http_trust_env(base_url):
            self._client = AioSandboxClient(**client_kwargs)
        else:
            direct_client = httpx.Client(timeout=600, follow_redirects=True, trust_env=False)
            self._client = AioSandboxClient(**client_kwargs, httpx_client=direct_client)
        self._home_dir = home_dir
        self._lock = threading.Lock()
        self._scope_registry_lock = threading.Lock()
        self._scoped_shell_sessions: dict[str, _ScopedShellSession] = {}
        self._recovery_session_id: str | None = None
        self._default_shell_corrupted = False
        self._closed = False
        # 设定为 bash.exec 后 True 答404(图像前作 /v1/bash/ *)
        # ),因此后期的内含通电话会以快快而快而快而快地失败而不再重接 HTTP #3921.
        self._bash_exec_unsupported = False
        self._session_creation_state_lock = threading.Lock()
        self._shell_session_creation_state = _SessionCreationState()
        self._bash_session_creation_state = _SessionCreationState()

    @property
    def base_url(self) -> str:
        return self._base_url

    def close(self) -> None:
        """Best-effort close of the host-side HTTP client owned by this sandbox.

        The agent_sandbox SDK is Fern-generated and exposes no ``close()`` /
        ``__exit__``, so we reach the socket-owning ``httpx.Client`` explicitly
        through its attribute chain::

            Sandbox._client_wrapper        -> SyncClientWrapper
                .httpx_client              -> Fern HttpClient (a wrapper, NOT httpx.Client)
                    .httpx_client          -> httpx.Client     <- the real socket owner

        Closing it releases pooled sockets so long-running provider lifecycles
        do not accumulate unreclaimed host-side resources (#2872).

        Resolution is most-specific-first with graceful degradation: if a future
        SDK adds a top-level ``Sandbox.close()`` it is picked up automatically
        without changing this code. Idempotent, thread-safe, and non-fatal:
        failures during teardown are logged and swallowed so provider/backend
        cleanup is never blocked.
        """
        # 关闭范围命令的录用，然后排出它们的会话。
        # 已经注册的有范围呼叫仍然停留在这个快
        # 照中，并通过下面的全镜锁定连接。后来
        # 的呼叫失败而未创建一个孤机登记条目。
        with self._scope_registry_lock:
            if self._closed:
                return
            self._closed = True
            scoped_sessions = list(self._scoped_shell_sessions.items())
            self._scoped_shell_sessions.clear()
        for scope_id, scoped in scoped_sessions:
            with scoped.lock:
                if scoped.session_id is not None and self._client is not None:
                    self._cleanup_session_best_effort(
                        self._client,
                        scoped.session_id,
                        context=f"execution scope {scope_id}",
                        request_options=self._bounded_cleanup_request_options(),
                    )
                    scoped.session_id = None

        with self._lock:
            if self._recovery_session_id is not None and self._client is not None:
                self._cleanup_session_best_effort(
                    self._client,
                    self._recovery_session_id,
                    context="default recovery session",
                    request_options=self._bounded_cleanup_request_options(),
                )
                self._recovery_session_id = None
            client = self._client
            if client is not None:
                shell_tombstones, bash_tombstones = self._ambiguous_session_creation_snapshot()
                for session_id in shell_tombstones:
                    self._cleanup_session_best_effort(
                        client,
                        session_id,
                        context="ambiguous shell session creation during close",
                        request_options=self._bounded_cleanup_request_options(),
                    )
                for session_id in bash_tombstones:
                    self._cleanup_bash_session_best_effort(
                        client,
                        session_id,
                    )
            # 将引用放入锁下， 用于关闭后的安全性:
            # 此实例上的任何后期命令都会大声
            # 失败， 而不是重用一个半闭合客户端。
            self._client = None

        if client is None:
            return

        # 从真 httpx.Client 上行到顶级
        # 客户端，取出第一个实际暴露出接近()的物体。
        wrapper = getattr(client, "_client_wrapper", None)
        fern_http = getattr(wrapper, "httpx_client", None)
        real_httpx = getattr(fern_http, "httpx_client", None)
        target = next(
            (c for c in (real_httpx, fern_http, client) if c is not None and hasattr(c, "close")),
            None,
        )
        if target is None:
            logger.debug("AioSandbox %s: no closable client found, nothing to release", self.id)
            return

        try:
            target.close()
        except Exception as e:
            logger.warning(f"Error closing AioSandbox client for {self.id}: {e}")

    @staticmethod
    def _cleanup_session_best_effort(
        client,
        session_id: str,
        *,
        context: str,
        request_options: dict[str, int] | None = None,
    ) -> None:
        try:
            client.shell.cleanup_session(
                session_id,
                **({"request_options": request_options} if request_options is not None else {}),
            )
        except Exception as cleanup_error:
            logger.warning(
                "Failed to release shell session %s (%s): %s",
                session_id,
                context,
                cleanup_error,
            )

    @staticmethod
    def _format_shell_result(result) -> tuple[str, int | None, str | None]:
        data = result.data if result else None
        output = data.output if data else ""
        exit_code = getattr(data, "exit_code", None) if data else None
        status = getattr(data, "status", None) if data else None
        return output, exit_code, status

    @staticmethod
    def _is_missing_shell_session_error(error: ApiError) -> bool:
        body = error.body
        if error.status_code != 404 or not isinstance(body, dict):
            return False
        message = body.get("message")
        return isinstance(message, str) and "session not found" in message.casefold()

    def _cleanup_bash_session_best_effort(self, client, session_id: str) -> None:
        try:
            client.bash.close_session(
                session_id,
                request_options=self._bounded_cleanup_request_options(),
            )
        except Exception as cleanup_error:
            logger.warning(
                "Failed to release transient bash session %s: %s",
                session_id,
                cleanup_error,
            )

    @staticmethod
    def _is_definite_session_creation_failure(error: Exception) -> bool:
        if isinstance(error, httpx.ConnectError):
            return True
        if isinstance(error, ApiError):
            return 400 <= error.status_code < 500
        return False

    def _session_creation_state(self, plane: str) -> _SessionCreationState:
        if plane == "shell":
            return self._shell_session_creation_state
        if plane == "bash":
            return self._bash_session_creation_state
        raise ValueError(f"unknown session creation plane: {plane}")

    def _begin_session_creation(self, plane: str, session_id: str) -> None:
        with self._session_creation_state_lock:
            state = self._session_creation_state(plane)
            if state.ambiguous:
                raise RuntimeError(f"AIO {plane} session creation is quarantined after an earlier ambiguous create outcome; recycle the sandbox before creating another session")
            state.pending.add(session_id)

    def _resolve_session_creation(self, plane: str, session_id: str) -> None:
        with self._session_creation_state_lock:
            self._session_creation_state(plane).pending.discard(session_id)

    def _mark_session_creation_ambiguous(
        self,
        plane: str,
        session_id: str,
    ) -> None:
        with self._session_creation_state_lock:
            state = self._session_creation_state(plane)
            state.pending.discard(session_id)
            state.ambiguous.add(session_id)

    def _ambiguous_session_creation_snapshot(
        self,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        with self._session_creation_state_lock:
            return (
                tuple(self._shell_session_creation_state.ambiguous),
                tuple(self._bash_session_creation_state.ambiguous),
            )

    @property
    def has_pending_session_creates(self) -> bool:
        """Whether a shell/bash create still needs its outcome reconciled."""
        with self._session_creation_state_lock:
            return bool(self._shell_session_creation_state.pending or self._bash_session_creation_state.pending)

    @property
    def requires_container_recycle(self) -> bool:
        with self._session_creation_state_lock:
            shell = self._shell_session_creation_state
            bash = self._bash_session_creation_state
            # 隐形外壳无法被已知的会话 ID 清除。
            # 其围栏必须超过客户，包括释放/收回。
            # 等待创造是飞行中短暂的要求，而不
            # 是不确定的结果:未解决的创造在
            # 合同执行之前就成了一块模棱两可的
            # 墓碑。 等待让一个同时获得回收
            # 的容器被另一个运行正在积极使用。
            return bool(self._default_shell_corrupted or shell.ambiguous or bash.ambiguous)

    def _create_shell_session(self, client) -> str:
        session_id = str(uuid.uuid4())
        self._begin_session_creation("shell", session_id)

        try:
            client.shell.create_session(
                id=session_id,
                request_options=self._session_create_request_options(),
            )
        except Exception as error:
            if self._is_definite_session_creation_failure(error):
                self._resolve_session_creation("shell", session_id)
                raise

            self._mark_session_creation_ambiguous("shell", session_id)

            # 最好的努力，成功的清理确实 NOT 清除了墓碑:
            # 原始创建可能在此清除返回后仍然会被执行。
            self._cleanup_session_best_effort(
                client,
                session_id,
                context="ambiguous shell session creation",
                request_options=self._bounded_cleanup_request_options(),
            )
            raise RuntimeError("AIO shell session creation outcome is unknown; the sandbox is quarantined for recycle") from error

        self._resolve_session_creation("shell", session_id)
        return session_id

    def _create_bash_session(self, client) -> str:
        session_id = str(uuid.uuid4())
        self._begin_session_creation("bash", session_id)

        try:
            client.bash.create_session(
                session_id=session_id,
                request_options=self._session_create_request_options(),
            )
        except Exception as error:
            if self._is_definite_session_creation_failure(error):
                self._resolve_session_creation("bash", session_id)
                raise

            self._mark_session_creation_ambiguous("bash", session_id)

            # 与外壳相同的规则:赔偿是受约束的，
            # 但不能证明最初的创造不会在以后发生。
            self._cleanup_bash_session_best_effort(
                client,
                session_id,
            )
            raise RuntimeError("AIO bash session creation outcome is unknown; the sandbox is quarantined for recycle") from error

        self._resolve_session_creation("bash", session_id)
        return session_id

    def _ensure_default_shell_session_id(self, client) -> str | None:
        """Return the session id that may safely receive default-shell work.

        A healthy implicit shell is represented by ``None``. Once that generation
        is fenced, all later shell-backed operations must target an explicit
        recovery session instead of re-entering the implicit shell.

        Caller must hold ``self._lock``.
        """
        if self._default_shell_corrupted and self._recovery_session_id is None:
            self._recovery_session_id = self._create_shell_session(client)
        return self._recovery_session_id

    def _exec_shell(
        self,
        client,
        command: str,
        *,
        session_id: str | None,
        timeout: float,
    ) -> tuple[str, int | None, str | None]:
        kwargs = {
            # /v1/shell is a persistent PTY. Keep its command and terminal stdin
            # 完好无损。 经纪人shim 已经将 a TTY 视为非负载输入。
            "command": command,
            "no_change_timeout": self._effective_no_change_timeout(timeout),
            "hard_timeout": timeout,
            "request_options": self._command_request_options(timeout),
        }
        if session_id is not None:
            kwargs["id"] = session_id
        return self._format_shell_result(client.shell.exec_command(**kwargs))

    def _rotate_and_retry_shell(
        self,
        client,
        command: str,
        *,
        corrupted_session_id: str | None,
        context: str,
        timeout: float,
    ) -> tuple[str, int | None, str | None, str | None]:
        cleanup_options = self._bounded_cleanup_request_options()
        if corrupted_session_id is not None:
            self._cleanup_session_best_effort(
                client,
                corrupted_session_id,
                context=f"corrupted {context}",
                request_options=cleanup_options,
            )
        replacement_id = self._create_shell_session(client)
        try:
            output, exit_code, status = self._exec_shell(
                client,
                command,
                session_id=replacement_id,
                timeout=timeout,
            )
        except BaseException:
            self._cleanup_session_best_effort(
                client,
                replacement_id,
                context=f"abandoned replacement for {context}",
                request_options=cleanup_options,
            )
            raise
        if self._is_session_invalidating_shell_status(status):
            if status == "terminated":
                cleanup_context = f"terminated replacement for {context}"
            elif status == "no_change_timeout":
                cleanup_context = f"ambiguous replacement for {context}"
            else:
                cleanup_context = f"unexpected replacement status for {context}"
            self._cleanup_session_best_effort(
                client,
                replacement_id,
                context=cleanup_context,
                request_options=cleanup_options,
            )
            return output, exit_code, status, None
        if status in (None, "completed") and output and _ERROR_OBSERVATION_SIGNATURE in output:
            self._cleanup_session_best_effort(
                client,
                replacement_id,
                context=f"failed replacement for {context}",
                request_options=cleanup_options,
            )
            return output, exit_code, status, None
        return output, exit_code, status, replacement_id

    def execute_command_in_scope(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        scope_id: str | None = None,
    ) -> str:
        """Run no-env commands in one persistent session per subagent run.

        Commands within a scope remain serialized, while independent subagents
        use distinct server-side sessions and can execute concurrently. Secret-
        bearing commands keep the existing fresh ``bash.exec`` behavior.
        """
        if env or scope_id is None:
            return self.execute_command(command, env=env, timeout=timeout)
        _validate_extra_env(env)

        try:
            with self._scope_registry_lock:
                if self._closed:
                    raise RuntimeError("sandbox client is closed")
                scoped = self._scoped_shell_sessions.setdefault(
                    scope_id,
                    _ScopedShellSession(),
                )
            with scoped.lock:
                # 注册和命令执行通过扫描等待来分隔。
                # 等待之后重现身份， 因此释
                # 放/关闭可以消除这个精确范围是硬
                # 寿命周期的栅栏: 排队的呼叫者
                # 无法在孤寡的注册条目上重现会话。
                with self._scope_registry_lock:
                    if self._closed or self._scoped_shell_sessions.get(scope_id) is not scoped:
                        raise RuntimeError("sandbox command scope is no longer active")
                client = self._client
                if client is None:
                    raise RuntimeError("sandbox client is closed")
                if scoped.session_id is None:
                    scoped.session_id = self._create_shell_session(client)
                try:
                    effective_timeout = self._effective_command_timeout(timeout)
                    output, exit_code, status = self._exec_shell(
                        client,
                        command,
                        session_id=scoped.session_id,
                        timeout=effective_timeout,
                    )
                except httpx.TransportError as exc:
                    session_id = scoped.session_id
                    scoped.session_id = None
                    if session_id is not None:
                        self._cleanup_session_best_effort(
                            client,
                            session_id,
                            context="execution scope after transport failure",
                            request_options=self._bounded_cleanup_request_options(),
                        )
                    return self._transport_failure_error(exc, effective_timeout)
                except ApiError as error:
                    if not self._is_missing_shell_session_error(error):
                        raise
                    logger.warning("Execution-scoped sandbox shell session is missing; recreating it once")
                    scoped.session_id = None
                    try:
                        output, exit_code, status, scoped.session_id = self._rotate_and_retry_shell(
                            client,
                            command,
                            corrupted_session_id=None,
                            context="execution scope after missing session",
                            timeout=effective_timeout,
                        )
                    except httpx.TransportError as exc:
                        return self._transport_failure_error(exc, effective_timeout)
                if self._is_session_invalidating_shell_status(status):
                    session_id = scoped.session_id
                    scoped.session_id = None
                    if session_id is not None:
                        if status == "terminated":
                            cleanup_context = "execution scope after terminal session loss"
                        elif status == "no_change_timeout":
                            cleanup_context = "execution scope after ambiguous no-change timeout"
                        else:
                            cleanup_context = "execution scope after unexpected status"
                        self._cleanup_session_best_effort(
                            client,
                            session_id,
                            context=cleanup_context,
                            request_options=self._bounded_cleanup_request_options(),
                        )
                if scoped.session_id is not None and status in (None, "completed") and output and _ERROR_OBSERVATION_SIGNATURE in output:
                    logger.warning("ErrorObservation detected in sandbox output for execution scope; rotating session")
                    corrupted_session_id = scoped.session_id
                    scoped.session_id = None
                    try:
                        output, exit_code, status, scoped.session_id = self._rotate_and_retry_shell(
                            client,
                            command,
                            corrupted_session_id=corrupted_session_id,
                            context="execution scope",
                            timeout=effective_timeout,
                        )
                    except httpx.TransportError as exc:
                        return self._transport_failure_error(exc, effective_timeout)
                return self._render_shell_output(
                    output,
                    exit_code,
                    status=status,
                    timeout=effective_timeout,
                )
        except Exception as e:
            logger.error(f"Failed to execute command in sandbox: {e}")
            return f"Error: {e}"

    def release_command_scope(self, scope_id: str) -> None:
        """Clean up one subagent's explicit server-side shell session."""
        with self._scope_registry_lock:
            scoped = self._scoped_shell_sessions.pop(scope_id, None)
        if scoped is None:
            return
        with scoped.lock:
            if scoped.session_id is None or self._client is None:
                return
            self._cleanup_session_best_effort(
                self._client,
                scoped.session_id,
                context=f"execution scope {scope_id}",
                request_options=self._bounded_cleanup_request_options(),
            )
            scoped.session_id = None

    @staticmethod
    def _format_timeout_duration(timeout: float) -> str:
        return f"{timeout:g}"

    @classmethod
    def _format_timeout_notice(cls, timeout: float) -> str:
        return f"Command timed out after {cls._format_timeout_duration(timeout)} seconds and was terminated."

    @classmethod
    def _bounded_cleanup_request_options(cls) -> dict[str, int]:
        return {
            "timeout_in_seconds": cls._CLEANUP_REQUEST_TIMEOUT_SECONDS,
            "max_retries": 0,
        }

    @classmethod
    def _session_create_request_options(cls) -> dict[str, int]:
        return {
            "timeout_in_seconds": cls._SESSION_CREATE_REQUEST_TIMEOUT_SECONDS,
            "max_retries": 0,
        }

    @classmethod
    def _transport_timeout_error(cls, timeout: float) -> str:
        request_timeout = cls._command_request_options(timeout)["timeout_in_seconds"]
        return f"Error: Sandbox command response timed out after {request_timeout} seconds; command outcome is unknown and the command was not retried."

    @classmethod
    def _transport_failure_error(cls, error: httpx.TransportError, timeout: float) -> str:
        if isinstance(error, httpx.TimeoutException):
            return cls._transport_timeout_error(timeout)
        return "Error: Sandbox command transport failed; command outcome is unknown and the command was not retried."

    @staticmethod
    def _is_unexpected_shell_status(status: str | None) -> bool:
        return status not in (None, "completed", "hard_timeout", "no_change_timeout", "terminated")

    @classmethod
    def _is_session_invalidating_shell_status(cls, status: str | None) -> bool:
        return status in ("terminated", "no_change_timeout") or cls._is_unexpected_shell_status(status)

    @classmethod
    def _unexpected_status_notice(cls, status: str) -> str:
        return f"Error: Sandbox command returned an unexpected status '{status}'; command outcome is unknown and the command was not retried."

    @classmethod
    def _render_shell_output(
        cls,
        output: str,
        exit_code: int | None,
        *,
        status: str | None,
        timeout: float,
    ) -> str:
        if status == "hard_timeout":
            notice = cls._format_timeout_notice(timeout)
            output = f"{output}\n{notice}" if output else notice
            return f"{output}\nExit Code: 124"

        if status == "no_change_timeout":
            effective_no_change_timeout = cls._effective_no_change_timeout(timeout)
            notice = f"Command produced no output change for {effective_no_change_timeout} seconds; it may still be running. Command outcome is unknown and was not retried."
            return f"{output}\n{notice}" if output else notice

        if status == "terminated":
            notice = "Command was terminated because its shell session ended."
            return f"{output}\n{notice}" if output else notice

        if cls._is_unexpected_shell_status(status):
            notice = cls._unexpected_status_notice(status)
            return f"{output}\n{notice}" if output else notice

        if exit_code not in (0, None):
            output = f"{output}\nExit Code: {exit_code}" if output else f"Command exited with code {exit_code}"
        return output if output else "(no output)"

    @property
    def home_dir(self) -> str:
        """Get the home directory inside the sandbox."""
        if self._home_dir is None:
            context = self._client.sandbox.get_context()
            self._home_dir = context.home_dir
        return self._home_dir

    # 默认 no_change_timeout 基地闲置后卫为 exec_command (秒).
    # 每个命令的有效值为最大值(600, ceil( T + 5));默
    # 认值为 T=600, 因此发送给沙箱的值为 605, 不是 600。
    _DEFAULT_NO_CHANGE_TIMEOUT = 600

    # 回退命令硬超时， 既要命令遗留 shell 路径， 也
    # 要命令内含 bash.exec, 当设置为不设提供方时。
    # 这条 bash.exec API 在遗产路径上没有暴露出闲置/无
    # 改变的超时(与 shell.exec_command 's
    # ``no_change_timeout`` 不同),因此内含命令以
    # 总的行墙时长为界，而不是自最后产出以来的时间。 以与遗产闲置预
    # 算相同的数值计算，因此两条路径广泛商定单一命令可能持续多长时间。
    # 运行。 未来 SDK,暴露出 bash.exec
    # 上闲置的超时状态，应该将这个呼叫站点切换到它。
    _DEFAULT_HARD_TIMEOUT = 600.0
    _REQUEST_TIMEOUT_GRACE_SECONDS = 5.0
    _CLEANUP_REQUEST_TIMEOUT_SECONDS = 5
    _SESSION_CREATE_REQUEST_TIMEOUT_SECONDS = 5

    # 目录操作截止时间 ``list_dir`` #5644. ``list_dir``
    # 是独立操作，而不是空壳命令:它不能继承 ``bash_command_timeout``
    # (600s默认),或者被楔形 ``find`` 持有
    # ``self._lock`` 全额预算 SDK. 60s远高于一真实
    # ``max_depth=2`` 的转盘和远低于 SDK 的600s,并且保持一个。
    # 私人常数而非新的操作员配置。
    _LIST_DIR_TIMEOUT_SECONDS = 60.0

    def _effective_command_timeout(self, timeout: float | None) -> float:
        return timeout if timeout is not None else (getattr(self, "_default_command_timeout", None) or self._DEFAULT_HARD_TIMEOUT)

    @classmethod
    def _effective_no_change_timeout(cls, timeout: float) -> int:
        return max(
            cls._DEFAULT_NO_CHANGE_TIMEOUT,
            math.ceil(timeout + cls._REQUEST_TIMEOUT_GRACE_SECONDS),
        )

    @classmethod
    def _command_request_options(cls, timeout: float) -> dict[str, int]:
        return {
            "timeout_in_seconds": max(
                1,
                math.ceil(timeout + cls._REQUEST_TIMEOUT_GRACE_SECONDS),
            ),
            "max_retries": 0,
        }

    def execute_command(
        self,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Execute a shell command in the sandbox.

        Uses a lock to serialize unscoped requests. The AIO sandbox container's
        implicit persistent shell corrupts when hit with concurrent
        ``exec_command`` calls (returning ``ErrorObservation`` instead of real
        output). If corruption is detected despite the lock (e.g. multiple
        processes sharing a sandbox), the replacement session is promoted for
        subsequent calls rather than returning to the corrupted implicit one.

        Args:
            command: The command to execute.
            env: Optional per-call environment variables (request-scoped secrets,
                issue #3861). When provided, the command runs via the ``bash.exec``
                API (which supports per-command env) on a fresh explicitly released
                session, so the secrets are scoped to this single command and never
                persist; secret values travel in the structured ``env`` field, never
                in the command string. When ``None``, the legacy persistent-shell
                path still uses the provider-wide command timeout via
                ``hard_timeout``, bounded request options, and returned-status
                interpretation.
            timeout: Optional per-call command timeout. The legacy shell path
                enforces it server-side and gives the request a small additional
                response-path grace period.

        Returns:
            The output of the command.
        """
        # 验证 ``env`` 密钥，然后转发到 ``bash.exec`` API.
        # 公众 ``Sandbox.execute_command`` 合
        # 同接受任意的密钥。 执行 POSIX 合同名称规则与当地和e2b
        # 保持一致沙箱并及早捕获不安全的密钥。 ``_validate_extra_env``
        # 当 ``env`` 实值 None 或为空。
        _validate_extra_env(env)
        effective_timeout = self._effective_command_timeout(timeout)
        if env:
            return self._execute_with_env(command, env, effective_timeout)
        with self._lock:
            try:
                client = self._client
                if getattr(self, "_closed", False) or client is None:
                    raise RuntimeError("sandbox client is closed")
                session_id = self._ensure_default_shell_session_id(client)
                recovered_missing_session = False
                try:
                    output, exit_code, status = self._exec_shell(
                        client,
                        command,
                        session_id=session_id,
                        timeout=effective_timeout,
                    )
                except httpx.TransportError as exc:
                    session_id = self._recovery_session_id
                    self._recovery_session_id = None
                    self._default_shell_corrupted = True
                    if session_id is not None:
                        self._cleanup_session_best_effort(
                            client,
                            session_id,
                            context="default shell after transport failure",
                            request_options=self._bounded_cleanup_request_options(),
                        )
                    return self._transport_failure_error(exc, effective_timeout)
                except ApiError as error:
                    if not self._is_missing_shell_session_error(error):
                        raise
                    logger.warning("Default sandbox shell session is missing; recreating it once")
                    self._default_shell_corrupted = True
                    self._recovery_session_id = None
                    recovered_missing_session = True
                    try:
                        output, exit_code, status, self._recovery_session_id = self._rotate_and_retry_shell(
                            client,
                            command,
                            corrupted_session_id=None,
                            context="default shell after missing session",
                            timeout=effective_timeout,
                        )
                    except httpx.TransportError as exc:
                        return self._transport_failure_error(exc, effective_timeout)

                if not recovered_missing_session and status in (None, "completed") and output and _ERROR_OBSERVATION_SIGNATURE in output:
                    self._default_shell_corrupted = True
                    logger.warning("ErrorObservation detected in sandbox output, retrying on a fresh session")
                    corrupted_session_id = self._recovery_session_id
                    self._recovery_session_id = None
                    try:
                        output, exit_code, status, self._recovery_session_id = self._rotate_and_retry_shell(
                            client,
                            command,
                            corrupted_session_id=corrupted_session_id,
                            context="default shell",
                            timeout=effective_timeout,
                        )
                    except httpx.TransportError as exc:
                        return self._transport_failure_error(exc, effective_timeout)

                if self._is_session_invalidating_shell_status(status):
                    session_id = self._recovery_session_id
                    self._recovery_session_id = None
                    self._default_shell_corrupted = True
                    if session_id is not None:
                        if status == "terminated":
                            cleanup_context = "default shell after terminal session loss"
                        elif status == "no_change_timeout":
                            cleanup_context = "default shell after ambiguous no-change timeout"
                        else:
                            cleanup_context = "default shell after unexpected status"
                        self._cleanup_session_best_effort(
                            client,
                            session_id,
                            context=cleanup_context,
                            request_options=self._bounded_cleanup_request_options(),
                        )

                return self._render_shell_output(
                    output,
                    exit_code,
                    status=status,
                    timeout=effective_timeout,
                )
            except Exception as e:
                logger.error(f"Failed to execute command in sandbox: {e}")
                return f"Error: {e}"

    def _execute_with_env(
        self,
        command: str,
        env: dict[str, str],
        timeout: float,
    ) -> str:
        """Execute a command with per-call environment variables injected.

        The persistent-shell ``shell.exec_command`` API has no env parameter, so
        injected commands use the ``bash.exec`` API which accepts per-command env.
        Each call creates an explicit transient session and closes it after the
        command, so injected request-scoped secrets are scoped to this command,
        never persist across calls, and do not consume the server's session
        capacity after completion. Secret values travel in the structured
        ``env`` field, never in the command string.

        Trade-off of the fresh-session choice: consecutive env-bearing bash calls
        within the same skill do not share session state (cwd, sourced venv,
        exported variables). This mirrors the LocalSandbox model (each call is a
        fresh subprocess) and is intentional — a shared session_id would let
        request-scoped secrets ride the session env into later commands, which the
        SDK does not contractually forbid. Skills that need setup must fold it into
        a single command (e.g. ``cd /mnt/user-data/workspace && source .venv/bin/activate && python run.py``).

        The ``_ERROR_OBSERVATION_SIGNATURE`` recovery contract is shared with the
        legacy persistent-shell path: if the (unlikely, since each call is a fresh
        session) corruption marker shows up, the call is retried on another fresh
        session rather than returned verbatim.

        Images older than all-in-one-sandbox 1.9.x have no ``/v1/bash/*`` routes;
        there is no fallback on the legacy shell path that would keep the secret
        values out of the command string, so the only safe behaviour is to fail
        fast with an actionable error (#3921).
        """
        if self._bash_exec_unsupported:
            return _BASH_EXEC_UNSUPPORTED_ERROR
        output, status = self._run_bash_exec(command, env, timeout)
        if status in (None, "completed") and output and _ERROR_OBSERVATION_SIGNATURE in output:
            logger.warning("ErrorObservation detected in bash.exec output, retrying on a fresh session")
            retried, retry_status = self._run_bash_exec(command, env, timeout)
            if retry_status not in (None, "completed"):
                return retried
            if retried and _ERROR_OBSERVATION_SIGNATURE not in retried:
                return retried
        return output

    def _run_bash_exec(
        self,
        command: str,
        env: dict[str, str],
        timeout: float,
    ) -> tuple[str, str | None]:
        """Single bash.exec invocation in an explicitly released fresh session."""
        with self._lock:
            for attempt in range(2):
                session_id: str | None = None
                try:
                    session_id = self._create_bash_session(self._client)
                    result = self._client.bash.exec(
                        # /v1/bash keeps a subprocess stdin pipe open for writes.
                        # 这个新鲜而已发布的会话是非交互的，所
                        # 以在运行原始脚本之前关闭它的默认输入。
                        # 清晰的管道/ heredocs/ 文件仍然覆盖
                        # fd0.。 平面前缀保留顶级解析( 化名/ extglob)
                        # , 并且绝不附加一条后向斜拉线可以消耗的分隔符。
                        # 不适用于上述持久性运输 PTY
                        command=f"exec < /dev/null\n{command}",
                        session_id=session_id,
                        env=env,
                        hard_timeout=timeout,
                        request_options=self._command_request_options(timeout),
                    )
                    data = result.data if result else None
                    stdout = (data.stdout or "") if data else ""
                    stderr = (data.stderr or "") if data else ""
                    exit_code = getattr(data, "exit_code", None) if data else None
                    status = getattr(data, "status", None) if data else None
                    output = stdout
                    if stderr:
                        output += f"\nStd Error:\n{stderr}" if output else stderr

                    if status == "timed_out":
                        notice = self._format_timeout_notice(timeout)
                        output = f"{output}\n{notice}" if output else notice
                        return f"{output}\nExit Code: 124", status

                    if status == "killed":
                        notice = "Command was killed before completion."
                        output = f"{output}\n{notice}" if output else notice
                        return output, status

                    if status == "running":
                        notice = "Error: Sandbox command returned a non-terminal running status; command outcome is unknown and was not retried."
                        output = f"{output}\n{notice}" if output else notice
                        return output, status

                    if status not in (None, "completed"):
                        notice = self._unexpected_status_notice(status)
                        output = f"{output}\n{notice}" if output else notice
                        return output, status

                    if exit_code not in (0, None):
                        # 镜像 LocalSandbox: 保留输出
                        # 文本中的实际外壳状态(接受-检查清单证据).
                        output = f"{output}\nExit Code: {exit_code}" if output else f"Command exited with code {exit_code}"
                    return output if output else "(no output)", status
                except httpx.TimeoutException:
                    return self._transport_timeout_error(timeout), "transport_timeout"
                except ApiError as e:
                    if self._is_missing_shell_session_error(e):
                        if attempt == 0:
                            logger.warning("Transient bash.exec session disappeared; retrying once")
                            continue
                        logger.error("Failed to execute command with injected env: bash.exec session disappeared after retry")
                        return "Error: bash.exec session disappeared after retry", None
                    if e.status_code == 404:
                        self._bash_exec_unsupported = True
                        logger.error("Sandbox %s does not support bash.exec (/v1/bash/exec returned 404); env-bearing commands are unavailable until the sandbox image is upgraded to all-in-one-sandbox >= 1.9.3", self.id)
                        return _BASH_EXEC_UNSUPPORTED_ERROR, None
                    logger.error(f"Failed to execute command with injected env in sandbox: {e}")
                    return f"Error: {e}", None
                except Exception as e:
                    logger.error(f"Failed to execute command with injected env in sandbox: {e}")
                    return f"Error: {e}", None
                finally:
                    if session_id is not None:
                        self._cleanup_bash_session_best_effort(self._client, session_id)
            return "Error: bash.exec session disappeared after retry", None

    def read_file(
        self,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """Read the content of a file in the sandbox.

        Args:
            path: The absolute path of the file to read.

        Returns:
            The content of the file.
        """
        try:
            kwargs = {}
            if start_line is not None:
                kwargs["start_line"] = max(start_line - 1, 0)
            if end_line is not None:
                kwargs["end_line"] = max(end_line, 0)
            result = self._client.file.read_file(file=path, **kwargs)
            return result.data.content if result.data else ""
        except ValidationError as e:
            # 服务器报告读取失败( Q)e.g. ENOENT)作为错误信封，带有
            # ``data: {}``,不能满足要求的 ``content``/
            # ``file`` 区域 SDK's FileReadResult 模型，
            # 所以， SDK 升为 ValidationError。缺失的文档是
            # 预期的结果(ReadBeforeWrite 探测每一个新文件的写作,
            # 所以悄悄地记录，返回一个明确，模型可操作的
            # 结果，而不是泄露出pydantic错误文本。
            logger.debug("Sandbox read_file validation failure for %r: %s", path, e)
            return f"Error: file not found or unreadable: {path}"
        except Exception as e:
            logger.error(f"Failed to read file in sandbox: {e}")
            return f"Error: {e}"

    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        """Download file bytes from the sandbox.

        Raises:
            PermissionError: If the path contains '..' traversal segments or is
                outside ``VIRTUAL_PATH_PREFIX``.
            OSError: If the file cannot be retrieved from the sandbox.
        """
        limit = download_limit(max_bytes, _MAX_DOWNLOAD_SIZE)
        # 在发送到容器前拒绝路径转弯 API。
        # LocalSandbox 通过_resolve_path间接获得;
        # 在此逐字传送路径， 因此我们必须明确检查。
        normalised = path.replace("\\", "/")
        for segment in normalised.split("/"):
            if segment == "..":
                logger.error(f"Refused download due to path traversal: {path}")
                raise PermissionError(f"Access denied: path traversal detected in '{path}'")

        stripped_path = normalised.lstrip("/")
        allowed_prefix = VIRTUAL_PATH_PREFIX.lstrip("/")
        if stripped_path != allowed_prefix and not stripped_path.startswith(f"{allowed_prefix}/"):
            logger.error("Refused download outside allowed directory: path=%s, allowed_prefix=%s", path, VIRTUAL_PATH_PREFIX)
            raise PermissionError(f"Access denied: path must be under '{VIRTUAL_PATH_PREFIX}': '{path}'")

        # 通过迭代和流清理保持锁: SDK 迭代器会
        # 懒然地打开 HTTP 响应， 在关闭集合
        # 连接之前关闭() 在同一锁下解开这个客户端。
        # 请求级别并发无法使下载安全地同时关闭。
        with self._lock:
            try:
                stream = self._client.file.download_file(path=path)
                return read_download_stream(stream, limit, path)
            except OSError:
                raise
            except Exception as e:
                logger.error(f"Failed to download file in sandbox: {e}")
                raise OSError(f"Failed to download file '{path}' from sandbox: {e}") from e

    def list_dir(self, path: str, max_depth: int = 2) -> list[str]:
        """List the contents of a directory in the sandbox.

        Args:
            path: The absolute path of the directory to list.
            max_depth: The maximum depth to traverse. Default is 2.

        Returns:
            The contents of the directory.
        """
        resolved = path
        timeout = self._LIST_DIR_TIMEOUT_SECONDS
        with self._lock:
            client = self._client
            session_id: str | None = None
            try:
                session_id = self._ensure_default_shell_session_id(client)

                kwargs = {
                    "command": remote_list_dir_command(resolved, max_depth),
                    "no_change_timeout": self._effective_no_change_timeout(timeout),
                    "hard_timeout": timeout,
                    "request_options": self._command_request_options(timeout),
                }
                if session_id is not None:
                    kwargs["id"] = session_id

                result = client.shell.exec_command(**kwargs)
            except httpx.TransportError as exc:
                # 回复从未到来，因此我们无法判断目标外壳
                # 生成是否还在运行 ``find``。
                # 将该生成的栅栏设为再玩一次。 本地恢
                # 复所有权在清理尝试之前就已放弃，所以失
                # 败的清理永远无法让模糊的会话重新使用。
                self._default_shell_corrupted = True
                if session_id is not None:
                    self._recovery_session_id = None
                    self._cleanup_session_best_effort(
                        client,
                        session_id,
                        context="list_dir after transport failure",
                        request_options=self._bounded_cleanup_request_options(),
                    )
                logger.error(f"Failed to list directory in sandbox: {exc}")
                reason = "request timed out" if isinstance(exc, httpx.TimeoutException) else "transport failed"
                raise OSError(f"Failed to list directory '{resolved}': {reason}; directory result is unknown") from exc
            except ApiError as exc:
                if self._is_missing_shell_session_error(exc):
                    # 服务器已经失去了这一代。 忘记它而不重
                    # 放列表。 下一个呼叫会创建新的恢复会话。
                    self._default_shell_corrupted = True
                    self._recovery_session_id = None
                logger.error(f"Failed to list directory in sandbox: {exc}")
                raise OSError(f"Failed to list directory '{resolved}' in sandbox: {exc}") from exc
            except Exception as e:
                logger.error(f"Failed to list directory in sandbox: {e}")
                raise OSError(f"Failed to list directory '{resolved}' in sandbox: {e}") from e

            data = result.data if result else None
            if data is None:
                raise OSError(f"Failed to list directory '{resolved}' in sandbox: empty response")

            # 只有完成的上市才是上市 ``list_dir``
            # 返回 ``list[str]`` 或升起。它从未将
            # 部分上市 ``find`` 作为目录的内容来表出。
            status = getattr(data, "status", None)
            if status == "hard_timeout":
                raise TimeoutError(f"Failed to list directory '{resolved}': find timed out after {timeout:g} seconds; directory result may be incomplete")
            if self._is_session_invalidating_shell_status(status):
                # 与模棱两可的运输超时合同相同:将实
                # 际执行这一列名的一代人围起来，在进
                # 行限界清理之前放弃当地回收所有权。
                self._default_shell_corrupted = True
                if session_id is not None:
                    self._recovery_session_id = None
                    self._cleanup_session_best_effort(
                        client,
                        session_id,
                        context=f"list_dir after ambiguous status {status}",
                        request_options=self._bounded_cleanup_request_options(),
                    )
                raise OSError(f"Failed to list directory '{resolved}' in sandbox: command status '{status}'; directory result is unknown")

            return parse_remote_list_dir_output(
                data.output or "",
                resolved,
                pipeline_exit_code=getattr(data, "exit_code", None),
            )

    def write_file(self, path: str, content: str, append: bool = False) -> None:
        """Write content to a file in the sandbox.

        Args:
            path: The absolute path of the file to write to.
            content: The text content to write to the file.
            append: Whether to append the content to the file.
        """
        with self._lock:
            try:
                if append:
                    self._client.file.write_file(file=path, content=content, append=True)
                else:
                    self._client.file.write_file(file=path, content=content)
            except Exception as e:
                logger.error(f"Failed to write file in sandbox: {e}")
                raise

    def glob(self, path: str, pattern: str, *, include_dirs: bool = False, max_results: int = 200) -> tuple[list[str], bool]:
        root_path = path.rstrip("/") or "/"
        if not include_dirs:
            result = self._client.file.find_files(path=path, glob=pattern)
            files = result.data.files if result.data and result.data.files else []
            filtered = [file_path for file_path in files if not should_ignore_path_under_root(file_path, root_path)]
            truncated = len(filtered) > max_results
            return filtered[:max_results], truncated

        result = self._client.file.list_path(path=path, recursive=True, show_hidden=False)
        entries = result.data.files if result.data and result.data.files else []
        matches: list[str] = []
        root_prefix = root_path if root_path == "/" else f"{root_path}/"
        for entry in entries:
            if entry.path != root_path and not entry.path.startswith(root_prefix):
                continue
            if should_ignore_path_under_root(entry.path, root_path):
                continue
            rel_path = entry.path[len(root_path) :].lstrip("/")
            if path_matches(pattern, rel_path):
                matches.append(entry.path)
                # 在决定前，请看一个匹配符。 在返回最大匹配符时，无法从
                # 一个持有更多符的列表中分辨出一个准确的
                # ``max_results``,因此，一个疲惫的列表被报告为被截断。它
                # 也返回了一个匹配符 ``max_results=0``。
                # ``include_dirs=False`` 分支
                # 下同 ``parse_remote_search_output``
                # 共享路径决定同样的方式。
                if len(matches) > max_results:
                    return matches[:max_results], True
        return matches, False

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
        import re as _re

        regex_source = _re.escape(pattern) if literal else pattern
        # 本地验证模式， 因此无效的 regex 升起
        # re.error ( 被 grep_tool 的
        # re.error 处理器 ) 而不是通用远程 API 错误。
        _re.compile(regex_source, 0 if case_sensitive else _re.IGNORECASE)
        total_cap = max(max_results * 4, max_results + 50)
        result = self._client.file.grep_files(
            path=path,
            pattern=pattern,
            case_insensitive=not case_sensitive,
            fixed_strings=literal,
            max_results=total_cap,
            max_file_size="1M",
            recursive=True,
        )
        data = result.data
        provider_matches = data.matches if data and data.matches else []
        root = path.rstrip("/") or "/"
        root_prefix = root if root == "/" else f"{root}/"

        matches: list[GrepMatch] = []
        truncated = bool(data and data.truncated)
        for match in provider_matches:
            file_path = match.file
            if should_ignore_path_under_root(file_path, root):
                continue
            if file_path == root:
                rel_path = file_path.rsplit("/", 1)[-1]
            elif file_path.startswith(root_prefix):
                rel_path = file_path[len(root_prefix) :]
            else:
                continue
            if glob is not None and not path_matches(glob, rel_path):
                continue
            matches.append(
                GrepMatch(
                    path=file_path,
                    line_number=match.line_number,
                    line=truncate_line(match.line_content),
                )
            )
            # 在决定前看一个比对，像 ``glob``
            # 返回时 ``max_results``
            # -th 匹配无法告诉一个完全持有更多
            # 的搜索， 因此一个疲惫的搜索被报告为短。
            if len(matches) > max_results:
                return matches[:max_results], True

        return matches, truncated

    def update_file(self, path: str, content: bytes) -> None:
        """Update a file with binary content in the sandbox.

        Args:
            path: The absolute path of the file to update.
            content: The binary content to write to the file.
        """
        with self._lock:
            try:
                base64_content = base64.b64encode(content).decode("utf-8")
                self._client.file.write_file(file=path, content=base64_content, encoding="base64")
            except Exception as e:
                logger.error(f"Failed to update file in sandbox: {e}")
                raise
