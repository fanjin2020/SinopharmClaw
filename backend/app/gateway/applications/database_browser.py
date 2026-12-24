"""数据库连接检查和元数据浏览。只读取目录，验证连接不要求已有业务表。"""

import asyncio
import ssl
from datetime import UTC, datetime

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import catalog
from app.gateway.applications.contracts import EXTERNAL_DATABASES, business_schema
from app.gateway.data_sources import database
from sinopharm.persistence.applications import app_sources, database_checks


def _directory(conn, default, requested, driver, permitted):
    inspector = sa.inspect(conn)
    if driver == "system-hr":
        schemas = []
        schema = None
    elif driver in {"postgresql", "vastbase", "oracle", "dameng"}:
        schemas = sorted(name for name in inspector.get_schema_names() if business_schema(name))
        schema = requested or default
        if schema not in schemas:
            if requested or not schemas:
                raise ValueError("模式不存在或不可访问，请核对只读账号的模式权限")
            schema = schemas[0]
    else:
        if not business_schema(default):
            raise ValueError("请配置可访问的业务模式")
        schemas, schema = [default], default
    if requested and requested != schema:
        raise ValueError("当前连接不允许切换到此模式")
    objects = []
    for category, names in (("table", inspector.get_table_names(schema=schema)), ("view", inspector.get_view_names(schema=schema))):
        for name in sorted(names):
            if permitted is not None and name not in permitted:
                continue
            if 0 < len(name) <= 100 and name.strip() == name:
                objects.append(dict(name=name, kind=category))
    return dict(schemas=schemas, db_schema=schema, objects=objects)


async def browse(row, requested=None):
    if row["kind"] != "database":
        raise ValueError("只支持浏览数据库")
    cfg = row["config"]
    driver = cfg["connection"]
    permitted = None
    if driver == "system-hr":
        permitted = catalog.SYSTEM_TABLES
    elif driver not in EXTERNAL_DATABASES:
        _, profile = await database.load_external_source(driver)
        permitted = {profile.organization_view, profile.personnel_view}
    async with catalog.connection(row) as (conn, schema):
        result = await conn.run_sync(_directory, schema, requested, driver, permitted)
    saved = set(cfg.get("tables") or permitted or [])
    selected = saved if result["db_schema"] == schema else set()
    visible = {x["name"] for x in result["objects"]}
    return {**result, "revision": row["revision"], "saved_schema": schema, "selected": sorted(selected & visible), "missing": sorted(selected - visible)}


def safe_error(exc):
    """驱动原文可能包含连接参数，仅按异常类别和标准错误码映射提示。"""
    current = exc
    for _ in range(6):
        if isinstance(current, ssl.SSLError):
            return "TLS 证书校验失败，请核对证书、服务名和有效期"
        if isinstance(current, TimeoutError):
            return "连接超时，请核对服务器地址、端口和网络"
        if isinstance(current, ConnectionRefusedError):
            return "目标拒绝连接，请核对数据库服务和监听端口"
        if isinstance(current, sa.exc.NoSuchTableError):
            return "所选表或视图不存在，请重新浏览数据库并选择业务表"
        code = getattr(current, "sqlstate", None)
        if code in {"28P01", "28000"}:
            return "数据库身份验证失败，请核对只读账号和密码"
        if code == "3D000":
            return "数据库不存在，请检查数据库名称"
        if code == "42501":
            return "只读账号无访问权限，请核对模式和表授权"
        current = current.__cause__ or getattr(current, "orig", None)
        if not current:
            break
    if type(exc) is ValueError and str(exc).startswith(("该应用未获准", "此地址已停用", "生产数据库连接必须", "请先由部署管理员", "本机数据库证书", "本机专用证书", "服务器尚未安装", "达梦证书目录")):
        return str(exc)
    return "数据库操作失败，请核对驱动、连接配置和只读权限"


async def verify(row):
    try:
        async with asyncio.timeout(16), catalog.connection(row) as (conn, _):
            # 不查询业务行，不因配置了无效的表名而错误判定账号无法登录。
            await conn.execute(sa.select(1))
        ok = True
        message = "连接成功，可浏览数据库并选择业务表"
    except Exception as exc:
        ok = False
        message = safe_error(exc)
    result = dict(ok=ok, checked_at=datetime.now(UTC).isoformat(), message=message)
    async with database.require_session_factory()() as db, db.begin():
        revision = await db.scalar(sa.select(app_sources.c.revision).where(app_sources.c.id == row["id"], app_sources.c.app_id == row["app_id"]).with_for_update())
        if revision != row["revision"]:
            raise HTTPException(409, "验证期间连接已变更，请重新验证")
        await db.execute(database_checks.delete().where(database_checks.c.source_id == row["id"]))
        await db.execute(database_checks.insert().values(source_id=row["id"], **result))
    if not ok:
        raise HTTPException(422, message)
    return result
