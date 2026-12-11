import logging
import threading
from collections import OrderedDict
from pathlib import Path

from deerflow.constants import DEFAULT_SKILLS_CONTAINER_PATH
from deerflow.sandbox.local.local_sandbox import LocalSandbox, PathMapping
from deerflow.sandbox.sandbox import Sandbox
from deerflow.sandbox.sandbox_provider import SandboxProvider
from deerflow.sandbox.security import is_host_bash_allowed

logger = logging.getLogger(__name__)

# 模块级别名保留，用于与老调用/测试直接达到 ``local_sandbox_provider._singleton``
# 的后向兼容性。新代码读取提供方实例属性
# ``_generic_sandbox`` / ``_thread_sandboxes``
# instead.
_singleton: LocalSandbox | None = None

# 由 ``acquire`` 所创建的每行图所必须保留的虚拟前缀——自
# ``config.yaml`` 所创建的自定义挂载可能与这些相不相重叠。
_USER_DATA_VIRTUAL_PREFIX = "/mnt/user-data"
_ACP_WORKSPACE_VIRTUAL_PREFIX = "/mnt/acp-workspace"

# 保留在记忆中的每行 LocalSandbox 的默认上行绑定。
# 每个缓存实例都是廉价的(一个小的 Python 对象，列表为
# PathMapping 和一组用于倒置解的代理写道),但在一
# 个长期网关中，区别的 thread_ids 数目是无限制的。
# 当超过上限时，将取消最近使用最少的条目。下一个条目
# ``acquire(thread_id)`` 给那个会话仅仅重建沙箱损失其
# 累积资产 ``_agent_written_paths`` (
# read_file 回到不反向分辨率，这是与新运行相同的行为)。
DEFAULT_MAX_CACHED_THREAD_SANDBOXES = 256


class LocalSandboxProvider(SandboxProvider):
    """Local-filesystem sandbox provider with per-thread path scoping.

    Earlier revisions of this provider returned a single process-wide
    ``LocalSandbox`` keyed by the literal id ``"local"``. That singleton could
    not honour the documented ``/mnt/user-data/...`` contract at the public
    ``Sandbox`` API boundary because the corresponding host directory is
    per-thread (``{base_dir}/users/{user_id}/threads/{thread_id}/user-data/``).

    The provider now produces a fresh ``LocalSandbox`` per ``thread_id`` whose
    ``path_mappings`` include thread-scoped entries for
    ``/mnt/user-data/{workspace,uploads,outputs}`` and ``/mnt/acp-workspace``,
    mirroring how :class:`AioSandboxProvider` bind-mounts those paths into its
    docker container. The legacy ``acquire()`` / ``acquire(None)`` call still
    returns a generic singleton with id ``"local"`` for callers (and tests)
    that do not have a thread context.

    Thread-safety: ``acquire``, ``get`` and ``reset`` may be invoked from
    multiple threads (Gateway tool dispatch, subagent worker pools, the
    background memory updater, …) so all cache state changes are serialised
    through a provider-wide :class:`threading.Lock`. This matches the pattern
    used by :class:`AioSandboxProvider`.

    Memory bound: ``_thread_sandboxes`` is an LRU cache capped at
    ``max_cached_threads`` (default :data:`DEFAULT_MAX_CACHED_THREAD_SANDBOXES`).
    When the cap is exceeded the least-recently-used entry is evicted on the
    next ``acquire``; the evicted thread's next ``acquire`` rebuilds a fresh
    sandbox (losing only its ``_agent_written_paths`` reverse-resolve hint,
    which gracefully degrades read_file output).

    The managed ``/mnt/skills`` projection is a logical boundary, not a host
    filesystem security boundary. When host bash is enabled, a subprocess can
    address canonical host paths without going through ``PathMapping``. The
    provider therefore advertises Agent skill isolation only while host bash
    remains disabled.
    """

    uses_thread_data_mounts = True
    needs_upload_permission_adjustment = False

    @property
    def supports_agent_skill_isolation(self) -> bool:
        """Whether the current tool surface can enforce the managed view."""
        try:
            return not is_host_bash_allowed()
        except Exception:
            # 不可读配置不能意外地将主
            # 机进程提供方变成隔离边界。
            return False

    def __init__(self, max_cached_threads: int = DEFAULT_MAX_CACHED_THREAD_SANDBOXES):
        """Initialize the local sandbox provider with static path mappings.

        Args:
            max_cached_threads: Upper bound on per-thread sandboxes retained in
                the LRU cache. When exceeded, the least-recently-used entry is
                evicted on the next ``acquire``.
        """
        self._skills_container_path = DEFAULT_SKILLS_CONTAINER_PATH
        self._path_mappings = self._setup_path_mappings()
        self._generic_sandbox: LocalSandbox | None = None
        self._thread_sandboxes: OrderedDict[tuple[str, str], LocalSandbox] = OrderedDict()
        self._max_cached_threads = max_cached_threads
        self._lock = threading.Lock()
        self._environment = self._load_sandbox_environment()

    def _load_sandbox_environment(self) -> dict[str, str]:
        """Load operator-configured ``sandbox.environment`` for local sandboxes.

        The file-backed AppConfig loader has already substituted every ``$VAR``
        reference in field values before the parsed config reaches here, so the
        values are consumed verbatim — re-resolving would corrupt a credential
        that legitimately starts with ``$`` (e.g. host ``APP_PASSWORD='$s3cret'``
        would be re-expanded into a different variable or the empty string).
        Missing/unloadable config yields an empty mapping (nothing injected;
        scrubbing alone applies).
        """
        try:
            from deerflow.config import get_app_config

            sandbox_config = get_app_config().sandbox
        except Exception:
            return {}
        env_config = getattr(sandbox_config, "environment", None) or {}
        return dict(env_config)

    def _setup_path_mappings(self) -> list[PathMapping]:
        """
        Setup static path mappings shared by every sandbox this provider yields.

        Static mappings cover the **public** skills directory and any custom
        mounts from ``config.yaml`` — both are process-wide and identical for
        every thread.  Per-thread ``/mnt/user-data/...``, ``/mnt/acp-workspace``
        and ``/mnt/skills/custom`` mappings are appended inside
        :meth:`_build_thread_path_mappings` because they depend on
        ``thread_id`` and the effective ``user_id``.

        Returns:
            List of static path mappings
        """
        mappings: list[PathMapping] = []

        # 地图技能: 公共分拆挂载 + 遗留 + 定制
        try:
            from deerflow.config import get_app_config

            config = get_app_config()
            container_path = config.skills.container_path
            self._skills_container_path = container_path.rstrip("/")
            projection = self._ensure_skills_projection()

            # 公共技能:全球，只读——静态，人人共享会话
            public_skills_path = projection.public
            if public_skills_path.exists():
                mappings.append(
                    PathMapping(
                        container_path=f"{container_path}/public",
                        local_path=str(public_skills_path),
                        read_only=True,
                    )
                )

            # NOTE: 遗留技能挂载在此 NOT,因为它只允许用户接触尚未
            # 达到每个用户定制技能的用户(Mirroring
            # ``UserScopedSkillStorage._iter_skill_files``,
            # 仅允许用户表面
            # SkillCategory. LEGACY )。
            # ``read_file("/mnt/skills/legacy/<name>/SKILL.md")``
            # 并读取列表层中告诉不存在的内容。请
            # 参见关于 PR #3889 - 遗迹山现在建在
            # ``_build_thread_path_mappings`` 等我们知道 user_id.

            # NOTE: 自定义技能挂载在此 NOT,因为它是每个用户的，必须动态地
            # 在内部 ``_build_thread_path_mappings``
            # 每行走构建。 先前绑入的静态挂载
            # ``get_effective_user_id()`` 是不正确的:
            # 每个后续用户的沙箱都会解决 ``/mnt/skills/custom``
            # 到init-time用户的目录。

            # 地图自定义自定义挂载自定义沙箱配置
            _RESERVED_CONTAINER_PATHS = {container_path}
            _RESERVED_CONTAINER_PREFIXES = [
                f"{container_path}/public",
                f"{container_path}/custom",
                f"{container_path}/integrations",
                f"{container_path}/legacy",
                _ACP_WORKSPACE_VIRTUAL_PREFIX,
                _USER_DATA_VIRTUAL_PREFIX,
            ]
            sandbox_config = config.sandbox
            if sandbox_config and sandbox_config.mounts:
                for mount in sandbox_config.mounts:
                    host_path = Path(mount.host_path)
                    container_path = mount.container_path.rstrip("/") or "/"

                    if not host_path.is_absolute():
                        logger.warning(
                            "Mount host_path must be absolute, skipping: %s -> %s",
                            mount.host_path,
                            mount.container_path,
                        )
                        continue

                    if not container_path.startswith("/"):
                        logger.warning(
                            "Mount container_path must be absolute, skipping: %s -> %s",
                            mount.host_path,
                            mount.container_path,
                        )
                        continue

                    # 拒绝将冲突与预留的容器路径挂载
                    if container_path in _RESERVED_CONTAINER_PATHS or any(container_path == p or container_path.startswith(p + "/") for p in _RESERVED_CONTAINER_PREFIXES):
                        logger.warning(
                            "Mount container_path conflicts with reserved prefix, skipping: %s",
                            mount.container_path,
                        )
                        continue
                    # 在添加映射前确保主机路径存在。
                    #
                    # ``host_path`` 是用运行此提供方的流程
                    # 的文件系统解决的——对于 ``make dev``
                    # 是主机，但是对于 ``make up`` 是
                    # ``deer-flow-gateway`` 容器，
                    # 所以没有被装入网关图像的任何主机路径都会被丢失。
                    # 在此。 默默跳过会使此功能成为高成本到调试
                    # 的无声失败沙箱 / 工具读取一个空目录而不
                    # 是所配置的挂载), 从而升级为 ERROR,
                    # 并包含可操作的引导。 见 #3244。
                    if host_path.exists():
                        mappings.append(
                            PathMapping(
                                container_path=container_path,
                                local_path=str(host_path.resolve()),
                                read_only=mount.read_only,
                            )
                        )
                    else:
                        logger.error(
                            "sandbox.mounts entry %s -> %s ignored: host_path %s does not exist from the "
                            "perspective of the gateway process. In Docker deployments (make up / docker-compose), "
                            "this path must also be bind-mounted into the gateway container — add a matching "
                            "volume entry under services.gateway.volumes in docker/docker-compose.yaml (and use "
                            "the in-container path here), or run in local mode (make dev) where the gateway sees "
                            "the host filesystem directly.",
                            mount.host_path,
                            mount.container_path,
                            mount.host_path,
                        )
        except Exception as e:
            # 日志， 但是配置装入失败时不要失败
            logger.warning("Could not setup path mappings: %s", e, exc_info=True)

        return mappings

    @staticmethod
    def _effective_acquire_user_id(user_id: str | None) -> str:
        from deerflow.runtime.user_context import get_effective_user_id

        return user_id or get_effective_user_id()

    @staticmethod
    def _thread_key(thread_id: str, user_id: str) -> tuple[str, str]:
        return (user_id, thread_id)

    @staticmethod
    def _ensure_skills_projection(user_id: str | None = None, *, thread_id: str | None = None):
        """Best-effort: a projection failure must not fail sandbox acquire.

        Mirrors the surrounding skill-mount setup, which has always logged
        and continued rather than failing the whole acquire (e.g. missing
        config.yaml in a test double). Callers see ``None`` and skip the
        skill mounts for this acquire; the projection self-heals on a later
        acquire once the underlying condition clears.
        """
        from deerflow.config import get_app_config
        from deerflow.skills.projection import (
            ensure_skill_projections,
            get_thread_skill_projection_paths,
            thread_skill_projection_exists,
        )
        from deerflow.skills.storage import get_or_new_skill_storage, get_or_new_user_skill_storage

        try:
            config = get_app_config()
            if user_id is None:
                storage = get_or_new_skill_storage(app_config=config)
            else:
                storage = get_or_new_user_skill_storage(user_id, app_config=config)
                if thread_id is not None and thread_skill_projection_exists(storage, thread_id):
                    return get_thread_skill_projection_paths(storage, thread_id)
            return ensure_skill_projections(storage)
        except Exception as exc:
            logger.warning(
                "Could not ensure skills projection for user/thread %s/%s: %s",
                user_id,
                thread_id,
                exc,
                exc_info=True,
            )
            return None

    @staticmethod
    def _append_public_skill_mapping(mappings: list[PathMapping], projection) -> None:
        if projection is None:
            return
        try:
            from deerflow.config import get_app_config

            container_path = get_app_config().skills.container_path.rstrip("/")
            public_container_path = f"{container_path}/public"
            if any(mapping.container_path.rstrip("/") == public_container_path for mapping in mappings):
                return
            mappings.append(
                PathMapping(
                    container_path=public_container_path,
                    local_path=str(projection.public),
                    read_only=True,
                )
            )
        except Exception as exc:
            logger.warning("Could not append public skill mapping: %s", exc, exc_info=True)

    @staticmethod
    def _sandbox_id_for_thread(thread_id: str, user_id: str) -> str:
        return f"local:{user_id}:{thread_id}"

    @staticmethod
    def _key_from_sandbox_id(sandbox_id: str) -> tuple[str, str] | None:
        if not sandbox_id.startswith("local:"):
            return None
        value = sandbox_id[len("local:") :]
        user_id, separator, thread_id = value.partition(":")
        if not separator or not user_id or not thread_id:
            return None
        return (user_id, thread_id)

    @staticmethod
    def _build_thread_path_mappings(thread_id: str, *, user_id: str | None = None, skill_projection=None) -> list[PathMapping]:
        """Build per-thread path mappings for /mnt/user-data, /mnt/acp-workspace,
        and /mnt/skills/custom.

        Uses the explicitly resolved user id when provided, falling back to
        :func:`get_effective_user_id` for legacy callers.  Custom skills are
        mounted per-user (read-only) because agent writes custom skills via
        ``skill_manage_tool`` on the host filesystem, not inside the sandbox.
        """
        from deerflow.config import get_app_config
        from deerflow.config.paths import get_paths

        paths = get_paths()
        effective_user_id = LocalSandboxProvider._effective_acquire_user_id(user_id)
        paths.ensure_thread_dirs(thread_id, user_id=effective_user_id)

        mappings = [
            # 将父目录的映射结果汇总到 ``ls /mnt/user-data``,
            # 其他父层次的操作表现与内部相同 AIO (母目录是真实的，包含三个子
            # 目录) 下方的更长子路径映射仍然为 ``/mnt/user-data/workspace/...``
            # 取胜，因为 ``_find_path_mapping``
            # 类型由 container_path 长度取出。
            PathMapping(
                container_path=_USER_DATA_VIRTUAL_PREFIX,
                local_path=str(paths.sandbox_user_data_dir(thread_id, user_id=effective_user_id)),
                read_only=False,
            ),
            PathMapping(
                container_path=f"{_USER_DATA_VIRTUAL_PREFIX}/workspace",
                local_path=str(paths.sandbox_work_dir(thread_id, user_id=effective_user_id)),
                read_only=False,
            ),
            PathMapping(
                container_path=f"{_USER_DATA_VIRTUAL_PREFIX}/uploads",
                local_path=str(paths.sandbox_uploads_dir(thread_id, user_id=effective_user_id)),
                read_only=False,
            ),
            PathMapping(
                container_path=f"{_USER_DATA_VIRTUAL_PREFIX}/outputs",
                local_path=str(paths.sandbox_outputs_dir(thread_id, user_id=effective_user_id)),
                read_only=False,
            ),
            PathMapping(
                container_path=_ACP_WORKSPACE_VIRTUAL_PREFIX,
                local_path=str(paths.acp_workspace_dir(thread_id, user_id=effective_user_id)),
                read_only=False,
            ),
        ]

        # 分类挂载在沙箱寿命期内始终存在。 它
        # 们的允许唯一内容在这些稳定根下会改变。
        try:
            config = get_app_config()
            skills_container_path = config.skills.container_path
            projection = skill_projection if skill_projection is not None else LocalSandboxProvider._ensure_skills_projection(effective_user_id)

            if projection is not None:
                thread_projection_root = paths.thread_skills_view_dir(
                    thread_id,
                    user_id=effective_user_id,
                )
                if projection.public.parent == thread_projection_root:
                    mappings.append(
                        PathMapping(
                            container_path=skills_container_path,
                            local_path=str(thread_projection_root),
                            read_only=True,
                        )
                    )
                else:
                    mappings.extend(
                        [
                            PathMapping(
                                container_path=f"{skills_container_path}/public",
                                local_path=str(projection.public),
                                read_only=True,
                            ),
                            PathMapping(
                                container_path=f"{skills_container_path}/custom",
                                local_path=str(projection.custom),
                                read_only=True,
                            ),
                            PathMapping(
                                container_path=f"{skills_container_path}/legacy",
                                local_path=str(projection.legacy),
                                read_only=True,
                            ),
                            PathMapping(
                                container_path=f"{skills_container_path}/integrations",
                                local_path=str(projection.integrations),
                                read_only=True,
                            ),
                        ]
                    )
        except Exception as exc:
            logger.warning("Could not setup per-thread skills projection mounts: %s", exc, exc_info=True)

        return mappings

    def _without_managed_skill_mappings(
        self,
        mappings: list[PathMapping],
        *,
        policy_scoped: bool,
    ) -> list[PathMapping]:
        """Drop mappings that would overlap the selected managed skill view.

        Ordinary sandboxes retain operator-defined mounts elsewhere below the
        configured skills root for backward compatibility. A policy-scoped
        sandbox removes the entire subtree before installing its coherent root
        mapping, so a nested custom mount cannot bypass the Agent allowlist.
        """
        root = self._skills_container_path
        managed_categories = tuple(f"{root}/{category}" for category in ("public", "custom", "legacy", "integrations"))

        def conflicts(mapping: PathMapping) -> bool:
            path = mapping.container_path.rstrip("/")
            if path == root:
                return True
            prefixes = (root,) if policy_scoped else managed_categories
            return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)

        return [mapping for mapping in mappings if not conflicts(mapping)]

    def acquire(self, thread_id: str | None = None, *, user_id: str | None = None) -> str:
        """Return a sandbox id scoped to *thread_id* (or the generic singleton).

        - ``thread_id=None`` keeps the legacy singleton with id ``"local"`` for
          callers that have no thread context (e.g. legacy tests, scripts).
        - ``thread_id="abc"`` yields a per-thread ``LocalSandbox`` with id
          ``"local:abc"`` whose ``path_mappings`` resolve ``/mnt/user-data/...``
          to that thread's host directories.

        Thread-safe under concurrent invocation: the cache check + insert is
        guarded by ``self._lock`` so two callers racing on the same
        ``thread_id`` always observe the same LocalSandbox instance.
        """
        global _singleton

        if thread_id is None:
            skill_projection = self._ensure_skills_projection()
            with self._lock:
                if self._generic_sandbox is None:
                    mappings = list(self._path_mappings)
                    self._append_public_skill_mapping(mappings, skill_projection)
                    self._generic_sandbox = LocalSandbox("local", path_mappings=mappings, environment=self._environment)
                    _singleton = self._generic_sandbox
                return self._generic_sandbox.id

        effective_user_id = self._effective_acquire_user_id(user_id)
        # 每次获取，包括缓存命中，都会运行到新清单刚
        # 出时的自愈漂移——便宜~3-4ms元数据
        # walk。 如果另一个工人自上次检查以来就变了
        # 用户的技能，则会触发跨过程投影锁下的全面重
        # 建~400ms(当地测得),串接同时获得和
        # 用户的突变， 编辑频率事件可以接受。
        #
        # A会话视图只用于执行智能体技能许可列表，而
        # SandboxMiddleware 仅保留其新鲜度，
        # 而此提供方则可以执行。由于主机击打允许它跳过
        # 视图(限制运行被拒绝),所以挂起所剩视图将给最后
        # 一个限制的智能体许可列表贴上。而使用共享投影。
        skill_projection = self._ensure_skills_projection(
            effective_user_id,
            thread_id=thread_id if self.supports_agent_skill_isolation else None,
        )
        key = self._thread_key(thread_id, effective_user_id)

        # ``_build_thread_path_mappings`` 触摸了文
        # 件系统 ``ensure_thread_dirs``;在I/O期间放出锁。
        from deerflow.config.paths import get_paths

        policy_scoped = bool(
            skill_projection is not None
            and skill_projection.public.parent
            == get_paths().thread_skills_view_dir(
                thread_id,
                user_id=effective_user_id,
            )
        )
        new_mappings = self._without_managed_skill_mappings(
            list(self._path_mappings),
            policy_scoped=policy_scoped,
        )
        new_mappings += self._build_thread_path_mappings(
            thread_id,
            user_id=effective_user_id,
            skill_projection=skill_projection,
        )

        with self._lock:
            cached = self._thread_sandboxes.get(key)
            if cached is None or cached.path_mappings != new_mappings:
                replacement = LocalSandbox(
                    self._sandbox_id_for_thread(thread_id, effective_user_id),
                    path_mappings=new_mappings,
                    environment=self._environment,
                )
                if cached is not None:
                    replacement._agent_written_paths.update(cached._agent_written_paths)
                cached = replacement
                self._thread_sandboxes[key] = cached
                self._evict_until_within_cap_locked()
            else:
                self._thread_sandboxes.move_to_end(key)
            return cached.id

    def _evict_until_within_cap_locked(self) -> None:
        """LRU-evict cached thread sandboxes once the cap is exceeded.

        Caller MUST hold ``self._lock``.
        """
        while len(self._thread_sandboxes) > self._max_cached_threads:
            evicted_key, _ = self._thread_sandboxes.popitem(last=False)
            logger.info(
                "Evicting LocalSandbox cache entry for user/thread %s/%s (cap=%d)",
                evicted_key[0],
                evicted_key[1],
                self._max_cached_threads,
            )

    def get(self, sandbox_id: str) -> Sandbox | None:
        if sandbox_id == "local":
            with self._lock:
                generic = self._generic_sandbox
            if generic is None:
                self.acquire()
                with self._lock:
                    return self._generic_sandbox
            return generic
        if isinstance(sandbox_id, str) and sandbox_id.startswith("local:"):
            key = self._key_from_sandbox_id(sandbox_id)
            if key is None:
                return None
            with self._lock:
                cached = self._thread_sandboxes.get(key)
                if cached is not None:
                    # 触摸一会话至 ``get`` (被 tools.py
                    # 使用),每工具调用一次查取一沙箱，在 LRU
                    # 命令中推广，所以活体会话不会被卸下载量驱逐。
                    self._thread_sandboxes.move_to_end(key)
                return cached
        return None

    def release(self, sandbox_id: str) -> None:
        # LocalSandbox 没有资源释放。 保留缓存实例，
        # 以便 ``_agent_written_paths`` (用
        # 于倒解代理作者所读文件内容上)在转弯之间存活。 LRU 驱
        # 逐 ``acquire`` 明确 ``reset()`` /
        # ``shutdown()`` 是唯一丢弃缓存条目的路径。
        #
        # 注:本方法故意不由 SandboxMiddleware
        # 调用，允许沙箱多转弯回用会话。
        pass

    def reset(self) -> None:
        """Drop all cached LocalSandbox instances.

        ``reset_sandbox_provider()`` calls this to ensure config / mount
        changes take effect on the next ``acquire()``. We also reset the
        module-level ``_singleton`` alias so older callers/tests that reach
        # into it see a fresh state.
        """
        global _singleton
        with self._lock:
            self._generic_sandbox = None
            self._thread_sandboxes.clear()
            _singleton = None

    def shutdown(self) -> None:
        # LocalSandboxProvider 除了缓存
        # ``LocalSandbox`` 例外，没有额外的资源，
        # 因此停机使用与 ``reset`` 相同的清理路径。
        self.reset()
