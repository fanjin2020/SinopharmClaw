"""连接只描述如何访问业务库。账号、角色与公司权限由统一管理接口维护。"""

import asyncio
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.concurrency import run_in_threadpool

from app.gateway.applications.targets import resolve_data_addresses
from app.gateway.auth_disabled import is_explicit_production_environment
from app.gateway.data_sources import database


async def _mysql_tls_connect(url, options):
    from aiomysql.connection import Connection
    from pymysql.constants import CLIENT

    class TLSConnection(Connection):
        async def _request_authentication(self):
            # 在发送身份凭据前要求服务端协商 TLS。
            if not self.server_capabilities & CLIENT.SSL:
                raise ValueError("MySQL 服务未提供 TLS，已停止连接")
            await super()._request_authentication()

    conn = TLSConnection(host=url.host, port=url.port, user=url.username, password=url.password, db=url.database, **options)
    try:
        await conn._connect()
    except BaseException:
        conn.close()
        raise
    return conn


async def _oracle_tls_connect(url, options):
    import oracledb

    params = oracledb.ConnectParams(host=url.host, port=url.port, **options)
    return await oracledb.connect_async(user=url.username, password=url.password, params=params)


def _dameng_options():
    """只接受部署侧证书目录。目录检查在建连线程执行，不能代替真实握手和实例验收。"""
    # 达梦分别使用毫秒登录超时和秒级执行超时。
    options = {"login_timeout": 6000, "connection_timeout": 8}
    directory = os.getenv("SC_DM_SSL_PATH", "").strip()
    if not directory:
        raise ValueError("达梦必须配置部署证书目录")
    if is_explicit_production_environment() and os.getenv("SC_DM_TLS_VERIFIED") != "1":
        raise ValueError("达梦生产连接必须配置证书目录并完成加密通道验收")
    path = Path(directory)
    try:
        usable = path.is_absolute() and path.is_dir() and any(item.suffix.lower() in {".crt", ".cer", ".pem", ".der", ".pfx", ".p12"} and item.is_file() and item.stat().st_size for item in path.iterdir())
    except OSError:
        usable = False
    if not usable:
        raise ValueError("达梦证书目录无效或未安装证书")
    options["ssl_path"] = str(path)
    if password := os.getenv("SC_DM_SSL_PWD"):
        options["ssl_pwd"] = password
    return options


def readonly_session_statements(dialect: str) -> tuple[str, ...]:
    """返回不同数据库方言在建连后的协议/会话级强制只读锁语句序列。"""
    normalized = (dialect or "").lower().strip()
    if normalized in {"postgresql", "postgres", "vastbase"}:
        return (
            "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
        )
    if normalized == "mysql":
        return (
            "SET SESSION TRANSACTION READ ONLY",
            "START TRANSACTION READ ONLY",
        )
    if normalized in {"oracle", "dameng", "dm"}:
        return ("SET TRANSACTION READ ONLY",)
    if normalized == "sqlite":
        return ("PRAGMA query_only = ON",)
    raise ValueError(f"该数据库引擎尚未配置只读会话策略: {dialect!r}")


async def apply_readonly_session(conn, dialect: str) -> None:
    """在已打开的外接数据库连接上逐条施加会话级只读保护，拒绝任何写入事务。"""
    for statement in readonly_session_statements(dialect):
        await conn.execute(sa.text(statement))


def driver_settings(cfg, password, *, address=None):
    """按引擎设置连接参数，使用结构化 URL，避免密码中的特殊字符改变连接目标。"""
    name = cfg["connection"]
    address = address or cfg["host"]
    params = dict(host=address, port=cfg["port"], username=cfg["username"], password=password)
    if name == "mysql":
        url = sa.URL.create("mysql+aiomysql", database=cfg["database"], **params)
        return url, dict(connect_timeout=6, ssl=database.connection_tls(address, cfg["host"])), readonly_session_statements("mysql")
    if name == "oracle":
        url = sa.URL.create("oracle+oracledb", query={"service_name": cfg["database"]}, **params)
        # 保留主机名校验。仅在配置证书主题时叠加驱动的 DN 匹配，避免驱动拿拨号 IP 当证书域名。
        options = dict(service_name=cfg["database"], tcp_connect_timeout=6, protocol="tcps", ssl_context=database.connection_tls(address, cfg["host"], allow_missing_hostname=True), ssl_server_dn_match=False)
        if policy := os.getenv("SC_ORACLE_TLS_DN", "").strip():
            try:
                values = json.loads(policy)
                if not isinstance(values, dict) or any(not isinstance(dn, str) or not dn.strip() for dn in values.values()):
                    raise ValueError
            except ValueError:
                raise ValueError("Oracle 证书主题清单配置无效") from None
            if distinguished_name := values.get(cfg["host"]):
                options["ssl_server_dn_match"] = True
                options["ssl_server_cert_dn"] = distinguished_name
        return url, options, readonly_session_statements("oracle")
    if name == "dameng":
        return sa.URL.create("dm+dmAsync", **params), _dameng_options(), readonly_session_statements("dameng")
    raise ValueError("该引擎尚未开放连接")


@asynccontextmanager
async def independent(cfg, name, password, *, trusted_context=None):
    """不兼容只读事务时直接报错，禁止静默切换至读写连接或其他数据库。"""
    if cfg["connection"] in {"postgresql", "vastbase"}:
        profile = database.DatabaseConnection(name=name, host=cfg["host"], database=cfg["database"], port=cfg["port"], username=cfg["username"], password=password, db_schema=cfg["db_schema"], tls=True)
        async with database.external_read_connection(profile, trusted_context=trusted_context) as conn:
            yield conn, profile.db_schema
        return

    async with asyncio.timeout(6):
        address = (await run_in_threadpool(resolve_data_addresses, cfg["host"]))[0]

    def build():
        url, options, sql = driver_settings(cfg, password, address=address)
        creator = {"mysql": _mysql_tls_connect, "oracle": _oracle_tls_connect}.get(cfg["connection"])
        arguments = {"async_creator": partial(creator, url, options)} if creator else {"connect_args": options}
        return create_async_engine(url, poolclass=sa.pool.NullPool, hide_parameters=True, **arguments), sql

    try:
        engine, sql = await run_in_threadpool(build)
    except (ImportError, sa.exc.NoSuchModuleError):
        raise ValueError("服务器尚未安装该数据库的兼容驱动，请联系系统管理员") from None
    try:
        async with AsyncExitStack() as stack:
            try:
                conn = await stack.enter_async_context(engine.connect())
            except TypeError as exc:
                if cfg["connection"] != "dameng":
                    raise
                raise ValueError("达梦驱动未识别连接或 TLS 参数，请核对受支持的驱动版本") from exc
            statements = (sql,) if isinstance(sql, str) else tuple(sql)
            for stmt in statements:
                await conn.execute(sa.text(stmt))
            yield conn, cfg["database"] if cfg["connection"] == "mysql" else cfg["db_schema"]
    finally:
        await engine.dispose()
