"""连接只描述如何访问业务库。账号、角色与公司权限由统一管理接口维护。"""

import ssl
from contextlib import asynccontextmanager

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.concurrency import run_in_threadpool

from app.gateway.data_sources import database


def driver_settings(cfg, password):
    """按引擎设置连接参数，使用结构化 URL，避免密码中的特殊字符改变连接目标。"""
    name = cfg["connection"]
    params = dict(host=cfg["host"], port=cfg["port"], username=cfg["username"], password=password)
    if name == "mysql":
        url = sa.URL.create("mysql+aiomysql", database=cfg["database"], **params)
        return url, dict(connect_timeout=6, ssl=ssl.create_default_context()), "START TRANSACTION READ ONLY"
    if name == "oracle":
        url = sa.URL.create("oracle+oracledb", query={"service_name": cfg["database"]}, **params)
        # 方言默认生成 TCP 描述符。清除自动生成的描述符，显式使用加密协议与服务名。
        options = dict(dsn=None, host=cfg["host"], port=cfg["port"], service_name=cfg["database"], tcp_connect_timeout=6, protocol="tcps", ssl_server_dn_match=True)
        return url, options, "SET TRANSACTION READ ONLY"
    if name == "dameng":
        return sa.URL.create("dm+dmAsync", **params), dict(connection_timeout=6), "SET TRANSACTION READ ONLY"
    raise ValueError("该引擎尚未开放连接")


@asynccontextmanager
async def independent(cfg, name, password):
    """不兼容只读事务时直接报错，禁止静默切换至读写连接或其他数据库。"""
    if cfg["connection"] in {"postgresql", "vastbase"}:
        profile = database.DatabaseConnection(name=name, host=cfg["host"], database=cfg["database"], port=cfg["port"], username=cfg["username"], password=password, db_schema=cfg["db_schema"])
        async with database.external_read_connection(profile) as conn:
            yield conn, profile.db_schema
        return

    def build():
        url, options, sql = driver_settings(cfg, password)
        return create_async_engine(url, poolclass=sa.pool.NullPool, hide_parameters=True, connect_args=options), sql

    try:
        engine, sql = await run_in_threadpool(build)
    except (ImportError, sa.exc.NoSuchModuleError):
        raise ValueError("服务器尚未安装该数据库的兼容驱动，请联系系统管理员") from None
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text(sql))
            yield conn, cfg["database"] if cfg["connection"] == "mysql" else cfg["db_schema"]
    finally:
        await engine.dispose()
