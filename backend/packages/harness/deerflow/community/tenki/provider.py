"""``TenkiSandboxProvider`` — DeerFlow :class:`SandboxProvider` backed by Tenki.

Integrates `Tenki <https://tenki.cloud>`_ cloud sandboxes as a DeerFlow sandbox
backend. Each sandbox is an isolated cloud microVM created from a stock base
image; the provider creates one per ``(user, thread)`` and reuses it within the
process, parking released sandboxes in a warm pool (shared
:class:`WarmPoolLifecycleMixin` machinery) for fast reclaim.

Config is read off :class:`SandboxConfig` (``extra="allow"``), so Tenki keys may
appear under ``sandbox:`` in ``config.yaml`` even though they are not declared on
the model — see this package's ``__init__`` docstring for the full set.

The Tenki SDK is imported lazily (``_import_client``) so the harness — and every
other provider — installs without ``tenki``; the dependency is only
needed once this provider is selected.
"""

from __future__ import annotations

import atexit
import logging
import shlex
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from deerflow.config import get_app_config
from deerflow.sandbox.acquire_serialization import AcquireSerializer
from deerflow.sandbox.identity import derive_sandbox_scope_token
from deerflow.sandbox.sandbox import Sandbox, _validate_extra_env
from deerflow.sandbox.sandbox_provider import SandboxProvider

from ..warm_pool_lifecycle import WarmPoolLifecycleMixin
from .sandbox import DEFAULT_TENKI_HOME_DIR, TenkiSandbox

if TYPE_CHECKING:
    from tenki_sandbox import Client

logger = logging.getLogger(__name__)

_SANDBOX_NAME_PREFIX = "deer-flow-tenki-"
# 腾基终止 a 沙箱最大寿命(~30 分钟默认),这将会默默地放
# 弃一个长期运行的会话'""州中论". DeerFlow 拥有
# 这里的生命周期——温水池 idle_timeout 收获未使用
# 沙箱 ——所以要求一生能比研究活得更舒适。
# sandbox.max_duration (秒);0回落到Tenki账户默认。
DEFAULT_MAX_DURATION = 4 * 60 * 60
# 靴子是最佳的，并握有镜面的获取锁，所以将它绑
# 定:在这里被绞死 e.g,卡住的sudo(
# 被困),否则会无限期地拖住它，然后排队，然后
# 得到它。一个超时退出会掉到现有的警告路径去。
_BOOTSTRAP_TIMEOUT = 30.0


def _bootstrap_script(home_dir: str) -> str:
    """Materialise DeerFlow's virtual path layout inside the sandbox.

    Tenki sandboxes run as the unprivileged ``tenki`` user with ``/mnt``
    root-owned, so ``mkdir -p /mnt/user-data/...`` fails with Permission denied.
    Mirroring ``community/e2b_sandbox``, we create the real backing directories
    under the writable HOME and best-effort ``sudo``-symlink ``/mnt/user-data``
    to it so commands using the documented ``/mnt/...`` paths still work. If
    sudo is unavailable the symlink step is skipped; the file APIs keep working
    via :meth:`TenkiSandbox._resolve_path`'s home remap.

    ``sudo -n`` (non-interactive) is deliberate: if the tenki user's sudoers
    entry needs a password, a bare ``sudo`` on a tty-allocating exec would block
    on the password prompt and — with this call's exec timeout — stall the whole
    acquire. ``-n`` fails fast instead, and the existing ``|| true`` swallows it.
    """
    home = shlex.quote(home_dir)
    return (
        f"mkdir -p {home}/workspace {home}/uploads {home}/outputs; "
        f"if command -v sudo >/dev/null 2>&1; then "
        f"  if [ ! -e /mnt/user-data ] || [ -L /mnt/user-data ]; then "
        f"    sudo -n ln -sfn {home} /mnt/user-data 2>/dev/null || true; "
        f"  fi; "
        f"fi; "
        f"echo BOOTSTRAP_OK"
    )


def _import_client() -> type[Client]:
    """Import Tenki's ``Client`` lazily.

    Kept out of module import so the harness (and every other provider) installs
    without Tenki; the dependency is only needed once this provider is selected.
    """
    try:
        from tenki_sandbox import Client
    except ImportError as e:  # pragma: no cover - depends on the optional dependency
        raise ImportError("TenkiSandboxProvider requires the optional 'tenki' dependency (it provides the tenki_sandbox module). Install it with: pip install 'deerflow-harness[tenki]' or pip install tenki.") from e
    return Client


class _ShutdownIncompleteError(RuntimeError):
    """Cleanup still owns acquisitions or remote terminations that need retry."""


class TenkiSandboxProvider(WarmPoolLifecycleMixin[TenkiSandbox], SandboxProvider):
    """Run each DeerFlow sandbox as a Tenki cloud microVM."""

    uses_thread_data_mounts = False
    needs_upload_permission_adjustment = True
    _idle_checker_thread_name = "tenki-idle-reaper"

    @staticmethod
    def _sandbox_id(thread_id: str, user_id: str) -> str:
        """Deterministic sandbox ID from user/thread scope.

        Includes user_id so a sandbox created for one user's bucket cannot be
        reclaimed by another user's thread with the same thread_id. The warm
        pool is keyed by this id alone (``_reclaim_warm_pool`` looks it up
        directly, with no full-seed fallback), so on a hosted multi-tenant
        gateway a hash collision would let one user reclaim another's parked
        sandbox. 64 bits, like community/e2b_sandbox, keeps that negligible.
        """
        return derive_sandbox_scope_token(user_id=user_id, thread_id=thread_id)

    # ── 提供方生命周期 ──

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sandboxes: dict[str, TenkiSandbox] = {}
        self._thread_sandboxes: dict[tuple[str, str], str] = {}
        self._warm_pool: dict[str, tuple[TenkiSandbox, float]] = {}
        self._acquire_serializer: AcquireSerializer[str] = AcquireSerializer(thread_name_prefix="tenki-acquire-wait")
        self._idle_checker_stop = threading.Event()
        self._idle_checker_thread: threading.Thread | None = None
        self._shutdown_called = False
        self._shutdown_complete = False
        self._shutdown_lock = threading.Lock()
        self._accepting = True
        self._acquires = 0
        # 对象身份事项:一个被替换者可以拥有相同的
        # 逻辑代号，而一个更老的远程代仍然需要终止。
        self._pending_closes: dict[int, TenkiSandbox] = {}
        self._closing: set[int] = set()
        self._client: Client | None = None
        self._config = self._load_config()
        atexit.register(self._shutdown_at_exit)
        self._start_idle_checker()

    def _load_config(self) -> dict[str, Any]:
        sandbox_config = get_app_config().sandbox

        def _opt(name: str, default: Any = None) -> Any:
            return getattr(sandbox_config, name, default)

        api_key = _opt("api_key")
        replicas = _opt("replicas")
        idle_timeout = _opt("idle_timeout")
        max_duration = _opt("max_duration")
        sticky = _opt("sticky", False)
        environment = dict(_opt("environment") or {})
        # 在一个错配置的密钥上失速 e.g. "坏键":每发调用
        # 后被打入相同的 POSIX -名检查入
        # execute_command,但这个静态的相接后被合并到每个指令中，
        # 否则只会被表面打乱 SDK,在创建/执行时间出现错误。
        _validate_extra_env(environment)
        # Tenki 1.x被移除的项目: ``Client.create`` 不再需
        # 要 project_id 和 IdentityWorkspace 不再携带
        # ``projects``. 范围是工作空间本身，警告而不是失败，所以一个现
        # 有的 config.yaml 保持启动—— SandboxConfig 是"
        # 额外",所以一个被扭曲的密钥否则会被任何人读取，并且默默地改变范围如何解决。
        if _opt("project_id") is not None:
            logger.warning("sandbox.project_id is ignored: Tenki 1.x removed projects. Scope is resolved by workspace alone — set sandbox.workspace_id if the account has more than one.")
        return {
            "max_duration": float(max_duration if max_duration is not None else DEFAULT_MAX_DURATION),
            # 默认关闭 SDK 默认 )。 温池沙箱保持旋转间
            # 运行， 所以主机只将问题固定在部署上， 而部署时
            # 也会暂停/ 重置。 显示它， 而不是为他们决定。
            "sticky": TypeAdapter(bool).validate_python(sticky) if sticky is not None else False,
            "api_key": api_key,  # None - SDK 回落到 TENKI_API_KEY / TENKI_AUTH_TOKEN
            "base_url": _opt("base_url"),
            "image": _opt("image"),  # None — Tenki 账户默认基站图像
            "home_dir": _opt("home_dir") or DEFAULT_TENKI_HOME_DIR,
            "workspace_id": _opt("workspace_id"),
            "cpu_cores": _opt("cpu_cores"),
            "memory_mb": _opt("memory_mb"),
            "environment": environment,
            "replicas": replicas if replicas is not None else self.DEFAULT_REPLICAS,
            "idle_timeout": idle_timeout if idle_timeout is not None else self.DEFAULT_IDLE_TIMEOUT,
        }

    def _get_client(self) -> Client:
        with self._lock:
            if self._client is not None:
                return self._client
        client_cls = _import_client()
        client = client_cls(auth_token=self._config["api_key"], base_url=self._config["base_url"])
        with self._lock:
            if self._client is None:
                self._client = client
            return self._client

    def _resolve_scope(self) -> str | None:
        """Return the workspace id to create in, auto-selecting when unambiguous.

        Tenki 1.x scopes a sandbox by workspace; the project layer that 0.4.0
        required is gone from both ``Client.create`` and ``IdentityWorkspace``.
        When the caller didn't set ``workspace_id`` in config, pick it if the
        account has exactly one workspace; otherwise raise with the choices so
        the operator can set it.
        """
        workspace_id = self._config["workspace_id"]
        if workspace_id is not None:
            return workspace_id

        identity = self._get_client().who_am_i()
        workspaces = list(identity.workspaces or [])
        workspace = self._require_single(workspaces, "workspace", "workspace_id")
        return workspace.id

    @staticmethod
    def _require_single(items: list[Any], kind: str, param: str) -> Any:
        if len(items) != 1:
            raise ValueError(f"Could not auto-select a Tenki {kind}; set sandbox.{param} in config.yaml. Found: {[(getattr(i, 'id', None), getattr(i, 'name', None)) for i in items]}")
        return items[0]

    @staticmethod
    def _thread_key(thread_id: str, user_id: str | None) -> tuple[str, str]:
        return (user_id or "", thread_id)

    @classmethod
    def _sandbox_name(cls, sandbox_id: str) -> str:
        return f"{_SANDBOX_NAME_PREFIX}{sandbox_id}"

    def _start_idle_checker(self) -> None:
        """Start idle cleanup when enabled; idle_timeout=0 keeps it disabled."""
        if self._config["idle_timeout"] <= 0:
            return
        super()._start_idle_checker()

    def _active_count_locked(self) -> int:
        return len(self._sandboxes) + len(self._pending_closes)

    def _cleanup_idle_resources(self, idle_timeout: float) -> None:
        self._retry_pending_closes()
        super()._cleanup_idle_resources(idle_timeout)

    def _destroy_warm_entry(self, sandbox_id: str, entry: TenkiSandbox, *, reason: str) -> None:
        self._close_quietly(entry, context=f"warm pool, reason={reason}")

    def _invalidate_sandbox(self, sandbox_id: str, reason: str, *, expected_sandbox: TenkiSandbox | None = None) -> None:
        """Destroy and deregister a sandbox after a terminal command-path failure."""
        to_close: TenkiSandbox | None = None
        with self._lock:
            active = self._sandboxes.get(sandbox_id)
            warm_entry = self._warm_pool.get(sandbox_id)
            current = active or (warm_entry[0] if warm_entry is not None else None)
            if expected_sandbox is not None and current is not expected_sandbox:
                # 已经飞行的操作在另一起故障拆除了它们的适
                # 配器并获得重建了这个范围后，可能会失败。
                # 逻辑id是稳定的。只有发端适配器拥
                # 有使这种活性或温暖的一代无效的权利。
                logger.debug("Ignoring late terminal failure from replaced Tenki sandbox %s: %s", sandbox_id, reason)
                return
            active = self._sandboxes.pop(sandbox_id, None)
            warm_entry = self._warm_pool.pop(sandbox_id, None)
            for key in [k for k, sid in self._thread_sandboxes.items() if sid == sandbox_id]:
                self._thread_sandboxes.pop(key, None)
            to_close = active or (warm_entry[0] if warm_entry is not None else None)
            if to_close is not None:
                # 解除了注册，在解剖上转移所有权。关闭时
                # 必须看到这个把手，甚至在它接近工人之前。
                self._pending_closes[id(to_close)] = to_close

        if to_close is None:
            logger.warning("Tenki sandbox %s failed terminally but was not tracked: %s", sandbox_id, reason)
            return
        logger.warning("Invalidating Tenki sandbox %s after terminal failure: %s", sandbox_id, reason)
        self._close_quietly(to_close, context="terminal failure")

    # 获得/释放 QQ

    @contextmanager
    def _acquiring(self) -> Iterator[None]:
        with self._lock:
            if not self._accepting:
                raise RuntimeError("Tenki provider is retired or shutting down")
            self._acquires += 1
        try:
            yield
        finally:
            with self._lock:
                self._acquires -= 1

    def acquire(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        with self._acquiring():
            if thread_id is None:
                sandbox_id = str(uuid.uuid4())[:8]
                sandbox = self._create_sandbox(sandbox_id)
                return self._publish_sandbox(sandbox)

            key = self._thread_key(thread_id, user_id)
            sandbox_id = self._sandbox_id(thread_id, user_id or "")
            with self._acquire_serializer.hold(sandbox_id):
                return self._acquire_scope_locked(key, sandbox_id)

    def _publish_sandbox(self, sandbox: TenkiSandbox, key: tuple[str, str] | None = None) -> str:
        with self._lock:
            if self._accepting:
                self._sandboxes[sandbox.id] = sandbox
                if key is not None:
                    self._thread_sandboxes[key] = sandbox.id
                return sandbox.id
        # 同步 SDK 工人通过这次清理拥有了它的手柄，
        # 即使当Aync呼叫器在创作运行时放弃了等待。
        self._close_quietly(sandbox, context="acquired after provider retirement")
        raise RuntimeError("Tenki provider retired or shut down during acquire")

    async def acquire_async(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Acquire without blocking the event loop.

        The entire synchronous acquire (serializer wait + body) runs on the
        serializer's dedicated executor — never the default executor. A
        cancelled awaiter abandons the worker thread, which runs to
        completion and releases the hold itself, so a retry serializes
        behind it instead of overlapping the abandoned body.
        """
        acquire = partial(self.acquire, thread_id, user_id=user_id)
        return await self._acquire_serializer.run_on_executor(acquire)

    def _acquire_scope_locked(self, key: tuple[str, str], sandbox_id: str) -> str:
        with self._lock:
            if not self._accepting:
                raise RuntimeError("Tenki provider is retired or shutting down")
            existing = self._thread_sandboxes.get(key)
            if existing is not None and existing in self._sandboxes:
                return existing

        reclaimed = self._reclaim_warm_pool(sandbox_id)
        if reclaimed is not None:
            with self._lock:
                if not self._accepting:
                    raise RuntimeError("Tenki provider retired or shut down during acquire")
                self._thread_sandboxes[key] = reclaimed
            return reclaimed

        sandbox = self._create_sandbox(sandbox_id)
        return self._publish_sandbox(sandbox, key)

    def _create_sandbox(self, sandbox_id: str) -> TenkiSandbox:
        # 强制复制软盖:如果活性+温暖
        # 处于容量，驱逐最古老的暖沙箱。
        replicas, total = self._replica_count()
        if total >= replicas:
            evicted = self._evict_oldest_warm()
            self._log_replicas_soft_cap(replicas, sandbox_id, evicted)

        client = self._get_client()
        workspace_id = self._resolve_scope()
        create_kwargs: dict[str, Any] = {
            "name": self._sandbox_name(sandbox_id),
            "workspace_id": workspace_id,
            "sticky": self._config["sticky"],
            # 等待我们自己(在下方),而不是在内部创造(:
            # 创建(wait= True ) 将会话处理器仍局部到
            # SDK,所以准备失败会泄露出一个运行，计费
            # microVM,这个提供方永远不会看到，也永远不会终止。
            "wait": False,
        }
        if self._config["max_duration"] > 0:
            create_kwargs["max_duration"] = self._config["max_duration"]
        for key in ("image", "cpu_cores", "memory_mb"):
            if self._config[key] is not None:
                create_kwargs[key] = self._config[key]
        if self._config["environment"]:
            create_kwargs["env"] = self._config["environment"]

        remote = client.create(**create_kwargs)
        try:
            remote.wait_ready()
        except Exception:
            self._terminate_orphan(sandbox_id, remote)
            raise

        # 唯物化 DeerFlow 在可写 HOME 下虚拟路径布局。
        # Best-effort:在失败时，文件API仍然通过家用回图工作。
        try:
            result = remote.exec("sh", "-lc", _bootstrap_script(self._config["home_dir"]), timeout=_BOOTSTRAP_TIMEOUT)
            if result.timed_out or result.exit_code not in (0, None) or "BOOTSTRAP_OK" not in (result.stdout_text or ""):
                logger.warning(
                    "Tenki bootstrap for %s exited code=%s timed_out=%s stderr=%s",
                    sandbox_id,
                    result.exit_code,
                    result.timed_out,
                    (result.stderr_text or "").strip(),
                )
        except Exception as e:
            logger.warning("Tenki bootstrap for %s raised: %s", sandbox_id, e)
        logger.info("Created Tenki sandbox %s (name=%s)", sandbox_id, self._sandbox_name(sandbox_id))
        sandbox = TenkiSandbox(
            sandbox_id,
            remote,
            default_env=self._config["environment"],
            home_dir=self._config["home_dir"],
            on_terminal_failure=lambda failed_id, reason: self._invalidate_sandbox(failed_id, reason, expected_sandbox=sandbox),
        )
        return sandbox

    def _terminate_orphan(self, sandbox_id: str, remote: Any) -> None:
        """Terminate a microVM that was created but never handed to the adapter."""
        self._close_quietly(TenkiSandbox(sandbox_id, remote), context="readiness failure")

    def _close_quietly(self, sandbox: TenkiSandbox, *, context: str) -> None:
        """Own termination until accepted, retaining failures for a later sweep."""
        token = id(sandbox)
        with self._lock:
            self._pending_closes[token] = sandbox
            if token in self._closing:
                return
            self._closing.add(token)
        closed = False
        try:
            sandbox.close()
        except Exception as e:
            logger.warning("Error closing Tenki sandbox %s (%s): %s", sandbox.id, context, e)
        else:
            closed = True
        finally:
            with self._lock:
                if closed:
                    self._pending_closes.pop(token, None)
                self._closing.discard(token)

    def _retry_pending_closes(self) -> None:
        with self._lock:
            pending = list(self._pending_closes.values())
        for sandbox in pending:
            self._close_quietly(sandbox, context="retry termination")

    def get(self, sandbox_id: str) -> Sandbox | None:
        with self._lock:
            return self._sandboxes.get(sandbox_id)

    def release(self, sandbox_id: str) -> None:
        """Release a sandbox into the warm pool — the microVM stays running.

        The sandbox moves from ``_sandboxes`` to ``_warm_pool`` and its
        ``_thread_sandboxes`` entries are cleared. It is NOT terminated unless
        shutdown has already begun.
        """
        close_sandbox: TenkiSandbox | None = None
        with self._lock:
            sandbox = self._sandboxes.pop(sandbox_id, None)
            for key in [k for k, sid in self._thread_sandboxes.items() if sid == sandbox_id]:
                self._thread_sandboxes.pop(key, None)
            if sandbox is None:
                return
            if self._shutdown_called:
                close_sandbox = sandbox
                self._pending_closes[id(sandbox)] = sandbox
            else:
                self._warm_pool[sandbox_id] = (sandbox, time.monotonic())

        if close_sandbox is not None:
            self._close_quietly(close_sandbox, context="released during shutdown")
            logger.info("Requested termination of released Tenki sandbox %s because shutdown is in progress", sandbox_id)
        else:
            logger.info("Released Tenki sandbox %s to warm pool (microVM still running)", sandbox_id)

    def _reclaim_warm_pool(self, sandbox_id: str) -> str | None:
        """Reclaim a warm-pool sandbox by id after a liveness health check.

        Returns sandbox_id on success, None if not present or the health check
        fails (the dead entry is destroyed).
        """
        with self._lock:
            if sandbox_id not in self._warm_pool:
                return None
            sandbox, _ = self._warm_pool[sandbox_id]

        try:
            result = sandbox.execute_command("echo ok", timeout=10)
            # 登录壳剖面可以围绕探测器标记添加stdout/stderr.
            # 继续拒绝适配器故障诊断，即使"ok"被打印出。
            lines = result.splitlines()
            healthy = "ok" in lines and not any(line.startswith(("Error:", "Exit Code:")) for line in lines)
            if not healthy:
                logger.warning("Tenki warm-pool sandbox %s health check failed: %s", sandbox_id, result)
        except Exception as e:
            logger.warning("Tenki warm-pool sandbox %s health check error: %s", sandbox_id, e)
            healthy = False

        if not healthy:
            with self._lock:
                warm_entry = self._warm_pool.pop(sandbox_id, None)
            if warm_entry is not None:
                self._destroy_warm_entry(sandbox_id, warm_entry[0], reason="health_check_failed")
            return None

        with self._lock:
            warm_entry = self._warm_pool.pop(sandbox_id, None)
            if warm_entry is None:
                return None  # 与另一人相赛会话
            admitted = self._accepting
            if admitted:
                self._sandboxes[sandbox_id] = warm_entry[0]

        if not admitted:
            self._close_quietly(warm_entry[0], context="reclaimed after provider retirement")
            raise RuntimeError("Tenki provider retired or shut down during acquire")

        logger.info("Reclaimed warm-pool Tenki sandbox %s", sandbox_id)
        return sandbox_id

    def reset(self) -> None:
        """Park tracked sandboxes into this instance's warm pool for later cleanup.

        ``reset_sandbox_provider()`` drops the singleton and calls this so config
        changes take effect on the next construction. Teardown belongs to
        ``shutdown()``; reset leaves running microVMs alive but visible to this
        instance's idle reaper and atexit shutdown instead of orphaning them.
        """
        with self._lock:
            self._accepting = False
            now = time.monotonic()
            for sandbox_id, sandbox in self._sandboxes.items():
                self._warm_pool.setdefault(sandbox_id, (sandbox, now))
            self._sandboxes.clear()
            self._thread_sandboxes.clear()
            self._acquire_serializer.close()

    def _shutdown_at_exit(self) -> None:
        try:
            self.shutdown()
        except _ShutdownIncompleteError as e:
            logger.warning("%s", e)

    def shutdown(self) -> None:
        # 关闭复工清理但永远不重新开放。 无法强制
        # 取消 SDK 电话:其工人保留所有权并关
        # 闭了后期的手柄。 报告未完成的工作而不是
        # 假装耗尽它，或者阻止关闭无限制远程电话。
        with self._shutdown_lock:
            with self._lock:
                if self._shutdown_complete:
                    return
                self._shutdown_called = True
                self._accepting = False
            self._acquire_serializer.close()
            self._stop_idle_checker()
            with self._lock:
                active = list(self._sandboxes.values())
                warm = [sandbox for sandbox, _ in self._warm_pool.values()]
                self._sandboxes.clear()
                self._warm_pool.clear()
                self._thread_sandboxes.clear()
                previous_pending = list(self._pending_closes.values())
            for sandbox in {id(box): box for box in active + warm + previous_pending}.values():
                self._close_quietly(sandbox, context="shutdown")
            with self._lock:
                if self._acquires or self._pending_closes:
                    raise _ShutdownIncompleteError(f"Tenki shutdown incomplete: {self._acquires} acquires and {len(self._pending_closes)} terminations pending; retry shutdown")
                self._shutdown_complete = True
