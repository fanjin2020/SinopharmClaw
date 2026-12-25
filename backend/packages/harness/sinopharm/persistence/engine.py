"""Async SQLAlchemy engine lifecycle management.

Initializes at Gateway startup, provides session factory for
repositories, disposes at shutdown.

When database.backend="memory", init_engine is a no-op and
get_session_factory() returns None. Repositories must check for
None and fall back to in-memory implementations.
"""

from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from sinopharm.utils.file_io import await_drained

# 在 stale 闲置套接字可以挂起之前回收集合 Postgres
# 连接 pool_pre_ping。 命令超时限会单独被停止 ORM。
POSTGRES_POOL_SIZE_DEFAULT = 20
POSTGRES_MAX_OVERFLOW_DEFAULT = 20
POSTGRES_POOL_TIMEOUT_SECONDS = 10
POSTGRES_POOL_RECYCLE_SECONDS = 300
POSTGRES_COMMAND_TIMEOUT_SECONDS = 30


def _json_serializer(obj: object) -> str:
    """JSON serializer with ensure_ascii=False for Chinese character support."""
    return json.dumps(obj, ensure_ascii=False)


def _postgres_engine_kwargs(
    *,
    echo: bool,
    pool_size: int,
    max_overflow: int = POSTGRES_MAX_OVERFLOW_DEFAULT,
    pool_timeout: float = POSTGRES_POOL_TIMEOUT_SECONDS,
    pool_recycle: int = POSTGRES_POOL_RECYCLE_SECONDS,
    command_timeout: float | None = POSTGRES_COMMAND_TIMEOUT_SECONDS,
    connect_args: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build the shared SQLAlchemy engine options for PostgreSQL."""
    merged_connect_args = dict(connect_args or {})
    if command_timeout is not None:
        merged_connect_args["command_timeout"] = command_timeout
    return {
        "echo": echo,
        "pool_size": pool_size,
        "max_overflow": max_overflow,
        "pool_timeout": pool_timeout,
        "pool_pre_ping": True,
        "pool_recycle": pool_recycle,
        "connect_args": merged_connect_args,
        "json_serializer": _json_serializer,
    }


logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

# SQLSTATE invalid_catalog_name: URL 中命名的数据库并不存在。
_MISSING_DATABASE_SQLSTATE = "3D000"
# SQLSTATE duplicate_database:由
# ``_auto_create_postgres_db`` 发行的
# CREATE DATABASE 输了一场对另一个网关发动同目标而出道
# 的比赛。 胜者目录行是在失败者被拒绝时被犯，所以数据库存在并可用。
_DUPLICATE_DATABASE_SQLSTATE = "42P04"


def _has_sqlstate(exc: BaseException, code: str) -> bool:
    """Return whether *exc*, or anything it wraps, carries SQLSTATE *code*.

    Postgres words missing relations, columns and roles as "does not exist"
    too, so the message cannot tell them apart; only the SQLSTATE can.
    asyncpg raises these unwrapped from connect(); follow ``orig``,
    ``__cause__`` and ``__context__`` (as ``_is_unique_violation`` in
    ``runtime/runs/manager.py`` does) so a wrapped copy is recognized as well.
    """
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if getattr(current, "sqlstate", None) == code:
            return True
        for attr in ("orig", "__cause__", "__context__"):
            inner = getattr(current, attr, None)
            if isinstance(inner, BaseException):
                pending.append(inner)
    return False


def _is_missing_database_error(exc: BaseException) -> bool:
    """Return whether *exc* means the target PostgreSQL database is absent."""
    return _has_sqlstate(exc, _MISSING_DATABASE_SQLSTATE)


def _is_duplicate_database_error(exc: BaseException) -> bool:
    """Return whether *exc* means the target PostgreSQL database already exists."""
    return _has_sqlstate(exc, _DUPLICATE_DATABASE_SQLSTATE)


async def _auto_create_postgres_db(url: str) -> None:
    """Connect to the ``postgres`` maintenance DB and CREATE DATABASE.

    The target database name is extracted from *url*.  The connection is
    made to the default ``postgres`` database on the same server using
    ``AUTOCOMMIT`` isolation (CREATE DATABASE cannot run inside a
    transaction).
    """
    from sqlalchemy import text
    from sqlalchemy.engine.url import make_url

    import re

    parsed = make_url(url)
    db_name = parsed.database
    if not db_name:
        raise ValueError("Cannot auto-create database: no database name in URL")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,62}", db_name):
        raise ValueError(f"Cannot auto-create database: unsafe database identifier {db_name!r}")

    # 连接到默认的'postgres'数据库以发行 CREATE DATABASE
    maint_url = parsed.set(database="postgres")
    maint_engine = create_async_engine(maint_url, isolation_level="AUTOCOMMIT")
    try:
        try:
            async with maint_engine.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
            logger.info("Auto-created PostgreSQL database: %s", db_name)
        except Exception as exc:
            # 两次网关启动相同的缺失数据库，既达到了这个点，也只有一次能够取胜。对于输家来说，数据库存在并且可以使用，所以调用方的重试应该进行而不是启动失败。其他一切，包括“ 不允许创建数据库”在内，
            # 都宣传没有被改变，因为一个 CREATE DATABASE 失败不是掩盖失败的理由。
            # 拖带错误导致这里。
            if not _is_duplicate_database_error(exc):
                raise
            logger.info("PostgreSQL database %s was created by a peer process; continuing", db_name)
    finally:
        # 排水:维护引擎是本地的，对于这个帮助者来说，
        # 所以废弃的处置器会将其池留给 ``postgres``
        # 数据库，没有留下任何可以关闭的，因
        # 此，主机的取消必须在处置实际完成后才能交付。
        await await_drained(maint_engine.dispose())


async def init_engine(
    backend: str,
    *,
    url: str = "",
    echo: bool = False,
    pool_size: int = POSTGRES_POOL_SIZE_DEFAULT,
    max_overflow: int = POSTGRES_MAX_OVERFLOW_DEFAULT,
    pool_timeout: float = POSTGRES_POOL_TIMEOUT_SECONDS,
    pool_recycle: int = POSTGRES_POOL_RECYCLE_SECONDS,
    command_timeout: float | None = POSTGRES_COMMAND_TIMEOUT_SECONDS,
    sqlite_dir: str = "",
    postgres_schema: str = "",
) -> None:
    """Create the async engine and session factory, then auto-create tables.

    Args:
        backend: "memory", "sqlite", or "postgres".
        url: SQLAlchemy async URL (for sqlite/postgres).
        echo: Echo SQL to log.
        pool_size: Postgres connection pool size.
        pool_recycle: Seconds before Postgres connections are recycled.
        command_timeout: Timeout in seconds for app ORM Postgres commands, or None to disable.
        sqlite_dir: Directory to create for SQLite (ensured to exist).
        postgres_schema: Target PostgreSQL schema. When set, the engine
            pins the connection ``search_path`` to it via asyncpg
            ``server_settings`` and the schema is created (if missing)
            before tables are auto-created. Ignored for non-postgres.
    """
    global _engine, _session_factory

    if backend == "memory":
        logger.info("Persistence backend=memory -- ORM engine not initialized")
        return

    if backend == "postgres":
        try:
            import asyncpg  # noqa: F401
        except ImportError:
            raise ImportError(
                "database.backend is set to 'postgres' but asyncpg is not installed.\n"
                "Install it with:\n"
                "    cd backend && uv sync --all-packages --extra postgres\n"
                "On the next `make dev` the postgres extra is auto-detected from\n"
                "config.yaml (database.backend: postgres) and reinstalled, so it\n"
                "will not be wiped again. Set UV_EXTRAS=postgres in .env to opt in\n"
                "explicitly. Or switch to backend: sqlite in config.yaml for\n"
                "single-node deployment."
            ) from None

    if backend == "sqlite":
        import os

        from sqlalchemy import event

        # 卸下目录创建 : ``init_engine`` 运行在 FastAPI
        # 寿命事件循环， 和同步 ``os.makedirs`` (一个 stat
        # + mkdir syscall) 启动时屏蔽它。 #1912 用于检查
        # 点存储器's ``ensure_sqlite_parent_dir``.
        await asyncio.to_thread(os.makedirs, sqlite_dir or ".", exist_ok=True)
        _engine = create_async_engine(url, echo=echo, json_serializer=_json_serializer)

        # 在每个新连接上启用 WAL. SQLite PRAGMA
        # 设置是每条连接，所以我们一启动就给听者发线而不是运行
        # PRAGMA。 WAL 给予同时读取的+写取器而不阻塞，
        # 是任何生产 SQLite 部署的标准建议 TC -
        # UPG - AUTH_TEST_PLAN.md - 06。
        # ``synchronous=NORMAL`` 是安全而快的对
        # 接——只有 WAL 检查点边界的同音相接，而不是每次承诺相接。
        # 我们还将 ``busy_timeout`` 扩展至30s。 Python 的克立特3 驱动程序默认为5s, 即是暂时行争， 但跨过程的初始化太紧: 第二-N 网关程序可能需要等待，
        # 而第一运行 ``ALTER TABLE`` / ``CREATE TABLE`` 则需要等待， 用于新的计划。 同样的扩展时段是。
        # 镜像在 ``migrations/env.py::run_migrations_online``
        # 中由
        # alembic-spawned engine上，所以其连接行为相同。
        @event.listens_for(_engine.sync_engine, "connect")
        def _enable_sqlite_wal(dbapi_conn, _record):  # noqa: ARG001 — SQLAlchemy contract
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=30000;")
            finally:
                cursor.close()
    elif backend == "postgres":
        from sinopharm.persistence.postgres_schema import build_asyncpg_connect_args

        pg_connect_args = build_asyncpg_connect_args(postgres_schema)
        _engine = create_async_engine(
            url,
            **_postgres_engine_kwargs(
                echo=echo,
                pool_size=pool_size,
                max_overflow=max_overflow,
                pool_timeout=pool_timeout,
                pool_recycle=pool_recycle,
                command_timeout=command_timeout,
                connect_args=pg_connect_args,
            ),
        )
    else:
        raise ValueError(f"Unknown persistence backend: {backend!r}")

    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    # 斯克马初始化( hybrid):
    #   - 空 DB - > create_all + alembic 邮票头
    #   - 遗产 DB -> create_all (仅基线表格， 回填+ alembic 邮票基线+升级头
    # - 已管理 - > alembic升级头并发: Postgres咨询锁 true 跨进程。 SQLite 使用一个在程序内 asyncio.Lock 加30s PRAGMA
    # busy_timeout (也设置在了 alembic在 env.py 中的自身连接上) -- 多进程 SQLite 初始化是最佳的，由 SQLite 的天然文件级写锁来封口。
    # 见 sinopharm.persistence.bootstrap 全州机。
    from sinopharm.persistence.bootstrap import bootstrap_schema

    async def _ensure_postgres_schema() -> None:
        # CREATE SCHEMA 是 DDL,不受 search_path
        # 的影响，因此即使连接 search_path 已经指向(尚未
        # 存在的)目标计划，它也必须在 ``bootstrap_schema``
        # 之前运行，所以后来 ``create_all`` /
        # alembic DDL 在目标计划中着陆，而不是在缺失的一站上失败。
        if backend == "postgres" and postgres_schema:
            from sqlalchemy.schema import CreateSchema

            async with _engine.begin() as conn:
                await conn.execute(CreateSchema(postgres_schema, if_not_exists=True))

    try:
        await _ensure_postgres_schema()
        await bootstrap_schema(_engine, backend=backend, postgres_schema=postgres_schema)
    except Exception as exc:
        if backend == "postgres" and _is_missing_database_error(exc):
            # 尚未创建的数据库 -- 试图自动创建， 然后重试。
            # 任何其他的初始化陷阱故障都会被重新提出，没有被改变 :a CREATE DATABASE )尝试会用"已经存在"或"不允许创建数据库"来取而代之。
            await _auto_create_postgres_db(url)
            # 重建引擎以对抗现在已有的数据库。重建引擎 MUST 保持不变 connect_args,因此重新试验的初始化在目标计划内着陆，而不是默认计划。
            await await_drained(_engine.dispose())
            _engine = create_async_engine(
                url,
                **_postgres_engine_kwargs(
                    echo=echo,
                    pool_size=pool_size,
                    max_overflow=max_overflow,
                    pool_timeout=pool_timeout,
                    pool_recycle=pool_recycle,
                    command_timeout=command_timeout,
                    connect_args=pg_connect_args,
                ),
            )
            _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
            await _ensure_postgres_schema()
            await bootstrap_schema(_engine, backend=backend, postgres_schema=postgres_schema)
        else:
            raise

    logger.info("Persistence engine initialized: backend=%s", backend)


async def init_engine_from_config(config) -> None:
    """Convenience: init engine from a DatabaseConfig object (with optional SC_DB_* env overrides)."""
    import os

    if config.backend == "memory":
        await init_engine("memory")
        return
    pool_size = int(os.environ["SC_DB_POOL_SIZE"]) if os.environ.get("SC_DB_POOL_SIZE", "").strip() else config.pool_size
    max_overflow = (
        int(os.environ["SC_DB_MAX_OVERFLOW"])
        if os.environ.get("SC_DB_MAX_OVERFLOW", "").strip()
        else getattr(config, "max_overflow", POSTGRES_MAX_OVERFLOW_DEFAULT)
    )
    pool_timeout = (
        float(os.environ["SC_DB_POOL_TIMEOUT"])
        if os.environ.get("SC_DB_POOL_TIMEOUT", "").strip()
        else getattr(config, "pool_timeout", POSTGRES_POOL_TIMEOUT_SECONDS)
    )
    await init_engine(
        backend=config.backend,
        url=config.app_sqlalchemy_url,
        echo=config.echo_sql,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        pool_recycle=config.pool_recycle,
        command_timeout=config.command_timeout,
        sqlite_dir=config.sqlite_dir if config.backend == "sqlite" else "",
        postgres_schema=config.postgres_schema if config.backend == "postgres" else "",
    )


def get_session_factory() -> async_sessionmaker[AsyncSession] | None:
    """Return the async session factory, or None if backend=memory."""
    return _session_factory


def get_engine() -> AsyncEngine | None:
    """Return the async engine, or None if not initialized."""
    return _engine


async def close_engine() -> None:
    """Dispose the engine before releasing the process-global ownership."""
    global _engine, _session_factory

    engine = _engine
    if engine is None:
        _session_factory = None
        return

    async def dispose_and_clear() -> None:
        global _engine, _session_factory

        await engine.dispose()
        logger.info("Persistence engine closed")
        if _engine is engine:
            _engine = None
            _session_factory = None

    await await_drained(dispose_and_clear())
