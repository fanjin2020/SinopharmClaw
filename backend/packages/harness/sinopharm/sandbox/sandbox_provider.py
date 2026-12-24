import asyncio
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from sinopharm.config import get_app_config
from sinopharm.reflection import resolve_class
from sinopharm.sandbox.lease import run_sync_lifecycle_operation
from sinopharm.sandbox.sandbox import Sandbox

if TYPE_CHECKING:
    from sinopharm.skills.projection import SkillProjectionPaths


class SandboxProvider(ABC):
    """Abstract base class for sandbox providers"""

    uses_thread_data_mounts: bool = False
    needs_upload_permission_adjustment: bool = True
    # 能够执行一个线索智能体的物理技能视图，横跨当前提
    # 供方的代理可访问工具表面。主机备份提供方在每次弹壳
    # 访问时必须返回 False,以绕过管理路径映射。
    supports_agent_skill_isolation: bool = False

    @abstractmethod
    def acquire(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Acquire a sandbox environment and return its ID.

        Returns:
            The ID of the acquired sandbox environment.
        """
        pass

    async def acquire_async(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Acquire a sandbox without blocking the event loop.

        Most sandbox providers expose a synchronous lifecycle API because local
        Docker/provisioner operations are blocking. Async runtimes should call
        this method so those blocking operations run in a worker thread instead
        of stalling the event loop.
        """
        return await asyncio.to_thread(self.acquire, thread_id, user_id=user_id)

    def sync_agent_skills(
        self,
        sandbox_id: str,
        *,
        thread_id: str,
        user_id: str,
        projection: "SkillProjectionPaths",
    ) -> None:
        """Synchronize a prepared thread skill projection into a sandbox.

        Bind-mount providers observe the stable projection roots directly and
        use this no-op implementation. Upload-based providers override it.
        """

    async def sync_agent_skills_async(
        self,
        sandbox_id: str,
        *,
        thread_id: str,
        user_id: str,
        projection: "SkillProjectionPaths",
    ) -> None:
        """Async wrapper that keeps lifecycle ownership until sync finishes."""
        await run_sync_lifecycle_operation(
            self.sync_agent_skills,
            sandbox_id,
            thread_id=thread_id,
            user_id=user_id,
            projection=projection,
        )

    @abstractmethod
    def get(self, sandbox_id: str) -> Sandbox | None:
        """Get a sandbox environment by ID.

        Args:
            sandbox_id: The ID of the sandbox environment to retain.
        """
        pass

    def get_scoped(
        self,
        sandbox_id: str,
        *,
        thread_id: str,
        user_id: str,
    ) -> Sandbox | None:
        """Return an active sandbox only when it belongs to this identity.

        This hook must remain a non-blocking in-memory lookup. Providers that
        do not implement identity-aware lookup fail closed; the caller then
        resolves the canonical sandbox through ``acquire``.
        """
        del sandbox_id, thread_id, user_id
        return None

    @abstractmethod
    def release(self, sandbox_id: str) -> None:
        """Release a sandbox environment.

        Args:
            sandbox_id: The ID of the sandbox environment to destroy.
        """
        pass

    def reset(self) -> None:
        """Clear cached state that survives provider instance replacement.

        Provider overrides can release resources and make the instance unusable.
        """
        pass

    def sandbox_network_mode(self) -> str:
        """Return the provider's effective outbound network mode."""
        return "open"

    def sandbox_network_temporary_grant_ttl(self) -> int:
        return 300

    def consume_network_policy_events(self, sandbox_id: str) -> list[dict[str, object]]:
        """Claim the oldest unsurfaced trusted-proxy event for a sandbox.

        Providers without a managed network policy use the empty default.
        """
        del sandbox_id
        return []

    async def consume_network_policy_events_async(self, sandbox_id: str) -> list[dict[str, object]]:
        return await run_sync_lifecycle_operation(
            self.consume_network_policy_events,
            sandbox_id,
        )

    def deny_pending_network_policy_events(self, sandbox_id: str) -> bool:
        """Atomically deny all unsurfaced trusted-proxy events for a sandbox."""
        del sandbox_id
        return False

    async def deny_pending_network_policy_events_async(self, sandbox_id: str) -> bool:
        return await run_sync_lifecycle_operation(
            self.deny_pending_network_policy_events,
            sandbox_id,
        )

    def decide_network_policy_request(self, sandbox_id: str, request_id: str, decision: str) -> bool:
        """Apply a user decision to one trusted-proxy event."""
        del sandbox_id, request_id, decision
        return False

    async def decide_network_policy_request_async(self, sandbox_id: str, request_id: str, decision: str) -> bool:
        return await run_sync_lifecycle_operation(
            self.decide_network_policy_request,
            sandbox_id,
            request_id,
            decision,
        )


_default_sandbox_provider: SandboxProvider | None = None
# 守护每一次读写 `_default_sandbox_provider`. 单通从一个以上的 OS 线程 e.g. 主事件循环和运行自有回路的飞舒通道线程可以到达，因此，
# 光验时创建可以双回初始化提供方，不同步的重设/下沉赛车可以手接调用方 `None` 或被撕破的例。 下方每个访问全球的通道都使用。
# ,包括读出后返回 `get_sandbox_provider()` 的锁。
#
# 锁只看守参考交换机提供方回调( N)`__init__`, `reset()`,
# `shutdown()`和动态导入 `resolve_class()`
# 运行 * 外部 * 锁: 它们都是插件提供( )
# `config.sandbox.use` ),并且可能缓慢，或者更糟糕的是，重新
# 进入这些生命周期功能。 `threading.Lock` 将他们之间,
# 自动锁定提供方，并在缓慢的拆卸过程中将每个同时被
# 封住 `get()`。将回调关闭锁可以避免两者。
_provider_lock = threading.Lock()

# 目前拥有的宿主网关年寿命)数量提供方年)已停用。
# 提供方建造时正向留相 SIGTERM / SIGINT 宿主，在召唤前排出飞
# 行中跑道 `shutdown_sandbox_provider()`. 由
# `_provider_lock` 守卫。由提供方建造者阅读，从未被它所覆盖。
_host_shutdown_owners = 0


@contextmanager
def hold_sandbox_shutdown_ownership() -> Iterator[None]:
    """Declare that the host, not provider signal handlers, shuts sandboxes down.

    Enter this before any provider can be built. Providers built inside it skip
    their SIGTERM/SIGINT handlers and keep the SIGHUP fallback, since uvicorn
    does not handle SIGHUP. A provider built earlier keeps the handlers it
    already installed.
    """
    global _host_shutdown_owners
    with _provider_lock:
        _host_shutdown_owners += 1
    try:
        yield
    finally:
        with _provider_lock:
            _host_shutdown_owners -= 1


def host_owns_sandbox_shutdown() -> bool:
    """Return whether a host currently owns sandbox provider shutdown."""
    with _provider_lock:
        return _host_shutdown_owners > 0


def get_initialized_sandbox_provider() -> SandboxProvider | None:
    """Return the provider only when another lifecycle path initialized it."""
    with _provider_lock:
        return _default_sandbox_provider


def get_sandbox_provider(**kwargs) -> SandboxProvider:
    """Get the sandbox provider singleton.

    Returns a cached singleton instance. Use `reset_sandbox_provider()` to clear
    the cache, or `shutdown_sandbox_provider()` to properly shutdown and clear.

    Returns:
        A sandbox provider instance.
    """
    global _default_sandbox_provider
    # 快路:单个被锁读出，所以同时重置/下沉不
    # 能 null 在检查和回取之间实现全局。
    with _provider_lock:
        if _default_sandbox_provider is not None:
            return _default_sandbox_provider

    # 冷启动。 解析 + 构建到锁外: 导入和提供方构
    # 建器是插件代码， 并且不能在非惯用锁下运行。 构造
    # 可能与另一个呼叫器相竞争。 我们在锁下进行调节。
    config = get_app_config()
    cls = resolve_class(config.sandbox.use, SandboxProvider)
    provider = cls(**kwargs)

    with _provider_lock:
        if _default_sandbox_provider is None:
            _default_sandbox_provider = provider
            return provider
        # 我们输掉了安装比赛:另一场会话先到， `winner`
        # 在同一锁下读取，所以它总是活生生的例子，从不 None.
        winner = _default_sandbox_provider

    # 放弃我们刚刚建造的实验(在锁外),因为提供方有副作用的建造者
    # e.g. AioSandboxProvider 开始一个闲
    # 置的检查者会话，这让孤儿泪下，以免它漏出——问题#3721.
    if hasattr(provider, "shutdown"):
        provider.shutdown()
    return winner


def reset_sandbox_provider() -> None:
    """Reset the sandbox provider singleton.

    This clears the cached instance without calling shutdown directly.
    The next call to `get_sandbox_provider()` will create a new instance.
    Useful for testing or when switching configurations.

    Providers can override `reset()` to clear any module-level state they keep
    alive across instances (for example, `LocalSandboxProvider`'s cached
    `LocalSandbox` singleton). Without it, config/mount changes would not take
    effect on the next acquire().

    A provider override can release active sandboxes during reset.
    Otherwise, active sandboxes become orphaned.
    Do not reuse the detached provider after reset.
    Use `shutdown_sandbox_provider()` for proper cleanup.
    """
    global _default_sandbox_provider
    # 将锁下引用的去除，再运行外接提供方的 `reset()`
    # 回调(参见 `_provider_lock` 注).
    with _provider_lock:
        provider = _default_sandbox_provider
        _default_sandbox_provider = None
    if provider is not None:
        from sinopharm.sandbox.lease import discard_sandbox_lease_manager

        discard_sandbox_lease_manager(provider)
        provider.reset()


def shutdown_sandbox_provider() -> None:
    """Shutdown the provider, keeping failed cleanup reachable for retry.

    A provider installed concurrently takes precedence over a failed instance.
    Provider callbacks run outside the registry lock; discard execution leases
    only after successful shutdown.
    """
    global _default_sandbox_provider
    # 解开锁下引用，然后运行外接(可能慢) `shutdown()`
    # 回调(参见 `_provider_lock` 注).
    with _provider_lock:
        provider = _default_sandbox_provider
        _default_sandbox_provider = None
    if provider is not None and hasattr(provider, "shutdown"):
        from sinopharm.sandbox.lease import discard_sandbox_lease_manager

        try:
            provider.shutdown()
        except BaseException:
            # 保留一个失败的清理可到达的后关机呼叫，
            # 而不替换在本次调用运行时安装的新提供方。
            with _provider_lock:
                if _default_sandbox_provider is None:
                    _default_sandbox_provider = provider
            raise
        else:
            discard_sandbox_lease_manager(provider)


def set_sandbox_provider(provider: SandboxProvider) -> None:
    """Set a custom sandbox provider instance.

    This allows injecting a custom or mock provider for testing purposes.

    Note: any previously installed provider is replaced but not shut down; the
    caller owns the lifecycle of the instance it is overwriting.

    Args:
        provider: The SandboxProvider instance to use.
    """
    global _default_sandbox_provider
    with _provider_lock:
        previous = _default_sandbox_provider
        _default_sandbox_provider = provider
    if previous is not None and previous is not provider:
        from sinopharm.sandbox.lease import discard_sandbox_lease_manager

        discard_sandbox_lease_manager(previous)
