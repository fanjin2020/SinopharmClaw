"""连接只描述如何访问业务库。账号、角色与公司权限由统一管理接口维护。"""

import os
import ssl
from contextlib import asynccontextmanager
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.concurrency import run_in_threadpool

from app.gateway.auth_disabled import is_explicit_production_environment
from app.gateway.data_sources import database


def _dameng_options():
    """只接受部署侧证书目录。目录检查在建连线程执行，不能代替真实握手和实例验收。"""
    # 达梦分别使用毫秒登录超时和秒级执行超时。
    options = {"login_timeout": 6000, "connection_timeout": 8}
    directory = os.getenv("SC_DM_SSL_PATH", "").strip()
    if is_explicit_production_environment() and (not directory or os.getenv("SC_DM_TLS_VERIFIED") != "1"):
        raise ValueError("达梦生产连接必须配置证书目录并完成加密通道验收")
    if directory:
        path = Path(directory)
        try:
            usable = path.is_absolute() and path.is_dir() and any(item.suffix.lower() in {".crt", ".cer", ".pem", ".der", ".pfx", ".p12"} and item.is_file() and item.stat().st_size for item in path.iterdir())
        except OSError:
            usable = False
        if not usable:
            raise ValueError("达梦证书目录无效或未安装证书")
        options["ssl_path"] = str(path)
    return options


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
        return sa.URL.create("dm+dmAsync", **params), _dameng_options(), "SET TRANSACTION READ ONLY"
    raise ValueError("该引擎尚未开放连接")


@asynccontextmanager
async def independent(cfg, name, password, *, trusted_context=None):
    """不兼容只读事务时直接报错，禁止静默切换至读写连接或其他数据库。"""
    if cfg["connection"] in {"postgresql", "vastbase"}:
        profile = database.DatabaseConnection(name=name, host=cfg["host"], database=cfg["database"], port=cfg["port"], username=cfg["username"], password=password, db_schema=cfg["db_schema"], tls=True)
        async with database.external_read_connection(profile, trusted_context=trusted_context) as conn:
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
