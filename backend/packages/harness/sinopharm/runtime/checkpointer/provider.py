"""Sync checkpointer factory.

Provides a **sync singleton** and a **sync context manager** for LangGraph
graph compilation and CLI tools.

Supported backends: memory, sqlite, postgres.

Usage::

    from sinopharm.runtime.checkpointer.provider import get_checkpointer, checkpointer_context

    # Singleton — reused across calls, closed on process exit
    cp = get_checkpointer()

    # One-shot — fresh connection, closed on block exit
    with checkpointer_context() as cp:
        graph.invoke(input, config={"configurable": {"thread_id": "1"}})
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator

from langgraph.types import Checkpointer

from sinopharm.config.app_config import AppConfig, get_app_config
from sinopharm.config.checkpointer_config import CheckpointerConfig, ensure_config_loaded, get_checkpointer_config
from sinopharm.persistence.postgres_schema import dsn_with_search_path, ensure_postgres_schema
from sinopharm.runtime.checkpoint_mode import frozen_checkpoint_channel_mode
from sinopharm.runtime.store._sqlite_utils import ensure_sqlite_parent_dir, resolve_sqlite_conn_str

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 错误消息常数——由 aio.provider 导入也
# ---------------------------------------------------------------------------

SQLITE_INSTALL = "langgraph-checkpoint-sqlite is required for the SQLite checkpointer. Install it with: uv add langgraph-checkpoint-sqlite"
POSTGRES_INSTALL = (
    "langgraph-checkpoint-postgres is required for the PostgreSQL checkpointer. Install the package extra with: pip install 'sinopharm-harness[postgres]' (or use: uv sync --all-packages --extra postgres when developing locally)"
)
POSTGRES_CONN_REQUIRED = "checkpointer.connection_string is required for the postgres backend"


def _ensure_postgres_schema(conn_string: str, schema: str) -> None:
    """Create the configured schema before LangGraph creates its tables."""
    ensure_postgres_schema(conn_string, schema, install_hint=POSTGRES_INSTALL)


# ---------------------------------------------------------------------------
# 配置解析
# ---------------------------------------------------------------------------


def _resolve_checkpointer_config(app_config: AppConfig) -> CheckpointerConfig:
    """Resolve the checkpointer backend from legacy or unified application config.

    The legacy ``checkpointer`` section remains authoritative when present so
    Checkpointer and Store keep using the same backend. Otherwise the unified
    ``database`` section drives the checkpointer, matching the async
    :func:`~sinopharm.runtime.checkpointer.async_provider.make_checkpointer`
    factory and the sync Store provider's ``_resolve_store_config``.
    """
    if app_config.checkpointer is not None:
        return app_config.checkpointer

    database = app_config.database
    if database is None or database.backend == "memory":
        return CheckpointerConfig(type="memory")
    if database.backend == "sqlite":
        return CheckpointerConfig(type="sqlite", connection_string=database.checkpointer_sqlite_path)
    if database.backend == "postgres":
        if not database.postgres_url:
            raise ValueError("database.postgres_url is required for the postgres backend")
        return CheckpointerConfig(type="postgres", connection_string=database.postgres_url, postgres_schema=database.postgres_schema)
    raise ValueError(f"Unknown database backend: {database.backend!r}")


def _get_checkpointer_config() -> CheckpointerConfig:
    """Load checkpointer config without holding the provider singleton lock."""
    ensure_config_loaded()

    # 保护调用方， 直接关闭遗留的配置。
    legacy_config = get_checkpointer_config()
    if legacy_config is not None:
        return legacy_config
    try:
        app_config = get_app_config()
    except FileNotFoundError:
        return CheckpointerConfig(type="memory")
    return _resolve_checkpointer_config(app_config)


# ---------------------------------------------------------------------------
# 同步厂
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _sync_checkpointer_cm(config: CheckpointerConfig) -> Iterator[Checkpointer]:
    """Context manager that creates and tears down a sync checkpointer.

    Returns a configured ``Checkpointer`` instance. Resource cleanup for any
    underlying connections or pools is handled by higher-level helpers in
    this module (such as the singleton factory or context manager); this
    function does not return a separate cleanup callback.
    """
    if config.type == "memory":
        from langgraph.checkpoint.memory import InMemorySaver

        logger.info("Checkpointer: using InMemorySaver (in-process, not persistent)")
        yield InMemorySaver()
        return

    if config.type == "sqlite":
        try:
            from langgraph.checkpoint.sqlite import SqliteSaver
        except ImportError as exc:
            raise ImportError(SQLITE_INSTALL) from exc

        conn_str = resolve_sqlite_conn_str(config.connection_string or "store.db")
        ensure_sqlite_parent_dir(conn_str)
        with SqliteSaver.from_conn_string(conn_str) as saver:
            saver.setup()
            logger.info("Checkpointer: using SqliteSaver (%s)", conn_str)
            yield saver
        return

    if config.type == "postgres":
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
        except ImportError as exc:
            raise ImportError(POSTGRES_INSTALL) from exc

        if not config.connection_string:
            raise ValueError(POSTGRES_CONN_REQUIRED)

        _ensure_postgres_schema(config.connection_string, config.postgres_schema)
        conn_string = dsn_with_search_path(config.connection_string, config.postgres_schema)
        with PostgresSaver.from_conn_string(conn_string) as saver:
            saver.setup()
            logger.info("Checkpointer: using PostgresSaver")
            yield saver
        return

    raise ValueError(f"Unknown checkpointer type: {config.type!r}")


# ---------------------------------------------------------------------------
# 同步单子
# ---------------------------------------------------------------------------

_checkpointer: Checkpointer | None = None
_checkpointer_ctx = None  # 打开上下文管理器， 保持连接的活性
_checkpointer_lock = threading.Lock()
_checkpointer_cache = None  # MemoryCheckpointHistoryCache 由包裹同步保存器共享的单通
_checkpointer_cache_prefix: str | None = None  # 键前缀


def _wrap_sync_if_delta(saver: Checkpointer, app_config: AppConfig) -> Checkpointer:
    """Wrap *saver* in a delta-history cache when the effective mode is ``delta``.

    The process-frozen mode wins; ``database.checkpoint_channel_mode`` is the
    fallback when nothing is frozen yet. Only the memory cache backend is
    supported on the sync path (TUI/embedded) — it is process-local anyway.
    """
    global _checkpointer_cache, _checkpointer_cache_prefix
    # 电话 ``_checkpointer_cache`` 单通在这里被重新分
    # 配，没有持有 ``_checkpointer_lock`` 自动调试
    # ``checkpointer_context()`` 路径(和锁定下)
    # ``get_checkpointer()`` 比赛是有意的，是良性的:最坏
    # 的情况是两个包装工得到自己的新鲜记忆缓存——上个写作者获胜，缓存只表现。
    db_config = getattr(app_config, "database", None)
    mode = frozen_checkpoint_channel_mode() or (db_config.checkpoint_channel_mode if db_config is not None else "full")
    if mode != "delta":
        return saver
    cache_config = app_config.database.checkpoint_cache
    if cache_config.type == "redis":
        raise ValueError("database.checkpoint_cache.type 'redis' is not supported on the sync checkpointer path (TUI/embedded); use 'memory'.")
    from sinopharm.runtime.checkpoint_cache.memory import MemoryCheckpointHistoryCache
    from sinopharm.runtime.checkpoint_cache.provider import checkpoint_cache_key_prefix
    from sinopharm.runtime.checkpointer.cached_saver import CachedHistorySaver

    key_prefix = checkpoint_cache_key_prefix(app_config)
    # 以容量 OR 重现命名空间:在被打乱的前缀下
    # 条目将无法被取出，并且不再被会话清洗所覆盖。
    if _checkpointer_cache is None or _checkpointer_cache._max_entries != cache_config.max_entries or _checkpointer_cache_prefix != key_prefix:
        _checkpointer_cache = MemoryCheckpointHistoryCache(max_entries=cache_config.max_entries)
        _checkpointer_cache_prefix = key_prefix
    return CachedHistorySaver(saver, _checkpointer_cache, key_prefix=key_prefix)


def get_checkpointer() -> Checkpointer:
    """Return the global sync checkpointer singleton, creating it on first call.

    The legacy ``checkpointer`` section takes precedence when configured;
    otherwise the unified ``database`` section selects the backend. Returns an
    ``InMemorySaver`` when neither selects a persistent backend.

    Raises:
        ImportError: If the required package for the configured backend is not installed.
        ValueError: If ``connection_string`` is missing for a backend that requires it.
    """
    global _checkpointer, _checkpointer_ctx

    if _checkpointer is not None:
        return _checkpointer

    # 配置加载可以重置两个恒定单通。 解析此提供方
    # 锁外的全配置， 以避免交叉提供者锁定顺序倒置。
    config = _get_checkpointer_config()

    # ``get_app_config()`` 可以触发一个配置重装，其
    # ``_apply_singleton_configs`` 的呼叫 ``reset_checkpointer()``
    # ——它需要 ``_checkpointer_lock``. 解析(非后置锁) BEFORE 获
    # 得下方的锁，与上方 ``_get_checkpointer_config()`` 完全相同。
    try:
        app_config = get_app_config()
    except FileNotFoundError:
        app_config = None

    with _checkpointer_lock:
        if _checkpointer is not None:
            return _checkpointer

        checkpointer_ctx = _sync_checkpointer_cm(config)
        checkpointer = checkpointer_ctx.__enter__()
        try:
            if app_config is not None:
                checkpointer = _wrap_sync_if_delta(checkpointer, app_config)
        except Exception:
            checkpointer_ctx.__exit__(None, None, None)
            raise
        _checkpointer_ctx = checkpointer_ctx
        _checkpointer = checkpointer

    return _checkpointer


def reset_checkpointer() -> None:
    """Reset the sync singleton, forcing recreation on the next call.

    Closes any open backend connections and clears the cached instance.
    Useful in tests or after a configuration change.
    """
    global _checkpointer, _checkpointer_ctx, _checkpointer_cache, _checkpointer_cache_prefix
    with _checkpointer_lock:
        if _checkpointer_ctx is not None:
            try:
                _checkpointer_ctx.__exit__(None, None, None)
            except Exception:
                logger.warning("Error during checkpointer cleanup", exc_info=True)
            _checkpointer_ctx = None
        _checkpointer = None
        _checkpointer_cache = None
        _checkpointer_cache_prefix = None


# ---------------------------------------------------------------------------
# 同步上下文管理器
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def checkpointer_context() -> Iterator[Checkpointer]:
    """Sync context manager that yields a checkpointer and cleans up on exit.

    Unlike :func:`get_checkpointer`, this does **not** cache the instance —
    each ``with`` block creates and destroys its own connection.  Use it in
    CLI scripts or tests where you want deterministic cleanup::

        with checkpointer_context() as cp:
            graph.invoke(input, config={"configurable": {"thread_id": "1"}})

    The legacy ``checkpointer`` section takes precedence when configured;
    otherwise the unified ``database`` section selects the backend. Yields an
    ``InMemorySaver`` when neither selects a persistent backend.
    """

    app_config = get_app_config()
    config = _resolve_checkpointer_config(app_config)
    with _sync_checkpointer_cm(config) as saver:
        yield _wrap_sync_if_delta(saver, app_config)
