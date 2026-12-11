"""AIO Sandbox Provider — orchestrates sandbox lifecycle with pluggable backends.

This provider composes:
- SandboxBackend: how sandboxes are provisioned (local container vs remote/K8s)

The provider itself handles:
- In-process caching for fast repeated access
- Idle timeout management
- Graceful shutdown with signal handling
- Mount computation (thread-specific, skills)
"""

import asyncio
import atexit
import contextlib
import contextvars
import errno
import hashlib
import logging
import math
import signal
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]
    import msvcrt

from deerflow.community.warm_pool_lifecycle import (
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_REPLICAS,
    WarmPoolLifecycleMixin,
)
from deerflow.community.warm_pool_lifecycle import (
    IDLE_CHECK_INTERVAL as _SHARED_IDLE_CHECK_INTERVAL,
)
from deerflow.config import get_app_config
from deerflow.config.paths import VIRTUAL_PATH_PREFIX, get_paths, join_host_path
from deerflow.constants import DEFAULT_SKILLS_CONTAINER_PATH
from deerflow.integrations.lark_cli import INTEGRATION_ID as LARK_CLI_INTEGRATION_ID
from deerflow.integrations.lark_cli import (
    LARK_CLI_SANDBOX_CONFIG_DIR,
    LARK_CLI_SANDBOX_DATA_DIR,
    LARK_CLI_SANDBOX_LOCKS_DIR,
    LARK_CLI_SANDBOX_RUNTIME_DIR,
    LarkBrokerCapabilityUnknownError,
    ensure_lark_cli_credential_tree,
    lark_skills_installed,
)
from deerflow.runtime.user_context import get_effective_user_id
from deerflow.sandbox.acquire_serialization import AcquireSerializer
from deerflow.sandbox.exceptions import SandboxCapacityExceededError
from deerflow.sandbox.identity import derive_sandbox_scope_token
from deerflow.sandbox.lease import discard_sandbox_lease_manager, get_sandbox_lease_manager, run_sync_lifecycle_operation
from deerflow.sandbox.sandbox import Sandbox
from deerflow.sandbox.sandbox_provider import SandboxProvider, host_owns_sandbox_shutdown
from deerflow.skills.types import SkillCategory
from deerflow.utils.file_io import await_drained

from .aio_sandbox import AioSandbox
from .backend import SANDBOX_LOCAL_PROVIDER_READY_TIMEOUT, SandboxBackend, SandboxCreationError, wait_for_sandbox_ready, wait_for_sandbox_ready_async
from .local_backend import LocalContainerBackend
from .ownership import (
    OwnershipBackendError,
    RenewOutcome,
    SandboxOwnershipStore,
    compute_lease_ttl,
    generate_owner_id,
    make_sandbox_ownership_store,
    resolve_ownership_config,
)
from .quarantine import SandboxQuarantine
from .remote_backend import RemoteSandboxBackend, _normalize_skills_container_path
from .sandbox_info import SandboxInfo

logger = logging.getLogger(__name__)

# 默认配置
DEFAULT_IMAGE = "enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest"
DEFAULT_PORT = 8080
DEFAULT_CONTAINER_PREFIX = "deer-flow-sandbox"
IDLE_CHECK_INTERVAL = _SHARED_IDLE_CHECK_INTERVAL
# 支持的 semver AIO 图像目前默认为十个 shell会话。
# 在图像默认情况下保留较低的货币部署。 只有在
# DeerFlow 配置的执行能力无法适应时才会覆盖它。
_AIO_DEFAULT_MAX_SHELL_SESSIONS = 10
_SHELL_SESSION_HEADROOM = 1


class SandboxBeingDestroyedError(RuntimeError):
    """A peer is tearing this container down, so it must not be handed out.

    Raised on the acquire path when the ownership lease is in its teardown state.
    The caller drops the container from tracking and lets the normal
    discover-or-create path provision a fresh one, rather than handing an agent a
    sandbox that is about to stop underneath it.
    """

    def __init__(self, sandbox_id: str) -> None:
        super().__init__(f"sandbox {sandbox_id} is being destroyed by another instance")
        self.sandbox_id = sandbox_id


class SandboxPolicyReplacementDeferredError(RuntimeError):
    """A quarantined or incompatible sandbox cannot be replaced until it is a true orphan."""

    def __init__(self, sandbox_id: str, *, reason: str | None = None) -> None:
        detail = reason or "has an incompatible provisioning policy; replacement is deferred until its current owner releases it"
        super().__init__(f"sandbox {sandbox_id} {detail}")
        self.sandbox_id = sandbox_id


class SandboxBrokerModeUnverifiedError(RuntimeError):
    """An existing runtime lacks the attestation needed for Lark admission."""

    def __init__(self, sandbox_id: str) -> None:
        super().__init__(f"sandbox {sandbox_id} Lark broker mode is unverified; update the provisioner before retrying; the existing runtime is preserved")
        self.sandbox_id = sandbox_id


class SandboxIdentityCollisionError(RuntimeError):
    """A deterministic ID is already tracked for a different user/thread."""

    def __init__(
        self,
        sandbox_id: str,
        stored_key: tuple[str, str] | None,
        requested_key: tuple[str, str],
    ) -> None:
        super().__init__(f"sandbox ID collision for {sandbox_id}: tracked identity is {stored_key!r}, requested identity is {requested_key!r}")
        self.sandbox_id = sandbox_id


async def _run_started_acquire_worker[T](
    executor,
    func: Callable[..., T],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Cancel queued acquire work, but drain a worker once it has started."""
    loop = asyncio.get_running_loop()
    done = asyncio.Event()
    context = contextvars.copy_context()
    call = partial(func, *args, **kwargs)
    worker = executor.submit(context.run, call)
    worker.add_done_callback(lambda _future: loop.call_soon_threadsafe(done.set))
    wrapped = asyncio.wrap_future(worker, loop=loop)
    try:
        return await wrapped
    except asyncio.CancelledError as cancellation:
        # 等待被包裹已经要求取消同时的未来。 如果它仍然排队，
        # 请保留旧的 to_thread 行为: 它永远不会运行。
        if worker.cancelled() or worker.cancel():
            raise
        # 运行后，工人无法安全地被阻止，在结算前
        # 保持同镜序列器所有权，并吸收重复取消。
        while not worker.done():
            try:
                await asyncio.shield(done.wait())
            except asyncio.CancelledError:
                continue
        try:
            worker.result()
        except Exception:
            logger.warning("Cancelled AIO acquire worker failed while draining", exc_info=True)
        raise cancellation


def _lock_file_exclusive(lock_file) -> None:
    if fcntl is not None:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        return

    lock_file.seek(0)
    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)


def _try_lock_file_exclusive(lock_file) -> bool:
    """Attempt the cross-process lock once without blocking the worker thread."""
    try:
        if fcntl is not None:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:  # pragma: no cover - Windows
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def _unlock_file(lock_file) -> None:
    if fcntl is not None:
        fcntl.flock(lock_file, fcntl.LOCK_UN)
        return

    lock_file.seek(0)
    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


def _open_lock_file(lock_path):
    return open(lock_path, "a", encoding="utf-8")


class AioSandboxProvider(WarmPoolLifecycleMixin[SandboxInfo], SandboxProvider):
    """Sandbox provider that manages containers running the AIO sandbox.

    Architecture:
        This provider composes a SandboxBackend (how to provision), enabling:
        - Local Docker/Apple Container mode (auto-start containers)
        - Remote/K8s mode (connect to pre-existing sandbox URL)

    Configuration options in config.yaml under sandbox:
        use: deerflow.community.aio_sandbox:AioSandboxProvider
        image: <container image>
        port: 8080                      # Base port for local containers
        container_prefix: deer-flow-sandbox
        idle_timeout: 600               # Idle timeout in seconds (0 to disable)
        replicas: 3                     # Max concurrent sandbox containers (LRU eviction when exceeded)
        thread_data_mounts: null        # null = backend auto-detection
        mounts:                         # Volume mounts for local containers
          - host_path: /path/on/host
            container_path: /path/in/container
            read_only: false
        environment:                    # Environment variables for containers
          NODE_ENV: production
          API_KEY: $MY_API_KEY
    """

    supports_agent_skill_isolation = True

    # 等待心跳会话离开多久 `_held_teardown_lease`,
    # 然后将最后的租赁释放推迟到(仍在运行)会话。
    # 商店的套接字超时限制每次操作， 但上下文出局
    # 可以捕捉到心跳的最后一回， 然后必须等待最后
    # 的发布。 将此保留在连续的五秒操作的上方， 因
    # 此通常的放出时速更新 + 释放仍然同步完成。
    _TEARDOWN_JOIN_TIMEOUT_SECONDS = 12.0

    @staticmethod
    def _positive_float(name: str, value: Any, default: float) -> float:
        try:
            resolved = float(default if value is None else value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"sandbox.{name} must be positive") from exc
        if not math.isfinite(resolved) or resolved <= 0:
            raise ValueError(f"sandbox.{name} must be positive")
        return resolved

    def __init__(self):
        self._lock = threading.Lock()
        self._sandboxes: dict[str, AioSandbox] = {}  # sandbox_id - > AioSandbox 实例
        self._sandbox_infos: dict[str, SandboxInfo] = {}  # sandbox_id - > SandboxInfo (用于销毁)
        self._thread_sandboxes: dict[tuple[str, str], str] = {}  # (user_id, thread_id) -> sandbox_id
        self._acquire_serializer: AcquireSerializer[tuple[str, str]] = AcquireSerializer(thread_name_prefix="aio-sandbox-lock-wait")
        # 锁上服务员可以用一个热键封住每个序列器工人。
        # 因此，在“键”被扣后完成的工作必须使用单独的池:
        # 由服务员提供，使持证人等待
        # 工人自己等待持证人释放钥匙。
        self._acquire_worker_executor = ThreadPoolExecutor(thread_name_prefix="aio-sandbox-owned-worker")
        self._last_activity: dict[str, float] = {}  # sandbox_id - > 最后活
        # 动时间戳暖池:放出沙箱其容器仍在运行。
        # 地图 sandbox_id -> SandboxInfo, release_timestamp.
        # 这里的集装箱可以被迅速回收(没有冷起
        # 动),或者在复制能力被耗尽时被摧毁。
        self._warm_pool: dict[str, tuple[SandboxInfo, float]] = {}
        self._active_sandbox_identity: dict[str, tuple[str, str] | None] = {}
        self._warm_pool_identity: dict[str, tuple[str, str] | None] = {}
        # sandbox_id - > 当核对首次看到它没有租约时运行。
        # 盖茨收养在复苏优待背后(见_adoptable_after_grace.
        self._unowned_since: dict[str, float] = {}
        # 同一程序排除的两分之一，所有权商店排除了同龄人，没有其他东西。
        # `claim()` 财务报告和已审计财务报表 `take()` 两者都通过设计成
        # 功与我们自己的租借 `del:` 对这个过程说不出什么会话。见
        # _reserve_local_teardown / _acquire_epoch.
        self._local_teardown: set[str] = set()
        self._acquire_epoch: dict[str, int] = {}
        self._acquire_epoch_counter = 0
        self._acquire_inflight: dict[str, int] = {}
        self._shutdown_called = False
        # 与 `_shutdown_called` 不同，失败的倒闭从未重新开放入会。
        self._admission_closed = False
        self._cleanup_retry_ids: set[str] = set()
        self._idle_checker_stop = threading.Event()
        self._idle_checker_thread: threading.Thread | None = None
        self._renewal_stop = threading.Event()
        self._renewal_thread: threading.Thread | None = None
        # 跨公司租赁使用的per-instance id 沙箱所有权租赁 #4206.
        self._owner_id = generate_owner_id()

        self._config = self._load_config()
        self._ownership_config = resolve_ownership_config(self._config.get("ownership"), stream_bridge=self._config.get("stream_bridge"))
        self._ownership: SandboxOwnershipStore = make_sandbox_ownership_store(self._ownership_config, owner_id=self._owner_id)
        if not self._ownership.supports_cross_process:
            # 同行们看不到这些租约，因此每个容器都看起
            # 来像孤儿。 说一次，而不是让#4206静静
            # 地重新出现一个从未设定配置的多工人部署。
            logger.warning(
                "Sandbox ownership store cannot coordinate across processes (sandbox.ownership.type: %s). "
                "Safe for a single gateway instance only — multi-worker / load-balanced gateways sharing a "
                "container backend must set sandbox.ownership.type: redis, or peers will adopt and idle-destroy "
                "each other's live sandboxes (#4206).",
                self._ownership_config.type,
            )
        self._backend: SandboxBackend = self._create_backend()

        # 登记册关闭处理器
        atexit.register(self.shutdown)
        self._register_signal_handlers()

        # 核对以往流程生命周期的孤箱
        self._reconcile_orphans()

        # 更新独立于闲置清理:即使闲置收割者被禁用，业主也必
        # 须不断证明自己还活着，或者同伴在租赁失效
        # idle_timeout:0是一个支持的配置后采用活容器。
        self._start_lease_renewal()

        # 启用时启动闲置的检查器
        if self._config.get("idle_timeout", DEFAULT_IDLE_TIMEOUT) > 0:
            self._start_idle_checker()

    @property
    def uses_thread_data_mounts(self) -> bool:
        """Whether thread workspace/uploads/outputs are visible via mounts.

        Local container backends bind-mount the thread data directories, so files
        written by the gateway are already visible when the sandbox starts.
        Remote backends may require explicit file sync. Operators can override
        this detection when gateway and remote sandboxes share the same storage.
        """
        override = self._config.get("thread_data_mounts")
        if override is not None:
            return override
        return isinstance(self._backend, LocalContainerBackend)

    # 工厂方法

    def _create_backend(self) -> SandboxBackend:
        """Create the appropriate backend based on configuration.

        Selection logic (checked in order):
        1. ``provisioner_url`` set → RemoteSandboxBackend (provisioner mode)
              Provisioner dynamically creates Pods + Services in k3s.
        2. Default → LocalContainerBackend (local mode)
              Local provider manages container lifecycle directly (start/stop).
        """
        provisioner_url = self._config.get("provisioner_url")
        if provisioner_url:
            if self.sandbox_network_mode() != "open":
                raise RuntimeError("sandbox.network restricted modes are currently supported only by the local Docker AIO backend")
            logger.info(f"Using remote sandbox backend with provisioner at {provisioner_url}")
            api_key = self._config.get("provisioner_api_key", "")
            return RemoteSandboxBackend(
                provisioner_url=provisioner_url,
                api_key=api_key,
                max_shell_sessions=self._config.get("max_shell_sessions"),
                required_shell_sessions=self._config.get("required_shell_sessions", 0),
            )

        logger.info("Using local container sandbox backend")
        return LocalContainerBackend(
            image=self._config["image"],
            base_port=self._config["port"],
            container_prefix=self._config["container_prefix"],
            config_mounts=self._config["mounts"],
            environment=self._config["environment"],
            network_config=self._config["network"],
            required_shell_sessions=self._config.get("required_shell_sessions", 0),
        )

    # 配置 QQ 配置 QQ

    def _load_config(self) -> dict:
        """Load sandbox configuration from app config."""
        config = get_app_config()
        sandbox_config = config.sandbox

        idle_timeout = getattr(sandbox_config, "idle_timeout", None)
        replicas = getattr(sandbox_config, "replicas", None)
        configured_skills_path = getattr(
            getattr(config, "skills", None),
            "container_path",
            None,
        )
        if not isinstance(configured_skills_path, str):
            configured_skills_path = DEFAULT_SKILLS_CONTAINER_PATH

        # $VARS 内 config.yaml 已经解决 AppConfig.resolve_env_variables;
        # 重新解决将重写一个以美元开头的秘密。
        environment = dict(sandbox_config.environment or {})
        command_timeout = self._positive_float(
            "bash_command_timeout",
            getattr(sandbox_config, "bash_command_timeout", None),
            AioSandbox._DEFAULT_HARD_TIMEOUT,
        )
        max_running_subagents = int(getattr(getattr(config, "subagent_runtime", None), "max_running", 3))
        required_shell_sessions = max_running_subagents + _SHELL_SESSION_HEADROOM
        configured_shell_sessions = environment.get("MAX_SHELL_SESSIONS")
        if configured_shell_sessions is None:
            max_shell_sessions = required_shell_sessions if required_shell_sessions > _AIO_DEFAULT_MAX_SHELL_SESSIONS else None
            if max_shell_sessions is not None:
                environment["MAX_SHELL_SESSIONS"] = str(max_shell_sessions)
        else:
            try:
                max_shell_sessions = int(configured_shell_sessions)
            except (TypeError, ValueError) as exc:
                raise ValueError("sandbox.environment.MAX_SHELL_SESSIONS must be a positive integer") from exc
            if max_shell_sessions < required_shell_sessions:
                raise ValueError(f"sandbox.environment.MAX_SHELL_SESSIONS must be at least subagent_runtime.max_running + {_SHELL_SESSION_HEADROOM} ({required_shell_sessions} for the current configuration)")

        return {
            "image": sandbox_config.image or DEFAULT_IMAGE,
            "port": sandbox_config.port or DEFAULT_PORT,
            "container_prefix": sandbox_config.container_prefix or DEFAULT_CONTAINER_PREFIX,
            "idle_timeout": idle_timeout if idle_timeout is not None else DEFAULT_IDLE_TIMEOUT,
            "command_timeout": command_timeout,
            "replicas": replicas if replicas is not None else DEFAULT_REPLICAS,
            "mounts": sandbox_config.mounts or [],
            "thread_data_mounts": getattr(sandbox_config, "thread_data_mounts", None),
            "environment": environment,
            "max_shell_sessions": max_shell_sessions,
            "required_shell_sessions": required_shell_sessions,
            "network": sandbox_config.network.model_dump(),
            "ownership": getattr(sandbox_config, "ownership", None),
            # 重分流桥表示部署是多连接的，这是所有权
            # 商店必须默认的。读取桥本身的解析器读取的
            # 同一源，而不仅仅是它的env var。
            "stream_bridge": getattr(config, "stream_bridge", None),
            # 动态吊舱管理提供机 URL e.g. http://provisioner:8002.
            "provisioner_url": getattr(sandbox_config, "provisioner_url", None) or "",
            "provisioner_api_key": getattr(sandbox_config, "provisioner_api_key", None) or "",
            "skills_container_path": _normalize_skills_container_path(
                configured_skills_path,
            ),
        }

    def sandbox_network_mode(self) -> str:
        return str(self._config.get("network", {}).get("mode", "open"))

    def sandbox_network_temporary_grant_ttl(self) -> int:
        return int(self._config.get("network", {}).get("temporary_grant_ttl", 300))

    def consume_network_policy_events(self, sandbox_id: str) -> list[dict[str, object]]:
        if not isinstance(self._backend, LocalContainerBackend):
            return []
        return self._backend.consume_network_policy_events(sandbox_id)

    def deny_pending_network_policy_events(self, sandbox_id: str) -> bool:
        if not isinstance(self._backend, LocalContainerBackend):
            return True
        return self._backend.deny_pending_network_policy_events(sandbox_id)

    def decide_network_policy_request(self, sandbox_id: str, request_id: str, decision: str) -> bool:
        if not isinstance(self._backend, LocalContainerBackend):
            return False
        return self._backend.decide_network_policy_request(sandbox_id, request_id, decision)

    # − 交叉所有权租赁

    def _publish_ownership(self, sandbox_id: str) -> None:
        """Take responsibility for *sandbox_id* on the acquire path.

        Takes over from whichever instance served this thread last — the
        container is deterministic per (user, thread), so a turn routing here is
        a legitimate handover. The previous owner's next renewal reports LOST and
        it stops tracking the container without touching it.

        Deliberately **not** fail-open. Swallowing the error and handing the
        sandbox out anyway would leave it unowned while in active use, so a peer
        would see an orphan and reap it — the exact failure this store exists to
        stop. Callers must let this propagate.

        The intent mark is published **before** the round trip, and that ordering
        is the point. ``take()`` makes the takeover durable before it returns —
        on redis the server has committed the SET while the reply is still in
        flight — so bumping the epoch afterwards leaves a window where the store
        already says the container is ours but the guard still reads as though it
        were not. A renewal holding an older ``LOST`` walks straight through it,
        drops the maps, and closes the client this call is about to hand back, so
        acquire returns an id the provider no longer tracks and ``get()`` answers
        ``None``. A guard must become visible no later than the transition it
        guards; the epoch alone cannot, because it can only be written after the
        call that performs the transition returns.

        So the two marks cover the two halves and are both needed: the intent
        mark covers "an acquire is mid-flight", the epoch covers "an acquire
        completed since you decided".

        Raises:
            SandboxBeingDestroyedError: a peer is tearing this container down, so
                it must not be handed to an agent (the destroy → re-acquire race).
            OwnershipBackendError: ownership could not be published.
        """
        with self._lock:
            self._acquire_inflight[sandbox_id] = self._acquire_inflight.get(sandbox_id, 0) + 1
        try:
            if not self._ownership.take(sandbox_id):
                raise SandboxBeingDestroyedError(sandbox_id)
            with self._lock:
                self._acquire_epoch_counter += 1
                self._acquire_epoch[sandbox_id] = self._acquire_epoch_counter
        finally:
            # 计数而非集:为一ID而获取的，由一行锁在
            # 今天进行序列化，所以集会等同——但这是对
            # 一个呼叫器的假设，向上分出两层，如果它
            # 停止了持有，一组会被第一个完成者清除，默
            # 地重开这个窗口。 计数可以去掉这个假设。
            with self._lock:
                remaining = self._acquire_inflight.get(sandbox_id, 0) - 1
                if remaining > 0:
                    self._acquire_inflight[sandbox_id] = remaining
                else:
                    self._acquire_inflight.pop(sandbox_id, None)

    # QQ 相同进程排除( 商店不提供一半) QQ
    #
    # 租赁不包括*peers*: `claim()` 通过设计成功与
    # 我们自己的 `own:` 租赁(即让一个破坏路径声称它已经拥有的
    # 东西), `take()` 也通过设计成功。 因此，在这一进程
    # 的收割者会话——闲置的检查者、续购者、驱逐者——和它自己的购置路
    # 径之间，商店提供**完全没有排斥**每个收割者在外部决定**。
    # `self._lock` (商
    # 店往返不得被锁在每一个获得的商店
    # 的门下),所以每个商店都根据一
    # 个获取的决定行事，可能已经失效。
    #
    #   收获——我们即将停止/放弃，因此没有什么可以促进它:
    #              保留它，并让每一个促进路径都尊重保留，
    #              正如它尊重同伴 `del:` 一样。
    #   忘记了——一个同伴合法拥有它，必须赢得它，所
    #              以，促进是发现的东西:比较我们决定的收购时代。

    def _reserve_local_teardown(self, sandbox_id: str, still_reapable: Callable[[], bool]) -> bool:
        """Reserve *sandbox_id* for teardown by this process.

        ``still_reapable`` is evaluated in the **same** critical section as the
        reservation, so no acquire can slip between the last check and the mark.
        That pairing is the whole point: checking first and marking second is the
        window, not a narrower version of it.

        Consequence, and the one rule a new caller has to know: **the predicate
        runs with ``self._lock`` held**, which is a plain ``Lock``, so a predicate
        that touches the lock — directly, or via a provider method that takes it —
        deadlocks. Predicates must be cheap, non-blocking reads of the maps
        (``sandbox_id in self._warm_pool``, a ``_last_activity`` comparison). The
        constraint is stated rather than engineered around on purpose: making the
        lock reentrant to tolerate it would trade a loud hang for a quiet class of
        re-entrancy bugs everywhere else in this provider.
        """
        with self._lock:
            if sandbox_id in self._local_teardown or not still_reapable():
                return False
            self._local_teardown.add(sandbox_id)
            return True

    def _finish_local_teardown(self, sandbox_id: str) -> None:
        with self._lock:
            self._local_teardown.discard(sandbox_id)

    def _being_torn_down_locally(self, sandbox_id: str) -> bool:
        """Whether a reaper thread in *this* process holds *sandbox_id*.

        Callers must already hold ``self._lock``.
        """
        return sandbox_id in self._local_teardown

    def _acquire_epoch_of(self, sandbox_id: str) -> int:
        """Snapshot the acquire generation, so a stale decision can be detected.

        Bumped only by ``_publish_ownership`` — i.e. exactly when an acquire path
        (re)takes the lease on the way to handing the sandbox to an agent.
        Re-establishing a lapsed lease from ``_refresh_ownership`` deliberately
        does not bump it: nothing was handed out, so a reaper's decision about
        that id is still current.
        """
        with self._lock:
            return self._acquire_epoch.get(sandbox_id, 0)

    def _claim_ownership(self, sandbox_id: str, *, for_destroy: bool = False) -> bool:
        """Take (or refresh) ownership of *sandbox_id*.

        A successful claim is what makes acting on the container safe: while we
        hold the lease a peer's claim fails. With ``for_destroy`` the lease is
        additionally marked as a teardown, which a concurrent acquire-side
        ``take()`` refuses — that is what closes the ownership-check → container-
        stop window the deleted per-sandbox flock guard used to cover.

        Fails closed on a backend error: ownership unknown is treated as
        "not ours" so we neither adopt nor destroy the container.
        """
        try:
            return self._ownership.claim(sandbox_id, for_destroy=for_destroy)
        except OwnershipBackendError as e:
            logger.warning("Sandbox ownership claim failed for %s (treating as not owned): %s", sandbox_id, e)
            return False

    def _release_ownership(self, sandbox_id: str) -> None:
        try:
            self._ownership.release(sandbox_id)
        except OwnershipBackendError as e:
            # 最佳努力:租赁自行到期，因此一次失败
            # 的放出会推迟再利用而不是腐蚀所有权。
            logger.warning("Failed to release sandbox ownership for %s: %s", sandbox_id, e)

    def _refresh_ownership(self, sandbox_id: str) -> bool:
        """Keep holding *sandbox_id*'s lease. False when a peer has taken it.

        A **lapsed** lease is re-established rather than treated as lost: nobody
        holds it, so re-claiming is safe, and this is what keeps a Redis restart
        (which drops every key) from evicting every live sandbox fleet-wide. A
        lease a peer actually holds is never re-taken — that is the #4206 kill.
        """
        try:
            outcome = self._ownership.renew(sandbox_id)
        except OwnershipBackendError as e:
            # 未知， 而非丢失: 保留沙箱并重试下个勾。
            # TTL 仍然限制着真正死去的业主持有租约的时间。
            logger.warning("Could not renew sandbox ownership for %s, will retry: %s", sandbox_id, e)
            return True

        if outcome is RenewOutcome.RENEWED:
            return True
        if outcome is RenewOutcome.LAPSED:
            # 免费: 重新建立。 这是故意的失败打开更新路径， 因此它
            # 不能使用 `_claim_ownership`: 帮助者
            # 将后端错误转换为 False, 用于收录/重新收录呼叫者，
            # 它将这两次往返旅行之间的中断与同行接管合并， 并驱逐一
            # 个直播沙箱。 未知的表示在这里保存和重播， 确切的就是。
            # 当 `renew()` 无法回答时，它就做了。
            try:
                if self._ownership.claim(sandbox_id):
                    logger.info("Re-established a lapsed ownership lease for %s", sandbox_id)
                    return True
            except OwnershipBackendError as e:
                logger.warning("Could not re-establish lapsed lease for %s, will retry: %s", sandbox_id, e)
                return True
            logger.warning("Lapsed ownership lease for %s was taken by a peer", sandbox_id)
            return False
        return False

    @contextlib.contextmanager
    def _held_teardown_lease(self, sandbox_id: str):
        """Keep *sandbox_id*'s teardown marker alive for as long as its stop runs.

        ``claim(..., for_destroy=True)`` writes the ``del:`` marker with the
        ordinary lease TTL, and normal ``renew()`` extends only ``own:`` while
        deliberately reporting a teardown as ``LOST``. Active and unhealthy
        destroy paths drop the sandbox from the maps ``_renew_owned_leases``
        iterates; the warm path keeps its entry visible until the stop succeeds,
        so ``_forget_lost_sandbox`` separately honours ``_local_teardown`` rather
        than misreading our own marker as a peer takeover. Without this heartbeat,
        a container stop that outlived the TTL let the marker lapse, a peer's
        ``take()`` succeeded against the still-running container, and the stop
        landed on the turn that had just been handed it — the very window the
        ``del:`` state exists to close, reopened by its own expiry.

        This is what the per-sandbox ``flock`` used to cover for free: a held lock
        cannot expire. A lease can, so the exclusion has to be held deliberately
        rather than assumed to outlast the work it guards. Reachable without an
        abnormal backend — the config schema permits very short derived TTLs
        (Redis down to 1 ms), so a legal setting can put the TTL below a normal
        container stop, and ``LocalContainerBackend._stop_container`` passes no
        ``timeout`` to ``subprocess.run``, so a wedged daemon blocks unbounded even
        at the default 120s.

        The TTL stays finite on purpose: the heartbeat dies with the process, so a
        destroyer that crashes mid-stop still releases the container one TTL later
        instead of marking it undestroyable forever.

        The final release is the heartbeat's own last act, not the caller's. A
        refresh ``claim`` still in flight when the context exits (the socket
        timeout bounds it, but it can be mid-call) would otherwise land *after* a
        caller-side release and rewrite the ``del:`` marker on a container whose
        stop had already completed — stranding a fresh ``take()`` (or rolling back
        a fresh create) until the TTL. Releasing from inside the heartbeat, after
        its loop has stopped, sequences the release strictly after the last
        refresh, so no claim can follow it.
        """
        stop = threading.Event()

        def beat() -> None:
            interval = self._ownership_config.renewal_interval_seconds
            try:
                while not stop.wait(interval):
                    try:
                        if not self._ownership.claim(sandbox_id, for_destroy=True):
                            # 只有在商店丢失了我们的
                            # 标记 * 和* 同伴
                            # 拿走了
                            # e.g...............
                            # a trace.
                            logger.error(
                                "Lost the teardown exclusion for %s while its container stop was still in flight; a peer may have taken it",
                                sandbox_id,
                            )
                            return
                    except Exception as e:
                        # 目的宽: 升起的刷新不能杀死心跳， 并拖住标记，
                        # 以进行一个可以不带界限的站点。 未知的，
                        # 而不是丢失的， 标记可能仍然在直播中， 而
                        # TTL 则会束缚一个已停止的标记。 重试下一勾。
                        logger.warning("Could not refresh the teardown lease for %s, will retry: %s", sandbox_id, e)
            finally:
                # 最后释放，从心跳本身，所以在清除标记后飞行中刷新就永远
                # 无法运行了。 `release()` 仅放弃了我们自己的
                # 租约，因此如果一个同行把它上方取走，这是安全的禁飞地。
                self._release_ownership(sandbox_id)

        beater = threading.Thread(target=beat, name="sandbox-teardown-lease", daemon=True)
        beater.start()
        try:
            yield
        finally:
            stop.set()
            beater.join(timeout=self._TEARDOWN_JOIN_TIMEOUT_SECONDS)
            if beater.is_alive():
                # 预算包括一个正常的出场时间更新和最后的
                # 发布。 发布是心跳的工作，目前仍在等
                # 待。在这里清除标记会重新开启它所拥有的
                # 准确种族，所以离开它——当它解开屏障
                # 时会话会释放，或者 TTL 会收获它。
                logger.warning(
                    "Teardown heartbeat for %s did not exit within %.1fs; its lease release is deferred to that thread",
                    sandbox_id,
                    self._TEARDOWN_JOIN_TIMEOUT_SECONDS,
                )

    # 启动调节 {}

    def _adoptable_after_grace(self, sandbox_id: str, now: float) -> bool:
        """Whether *sandbox_id* has looked unowned long enough to be a real orphan.

        An absent lease normally proves the owner died and its TTL ran out. But
        the store can lose every key while every owner is alive and serving — a
        Redis restart without persistence, or eviction under ``maxmemory``
        pressure. ``_refresh_ownership`` already refuses to read that as
        abandonment (``LAPSED`` is re-established, not surrendered). Reading the
        same signal as "orphan, adopt" here would contradict it on the other
        path: whoever reconciles first would adopt every live container in the
        window before its owner's next renewal tick, that owner's renewal would
        then report ``LOST``, and it would drop a sandbox it is actively serving
        for the adopter to idle-destroy — #4206 through the back door.

        Waiting one full lease TTL rebuilds the delay the state loss erased. A
        live owner republishes within one renewal interval, which is shorter than
        the TTL by construction (``ttl_multiplier >= 2``), so only a container
        whose owner is really gone stays unowned across the whole grace.
        """
        if not self._ownership.supports_cross_process:
            # 没有任何同伴能持有租赁权，这家商店会给我们展示，
            # 所以一个没有所有权的集装箱不能成为活的同伴的，它
            # 来自这个过程的死生周期。 单人部署会保持即时清理，
            # 而且无论怎样，一个多工人的恩典也帮不了这个商店:
            # 同伴们对彼此的租借来说是隐形的，无论有没有这种租借。
            return True

        try:
            current_owner = self._ownership.owner(sandbox_id)
        except OwnershipBackendError as e:
            # 未知， 不自由:失败时拒绝访问， 与_claim_ownership相同。
            logger.warning("Could not read sandbox ownership for %s during reconciliation (deferring adoption): %s", sandbox_id, e)
            return False

        if current_owner is not None:
            # 拥有 — — 由同伴拥有，或已经拥有我们。 无论
            # 哪种方式，都不是孤儿，一个活的主人重新获得，都
            # 必须重新开始恩惠，而不是让一个被困在租房后死去。
            self._unowned_since.pop(sandbox_id, None)
            return False

        first_seen = self._unowned_since.setdefault(sandbox_id, now)
        return now - first_seen >= compute_lease_ttl(self._ownership_config)

    def _replace_incompatible_sandbox(self, info: SandboxInfo, now: float) -> bool:
        """Destroy an incompatible sandbox only after both ownership fences.

        Backends report policy mismatches through ``SandboxInfo`` without
        mutating Docker state. That is essential during rolling upgrades: an
        older Gateway may still be serving the container under a live lease.
        Replacement is therefore an orphan-reconciliation operation, not a
        discovery side effect. The recovery grace protects against ownership
        store state loss, the teardown lease excludes peers, and the local
        reservation excludes this provider's own acquire/reaper paths.
        """
        if not info.requires_replacement:
            return False
        if not self._adoptable_after_grace(info.sandbox_id, now):
            return False
        if not self._reserve_local_teardown(
            info.sandbox_id,
            lambda: info.sandbox_id not in self._sandboxes and info.sandbox_id not in self._sandbox_infos and info.sandbox_id not in self._warm_pool,
        ):
            return False

        try:
            if not self._claim_ownership(info.sandbox_id, for_destroy=True):
                return False
            try:
                with self._held_teardown_lease(info.sandbox_id):
                    self._backend.destroy(info)
            except Exception as e:
                logger.warning("Failed to replace sandbox %s with incompatible provisioning policy: %s", info.sandbox_id, e)
                return False
            self._unowned_since.pop(info.sandbox_id, None)
            logger.info("Removed orphaned sandbox %s with incompatible provisioning policy", info.sandbox_id)
            return True
        finally:
            self._finish_local_teardown(info.sandbox_id)

    def _reconcile_orphans(self) -> None:
        """Reconcile orphaned containers left by previous process lifecycles.

        On startup (and periodically from the idle checker), enumerate running
        containers matching our prefix and adopt **true orphans** into the warm
        pool.  A container is only adopted when this instance can claim its
        ownership lease — so multi-instance gateways cannot adopt and later
        idle-destroy a peer's live sandbox (#4206).

        Adopted orphans get a fresh warm-pool timestamp; the idle checker then
        destroys them if nobody re-acquires within ``idle_timeout``.  That still
        cleans containers left by a crashed process once its lease expires.

        An unowned container is not adopted on sight — it must stay unowned for a
        recovery grace first, so a store that lost its state cannot be mistaken
        for a fleet of dead owners (see ``_adoptable_after_grace``).
        """
        try:
            running = self._backend.list_running()
        except Exception as e:
            logger.warning(f"Failed to enumerate running containers during startup reconciliation: {e}")
            return

        # 忘记已不存在的容器的宽限期器， 因此一个长寿
        # 命的实例不会在每个被销毁的容器中累积一个条目。
        # 在空列表返回之前运行， 从而也排出水去。
        running_ids = {info.sandbox_id for info in running}
        self._unowned_since = {sid: seen for sid, seen in self._unowned_since.items() if sid in running_ids}

        if not running:
            return

        current_time = time.time()
        adopted = 0
        replaced = 0
        skipped_live = 0
        deferred = 0

        for info in running:
            if self._quarantine_store().contains(info):
                info.requires_replacement = True
            age = current_time - info.created_at if info.created_at > 0 else float("inf")
            if info.requires_replacement:
                if self._replace_incompatible_sandbox(info, current_time):
                    replaced += 1
                else:
                    deferred += 1
                    logger.debug(
                        "Deferring replacement of container %s during reconciliation: owned, locally tracked, or not yet past the recovery grace",
                        info.sandbox_id,
                    )
                continue

            if not self._adoptable_after_grace(info.sandbox_id, current_time):
                deferred += 1
                logger.debug("Deferring container %s during reconciliation: owned, or not yet past the recovery grace", info.sandbox_id)
                continue

            # 第二点:成功的主张证明集装箱不是同级的，而
            # 是锁住同级的，它只说“我们”——它通过设计
            # 成功地违反了我们自己的租约——所以它不能取代
            # 下面的当地拆分检查。 上面的恩典同样是一个
            # 先决条件，而不是替代。只有主张是原子性的。
            if not self._claim_ownership(info.sandbox_id):
                skipped_live += 1
                logger.debug("Skipping container %s during reconciliation: owned by another instance", info.sandbox_id)
                continue

            # 每容器单锁取用:原子验收并插入。
            # 避免在"已跟踪到"的检查和"温暖池"
            # 插入之间设置一 TOCTOU 窗口。
            with self._lock:
                if info.sandbox_id in self._sandboxes or info.sandbox_id in self._warm_pool:
                    continue
                if self._being_torn_down_locally(info.sandbox_id):
                    # 收养是一种促进，因此它需要与其他三个相
                    # 同的保留检查。 这里被撕开的容器没有
                    # 轨迹，仍在运行，这正是这个循环所采用的
                    # 形状——而且要求和恩典都没有排除它。
                    # `memory`, 宽度被彻底跳过。
                    # (
                    # `supports_cross_process = False`
                    # 将一个
                    # 容器停放在暖水池的岸上,
                    deferred += 1
                    logger.debug("Deferring container %s during reconciliation: this instance is tearing it down", info.sandbox_id)
                    continue
                self._warm_pool[info.sandbox_id] = (info, time.monotonic())
                self._warm_pool_identity[info.sandbox_id] = None
            self._unowned_since.pop(info.sandbox_id, None)
            adopted += 1
            logger.info(f"Adopted container {info.sandbox_id} into warm pool (age: {age:.0f}s)")

        logger.info(
            "Startup reconciliation complete: %s adopted into warm pool, %s incompatible orphan(s) replaced, %s skipped (live peer ownership), %s deferred (owned, locally tracked, or within recovery grace), %s total found",
            adopted,
            replaced,
            skipped_live,
            deferred,
            len(running),
        )

    # 确定性 ID ─────────────────────────────────────────────────

    @staticmethod
    def _effective_acquire_user_id(user_id: str | None) -> str:
        return user_id or get_effective_user_id()

    @staticmethod
    def _thread_key(thread_id: str, user_id: str) -> tuple[str, str]:
        return (user_id, thread_id)

    @staticmethod
    def _deterministic_sandbox_id(thread_id: str, user_id: str) -> str:
        """Generate a deterministic sandbox ID from user/thread scope.

        Includes user_id so a previously-created default-bucket sandbox cannot be
        reused for an auth/channel run that should mount a user-scoped bucket.

        During a mixed-version rollout, older 8-character containers are not
        reused under the new 16-character identity. They remain eligible for
        normal orphan cleanup while the first new-version acquire cold-starts.
        """
        return derive_sandbox_scope_token(user_id=user_id, thread_id=thread_id)

    @staticmethod
    def _thread_skill_projection_active(thread_id: str, user_id: str) -> bool:
        return get_paths().thread_skills_view_dir(thread_id, user_id=user_id).exists()

    @staticmethod
    def _policy_scoped_sandbox_id(
        thread_id: str,
        user_id: str,
        skills_container_path: str,
    ) -> str:
        """Return a root-aware domain-separated identity for a policy sandbox."""
        normalized_root = _normalize_skills_container_path(skills_container_path)
        seed = b"agent-skills-v2\0" + user_id.encode() + b"\0" + thread_id.encode() + b"\0" + normalized_root.encode()
        return hashlib.sha256(seed).hexdigest()[:16]

    @staticmethod
    def _custom_root_sandbox_id(
        thread_id: str,
        user_id: str,
        skills_container_path: str,
    ) -> str:
        """Return an identity for a shared-view sandbox at a custom root."""
        normalized_root = _normalize_skills_container_path(skills_container_path)
        seed = b"skills-root-v1\0" + user_id.encode() + b"\0" + thread_id.encode() + b"\0" + normalized_root.encode()
        return hashlib.sha256(seed).hexdigest()[:16]

    def _assert_active_identity_available_locked(
        self,
        sandbox_id: str,
        requested_key: tuple[str, str],
    ) -> None:
        """Fail closed if an active truncated ID belongs to another identity."""
        if sandbox_id not in self._sandboxes and sandbox_id not in self._sandbox_infos:
            return

        stored_key = self._active_sandbox_identity.get(sandbox_id)
        if stored_key is None:
            matching_keys = [key for key, mapped_id in self._thread_sandboxes.items() if mapped_id == sandbox_id]
            if len(matching_keys) == 1:
                stored_key = matching_keys[0]
        if stored_key != requested_key:
            raise SandboxIdentityCollisionError(sandbox_id, stored_key, requested_key)

    def _assert_warm_identity_available_locked(
        self,
        sandbox_id: str,
        requested_key: tuple[str, str],
    ) -> None:
        """Fail closed if a warm ID changed tenants during an acquire."""
        if sandbox_id not in self._warm_pool:
            return
        # 启动通过录入的条目在第一次恢复之前身份不明。
        stored_key = self._warm_pool_identity.get(sandbox_id)
        if stored_key is not None and stored_key != requested_key:
            raise SandboxIdentityCollisionError(sandbox_id, stored_key, requested_key)

    # ── 挂载辅助函数 ──

    def _get_extra_mounts(self, thread_id: str | None, *, user_id: str | None = None) -> list[tuple[str, str, bool]]:
        """Collect all extra mounts for a sandbox (thread-specific + skills)."""
        mounts: list[tuple[str, str, bool]] = []
        skills_container_path = self._configured_skills_container_path()

        if thread_id:
            mounts.extend(self._get_thread_mounts(thread_id, user_id=user_id))
            logger.info(f"Adding thread mounts for thread {thread_id}: {mounts}")

        skills_mounts = self._get_skills_mounts(
            thread_id,
            user_id=user_id,
            skills_container_path=skills_container_path,
        )
        if skills_mounts:
            mounts.extend(skills_mounts)
            logger.info(f"Adding skills mounts: {skills_mounts}")

        effective_user_id = self._effective_acquire_user_id(user_id)
        thread_projection_active = bool(
            thread_id
            and self._thread_skill_projection_active(
                thread_id,
                effective_user_id,
            )
        )
        user_skill_mounts = (
            []
            if thread_projection_active
            else self._get_user_skill_mounts(
                user_id=user_id,
                skills_container_path=skills_container_path,
            )
        )
        if user_skill_mounts:
            mounts.extend(user_skill_mounts)
            logger.info(f"Adding user skill mounts: {user_skill_mounts}")

        lark_cli_mounts = self._get_lark_cli_runtime_mounts(user_id=user_id)
        if lark_cli_mounts:
            mounts.extend(lark_cli_mounts)
            logger.info(f"Adding Lark CLI runtime mounts: {lark_cli_mounts}")

        return self._dedupe_mounts_by_container_path(mounts)

    def _local_config_mount_exclusion_root(
        self,
        thread_id: str | None,
        *,
        user_id: str,
    ) -> str | None:
        """Return the skills subtree owned by a policy-scoped local sandbox."""
        if not isinstance(self._backend, LocalContainerBackend) or not thread_id:
            return None
        if not self._thread_skill_projection_active(thread_id, user_id):
            return None
        return self._configured_skills_container_path()

    def _configured_skills_container_path(self) -> str:
        """Return the provider-startup skills root used by IDs and mounts."""
        # 少数挂载帮助呼叫者有意构建一个未初始化提供
        # 方。 生产实例总是使用启动快照，而狭义相
        # 容路径则会以懒惰的方式装入相同的被验证值。
        config = getattr(self, "_config", None)
        if not isinstance(config, dict):
            config = self._load_config()
        return _normalize_skills_container_path(
            config.get(
                "skills_container_path",
                DEFAULT_SKILLS_CONTAINER_PATH,
            )
        )

    @staticmethod
    def _dedupe_mounts_by_container_path(mounts: list[tuple[str, str, bool]]) -> list[tuple[str, str, bool]]:
        """Keep the first mount for each container path.

        Duplicate container paths are rejected by the provisioner and can also
        fail local Docker creation. The earlier mount wins because mount helpers
        are appended in priority order: thread data, skill roots, integration
        skill roots, then integration runtimes/credentials.
        """
        seen: set[str] = set()
        deduped: list[tuple[str, str, bool]] = []
        for host_path, container_path, read_only in mounts:
            if container_path in seen:
                logger.warning(
                    "Skipping duplicate sandbox mount for container path %s from host %s",
                    container_path,
                    host_path,
                )
                continue
            seen.add(container_path)
            deduped.append((host_path, container_path, read_only))
        return deduped

    @staticmethod
    def _get_thread_mounts(thread_id: str, *, user_id: str | None = None) -> list[tuple[str, str, bool]]:
        """Get volume mounts for a thread's data directories.

        Creates directories if they don't exist (lazy initialization).
        Mount sources use host_base_dir so that when running inside Docker with a
        mounted Docker socket (DooD), the host Docker daemon can resolve the paths.
        """
        paths = get_paths()
        effective_user_id = AioSandboxProvider._effective_acquire_user_id(user_id)
        paths.ensure_thread_dirs(thread_id, user_id=effective_user_id)

        return [
            (paths.host_sandbox_work_dir(thread_id, user_id=effective_user_id), f"{VIRTUAL_PATH_PREFIX}/workspace", False),
            (paths.host_sandbox_uploads_dir(thread_id, user_id=effective_user_id), f"{VIRTUAL_PATH_PREFIX}/uploads", False),
            (paths.host_sandbox_outputs_dir(thread_id, user_id=effective_user_id), f"{VIRTUAL_PATH_PREFIX}/outputs", False),
            # ACP 工作空间: 只读内部沙箱(领导智能体读取结果;
            # , ACP 子进程从主机侧写出，而不是从容器内写出).
            (paths.host_acp_workspace_dir(thread_id, user_id=effective_user_id), "/mnt/acp-workspace", True),
        ]

    @staticmethod
    def _get_skills_mounts(
        thread_id: str | None = None,
        *,
        user_id: str | None = None,
        skills_container_path: str | None = None,
    ) -> list[tuple[str, str, bool]]:
        """Get skills directory mount configurations for three-way skills layout.

        Mirrors ``LocalSandboxProvider._build_thread_path_mappings`` for AIO
        sandboxes: public, per-user custom, and legacy (pre-migration
        global-custom) skills are mounted to separate container subdirectories so
        that ``Skill.get_container_path()`` category-aware paths resolve
        correctly inside the sandbox.

        Mount sources use ``DEER_FLOW_HOST_BASE_DIR`` when running inside
        Docker (DooD) so the host Docker daemon can resolve the projection
        paths.
        """
        mounts: list[tuple[str, str, bool]] = []
        try:
            config = get_app_config()
            container_path = _normalize_skills_container_path(skills_container_path or config.skills.container_path)
            effective_user_id = AioSandboxProvider._effective_acquire_user_id(user_id)
            paths = get_paths()
            host_base_dir = str(paths.host_base_dir)

            if thread_id and AioSandboxProvider._thread_skill_projection_active(
                thread_id,
                effective_user_id,
            ):
                host_root = paths.host_thread_skills_view_dir(
                    thread_id,
                    user_id=effective_user_id,
                )
                return [
                    (
                        join_host_path(host_root, category.value),
                        f"{container_path}/{category.value}",
                        True,
                    )
                    for category in SkillCategory
                ]

            AioSandboxProvider._ensure_skills_projection(effective_user_id)

            # 1. 公共技能:全球，只读——静态，人人共享会话
            mounts.append(
                (
                    join_host_path(host_base_dir, "skills_view", "public"),
                    f"{container_path}/public",
                    True,
                )
            )

            # 2. 用户自定义技能:只读，每行/每用户
            host_user_custom = join_host_path(
                host_base_dir,
                "users",
                effective_user_id,
                "skills_view",
                "custom",
            )
            mounts.append(
                (
                    host_user_custom,
                    f"{container_path}/custom",
                    True,
                )
            )

            # 3. 遗留的能见度通过投影内容编码。 即使目
            # 录为空， 也要保持挂载稳定， 因此以后
            # 的状态变化可以显示， 而不重创建沙箱。
            mounts.append(
                (
                    join_host_path(host_base_dir, "users", effective_user_id, "skills_view", "legacy"),
                    f"{container_path}/legacy",
                    True,
                )
            )
        except Exception as e:
            logger.warning("Could not setup skills mounts: %s", e)

        return mounts

    @staticmethod
    def _ensure_skills_projection(user_id: str):
        """Best-effort: a projection failure must not fail sandbox acquire.

        Called directly (for its side effect) from ``_acquire_internal`` /
        ``_acquire_internal_async`` outside any try/except, as well as from
        within ``_get_skills_mounts``'s own guarded block — swallowing here
        keeps both call sites safe without duplicating the guard.
        """
        from deerflow.skills.projection import ensure_skill_projections
        from deerflow.skills.storage import get_or_new_user_skill_storage

        try:
            storage = get_or_new_user_skill_storage(user_id, app_config=get_app_config())
            return ensure_skill_projections(storage)
        except Exception as exc:
            logger.warning("Could not ensure skills projection for user %s: %s", user_id, exc, exc_info=True)
            return None

    @staticmethod
    def _get_user_skill_mounts(
        *,
        user_id: str | None = None,
        skills_container_path: str | None = None,
    ) -> list[tuple[str, str, bool]]:
        """Mount enabled managed integration skills into AIO sandboxes.

        Per-user custom skills are already mounted by ``_get_skills_mounts``.
        Integration packages are shared, but their enabled state is per-user, so
        this helper mounts the user's projection instead of the raw shared root.
        """
        try:
            config = get_app_config()
            paths = get_paths()
            resolved_skills_container_path = _normalize_skills_container_path(skills_container_path or config.skills.container_path)
            effective_user_id = AioSandboxProvider._effective_acquire_user_id(user_id)
            AioSandboxProvider._ensure_skills_projection(effective_user_id)
            return [
                (
                    join_host_path(
                        str(paths.host_base_dir),
                        "users",
                        effective_user_id,
                        "skills_view",
                        "integrations",
                    ),
                    f"{resolved_skills_container_path}/integrations",
                    True,
                ),
            ]
        except Exception as e:
            logger.warning(f"Could not setup user skill mounts: {e}")
            return []

    @staticmethod
    def _lark_integration_active(user_id: str | None = None) -> bool:
        """Whether the managed Lark skill pack is installed for this user.

        Drives whether a sandbox requests the lark-cli runtime (init container /
        Gateway-download mount). Independent of whether a local ``sandbox-cli``
        dir exists, so remote/K8s can opt in without a Gateway-side download.
        """
        try:
            effective_user_id = AioSandboxProvider._effective_acquire_user_id(user_id)
            return lark_skills_installed(effective_user_id)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(f"Could not determine Lark integration state: {e}")
            return False

    @staticmethod
    def _lark_broker_active(user_id: str | None = None, *, observed_mode: bool | None = None) -> bool:
        """Whether this user's sandbox should use the lark-cli broker (Pattern B).

        True only when the Lark pack is installed AND the remote provisioner
        reports a configured broker image. When true, the provisioner keeps the
        credentials in a sidecar and the sandbox gets only a shim, so the
        Gateway-side credential-mount overlay must not run either.
        """
        if not AioSandboxProvider._lark_integration_active(user_id):
            return False
        from deerflow.integrations.lark_cli import sandbox_lark_broker_active

        return sandbox_lark_broker_active(observed_mode=observed_mode) if observed_mode is not None else sandbox_lark_broker_active()

    def _quarantine_store(self) -> SandboxQuarantine:
        store = getattr(self, "_quarantine", None)
        if store is None:
            scope = (self._config.get("provisioner_url") or "").rstrip("/") or f"local:{self._config.get('container_prefix', DEFAULT_CONTAINER_PREFIX)}"
            store = SandboxQuarantine(get_paths().base_dir / "sandbox-quarantine", scope)
            self._quarantine = store
        return store

    def _check_sandbox_reuse_policy(self, info: SandboxInfo, user_id: str) -> None:
        if self._quarantine_store().contains(info):
            info.requires_replacement = True
        if info.requires_replacement:
            return
        if isinstance(self._backend, RemoteSandboxBackend) and self._lark_integration_active(user_id):
            # 未知不是漂移的证据。 较老的提供方也不
            # 能创建经认证的替换， 因此拒绝承认而
            # 不破坏用户的现有运行时或检测部署模式。
            if info.lark_cli_broker is None:
                raise SandboxBrokerModeUnverifiedError(info.sandbox_id)
            # 矛盾的波德观察绕过缓存，在决定
            # 更换之前与其他工人分享一个刷新。
            try:
                required_broker = self._lark_broker_active(user_id, observed_mode=info.lark_cli_broker)
            except LarkBrokerCapabilityUnknownError:
                # Pod 自己的证明决定了它如何执行 lark-cli,
                # 以及使用被证明模式的行刑。 无法
                # 部署的级别探测器只会延迟漂移探测( 替换 );
                # 它不能否认对一个健康运行时模式的再利用。
                # 一旦探测器恢复，漂移检查会每晚重新运行一次。
                logger.warning(
                    "Lark broker capability probe unavailable; reusing sandbox %s with its attested mode %s",
                    info.sandbox_id,
                    info.lark_cli_broker,
                )
                return
            if info.lark_cli_broker is not required_broker:
                info.requires_replacement = True

    @staticmethod
    def _get_lark_cli_runtime_mounts(*, user_id: str | None = None) -> list[tuple[str, str, bool]]:
        """Mount the per-user lark-cli config/data dirs used by Settings auth.

        Settings endpoints run ``lark-cli`` on the Gateway with
        ``LARKSUITE_CLI_CONFIG_DIR`` / ``DATA_DIR`` pointing at
        ``users/{user}/integrations/lark-cli``. Agent conversations run
        ``lark-cli`` inside the sandbox, so those same directories must be
        mounted into the container or the CLI sees a separate unauthenticated
        profile.

        The ``config`` dir holds the long-lived Lark ``appSecret`` (written by
        ``lark-cli config init`` on the Gateway, never in-sandbox), so it is
        mounted **read-only**: sandbox processes only need to read it, and a
        read-only bind stops a compromised agent from tampering with or
        replacing the app credentials. Newer ``lark-cli`` versions coordinate
        API calls through ``config/locks``, so that empty subdirectory is
        over-mounted writable without exposing the rest of ``config`` to
        writes. The ``data`` dir holds refreshable OAuth tokens that
        ``lark-cli auth`` updates in-sandbox, so it stays writable.
        This is defense-in-depth only — both dirs remain readable to arbitrary
        sandbox processes until the auth-proxy follow-up (issue #4338) lands.
        See the sandbox trust-boundary note in ``backend/AGENTS.md``.
        """
        try:
            paths = get_paths()
            effective_user_id = AioSandboxProvider._effective_acquire_user_id(user_id)
            ensure_lark_cli_credential_tree(effective_user_id, paths=paths)
            config_dir = paths.host_user_integration_config_dir(effective_user_id, LARK_CLI_INTEGRATION_ID)
            mounts = [
                (config_dir, LARK_CLI_SANDBOX_CONFIG_DIR, True),
                (join_host_path(config_dir, "locks"), LARK_CLI_SANDBOX_LOCKS_DIR, False),
                (paths.host_user_integration_data_dir(effective_user_id, LARK_CLI_INTEGRATION_ID), LARK_CLI_SANDBOX_DATA_DIR, False),
            ]
            runtime_dir = paths.base_dir / "integrations" / LARK_CLI_INTEGRATION_ID / "sandbox-cli"
            if runtime_dir.is_dir():
                mounts.append(
                    (
                        join_host_path(str(paths.host_base_dir), "integrations", LARK_CLI_INTEGRATION_ID, "sandbox-cli"),
                        LARK_CLI_SANDBOX_RUNTIME_DIR,
                        True,
                    )
                )
            return mounts
        except Exception as e:
            logger.warning(f"Could not setup Lark CLI runtime mounts: {e}")
            return []

    # 时间超时管理

    def _cleanup_idle_resources(self, idle_timeout: float) -> None:
        """Clean AIO resources idle longer than ``idle_timeout`` seconds."""
        # 取出自启动以来到期的同级租约(崩溃路径)的集装箱。
        self._reconcile_orphans()
        self._cleanup_idle_sandboxes(idle_timeout)

    # 所有权租赁续期

    def _start_lease_renewal(self) -> None:
        """Start the daemon thread that keeps this instance's leases alive.

        Deliberately not folded into the idle checker: that thread only starts
        when ``idle_timeout > 0``, so renewal riding on it silently stopped for
        ``idle_timeout: 0`` deployments — a supported config ("keep warm VMs
        until shutdown") — letting every lease lapse and reopening #4206 one TTL
        later. Liveness and reaping must not share a switch.
        """
        if self._renewal_thread is not None and self._renewal_thread.is_alive():
            return

        self._renewal_stop.clear()
        self._renewal_thread = threading.Thread(
            target=self._lease_renewal_loop,
            name="sandbox-lease-renewal",
            daemon=True,
        )
        self._renewal_thread.start()
        logger.info(
            "Started sandbox ownership renewal thread (interval: %.1fs, ttl: %.1fs)",
            self._ownership_config.renewal_interval_seconds,
            self._ownership_config.renewal_interval_seconds * self._ownership_config.ttl_multiplier,
        )

    def _stop_lease_renewal(self) -> None:
        self._renewal_stop.set()
        thread = self._renewal_thread
        if thread is None or thread is threading.current_thread():
            return
        if thread.is_alive():
            thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("Sandbox lease-renewal thread is still running after stop timeout")

    def _lease_renewal_loop(self) -> None:
        interval = self._ownership_config.renewal_interval_seconds
        while not self._renewal_stop.wait(interval):
            try:
                self._renew_owned_leases()
            except Exception:
                logger.exception("Error in sandbox ownership renewal loop")

    def _renew_owned_leases(self) -> None:
        """Renew every container this instance believes it owns.

        Covers warm entries as well as active ones: a warm container is still
        ours (we hold it for fast reclaim), so letting its lease lapse would let
        a peer adopt a container we are about to hand back to its thread.

        Only a lease a **peer** now holds means the container is no longer ours;
        a lapsed one is re-established (see ``_refresh_ownership``). Conflating
        the two would evict every live sandbox on this instance the first time
        the store lost its state.
        """
        with self._lock:
            owned_ids = list(self._sandboxes.keys()) + list(self._warm_pool.keys())

        for sandbox_id in owned_ids:
            # 转会前的快照:到时 `renew()` 答
            # LOST, 在这个过程中的获取可能已经收回了租
            # 约并提升了id, 答案是当时我们持有的租约。
            epoch = self._acquire_epoch_of(sandbox_id)
            if not self._refresh_ownership(sandbox_id):
                logger.warning("Lost sandbox ownership lease for %s; dropping it from this instance", sandbox_id)
                self._forget_lost_sandbox(sandbox_id, expected_epoch=epoch)

    def _forget_lost_sandbox(self, sandbox_id: str, *, expected_epoch: int | None = None) -> None:
        """Drop a sandbox whose lease we no longer hold, without touching the container.

        The container now belongs to whichever instance holds the lease, so
        stopping it here would be the very cross-instance kill this store exists
        to prevent. Only our host-side handle goes away.

        ``expected_epoch`` guards callers whose "we lost it" decision came from a
        store round trip made outside the lock. An acquire **mid-flight** counts
        too: its ``take()`` can already have made the takeover durable while the
        epoch is still unwritten, so the epoch alone would let a stale decision
        through (see ``_publish_ownership``). An acquire that re-took the lease
        in that window has already handed the sandbox to a turn — and, on the
        reuse path, handed out the *same* tracked client, so no object-identity
        check would notice. Dropping it then closes a client mid-turn and leaves
        the agent holding an id whose tool calls fail until the next turn.
        """
        with self._lock:
            # 温性地撕裂会故意保持其进入的可见性，直到后端停止
            # 成功。 其自有 `del:` 标记会 `renew()`
            # 报告 LOST,但这不是同行接管，决不能
            # 弹出所保留的输入——特别是当停止失败而容器仍然活下
            # 来进行重试/重取时。 撕裂路径在成功时将其移除。
            if sandbox_id in self._local_teardown:
                logger.debug("Not dropping sandbox %s: this instance is tearing it down", sandbox_id)
                return
            # 飞行中检查是故意的，但以 `expected_epoch`
            # 为条件。 今天的无时代召机员(两个
            # `SandboxBeingDestroyedError` 处理者)不能与同一种
            # ID的出版相冲突—— `_publish_ownership`
            # 在他们运行时已经清除了标记，为一种ID获得的标记是:
            # 由每行键锁所串接的——所以这不会改变当前
            # 的行为。这里是因为“没有时代提供”读作“
            # 根本没有警卫”是危险的原始人下一个呼叫者
            # 如何被写出。现在获得的ID绝不能被丢出。
            if sandbox_id in self._acquire_inflight:
                logger.info("Not dropping sandbox %s: an acquire is publishing ownership for it", sandbox_id)
                return
            if expected_epoch is not None and self._acquire_epoch.get(sandbox_id, 0) != expected_epoch:
                logger.info("Not dropping sandbox %s: this instance re-acquired it after the lease check", sandbox_id)
                return

            sandbox = self._sandboxes.pop(sandbox_id, None)
            self._sandbox_infos.pop(sandbox_id, None)
            self._active_sandbox_identity.pop(sandbox_id, None)
            self._last_activity.pop(sandbox_id, None)
            self._warm_pool.pop(sandbox_id, None)
            self._warm_pool_identity.pop(sandbox_id, None)
            self._acquire_epoch.pop(sandbox_id, None)
            for key, mapped_id in list(self._thread_sandboxes.items()):
                if mapped_id == sandbox_id:
                    del self._thread_sandboxes[key]

        # 关闭主机侧 HTTP 客户端，我们正丢下
        # #2872;集装箱本身为新所有人而留置。
        if sandbox is not None:
            try:
                sandbox.close()
            except Exception as e:
                logger.warning(f"Error closing sandbox {sandbox_id} after losing its lease: {e}")

    def _cleanup_idle_sandboxes(self, idle_timeout: float) -> None:
        current_time = time.monotonic()
        active_to_destroy = []

        with self._lock:
            # 活动沙箱:通过_last_activity跟踪
            for sandbox_id, last_activity in self._last_activity.items():
                idle_duration = current_time - last_activity
                if idle_duration > idle_timeout:
                    active_to_destroy.append(sandbox_id)
                    logger.info(f"Sandbox {sandbox_id} idle for {idle_duration:.1f}s, marking for destroy")

        # 销毁活性沙箱(在行动前重新核实仍然闲置).
        #
        # 重新核实必须在与拆卸保留书相同的关键部分进行，这就是
        # 为什么它被交给 `_destroy_tracked`
        # 作为上游而不是在这里运行。 检查这里并摧毁之后留下了
        # 一个窗口 — — 由这个 PR 从几个指令拓宽到商店的
        # 往返，因为 `destroy()` 现在声称拥有它。
        # 无人跟踪——转弯后，沙箱重新
        # 获得，然后其集装箱被停在下面。
        def still_idle(sandbox_id: str) -> bool:
            last_activity = self._last_activity.get(sandbox_id)
            if last_activity is None:
                # 已被其它路径释放或被破坏——跳过。
                logger.info(f"Sandbox {sandbox_id} already gone before idle destroy, skipping")
                return False
            if (time.monotonic() - last_activity) < idle_timeout:
                # 自快照后重新获得(更新活动)——跳出。
                logger.info(f"Sandbox {sandbox_id} was re-acquired before idle destroy, skipping")
                return False
            return True

        for sandbox_id in active_to_destroy:
            try:
                logger.info(f"Destroying idle sandbox {sandbox_id}")
                self._destroy_tracked(sandbox_id, still_reapable=lambda sid=sandbox_id: still_idle(sid))
            except Exception as e:
                logger.error(f"Failed to destroy idle sandbox {sandbox_id}: {e}")

        self._reap_expired_warm(idle_timeout)

    def _reap_expired_warm(self, idle_timeout: float | None = None) -> None:
        """Destroy warm entries older than ``idle_timeout``, never a peer's live container."""
        timeout = float(self._config.get("idle_timeout", DEFAULT_IDLE_TIMEOUT) if idle_timeout is None else idle_timeout)
        if timeout <= 0:
            return

        now = time.monotonic()
        expired: list[tuple[str, SandboxInfo]] = []
        with self._lock:
            for sandbox_id, (entry, timestamp) in self._warm_pool.items():
                if now - timestamp > timeout:
                    expired.append((sandbox_id, entry))

        # 只要我们知道暖水池确实要消失，就从暖水池上掉入一粒。
        # 弹出会先在被拒绝或无法回答的声称上丢失容器:仍
        # 然运行，不再被任何人跟踪。 推迟的流行是需要保留
        # 的原因 — — 整个站点的入口保持可见度
        # `_reclaim_warm_pool_sandbox`。
        for sandbox_id, entry in expired:
            self._destroy_warm_entry(sandbox_id, entry, reason="idle_timeout", still_reapable=lambda sid=sandbox_id: sid in self._warm_pool)

    def _evict_oldest_warm(self) -> str | None:
        """Evict the oldest warm entry this instance still owns."""
        with self._lock:
            if not self._warm_pool:
                return None
            # 锁下最古老的一号快照。所有权在
            # 锁外解决，因为索赔可以是网络往
            # 返，提供方锁护每条获得的路径。
            candidates = [(sandbox_id, entry) for sandbox_id, (entry, _) in sorted(self._warm_pool.items(), key=lambda item: item[1][1])]

        for sandbox_id, entry in candidates:
            # “仍然在暖池里?” 是否可收割的支票， 它必须
            # 运行在与保留区相同的关键部分中—— 检查这里和保
            # 留后， 正好是窗外的回收滑道。
            # `_destroy_warm_entry` 两者都在一个锁下。
            if not self._destroy_warm_entry(sandbox_id, entry, reason="replica_enforcement", still_reapable=lambda sid=sandbox_id: sid in self._warm_pool):
                continue
            return sandbox_id

        return None

    # ── 信号处理 ──

    def _register_signal_handlers(self) -> None:
        """Register signal handlers for graceful shutdown.

        Handles SIGTERM, SIGINT, and SIGHUP (terminal close) to ensure
        sandbox containers are cleaned up even when the user closes the terminal.
        A host that owns sandbox shutdown (the Gateway lifespan) keeps SIGTERM
        and SIGINT: it drains in-flight runs before shutting the provider down,
        and this synchronous teardown would run first on the event-loop thread.
        SIGHUP keeps the fallback because uvicorn does not handle it.
        """
        self._original_sigterm = signal.getsignal(signal.SIGTERM)
        self._original_sigint = signal.getsignal(signal.SIGINT)
        self._original_sighup = signal.getsignal(signal.SIGHUP) if hasattr(signal, "SIGHUP") else None
        signums = [] if host_owns_sandbox_shutdown() else [signal.SIGTERM, signal.SIGINT]
        if hasattr(signal, "SIGHUP"):
            signums.append(signal.SIGHUP)

        def signal_handler(signum, frame):
            try:
                self.shutdown()
            except Exception:
                logger.exception("Sandbox shutdown failed while handling signal %s; forwarding signal", signum)
            if signum == signal.SIGTERM:
                original = self._original_sigterm
            elif hasattr(signal, "SIGHUP") and signum == signal.SIGHUP:
                original = self._original_sighup
            else:
                original = self._original_sigint
            if callable(original):
                original(signum, frame)
            elif original == signal.SIG_DFL:
                signal.signal(signum, signal.SIG_DFL)
                signal.raise_signal(signum)

        try:
            for signum in signums:
                signal.signal(signum, signal_handler)
        except ValueError:
            logger.debug("Could not register signal handlers (not main thread)")

    # QQ 会话锁定(在建) QQ

    def _sandbox_id_for_thread(self, thread_id: str | None, user_id: str | None) -> str:
        """Return deterministic IDs for thread sandboxes and random IDs otherwise."""
        if not thread_id:
            return str(uuid.uuid4())[:8]
        effective_user_id = self._effective_acquire_user_id(user_id)
        skills_container_path = self._configured_skills_container_path()
        if self._thread_skill_projection_active(thread_id, effective_user_id):
            return self._policy_scoped_sandbox_id(
                thread_id,
                effective_user_id,
                skills_container_path,
            )
        # 保留默认根的历史定型 ID,同
        # 时防止自定义根 Pod/容器在配
        # 置的挂载目的地改变后被再利用。
        if skills_container_path != DEFAULT_SKILLS_CONTAINER_PATH:
            return self._custom_root_sandbox_id(
                thread_id,
                effective_user_id,
                skills_container_path,
            )
        return self._deterministic_sandbox_id(thread_id, effective_user_id)

    def _reuse_in_process_sandbox(self, thread_id: str | None, *, user_id: str | None = None, post_lock: bool = False) -> str | None:
        """Reuse an active in-process sandbox for a thread if one is still tracked."""
        if thread_id is None:
            return None

        effective_user_id = self._effective_acquire_user_id(user_id)
        key = self._thread_key(thread_id, effective_user_id)
        root_scoped_identity = (
            self._thread_skill_projection_active(
                thread_id,
                effective_user_id,
            )
            or self._configured_skills_container_path() != DEFAULT_SKILLS_CONTAINER_PATH
        )
        expected_id = self._sandbox_id_for_thread(thread_id, effective_user_id)
        stale_id: str | None = None
        with self._lock:
            if key not in self._thread_sandboxes:
                return None

            existing_id = self._thread_sandboxes[key]
            if root_scoped_identity and existing_id != expected_id:
                stale_id = existing_id
            elif self._being_torn_down_locally(existing_id):
                # 在这个过程中，一个收割者会话正在阻止这个集装箱。
                # 与同辈 `del:` 租借的相同答案:取而代之的是冷起。
                logger.info("Cached sandbox %s is being destroyed by this instance; not reusing it", existing_id)
                return None
            elif existing_id in self._sandboxes:
                info = self._sandbox_infos.get(existing_id)
            else:
                del self._thread_sandboxes[key]
                return None

        if stale_id is not None:
            logger.info(
                "Replacing sandbox %s with expected identity %s for user/thread %s/%s",
                stale_id,
                expected_id,
                effective_user_id,
                thread_id,
            )
            if not self._destroy_tracked(stale_id, still_reapable=lambda: self._thread_sandboxes.get(key) == stale_id):
                raise SandboxPolicyReplacementDeferredError(stale_id, reason="has an outdated skills identity but is still in use or cannot be destroyed; retry shortly")
            return None

        if info is not None:
            self._check_sandbox_reuse_policy(info, effective_user_id)
            if info.requires_replacement:
                if self._recycle_fenced_tracked_sandbox(existing_id):
                    return None
                raise SandboxPolicyReplacementDeferredError(
                    existing_id,
                    reason="is quarantined or carries an incompatible policy and its fenced recycle did not complete; retry shortly",
                )
        with self._lock:
            recycle_candidate = self._sandboxes.get(existing_id)
        if recycle_candidate is not None and getattr(recycle_candidate, "requires_container_recycle", False) is True:
            if self._recycle_fenced_tracked_sandbox(existing_id):
                return None
            raise SandboxPolicyReplacementDeferredError(
                existing_id,
                reason="is quarantined after an uncertain shell outcome and its fenced recycle did not complete; retry shortly",
            )

        alive = self._check_tracked_sandbox_alive(existing_id, info) if info is not None else True
        if alive is False:
            self._drop_unhealthy_sandbox(
                existing_id,
                "in-process cache failed health check",
                expected_info=info,
            )
            return None

        with self._lock:
            if self._thread_sandboxes.get(key) != existing_id:
                return None
            if existing_id not in self._sandboxes:
                self._thread_sandboxes.pop(key, None)
                return None

            suffix = " (post-lock check)" if post_lock else ""
            logger.info(f"Reusing in-process sandbox {existing_id} for user/thread {effective_user_id}/{thread_id}{suffix}")
            self._last_activity[existing_id] = time.monotonic()

        # 失败时拒绝访问: a 数据 OwnershipBackendError
        # 宣传而不是分发沙箱我们无法公布所有权。
        try:
            self._publish_ownership(existing_id)
        except SandboxBeingDestroyedError:
            # 同伴正在停止这个容器。 放下它，
            # 让呼叫者发现或创建一个新容器，
            # 而不是交出即将消失的沙箱。
            logger.info("Cached sandbox %s is being destroyed by another instance; not reusing it", existing_id)
            self._forget_lost_sandbox(existing_id)
            return None

        if info is not None:
            self._check_sandbox_reuse_policy(info, effective_user_id)
            if info.requires_replacement:
                raise SandboxPolicyReplacementDeferredError(existing_id)
        with self._lock:
            if self._being_torn_down_locally(existing_id):
                # 第一次预订检查是在后端健康检查和所有权往
                # 返之前进行的。 本地收割者在飞行中都可以获
                # 胜，并且故意将记录保留在 `_sandboxes`
                # 中，直到其销毁要求成功。 因此，
                # 单靠会员无法证明这一身份仍然安全返回。
                logger.info("Cached sandbox %s was reserved for teardown while publishing ownership; not reusing it", existing_id)
                return None
            if existing_id not in self._sandboxes:
                # 意图标记关闭窗口 * side *
                # `_publish_ownership`, 但不是它
                # 之前的空白: 在标记被设定续签之前 `LOST`
                # 是既当前又正确的—— 同行真的持有租约
                # —— 所以忘记者合法运行并关闭客户端。 返回
                # ID反正会把一个沙箱其亲亲 `get()` 实值 `None`.
                # 倒过来。打电话者重新发现并建立了一个新的
                # 客户， 而我们刚刚租的租约已经是我们的了。
                logger.info("Cached sandbox %s was dropped while publishing ownership; falling through to discovery", existing_id)
                return None
            if getattr(self._sandboxes[existing_id], "requires_container_recycle", False) is True:
                raise SandboxPolicyReplacementDeferredError(
                    existing_id,
                    reason="became quarantined while ownership was published; the next acquire recycles it",
                )
        return existing_id

    def _recycle_fenced_tracked_sandbox(self, sandbox_id: str) -> bool:
        """Destroy a fenced sandbox still tracked by this instance (inline recycle).

        A failed ``release()`` recycle leaves the sandbox tracked with its fence
        marked, and neither orphan reconciliation nor the idle reaper owns tracked
        active entries — deferring here would fail every acquire until some later
        release retried. Recycling inline turns that wedge into one slow acquire.
        A live execution holder turns the answer back into a deferral: destroying
        the runtime under a running run would tear it down mid-turn, so the
        recycle waits for the holders to finish — their release retries it, and
        a later acquire retries inline if that failed too.
        Returns True when the residue is gone and the caller may fall through to
        discovery/create; False when the destroy did not complete (the fence is
        retained and the caller must defer).
        """
        with self._lock:
            sandbox = self._sandboxes.get(sandbox_id)
            info = self._sandbox_infos.get(sandbox_id)
        if sandbox is None:
            return True
        try:
            # 即便活捉者推迟了毁灭，也依然坚持真正的不确
            # 定性。 等待创造者永远无法独自走这条道路。
            if getattr(sandbox, "requires_container_recycle", False) is True:
                if info is None:
                    raise RuntimeError(f"Cannot quarantine sandbox {sandbox_id} without its runtime metadata")
                info.requires_replacement = True
                self._quarantine_store().mark(info)
            return self._destroy_tracked(sandbox_id, still_reapable=lambda: self._sandboxes.get(sandbox_id) is sandbox)
        except Exception:
            logger.warning("Failed to recycle fenced sandbox %s during acquire; deferring", sandbox_id, exc_info=True)
            return False

    def _reclaim_warm_pool_sandbox(
        self,
        thread_id: str | None,
        sandbox_id: str,
        *,
        user_id: str | None = None,
        post_lock: bool = False,
    ) -> str | None:
        """Promote a warm-pool sandbox back to active tracking if available."""
        if thread_id is None:
            return None

        effective_user_id = self._effective_acquire_user_id(user_id)
        key = self._thread_key(thread_id, effective_user_id)
        with self._lock:
            if sandbox_id not in self._warm_pool:
                return None
            self._assert_warm_identity_available_locked(sandbox_id, key)
            if self._being_torn_down_locally(sandbox_id):
                # 输入部分故意停留在 `_warm_pool`
                # 整站(因此被拒绝的索赔不会丢失集装箱)
                # ,因此仅是池会籍并不意味着它可以收回。
                logger.info("Warm-pool sandbox %s is being destroyed by this instance; not reclaiming it", sandbox_id)
                return None

            info, _ = self._warm_pool[sandbox_id]

        self._check_sandbox_reuse_policy(info, effective_user_id)
        if info.requires_replacement:
            if not self._destroy_warm_entry(
                sandbox_id,
                info,
                reason="incompatible provisioning policy",
                still_reapable=lambda: self._warm_pool.get(sandbox_id, (None,))[0] is info,
            ):
                raise SandboxPolicyReplacementDeferredError(sandbox_id)
            return None

        alive = self._check_tracked_sandbox_alive(sandbox_id, info)
        if alive is False:
            self._drop_unhealthy_sandbox(
                sandbox_id,
                "warm-pool cache failed health check",
                expected_info=info,
            )
            return None

        # 发布在温暖的 – 积极过渡前的拥有权: 在这
        # 里的提升不能让跟踪到的沙箱活跃但无拥有权(同行
        # 会看到孤儿并在中转时收获它 )。 如果失败，
        # 进入将保持温暖， 并且保持其现有的租赁状态。
        try:
            self._publish_ownership(sandbox_id)
        except SandboxBeingDestroyedError:
            logger.info("Warm-pool sandbox %s is being destroyed by another instance; not reclaiming it", sandbox_id)
            self._forget_lost_sandbox(sandbox_id)
            return None

        self._check_sandbox_reuse_policy(info, effective_user_id)
        if info.requires_replacement:
            raise SandboxPolicyReplacementDeferredError(sandbox_id)
        with self._lock:
            if self._being_torn_down_locally(sandbox_id):
                # 重新检查，因为第一次检查是在往返之前。
                # 收割者可以保留* 之后的我们 `take()` ——
                # 温暖的入地仍然在那里，因为它的流行被推迟到停止返回
                # 之后—— 然后声称 `del:` (它成功:租赁是我
                # 们的，我们只是把它拿走)并停止了容器。无论哪个流行土
                # 地首先决定，如果我们的流行土地是安装一个容器的客户。
                # 已经停止了
                logger.info("Warm-pool sandbox %s was claimed for teardown while publishing ownership; not reclaiming it", sandbox_id)
                return None
            self._assert_warm_identity_available_locked(sandbox_id, key)
            # 让入口暖和点关闭自己的暖池倒塌。
            self._raise_if_shutting_down()
            warm_item = self._warm_pool.get(sandbox_id)
            if warm_item is None or warm_item[0] is not info:
                # 上面的再利用检查没有通过不同的条目。
                return None
            self._warm_pool.pop(sandbox_id)
            self._warm_pool_identity.pop(sandbox_id, None)
            sandbox = AioSandbox(
                id=sandbox_id,
                base_url=info.sandbox_url,
                request_headers=info.request_headers,
                default_command_timeout=self._config.get("command_timeout", AioSandbox._DEFAULT_HARD_TIMEOUT),
                lark_cli_broker=info.lark_cli_broker,
            )
            self._sandboxes[sandbox_id] = sandbox
            self._sandbox_infos[sandbox_id] = info
            getattr(self, "_cleanup_retry_ids", set()).discard(sandbox_id)
            self._active_sandbox_identity[sandbox_id] = key
            self._last_activity[sandbox_id] = time.monotonic()
            self._thread_sandboxes[key] = sandbox_id

        suffix = " (post-lock check)" if post_lock else f" at {info.sandbox_url}"
        logger.info(f"Reclaimed warm-pool sandbox {sandbox_id} for user/thread {effective_user_id}/{thread_id}{suffix}")
        return sandbox_id

    def _recheck_cached_sandbox(self, thread_id: str, sandbox_id: str, *, user_id: str) -> str | None:
        """Re-check in-memory caches after acquiring the cross-process file lock."""
        return self._reuse_in_process_sandbox(thread_id, user_id=user_id, post_lock=True) or self._reclaim_warm_pool_sandbox(
            thread_id,
            sandbox_id,
            user_id=user_id,
            post_lock=True,
        )

    def _register_discovered_sandbox(self, thread_id: str, info: SandboxInfo, *, user_id: str) -> str:
        """Track a sandbox discovered through the backend.

        Raises:
            SandboxBeingDestroyedError: discovery found the container still
                running, but a peer is stopping it. Deliberately propagated
                rather than swallowed: falling through to create would collide
                with the not-yet-removed container name, and handing this one to
                an agent is exactly the mid-turn death (#4206) the store exists to
                prevent. The window is a peer's in-flight container stop, so the
                thread's next turn discovers nothing and cold-starts cleanly.
        """
        self._check_sandbox_reuse_policy(info, user_id)
        if info.requires_replacement:
            raise SandboxPolicyReplacementDeferredError(info.sandbox_id)
        key = self._thread_key(thread_id, user_id)
        with self._lock:
            if self._being_torn_down_locally(info.sandbox_id):
                # 发现是一旦缓存失守，就会掉入，所以这也是收割者
                # 自己无法追踪的开通道路。 `take()` 只有
                # 在收割者 `del:` 的主张落地后才会拒绝;
                # 在那之前，它会成功与我们自己的租借。
                raise SandboxBeingDestroyedError(info.sandbox_id)
            self._assert_active_identity_available_locked(info.sandbox_id, key)
            self._assert_warm_identity_available_locked(info.sandbox_id, key)

        sandbox = AioSandbox(
            id=info.sandbox_id,
            base_url=info.sandbox_url,
            request_headers=info.request_headers,
            default_command_timeout=self._config.get("command_timeout", AioSandbox._DEFAULT_HARD_TIMEOUT),
            lark_cli_broker=info.lark_cli_broker,
        )
        # 首先，当权者不能让一个跟踪但无主的沙箱。
        # 没有容器可以倒转(我们没有创建),但上面建造的东道方
        # HTTP 客户端是我们的，不能泄露——与
        # `_register_created_sandbox` 一样的近距离失败。
        try:
            self._publish_ownership(info.sandbox_id)
            self._check_sandbox_reuse_policy(info, user_id)
            if info.requires_replacement:
                raise SandboxPolicyReplacementDeferredError(info.sandbox_id)
            with self._lock:
                if self._being_torn_down_locally(info.sandbox_id):
                    # 预推预留取用检查只是早期出道:
                    # 本地收割者可以在商店往返期
                    # 间保留ID. 不要为收割者已
                    # 经承诺停止的容器安装客户端。
                    raise SandboxBeingDestroyedError(info.sandbox_id)
                self._assert_active_identity_available_locked(info.sandbox_id, key)
                self._assert_warm_identity_available_locked(info.sandbox_id, key)
                self._raise_if_shutting_down()
                # 活跃而温暖是排他性状态，只有这个插入可以违反: 同一
                # 标识的温暖输入在标识开始激活时就已停止。 留在那里让两
                # 个收割者—— `_reap_expired_warm`
                # 以温暖的时间戳判断它， 并且永远不看
                # `_last_activity`, 所以它会停止一个标识的容器。
                # 智能体正在积极使用，而 `_sandboxes` 仍在使用
                # client.
                self._warm_pool.pop(info.sandbox_id, None)
                self._warm_pool_identity.pop(info.sandbox_id, None)
                self._sandboxes[info.sandbox_id] = sandbox
                self._sandbox_infos[info.sandbox_id] = info
                getattr(self, "_cleanup_retry_ids", set()).discard(info.sandbox_id)
                self._active_sandbox_identity[info.sandbox_id] = key
                self._last_activity[info.sandbox_id] = time.monotonic()
                self._thread_sandboxes[key] = info.sandbox_id
        except Exception:
            try:
                sandbox.close()
            except Exception as e:
                logger.warning(f"Error closing sandbox {info.sandbox_id} after failed ownership publish: {e}")
            raise

        logger.info(f"Discovered existing sandbox {info.sandbox_id} for user/thread {user_id}/{thread_id} at {info.sandbox_url}")
        return info.sandbox_id

    def _register_created_sandbox(self, thread_id: str | None, sandbox_id: str, info: SandboxInfo, *, user_id: str | None = None) -> str:
        """Track a newly-created sandbox in the active maps."""
        sandbox: AioSandbox | None = None
        # 后 backend.create 的一切都属于同回滚边界。
        # 创造可以还原现有的Pod,因此清理必须依然
        # 尊重同伴所有权，而这提供方的活性/温暖保留。
        try:
            self._check_sandbox_reuse_policy(info, self._effective_acquire_user_id(user_id))
            if info.requires_replacement:
                raise SandboxPolicyReplacementDeferredError(sandbox_id)
            sandbox = AioSandbox(
                id=sandbox_id,
                base_url=info.sandbox_url,
                request_headers=info.request_headers,
                default_command_timeout=self._config.get("command_timeout", AioSandbox._DEFAULT_HARD_TIMEOUT),
                lark_cli_broker=info.lark_cli_broker,
            )
            key = self._thread_key(thread_id, self._effective_acquire_user_id(user_id)) if thread_id else None
            if key is not None:
                with self._lock:
                    self._assert_active_identity_available_locked(sandbox_id, key)
                    self._assert_warm_identity_available_locked(sandbox_id, key)
            self._publish_ownership(sandbox_id)

            with self._lock:
                if key is not None:
                    self._assert_active_identity_available_locked(sandbox_id, key)
                    self._assert_warm_identity_available_locked(sandbox_id, key)
                # 一个永远关闭的创造物将快照卷回了下面
                self._raise_if_shutting_down()
                # 与发现路径相同的独家规则。
                self._warm_pool.pop(sandbox_id, None)
                self._warm_pool_identity.pop(sandbox_id, None)
                self._sandboxes[sandbox_id] = sandbox
                self._sandbox_infos[sandbox_id] = info
                getattr(self, "_cleanup_retry_ids", set()).discard(sandbox_id)
                self._active_sandbox_identity[sandbox_id] = key
                self._last_activity[sandbox_id] = time.monotonic()
                if key is not None:
                    self._thread_sandboxes[key] = sandbox_id
        except Exception:
            logger.error(
                "Could not register new sandbox %s; attempting ownership-fenced cleanup",
                sandbox_id,
            )
            if sandbox is not None:
                try:
                    sandbox.close()
                except Exception as e:
                    logger.warning(f"Error closing sandbox {sandbox_id} during ownership rollback: {e}")
            self._destroy_unready_sandbox(sandbox_id, info)
            raise

        logger.info(f"Created sandbox {sandbox_id} for thread {thread_id} at {info.sandbox_url}")
        return sandbox_id

    def _check_tracked_sandbox_alive(self, sandbox_id: str, info: SandboxInfo) -> bool | None:
        """Return whether a tracked sandbox appears alive, or None if unknown."""
        try:
            return self._backend.is_alive(info)
        except Exception as e:
            logger.warning(f"Failed to check sandbox {sandbox_id} health: {e}")
            return None

    def _remove_tracked_sandbox(
        self,
        sandbox_id: str,
        *,
        expected_info: SandboxInfo | None = None,
    ) -> tuple[Sandbox | None, SandboxInfo | None, bool]:
        """Remove a sandbox from in-process tracking maps.

        When expected_info is provided, removal only happens if the currently
        tracked active or warm-pool entry is the exact info object that was
        checked. This prevents a stale health-check result from deleting a
        freshly recreated sandbox with the same deterministic id.
        """
        thread_keys_to_remove: list[tuple[str, str]] = []

        with self._lock:
            active_info = self._sandbox_infos.get(sandbox_id)
            warm_item = self._warm_pool.get(sandbox_id)
            warm_info = warm_item[0] if warm_item is not None else None
            if expected_info is not None and active_info is not expected_info and warm_info is not expected_info:
                return None, None, False

            sandbox = self._sandboxes.pop(sandbox_id, None)
            info = self._sandbox_infos.pop(sandbox_id, None)
            self._active_sandbox_identity.pop(sandbox_id, None)
            thread_keys_to_remove = [key for key, sid in self._thread_sandboxes.items() if sid == sandbox_id]
            for key in thread_keys_to_remove:
                del self._thread_sandboxes[key]
            self._last_activity.pop(sandbox_id, None)
            self._acquire_epoch.pop(sandbox_id, None)
            if info is None and sandbox_id in self._warm_pool:
                info, _ = self._warm_pool.pop(sandbox_id)
            else:
                self._warm_pool.pop(sandbox_id, None)
            self._warm_pool_identity.pop(sandbox_id, None)

        return sandbox, info, True

    def _drop_unhealthy_sandbox(self, sandbox_id: str, reason: str, *, expected_info: SandboxInfo | None = None) -> None:
        """Remove and destroy a sandbox after a definitive failed health check."""
        # 准备走整个道路，而不只是停留:这一条没有轨迹，
        # 因此在未轨迹和 `del:` 之间，有人声称收
        # 购者错过了缓存，并落入了发现的地步，在那里
        # `take()` 仍然以我们自己的租约为条件成功。
        if not self._reserve_local_teardown(sandbox_id, lambda: True):
            logger.info(f"Skipped dropping sandbox {sandbox_id}: already being torn down by this instance")
            return
        try:
            self._drop_unhealthy_reserved(sandbox_id, reason, expected_info=expected_info)
        finally:
            self._finish_local_teardown(sandbox_id)

    def _drop_unhealthy_reserved(self, sandbox_id: str, reason: str, *, expected_info: SandboxInfo | None = None) -> None:
        sandbox, info, removed = self._remove_tracked_sandbox(sandbox_id, expected_info=expected_info)
        if not removed:
            logger.info(f"Skipped dropping sandbox {sandbox_id}: tracked info changed after health check")
            return

        if sandbox is not None:
            try:
                sandbox.close()
            except Exception as e:
                logger.warning(f"Error closing unhealthy sandbox {sandbox_id}: {e}")

        if info is not None:
            # 打开这个门就像其他所有收获路径一样。 容器没有
            # 经过明确的健康检查， 但“确定对我们来说是死”
            # 并不是我们的: 可能是同伴替换了这个ID后面的
            # 容器，在这种情况下，停止它就是再次的交叉谋杀。
            if self._claim_ownership(sandbox_id, for_destroy=True):
                try:
                    # 和另外两条停止路径一样:这条在声称之前就已
                    # 无轨，所以 `_renew_owned_leases`
                    # 也看不到ID,没有其他东西
                    # 可以刷新标记。心跳释放出退出(成功或失败)
                    # 标记，因此没有呼叫方释放来进行延迟刷新。
                    with self._held_teardown_lease(sandbox_id):
                        self._backend.destroy(info)
                except Exception as e:
                    logger.warning(f"Error destroying unhealthy sandbox {sandbox_id}: {e}")
            else:
                logger.info("Not destroying unhealthy sandbox %s: owned by another instance", sandbox_id)

        logger.warning(f"Dropped unhealthy sandbox {sandbox_id}: {reason}")

    def _active_count_locked(self) -> int:
        """Return active AIO sandbox count while ``_lock`` is held."""
        return len(self._sandboxes)

    def _destroy_warm_entry(self, sandbox_id: str, entry: SandboxInfo, *, reason: str, still_reapable: Callable[[], bool]) -> bool:
        """Destroy a warm-pool sandbox using AIO-specific backend logging.

        Claiming for destroy is the exclusion against **peers**: the lease is
        marked as a teardown, so a concurrent acquire on another instance is
        refused and the container cannot be re-acquired between this decision and
        the stop. That pairing is what replaced the per-sandbox flock guard. A
        claim that fails — peer-owned or backend unavailable — fails closed and
        we do not destroy.

        It is *not* an exclusion against this process: `claim()` succeeds against
        our own `own:` lease, so a same-process reclaim that ran before it wins
        the container and this stop lands on a turn already using it. The
        reservation is that half, and it is taken before the claim — after it,
        the entry stays visible in `_warm_pool` for the whole stop, so a reclaim
        would otherwise still find it.

        ``still_reapable`` is required rather than defaulting to unconditional:
        the safe default is the one that makes a new call site think about it,
        and this signature deliberately diverges from ``WarmPoolLifecycleMixin``'s
        hook for that reason. Safe because this provider overrides both mixin
        callers (``_evict_oldest_warm`` / ``_reap_expired_warm``); if those
        overrides were ever dropped, the mixin's call would fail loudly here
        rather than silently reopen the window.

        Returns:
            ``True`` when the container was stopped and the caller should drop
            its warm-pool entry; ``False`` when it is still running.
        """
        if not self._reserve_local_teardown(sandbox_id, still_reapable):
            logger.info("Refusing to destroy warm-pool sandbox %s for %s: reclaimed by this instance", sandbox_id, reason)
            return False

        try:
            if not self._claim_ownership(sandbox_id, for_destroy=True):
                logger.info("Refusing to destroy warm-pool sandbox %s for %s: owned by another instance", sandbox_id, reason)
                return False

            try:
                # 标记必须超过停留时间，而不是它所写的 TTL,
                # 并且是由出口时的心跳释放。 在一次失败
                # 的停止中，释放同样重要 — — 容器可能还在
                # 上升，所以留下的标记会阻止它会话重新获取。
                with self._held_teardown_lease(sandbox_id):
                    try:
                        self._backend.destroy(entry)
                    except Exception:
                        if reason == "shutdown":
                            # 关闭已没有闲置的勾选。 在释放所
                            # 有权围栏或降下元数据之前坚持不懈。
                            self._remember_failed_teardown(sandbox_id, entry)
                            with self._lock:
                                current = self._warm_pool.get(sandbox_id)
                                if current is not None and current[0] is entry:
                                    self._warm_pool.pop(sandbox_id, None)
                                    self._warm_pool_identity.pop(sandbox_id, None)
                        raise
            except Exception as e:
                if reason == "idle_timeout":
                    logger.error(f"Failed to destroy idle warm-pool sandbox {sandbox_id}: {e}")
                elif reason == "replica_enforcement":
                    logger.error(f"Failed to destroy warm-pool sandbox {sandbox_id}: {e}")
                else:
                    logger.error(f"Failed to destroy warm-pool sandbox {sandbox_id} for {reason}: {e}")
                return False

            # 将保留地内的物品移走，而不是留给呼叫
            # 者。 当停止返回后，保留地留下一个空
            # 白，集装箱已经停止，入口仍在
            # `_warm_pool`,没有标记——所以回
            # 收地把它捡起，把一个已死容器拿出来。
            # 与*stop*(一个被拒绝或失败的停止保留该条
            # 目)相比，流行性保留被推迟，只是不再相对于保留。
            with self._lock:
                current = self._warm_pool.get(sandbox_id)
                if current is not None and current[0] is entry:
                    self._warm_pool.pop(sandbox_id, None)
                    self._warm_pool_identity.pop(sandbox_id, None)
        finally:
            self._finish_local_teardown(sandbox_id)

        if reason == "idle_timeout":
            logger.info(f"Destroyed idle warm-pool sandbox {sandbox_id}")
        elif reason == "replica_enforcement":
            logger.info(f"Destroyed warm-pool sandbox {sandbox_id}")
        else:
            logger.info(f"Destroyed warm-pool sandbox {sandbox_id} for {reason}")
        return True

    # ++ Core:获取/获得/发布/关闭 +++

    def _raise_if_shutting_down(self) -> None:
        """Refuse admission once shutdown began; safe with or without ``_lock`` held."""
        if not getattr(self, "_admission_closed", False):
            return
        raise SandboxCapacityExceededError(
            "Sandbox provider is shutting down; cannot acquire sandbox",
            active=len(self._sandboxes),
            warm=len(self._warm_pool),
            replicas=int(self._config.get("replicas", DEFAULT_REPLICAS)),
            retry_after_seconds=30.0,
            reason="shutdown",
        )

    def acquire(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Acquire a sandbox environment and return its ID.

        For the same thread_id, this method will return the same sandbox_id
        across multiple turns, multiple processes, and (with shared storage)
        multiple pods.

        Thread-safe with both in-process and cross-process locking.

        Args:
            thread_id: Optional thread ID for thread-specific configurations.

        Returns:
            The ID of the acquired sandbox environment.
        """
        self._raise_if_shutting_down()
        effective_user_id = self._effective_acquire_user_id(user_id)
        if thread_id:
            with self._acquire_serializer.hold(self._thread_key(thread_id, effective_user_id)):
                return self._acquire_internal(thread_id, user_id=effective_user_id)
        return self._acquire_internal(thread_id, user_id=effective_user_id)

    async def acquire_async(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Acquire a sandbox environment without blocking the event loop.

        Mirrors ``acquire()`` while keeping blocking backend operations off the
        event loop and using async-native readiness polling for newly created
        sandboxes.
        """
        self._raise_if_shutting_down()
        effective_user_id = self._effective_acquire_user_id(user_id)
        if thread_id:
            async with self._acquire_serializer.hold_async(self._thread_key(thread_id, effective_user_id)):
                return await self._acquire_internal_async(thread_id, user_id=effective_user_id)
        return await self._acquire_internal_async(thread_id, user_id=effective_user_id)

    def _acquire_internal(self, thread_id: str | None, *, user_id: str) -> str:
        """Internal sandbox acquisition with two-layer consistency.

        Layer 1: In-process cache (fastest, covers same-process repeated access)
        Layer 2: Backend discovery (covers containers started by other processes;
                 sandbox_id is deterministic from thread_id so no shared state file
                 is needed — any process can derive the same container name)
        """
        # 序列器可能已经排队了这个呼叫器，然后才开始关闭。
        self._raise_if_shutting_down()
        self._ensure_skills_projection(user_id)
        cached_id = self._reuse_in_process_sandbox(thread_id, user_id=user_id)
        if cached_id is not None:
            return cached_id

        # 特定线程的定型 ID,匿名的随机
        sandbox_id = self._sandbox_id_for_thread(thread_id, user_id)
        if thread_id:
            key = self._thread_key(thread_id, user_id)
            with self._lock:
                self._assert_active_identity_available_locked(sandbox_id, key)

        # QQ 第1.5层:暖池(容器仍在运行，没有冷起动) QQ
        reclaimed_id = self._reclaim_warm_pool_sandbox(thread_id, sandbox_id, user_id=user_id)
        if reclaimed_id is not None:
            return reclaimed_id

        # QQ 第2层:后端发现+创建(由跨进程锁保护)
        # 使用文件锁，这样两个进程会赛跑为相同沙箱创建相同
        # 的 thread_id 序列化在此:第二个进程会
        # 发现由第一个开始的容器而不是打出一个名称-冲突。
        if thread_id:
            return self._discover_or_create_with_lock(thread_id, sandbox_id, user_id=user_id)

        return self._create_sandbox(thread_id, sandbox_id, user_id=user_id)

    async def _acquire_internal_async(self, thread_id: str | None, *, user_id: str) -> str:
        """Async counterpart to ``_acquire_internal``."""
        self._raise_if_shutting_down()
        await asyncio.to_thread(self._ensure_skills_projection, user_id)
        cached_id = await _run_started_acquire_worker(
            self._acquire_worker_executor,
            self._reuse_in_process_sandbox,
            thread_id,
            user_id=user_id,
        )
        if cached_id is not None:
            return cached_id

        # 定型 ID 用于特指线，随机为匿名。 衍生出通过
        # Paths.base_dir 的磁盘上检查会话的
        # skills_view,所以它运行在像周围地层一样的工人身上。
        sandbox_id = await _run_started_acquire_worker(
            self._acquire_worker_executor,
            self._sandbox_id_for_thread,
            thread_id,
            user_id,
        )
        if thread_id:
            key = self._thread_key(thread_id, user_id)
            with self._lock:
                self._assert_active_identity_available_locked(sandbox_id, key)

        # QQ 第1.5层:暖池(容器仍在运行，没有冷起动) QQ
        reclaimed_id = await _run_started_acquire_worker(
            self._acquire_worker_executor,
            self._reclaim_warm_pool_sandbox,
            thread_id,
            sandbox_id,
            user_id=user_id,
        )
        if reclaimed_id is not None:
            return reclaimed_id

        # QQ 第2层:后端发现+创建(由跨进程锁保护) QQ
        if thread_id:
            return await self._discover_or_create_with_lock_async(thread_id, sandbox_id, user_id=user_id)

        return await self._create_sandbox_async(thread_id, sandbox_id, user_id=user_id)

    def _discover_or_create_with_lock(self, thread_id: str, sandbox_id: str, *, user_id: str | None = None) -> str:
        """Discover an existing sandbox or create a new one under a cross-process file lock.

        The file lock serializes concurrent sandbox creation for the same thread_id
        across multiple processes, preventing container-name conflicts.
        """
        paths = get_paths()
        effective_user_id = self._effective_acquire_user_id(user_id)
        paths.ensure_thread_dirs(thread_id, user_id=effective_user_id)
        lock_path = paths.thread_dir(thread_id, user_id=effective_user_id) / f"{sandbox_id}.lock"

        with open(lock_path, "a", encoding="utf-8") as lock_file:
            locked = False
            try:
                _lock_file_exclusive(lock_file)
                locked = True
                # 重查文件锁下的进程内缓存，以防此过程
                # 中的另一个会话在我们等待时赢得比赛。
                cached_id = self._recheck_cached_sandbox(thread_id, sandbox_id, user_id=effective_user_id)
                if cached_id is not None:
                    return cached_id

                # 后端发现:另一个过程可能已经创建了容器。
                discovered = self._backend.discover(sandbox_id)
                if discovered is not None:
                    self._check_sandbox_reuse_policy(discovered, effective_user_id)
                    if discovered.requires_replacement:
                        if not self._replace_incompatible_sandbox(discovered, time.time()):
                            raise SandboxPolicyReplacementDeferredError(sandbox_id)
                    else:
                        return self._register_discovered_sandbox(thread_id, discovered, user_id=effective_user_id)

                return self._create_sandbox(thread_id, sandbox_id, user_id=effective_user_id)
            finally:
                if locked:
                    _unlock_file(lock_file)

    async def _discover_or_create_with_lock_async(self, thread_id: str, sandbox_id: str, *, user_id: str | None = None) -> str:
        """Async counterpart to ``_discover_or_create_with_lock``."""
        paths = get_paths()
        effective_user_id = self._effective_acquire_user_id(user_id)
        await asyncio.to_thread(paths.ensure_thread_dirs, thread_id, user_id=effective_user_id)

        def _lock_path():
            # 工人线程: thread_dir ()解决了通过
            # Paths.base_dir,这是一个叫号——同样的原因
            # ensure_thread_dirs 直接上方，而这种叫号后再走的每一步被卸下。
            return paths.thread_dir(thread_id, user_id=effective_user_id) / f"{sandbox_id}.lock"

        lock_path = await asyncio.to_thread(_lock_path)

        lock_file = await asyncio.to_thread(_open_lock_file, lock_path)
        locked = False
        try:
            while not locked:
                locked = await run_sync_lifecycle_operation(_try_lock_file_exclusive, lock_file)
                if not locked:
                    await asyncio.sleep(0.02)
            # 重查文件锁下的进程内缓存，以防此过程
            # 中的另一个会话在我们等待时赢得比赛。
            cached_id = await run_sync_lifecycle_operation(self._recheck_cached_sandbox, thread_id, sandbox_id, user_id=effective_user_id)
            if cached_id is not None:
                return cached_id

            # 后端发现是同步的，因为本地发现可能检查
            # Docker 并进行健康检查。使其不发生事件循环。
            discovered = await run_sync_lifecycle_operation(self._backend.discover, sandbox_id)
            if discovered is not None:
                await run_sync_lifecycle_operation(self._check_sandbox_reuse_policy, discovered, effective_user_id)
                if discovered.requires_replacement:
                    replaced = await run_sync_lifecycle_operation(
                        self._replace_incompatible_sandbox,
                        discovered,
                        time.time(),
                    )
                    if not replaced:
                        raise SandboxPolicyReplacementDeferredError(sandbox_id)
                else:
                    # 注册发布所有权，即屏蔽商店 IO
                    # (文件系统或网络取决于后端)——同样
                    # 的原因，这个衣冠中的每一步被卸下。
                    return await run_sync_lifecycle_operation(self._register_discovered_sandbox, thread_id, discovered, user_id=effective_user_id)

            # 整个合成物在跨过程群下形成生命周期。
            # 仅保护个人 to_thread 名工人)是不够的:
            # 在 backend.create ()之后取消，
            # 否则在准备和登记/清理之前就丢弃 SandboxInfo,
            # 最后将羊群放出一个未登记的确定性容器。
            return await await_drained(self._create_sandbox_async(thread_id, sandbox_id, user_id=effective_user_id))
        finally:
            try:
                if locked:
                    await run_sync_lifecycle_operation(_unlock_file, lock_file)
            finally:
                await run_sync_lifecycle_operation(lock_file.close)

    def _destroy_unready_sandbox(self, sandbox_id: str, info: SandboxInfo) -> None:
        """Tear down a freshly-created container whose readiness check failed.

        The container was started by the backend but never reached ready, so it
        never entered ``_register_created_sandbox`` and the ownership store has
        no lease for it yet. For the full readiness timeout (60s) it runs
        unowned, which is exactly the window a peer gateway's startup
        reconciliation is built to adopt across (#4206). Without a claim, a peer
        that adopts the not-yet-ready Pod and then has this instance's stop land
        on it is a cross-instance kill that interrupts an active turn (#4248).

        Claim the teardown lease first so this reap path is gated by the same
        ownership guard as every other destroy (``_destroy_warm_entry``,
        ``_drop_unhealthy_reserved``); fail closed (leave the container for the
        peer to reap via its own reconciliation) if a peer already owns it or
        the ownership store cannot answer.

        The claim alone is only the cross-**instance** half: it succeeds against
        our own lease by design, so it says nothing about this process. The
        same-process half is the local teardown reservation, taken first and
        held across the whole path — between the readiness timeout and the
        claim, ``_reconcile_orphans`` (idle checker, every 60s) can see this
        container running, untracked, and past its recovery grace, and park it
        in ``_warm_pool``; the subsequent claim would still succeed and the
        stop would land on an entry this instance has just adopted, leaving a
        dead warm entry for the next reclaim to hand out. The predicate checks
        the id is absent from both the active and warm maps; the reservation
        makes that check and the teardown mark one critical section, so no
        adopt/acquire can slip between them (same pairing as
        ``_destroy_warm_entry``).
        """
        if not self._reserve_local_teardown(
            sandbox_id,
            lambda: sandbox_id not in self._sandboxes and sandbox_id not in self._sandbox_infos and sandbox_id not in self._warm_pool,
        ):
            logger.warning(
                "Not destroying unready sandbox %s: adopted or being torn down by this instance",
                sandbox_id,
            )
            return
        try:
            if not self._claim_ownership(sandbox_id, for_destroy=True):
                logger.warning(
                    "Not destroying unready sandbox %s: owned by another instance or ownership unavailable",
                    sandbox_id,
                )
                return
            try:
                with self._held_teardown_lease(sandbox_id):
                    self._backend.destroy(info)
            except Exception as e:
                logger.warning(f"Error destroying unready sandbox {sandbox_id}: {e}")
        finally:
            self._finish_local_teardown(sandbox_id)

    def _retire_absent_quarantine(self, sandbox_id: str) -> None:
        """Retry fenced cleanup and retire records only after confirmed absence."""
        info = SandboxInfo(sandbox_id, "")
        store = self._quarantine_store()
        if not store.contains(info):
            return
        if not self._reserve_local_teardown(
            sandbox_id,
            lambda: sandbox_id not in self._sandboxes and sandbox_id not in self._sandbox_infos and sandbox_id not in self._warm_pool,
        ):
            raise SandboxPolicyReplacementDeferredError(
                sandbox_id,
                reason="is quarantined and still tracked; its cleanup is deferred until the in-flight teardown finishes",
            )
        try:
            if not self._claim_ownership(sandbox_id, for_destroy=True):
                raise SandboxPolicyReplacementDeferredError(
                    sandbox_id,
                    reason="is quarantined and owned by a peer; its cleanup is deferred until that owner releases it",
                )
            with self._held_teardown_lease(sandbox_id):
                self._complete_quarantined_teardown(sandbox_id, store, retire_replaced=True)
        finally:
            self._finish_local_teardown(sandbox_id)

    def _remember_failed_teardown(self, sandbox_id: str, info: SandboxInfo) -> None:
        """Fence an uncertain stop before dropping its retry metadata."""
        with self._lock:
            self._cleanup_retry_ids = getattr(self, "_cleanup_retry_ids", set()) | {sandbox_id}
        info.requires_replacement = True
        self._quarantine_store().mark(info)

    def _complete_quarantined_teardown(self, sandbox_id: str, store: SandboxQuarantine, *, retire_replaced: bool) -> bool:
        """Retry under the caller's local reservation and ownership heartbeat."""
        if self._backend.is_absent(sandbox_id) is not True:
            inspect_runtime = getattr(self._backend, "inspect_runtime", None)
            if not callable(inspect_runtime):
                raise RuntimeError(f"Runtime inspection is unavailable for sandbox {sandbox_id}")
            current = inspect_runtime(sandbox_id)
            if current is not None:
                if not isinstance(current, SandboxInfo) or current.sandbox_id != sandbox_id:
                    raise RuntimeError(f"Runtime inspection returned invalid identity for sandbox {sandbox_id}")
                # 替换者可以在无法使用时共享逻辑
                # ID。 不要停止未限定的运行时。 创
                # 建可以修复其端点并验证实际供给模式。
                # 替换本身证明了没有被栅栏所覆盖
                # 的世代( 逻辑标识是独一无二的 )
                # 完全退休也会抹去
                # 一个同伴为这代
                # 人刚刚写的栅栏。
                if not store.contains(current):
                    if retire_replaced:
                        store.retire_replaced_generations(current)
                        with self._lock:
                            getattr(self, "_cleanup_retry_ids", set()).discard(sandbox_id)
                    return False
                # 检查回收运行时身份，但替换清
                # 理也必须去除其先前的政策资源。
                current.requires_replacement = True
                self._backend.destroy(current)
            # DELETE 接收不能证明Pod/集装箱消失了。
            # 也检查一下我们观察中消失的时候
            if self._backend.is_absent(sandbox_id) is not True:
                raise SandboxPolicyReplacementDeferredError(
                    sandbox_id,
                    reason="is quarantined and its previous runtime is still present; the fence is retained",
                )
        self._backend.complete_absent_teardown(sandbox_id)
        store.retire(SandboxInfo(sandbox_id, ""))
        with self._lock:
            getattr(self, "_cleanup_retry_ids", set()).discard(sandbox_id)
        return True

    def _create_sandbox(self, thread_id: str | None, sandbox_id: str, *, user_id: str | None = None) -> str:
        """Create a new sandbox via the backend.

        Args:
            thread_id: Optional thread ID.
            sandbox_id: The sandbox ID to use.

        Returns:
            The sandbox_id.

        Raises:
            RuntimeError: If sandbox creation or readiness check fails.
        """
        self._retire_absent_quarantine(sandbox_id)
        effective_user_id = self._effective_acquire_user_id(user_id)
        extra_mounts = self._get_extra_mounts(thread_id, user_id=effective_user_id)
        provision_lark_cli_runtime = self._lark_integration_active(effective_user_id)
        provision_lark_cli_broker = self._lark_broker_active(effective_user_id)
        config_mount_exclusion_root = self._local_config_mount_exclusion_root(
            thread_id,
            user_id=effective_user_id,
        )

        # 强制复制品:只有温泉容器才算作驱逐预算。
        # 活地沙箱被活地会话使用，不得强行截取。
        replicas, total = self._replica_count()
        if total >= replicas:
            evicted = self._evict_oldest_warm()
            self._log_replicas_soft_cap(replicas, sandbox_id, evicted)

        create_kwargs = {}
        if config_mount_exclusion_root is not None:
            create_kwargs["config_mount_exclusion_root"] = config_mount_exclusion_root
        if isinstance(self._backend, RemoteSandboxBackend):
            create_kwargs["skills_container_path"] = self._configured_skills_container_path()
        try:
            info = self._backend.create(
                thread_id,
                sandbox_id,
                extra_mounts=extra_mounts or None,
                user_id=effective_user_id,
                provision_lark_cli_runtime=provision_lark_cli_runtime,
                provision_lark_cli_broker=provision_lark_cli_broker,
                **create_kwargs,
            )
        except SandboxCreationError as exc:
            self._destroy_unready_sandbox(sandbox_id, exc.info)
            raise

        # 等待沙箱准备
        readiness_kwargs = {"headers": info.request_headers} if info.request_headers else {}
        if not wait_for_sandbox_ready(info.sandbox_url, timeout=SANDBOX_LOCAL_PROVIDER_READY_TIMEOUT, **readiness_kwargs):
            # 集装箱在运行，但无人拥有:所有权由
            # ``_register_created_sandbox``
            # 在此门后公布。 在停止之前，先要求拆解租赁，这样
            # 同伴就不能同时采用尚未准备好的Pod#4248。
            self._destroy_unready_sandbox(sandbox_id, info)
            raise RuntimeError(f"Sandbox {sandbox_id} failed to become ready within timeout at {info.sandbox_url}")

        return self._register_created_sandbox(thread_id, sandbox_id, info, user_id=effective_user_id)

    async def _create_sandbox_async(self, thread_id: str | None, sandbox_id: str, *, user_id: str | None = None) -> str:
        """Async counterpart to ``_create_sandbox``."""
        await run_sync_lifecycle_operation(self._retire_absent_quarantine, sandbox_id)
        effective_user_id = self._effective_acquire_user_id(user_id)
        extra_mounts = await run_sync_lifecycle_operation(self._get_extra_mounts, thread_id, user_id=effective_user_id)
        provision_lark_cli_runtime = await run_sync_lifecycle_operation(self._lark_integration_active, effective_user_id)
        provision_lark_cli_broker = await run_sync_lifecycle_operation(self._lark_broker_active, effective_user_id)
        config_mount_exclusion_root = await run_sync_lifecycle_operation(
            self._local_config_mount_exclusion_root,
            thread_id,
            user_id=effective_user_id,
        )

        # 强制复制品:只有温泉容器才算作驱逐预算。
        # 活地沙箱被活地会话使用，不得强行截取。
        replicas, total = self._replica_count()
        if total >= replicas:
            evicted = await run_sync_lifecycle_operation(self._evict_oldest_warm)
            self._log_replicas_soft_cap(replicas, sandbox_id, evicted)

        create_kwargs = {}
        if config_mount_exclusion_root is not None:
            create_kwargs["config_mount_exclusion_root"] = config_mount_exclusion_root
        if isinstance(self._backend, RemoteSandboxBackend):
            create_kwargs["skills_container_path"] = self._configured_skills_container_path()
        try:
            info = await run_sync_lifecycle_operation(
                self._backend.create,
                thread_id,
                sandbox_id,
                extra_mounts=extra_mounts or None,
                user_id=effective_user_id,
                provision_lark_cli_runtime=provision_lark_cli_runtime,
                provision_lark_cli_broker=provision_lark_cli_broker,
                **create_kwargs,
            )
        except SandboxCreationError as exc:
            await run_sync_lifecycle_operation(self._destroy_unready_sandbox, sandbox_id, exc.info)
            raise

        # 等待沙箱在不阻碍事件回路的情况下准备。
        readiness_kwargs = {"headers": info.request_headers} if info.request_headers else {}
        if not await wait_for_sandbox_ready_async(
            info.sandbox_url,
            timeout=SANDBOX_LOCAL_PROVIDER_READY_TIMEOUT,
            **readiness_kwargs,
        ):
            # 集装箱在运行，但无人拥有:所有权由
            # ``_register_created_sandbox``
            # 在此门后公布。 在停止之前，先要求拆解租赁，这样
            # 同伴就不能同时采用尚未准备好的Pod#4248。
            await run_sync_lifecycle_operation(self._destroy_unready_sandbox, sandbox_id, info)
            raise RuntimeError(f"Sandbox {sandbox_id} failed to become ready within timeout at {info.sandbox_url}")

        # 注册会公布所有权(屏蔽商店 IO ),所以
        # 它像这条道路上的所有其他屏蔽步骤一样被卸载。
        return await run_sync_lifecycle_operation(self._register_created_sandbox, thread_id, sandbox_id, info, user_id=effective_user_id)

    def get(self, sandbox_id: str) -> Sandbox | None:
        """Get a sandbox by ID. Updates last activity timestamp.

        Stays a pure in-memory lookup: async tool paths call this directly on the
        event loop (``ensure_sandbox_initialized_async``), so it must not touch
        the ownership store — that is blocking filesystem or network IO depending
        on the backend. Ownership is published off the event loop on
        acquire/reclaim and refreshed by the renewal thread (see
        ``_renew_owned_leases``).

        Args:
            sandbox_id: The ID of the sandbox.

        Returns:
            The sandbox instance if found, None otherwise.
        """
        with self._lock:
            if sandbox_id in getattr(self, "_cleanup_retry_ids", set()):
                return None
            sandbox = self._sandboxes.get(sandbox_id)
            if sandbox is not None:
                self._last_activity[sandbox_id] = time.monotonic()
        return sandbox

    def get_scoped(
        self,
        sandbox_id: str,
        *,
        thread_id: str,
        user_id: str,
    ) -> Sandbox | None:
        """Return a cached client only for its recorded user/thread identity."""
        key = self._thread_key(thread_id, user_id)
        with self._lock:
            if sandbox_id in getattr(self, "_cleanup_retry_ids", set()):
                return None
            if self._thread_sandboxes.get(key) != sandbox_id:
                return None
            if self._active_sandbox_identity.get(sandbox_id) != key:
                return None
            sandbox = self._sandboxes.get(sandbox_id)
            if sandbox is not None:
                self._last_activity[sandbox_id] = time.monotonic()
            return sandbox

    def release(self, sandbox_id: str) -> None:
        """Release a sandbox from active use.

        Healthy sandboxes are parked in the warm pool for fast reuse. An unsafe
        implicit shell or ambiguous session creation is quarantined by runtime
        generation before destruction, so a failed stop cannot make discovery
        or a restarted Gateway erase unresolved server-side state.

        Release is best-effort at turn teardown: recycle failures are logged
        rather than propagated to the completed agent run.

        Args:
            sandbox_id: The ID of the sandbox to release.
        """
        with get_sandbox_lease_manager(self).reserve_idle_teardown(sandbox_id) as reserved:
            if not reserved:
                logger.info("Deferring release of sandbox %s: an execution holder or another teardown is still active", sandbox_id)
                return
            self._release_idle_sandbox(sandbox_id)

    def _release_idle_sandbox(self, sandbox_id: str) -> None:
        """Park or recycle while new execution bindings are excluded."""
        with self._lock:
            recycle_sandbox = self._sandboxes.get(sandbox_id)

        # 任何尚未完成的创建都放弃了，
        # 所以保守地将它运行时退役。
        # 先读待决，然后是待决的 - > 模糊的过渡不
        # 能在两次检查之间滑倒，而意外地进入了暖水池。
        if recycle_sandbox is not None and (getattr(recycle_sandbox, "has_pending_session_creates", False) is True or recycle_sandbox.requires_container_recycle):
            logger.warning(
                "Recycling sandbox %s instead of returning it to the warm pool after an uncertain shell outcome",
                sandbox_id,
            )
            try:
                self._destroy_tracked(
                    sandbox_id,
                    still_reapable=lambda: self._sandboxes.get(sandbox_id) is recycle_sandbox,
                )
            except Exception:
                logger.error(
                    "Failed to recycle quarantined sandbox %s",
                    sandbox_id,
                    exc_info=True,
                )
            return

        info = None
        sandbox = None
        thread_keys_to_remove: list[tuple[str, str]] = []

        with self._lock:
            sandbox = self._sandboxes.pop(sandbox_id, None)
            info = self._sandbox_infos.pop(sandbox_id, None)
            thread_keys_to_remove = [key for key, sid in self._thread_sandboxes.items() if sid == sandbox_id]
            for key in thread_keys_to_remove:
                del self._thread_sandboxes[key]
            active_identity = self._active_sandbox_identity.pop(sandbox_id, None)
            self._last_activity.pop(sandbox_id, None)
            # 公园在暖水池里——集装箱不断运行
            if info and sandbox_id not in self._warm_pool:
                self._warm_pool[sandbox_id] = (info, time.monotonic())
                self._warm_pool_identity[sandbox_id] = thread_keys_to_remove[0] if thread_keys_to_remove else active_identity

        if sandbox is not None:
            # 防御深度:关闭()已经吞下自己的错误。这
            # 个守护只保护未来关闭()不行为不当，因此
            # 主机侧客户端清理无法阻挡温暖池内的停车。
            try:
                sandbox.close()
            except Exception as e:
                logger.warning(f"Error closing sandbox {sandbox_id} during release: {e}")

        # 保持租借，同时温暖，这样同伴在重新开垦前不
        # 能采用+销毁，如果在漫长的转折中失效，则重
        # 新建立租借。 永远不要提高:转折已经结束，
        # 所以商店问题不能通过 after_agent,
        # 续约会话是实际保证——这只会缩小窗口。
        if info is not None:
            # 与续作会话一样的沉闷:刷新是商店的往返，
            # 而会话下回转会可以在飞行中收回这个温暖
            # 的入会，如果此后再无任何结果，只能放弃。
            epoch = self._acquire_epoch_of(sandbox_id)
            if not self._refresh_ownership(sandbox_id):
                logger.warning("Sandbox %s is owned by another instance; releasing it from this warm pool", sandbox_id)
                self._forget_lost_sandbox(sandbox_id, expected_epoch=epoch)

        logger.info(f"Released sandbox {sandbox_id} to warm pool (container still running)")

    def destroy(self, sandbox_id: str) -> bool:
        """Destroy a sandbox: stop the container and free all resources.

        Unlike release(), this actually stops the container.  Use this for
        explicit cleanup, capacity-driven eviction, or shutdown.

        The host-side HTTP client owned by the cached ``AioSandbox`` instance is
        closed alongside backend/container destruction so no client/socket
        resources leak (#2872).

        Args:
            sandbox_id: The ID of the sandbox to destroy.

        Returns:
            True when the container was destroyed. False when teardown was
            deferred because an execution/upload holder or a peer teardown is
            still active — the sandbox stays tracked and the deferred destroy
            is retried by the release/idle paths once the holders drain.
        """
        return self._destroy_tracked(sandbox_id, still_reapable=lambda: True)

    def _destroy_tracked(self, sandbox_id: str, *, still_reapable: Callable[[], bool], force: bool = False) -> bool:
        """``destroy()`` with a caller-supplied "is this still reapable" gate.

        Callers that decided to destroy *earlier* (the idle checker) pass their
        own predicate so the decision is re-validated in the same critical
        section that reserves the teardown. ``destroy()`` itself passes a
        constant: an explicit destroy is a decision made now.
        """
        reservation = contextlib.nullcontext(True) if force else get_sandbox_lease_manager(self).reserve_idle_teardown(sandbox_id)
        with reservation as reserved:
            if not reserved:
                logger.info("Deferring destroy of sandbox %s: an execution holder or another teardown is still active", sandbox_id)
                return False
            if not self._reserve_local_teardown(sandbox_id, still_reapable):
                logger.info("Skipping destroy of sandbox %s: re-acquired by this instance or already being torn down", sandbox_id)
                return False
            try:
                return self._destroy_reserved(sandbox_id)
            finally:
                self._finish_local_teardown(sandbox_id)

    def _destroy_reserved(self, sandbox_id: str) -> bool:
        with self._lock:
            sandbox = self._sandboxes.get(sandbox_id)
            info = self._sandbox_infos.get(sandbox_id)
            if info is None and (warm := self._warm_pool.get(sandbox_id)) is not None:
                info = warm[0]
        store = self._quarantine_store()
        with self._lock:
            retry_cleanup = sandbox_id in getattr(self, "_cleanup_retry_ids", set())
        retry_cleanup = retry_cleanup or (info is None and store.contains(SandboxInfo(sandbox_id, "")))
        if getattr(sandbox, "has_pending_session_creates", False) is True or getattr(sandbox, "requires_container_recycle", False) is True or (retry_cleanup and info is not None):
            if info is None:
                raise RuntimeError(f"Cannot quarantine sandbox {sandbox_id} without its runtime metadata")
            # 所有破坏路径都必须坚持到要求/不跟踪。
            # 如果存储失败，则保留肮脏客户及其续租，这样
            # 以后就闲置/沉没/隐藏销毁重置同一围栏。
            info.requires_replacement = True
            store.mark(info)

        # 将地方的预留地和所有权围栏都保留到停站。
        # 失败的停站必须保留一个世代相传的清理目标，然后
        # 才能失去其进行中元数据，否则第二次破坏就失败了。
        if not self._claim_ownership(sandbox_id, for_destroy=True):
            logger.warning("Refusing to destroy sandbox %s: owned by another instance", sandbox_id)
            return False

        if retry_cleanup:
            # 先前的失败站点可能已经丢失了终点， 或者被替换
            # 在相同的逻辑 ID 下。 使用现有的权威探测器。
            with self._held_teardown_lease(sandbox_id):
                if info is not None:
                    self._remove_tracked_sandbox(sandbox_id, expected_info=info)
                if sandbox is not None:
                    try:
                        sandbox.close()
                    except Exception as e:
                        logger.warning(f"Error closing sandbox {sandbox_id} during destroy: {e}")
                return self._complete_quarantined_teardown(sandbox_id, store, retire_replaced=False)

        if info:
            # 标记必须超过站口，而不是它所写的 TTL,心跳在出口
            # 时释放出来，同时在两种结果上。 在故障站上，容器可能
            # 仍然在上升，所以留下的标记会拒绝自己的会话 `take()`,
            # 直到 TTL 失效。 停止时，它会自动停止。
            # 错误仍然传播出 `with` `shutdown()`
            # 日志/沙箱，这已经不是这种方法的工作了。
            with self._held_teardown_lease(sandbox_id):
                try:
                    self._backend.destroy(info)
                except Exception:
                    self._remember_failed_teardown(sandbox_id, info)
                    self._remove_tracked_sandbox(sandbox_id, expected_info=info)
                    if sandbox is not None:
                        try:
                            sandbox.close()
                        except Exception as e:
                            logger.warning(f"Error closing sandbox {sandbox_id} after failed destroy: {e}")
                        sandbox = None
                    raise
                # 陈旧的完成不得排除替代的一代。
                self._remove_tracked_sandbox(sandbox_id, expected_info=info)
            logger.info(f"Destroyed sandbox {sandbox_id}")
        else:
            self._remove_tracked_sandbox(sandbox_id)
            # 无法将租赁合
            # 同留在
            # `del:` 中。
            self._release_ownership(sandbox_id)
        if sandbox is not None:
            try:
                sandbox.close()
            except Exception as e:
                logger.warning(f"Error closing sandbox {sandbox_id} during destroy: {e}")
        return True

    def reset(self) -> None:
        """Release process-local acquire workers when this instance is detached."""
        discard_sandbox_lease_manager(self)
        self._acquire_serializer.close()
        self._acquire_worker_executor.shutdown(wait=False, cancel_futures=True)

    def shutdown(self) -> None:
        """Shutdown all sandboxes. Thread-safe and idempotent."""
        with self._lock:
            # 关闭在锁下，守护每个活性/温暖的进行，因此
            # 在下面的快照后，任何获取都无法安装一个沙箱。
            self._admission_closed = True
            if self._shutdown_called:
                return
            self._shutdown_called = True

        try:
            self._stop_idle_checker()
            # 停止续约，然后拆卸履带所有权:破坏路径本身就声
            # 称拥有所有权，而续约赛跑的倒扣可以重新推出我们
            # 即将放弃的租约。 限时的加时失败时拒绝访问必须完
            # 成，因此每次重试仍然拥有所有活跃而温暖的入场。
            self._stop_lease_renewal()
        except Exception:
            with self._lock:
                self._shutdown_called = False
            raise

        # 在已知两个维护工人停止前， 请不要分
        # 解跟踪沙箱。 如果两个连接失败， 每
        # 一个活跃而温暖的输入都必须进行重试。
        with self._lock:
            pending = getattr(self, "_cleanup_retry_ids", set())
            sandbox_ids = list(set(self._sandboxes) | pending)
            warm_items = [(sid, item) for sid, item in self._warm_pool.items() if sid not in pending]

        logger.info(f"Shutting down {len(sandbox_ids)} active + {len(warm_items)} warm-pool sandbox(es)")

        failed: set[str] = set()
        for sandbox_id in sandbox_ids:
            try:
                # 关闭已经阻止了维修工人，并关闭了整
                # 个提供方。 退位者还必须清理未完成
                # 的处决，其委托人在中断后已经脱身。
                destroyed = self._destroy_tracked(sandbox_id, still_reapable=lambda: True, force=True)
                if not destroyed:
                    failed.add(sandbox_id)
            except Exception as e:
                failed.add(sandbox_id)
                logger.error(f"Failed to destroy sandbox {sandbox_id} during shutdown: {e}")

        for sandbox_id, (info, _) in warm_items:
            # 帮助者会在其保留下移除成功的条目，并为
            # 下一次尝试保留了跟踪或隔离失败的条目。
            try:
                destroyed = self._destroy_warm_entry(sandbox_id, info, reason="shutdown", still_reapable=lambda sid=sandbox_id, expected=info: self._warm_pool.get(sid, (None,))[0] is expected)
            except Exception as e:
                logger.error(f"Failed to destroy warm-pool sandbox {sandbox_id} during shutdown: {e}")
                destroyed = False
            if not destroyed:
                failed.add(sandbox_id)

        # 已知的对等方拥有自己的清理。 未知的所有权或失败的停
        # 止必须保留记录、 管理器和后端， 以进行明确的重试。
        for sandbox_id in list(failed):
            epoch = self._acquire_epoch_of(sandbox_id)
            try:
                owner = self._ownership.owner(sandbox_id)
            except OwnershipBackendError:
                continue
            if owner is not None and owner != self._owner_id:
                self._forget_lost_sandbox(sandbox_id, expected_epoch=epoch)
                with self._lock:
                    if sandbox_id not in self._sandboxes and sandbox_id not in self._warm_pool:
                        failed.remove(sandbox_id)
                        getattr(self, "_cleanup_retry_ids", set()).discard(sandbox_id)

        if failed:
            with self._lock:
                self._shutdown_called = False
                self._cleanup_retry_ids = getattr(self, "_cleanup_retry_ids", set()) | failed
            raise RuntimeError(f"Failed to destroy {len(failed)} sandbox(es) during AIO shutdown; retry shutdown")

        try:
            self._ownership.close()
        except Exception as e:
            logger.warning(f"Error closing sandbox ownership store during shutdown: {e}")

        discard_sandbox_lease_manager(self)
        self._acquire_serializer.close()
        self._acquire_worker_executor.shutdown(wait=False, cancel_futures=True)
