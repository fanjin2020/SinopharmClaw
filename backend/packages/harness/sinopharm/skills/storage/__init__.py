"""SkillStorage singleton + reflection-based factory.

Mirrors the pattern used by ``sinopharm/sandbox/sandbox_provider.py``.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

from sinopharm.skills.storage.local_skill_storage import LocalSkillStorage
from sinopharm.skills.storage.skill_storage import SkillStorage
from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage
from sinopharm.skills.types import SkillCategory

logger = logging.getLogger(__name__)

_default_skill_storage: SkillStorage | None = None
_default_skill_storage_config: object | None = None  # AppConfig 单子身份是建自
_skill_storage_lock = threading.Lock()

# 用于缓存的每个用户存储实例的最大数量。
# 实际世界部署的每个进程很少有少数同时使用的人;
# 64是一个慷慨的上限，无法实现无限制的增长记忆。
_MAX_USER_SCOPED_STORAGES = 64

# 用户技能存储缓存，并带有双检查锁，用于同时创建。
# OrderedDict 这样 LRU 驱逐可通过下列途径去除最近使用最少的入境者:
# ``move_to_end`` + ``popitem(last=False)`` 当缓存超过时
# ``_MAX_USER_SCOPED_STORAGES``.
_user_scoped_storages: OrderedDict[str, tuple[object, UserScopedSkillStorage]] = OrderedDict()
_user_scoped_storage_lock = threading.Lock()


def get_or_new_skill_storage(**kwargs) -> SkillStorage:
    """Return a ``SkillStorage`` instance — either a new one or the process singleton.

    **New instance** is created (never cached) when:
    - ``skills_path`` is provided — uses it as the ``host_path`` override (class still resolved via config).
    - ``app_config`` is provided — constructs a storage from ``app_config.skills``
      so that per-request config (e.g. Gateway ``Depends(get_config)``) is respected
      without polluting the process-level singleton.

    **Singleton** is returned (created on first call, then reused) when neither
    ``skills_path`` nor ``app_config`` is given — uses ``get_app_config()`` to
    resolve the active configuration.

    This singleton is used for reading **public** skills (global, read-only).
    For user-scoped custom skill operations, use
    :func:`get_or_new_user_skill_storage` instead.
    """
    global _default_skill_storage, _default_skill_storage_config

    from sinopharm.config import get_app_config
    from sinopharm.config.skills_config import SkillsConfig

    def _make_storage(skills_config: SkillsConfig, *, app_config=None, host_path: str | None = None, **kwargs) -> SkillStorage:
        from sinopharm.reflection import resolve_class

        cls = resolve_class(skills_config.use, SkillStorage)
        if issubclass(cls, LocalSkillStorage):
            kwargs["app_config"] = app_config
        return cls(
            host_path=host_path if host_path is not None else str(skills_config.get_skills_path()),
            container_path=skills_config.container_path,
            **kwargs,
        )

    skills_path = kwargs.pop("skills_path", None)
    app_config = kwargs.pop("app_config", None)

    if skills_path is not None:
        if app_config is not None:
            return _make_storage(app_config.skills, app_config=app_config, host_path=str(skills_path), **kwargs)
        # 编号 app_config:使用默认值 SkillsConfig,因此当调用方已经提供了明确的主机路径时，我们就不需要读取 config.yaml.
        from sinopharm.config.skills_config import SkillsConfig

        return _make_storage(SkillsConfig(), host_path=str(skills_path), **kwargs)

    if app_config is not None:
        return _make_storage(app_config.skills, app_config=app_config, **kwargs)

    # 如果单子是手动注射的(e.g.在测试中),没有配置身份(
    # ._default_skill_storage_config 实值 None),跳过
    # get_app_config(a) 完全避免要求 config.yaml 在磁盘上。
    if _default_skill_storage is not None and _default_skill_storage_config is None:
        return _default_skill_storage

    app_config_now = get_app_config()

    # 将单子装入锁下，用双子检查，这样，赛跑冷起动呼叫器就构造了完全一个实
    # 例， reset_skill_storage 不能在同时读取下 null
    # 全球的。我们构建*侧锁——镜像 get_memory_storage
    # ()而不是 sandbox_provider 的外接-后被丢弃
    # 的-输家，因为 SkillStorage 没有倒扣的钩子，所以是一个
    # 失去的赛车手的孤儿案例无法清理。
    with _skill_storage_lock:
        if _default_skill_storage is None or _default_skill_storage_config is not app_config_now:
            _default_skill_storage = _make_storage(app_config_now.skills, app_config=app_config_now, **kwargs)
            _default_skill_storage_config = app_config_now
        return _default_skill_storage


def get_or_new_user_skill_storage(user_id: str, **kwargs) -> SkillStorage:
    """Return a per-user ``SkillStorage`` instance for custom skill isolation.

    Uses :class:`UserScopedSkillStorage` which redirects custom skill paths
    to ``{base_dir}/users/{user_id}/skills/custom/`` while keeping public
    skill reads from the global root.

    ``user_id`` is normalised via :func:`make_safe_user_id` so that external
    identities (e.g. IM channel ids containing non-``[A-Za-z0-9_-]`` chars)
    are safely bucketed before reaching :class:`UserScopedSkillStorage`, which
    calls :func:`_validate_user_id` internally.

    Instances are cached by the *normalised* ``user_id`` and current
    ``AppConfig`` identity with double-check locking to prevent concurrent
    creation races. When the cache exceeds ``_MAX_USER_SCOPED_STORAGES``, the
    least-recently-accessed entry is evicted (true LRU, not FIFO).
    """
    from sinopharm.config import get_app_config
    from sinopharm.config.paths import make_safe_user_id

    safe_id = make_safe_user_id(user_id)
    app_config = kwargs.get("app_config")
    if app_config is None:
        app_config = get_app_config()
    kwargs["app_config"] = app_config
    # 用户扫描存储器必须安装与公共存储器相
    # 同的配置根。一个明确的调用器仍然胜出。
    kwargs.setdefault("container_path", app_config.skills.container_path)

    # 总是获得锁，所以 move_to_end 是安全的——使这个锁成为
    # true LRU 缓存而不是 FIFO,因为Dict操作速度快，
    # 而且每个代理创建周期一次就称为这个功能，所以其上层是微不足道的。
    with _user_scoped_storage_lock:
        cached = _user_scoped_storages.get(safe_id)
        if cached is not None and cached[0] is app_config:
            _user_scoped_storages.move_to_end(safe_id)
            return cached[1]

        storage = UserScopedSkillStorage(safe_id, **kwargs)
        _user_scoped_storages[safe_id] = (app_config, storage)
        _user_scoped_storages.move_to_end(safe_id)
        # 如果缓存超过上限， 则使用最少的条目。
        # 由于我们刚刚将电流 user_id 移到尾端,
        # poptime(上接 False )将驱逐最古老
        # /最近进入的条目(从未有我们刚刚创建的条目).
        while len(_user_scoped_storages) > _MAX_USER_SCOPED_STORAGES:
            evicted_key, _ = _user_scoped_storages.popitem(last=False)
            logger.info("Evicted user-scoped skill storage for safe_id=%s (cache ceiling %d)", evicted_key, _MAX_USER_SCOPED_STORAGES)
        return storage


def user_should_see_legacy_skills(user_id: str, **kwargs) -> bool:
    """Return whether discovery exposes any LEGACY skills for this user.

    Sandbox mounts must not be more permissive than skill discovery. This
    helper centralizes that contract so local, AIO, and remote providers all
    follow the same visibility rule.
    """
    if kwargs:
        from sinopharm.config.paths import make_safe_user_id

        # 一次性的建筑也挂在所配置的根上，与工厂
        # 路径相同。一个明确的呼叫器覆盖仍然获胜。
        app_config = kwargs.get("app_config")
        if app_config is None:
            from sinopharm.config import get_app_config

            app_config = get_app_config()
        kwargs.setdefault("container_path", app_config.skills.container_path)
        storage = UserScopedSkillStorage(make_safe_user_id(user_id), **kwargs)
    else:
        storage = get_or_new_user_skill_storage(user_id)
    return any((skill.category.value if hasattr(skill.category, "value") else skill.category) == SkillCategory.LEGACY.value for skill in storage.load_skills(enabled_only=False))


def reset_skill_storage() -> None:
    """Clear all cached storage instances (used in tests and hot-reload scenarios)."""
    global _default_skill_storage, _default_skill_storage_config
    with _skill_storage_lock:
        _default_skill_storage = None
        _default_skill_storage_config = None
    with _user_scoped_storage_lock:
        _user_scoped_storages.clear()


def reset_user_skill_storage(user_id: str | None = None) -> None:
    """Clear per-user skill storage cache for a specific user, or all users.

    ``user_id`` is normalised via :func:`make_safe_user_id` so that the
    cache key matches the one used by :func:`get_or_new_user_skill_storage`.
    Without normalisation, IM-channel user IDs (e.g. ``feishu:xxx``) would
    fail to clear their stale cache entries.

    Args:
        user_id: If provided, remove only that user's cached storage.
            If ``None``, clear the entire per-user cache.
    """
    from sinopharm.config.paths import make_safe_user_id

    with _user_scoped_storage_lock:
        if user_id is not None:
            safe_id = make_safe_user_id(user_id)
            _user_scoped_storages.pop(safe_id, None)
        else:
            _user_scoped_storages.clear()


__all__ = [
    "LocalSkillStorage",
    "SkillStorage",
    "UserScopedSkillStorage",
    "get_or_new_skill_storage",
    "get_or_new_user_skill_storage",
    "user_should_see_legacy_skills",
    "reset_skill_storage",
    "reset_user_skill_storage",
]
