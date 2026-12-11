"""Alembic environment for DeerFlow application tables.

ONLY manages DeerFlow's tables (runs, threads_meta, feedback, users,
run_events, channel_connections, channel_credentials, channel_oauth_states,
channel_conversations).

LangGraph's checkpointer tables (``checkpoints``, ``checkpoint_blobs``,
``checkpoint_writes``, ``checkpoint_migrations``) are managed by LangGraph
itself -- they have their own schema lifecycle and must not be touched by
Alembic. The ``include_object`` filter below explicitly excludes them so a
future ``alembic revision --autogenerate`` will not emit ``drop_table`` for
tables it does not own.
"""

from __future__ import annotations

import asyncio
import logging
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from deerflow.persistence.base import Base
from deerflow.persistence.migrations._env_filters import (
    LANGGRAPH_OWNED_TABLES,
    include_object,
    register_configured_extension_table_prefixes,
)

# 任何通过 ``env.LANGGRAPH_OWNED_TABLES`` /
# ``env.include_object`` 处理这些产品的消费者，在模块命名空间下再出口。
__all__ = ["LANGGRAPH_OWNED_TABLES", "include_object"]

# 输入所有型号，这样元数据都是人烟。
try:
    import deerflow.persistence.models as models  # 装有 Base.metadata 的机型 ORM

    _ = models
except ImportError:
    # 无法提供的模式——移徙将仅与现有的元数据合作。
    logging.getLogger(__name__).warning("Could not import deerflow.persistence.models; Alembic may not detect all tables")

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 这一过程从未开始网关，所以 ``load_extensions()``
# 还没有运行， ``EXTENSION_TABLE_PREFIXES``
# 在一处是空的 ``include_object``
# 读取。从配置直接读取声明。此处从不导入扩展代码。
_extension_prefixes = register_configured_extension_table_prefixes()
if _extension_prefixes:
    logging.getLogger(__name__).info("alembic: excluding extension-owned tables with prefixes %s", ", ".join(sorted(_extension_prefixes)))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # 所需经费 SQLite ALTER TABLE 支助
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    url = config.get_main_option("sqlalchemy.url")
    # 当定制的 Postgres 设计方案配置时，将 alembic-spawn 引擎的
    # search_path 固定在它上。这个引擎是从光线 URL 建造的，并且 NOT
    # 继承了通过 ``connect_args`` 的 Asyncpg
    # ``server_settings`` 应用引擎的套装，所以如果没有这两个系统 ``alembic_version``
    # 和每次迁移 DDL 都将在默认情况下着陆 ``public``。
    # ORM 在定制的图案中表地 ``init_engine`` 在靴子跑出之前已
    # 经创建了图案 ``CREATE SCHEMA IF NOT EXISTS``.
    pg_schema = config.get_main_option("deerflow_pg_schema")
    connect_args: dict = {}
    # 接受"克能克" ``postgresql`` 和"libpq" ``postgres``
    # 的短子计划(无论有无SQLAlchemy ``+driver`` 后缀),所以a
    # ``postgres://`` DSN 仍然得到它的 search_path 被钉住而未默写
    # ``alembic_version`` +迁移 DDL 被默认的"克能克"被被固定到"克能克".
    if pg_schema and url and url.split("+", 1)[0].split(":", 1)[0] in {"postgresql", "postgres"}:
        from deerflow.persistence.postgres_schema import build_asyncpg_connect_args

        connect_args = build_asyncpg_connect_args(pg_schema)

    connectable = create_async_engine(url, connect_args=connect_args)

    # 跨进程靴子安全用于 SQLite:每个连接的 alembic 打开需要宽度
    # ``busy_timeout``,这样当另一个进程持有文件写锁 e.g. 中波特被扣时，我们的写作就
    # 等待而不是提升 ``database is locked``. 生产引擎在
    # ``deerflow.persistence.engine`` 中将它设置在自己的连接上，但是它会
    # 让它成为一个连接的连接，但是，当它被安装在了一个连接上时，我们就会被安装在了一个连接上。
    # 异能产出它的引擎 OWN 这些连接不会
    # 继承任何东西除非我们用同样的钩子连接它。
    if connectable.url.drivername.startswith("sqlite"):
        from sqlalchemy import event

        @event.listens_for(connectable.sync_engine, "connect")
        def _alembic_sqlite_busy_timeout(dbapi_conn, _record):  # noqa: ARG001
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=30000;")
            finally:
                cursor.close()

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
