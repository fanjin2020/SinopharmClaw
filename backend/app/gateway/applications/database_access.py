"""数据库访问只作用于指定应用的精确地址。连接授权与部门、角色、字段授权相互独立。"""

import os
import ssl
from ipaddress import ip_address

import sqlalchemy as sa
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.data_targets import normalize_host
from app.gateway.applications.contracts import EXTERNAL_DATABASES, DatabaseTarget
from app.gateway.applications.targets import check_target
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from deerflow.persistence.applications import app_sources, database_checks
from deerflow.persistence.applications import database_targets as targets


class _LocalPostgresTLS(ssl.SSLContext):
    """本机实例使用回环地址连接，TLS 仍按部署时登记的服务名核验证书。"""

    def wrap_bio(self, *args, server_hostname=None, **kwargs):
        if server_hostname != self.address:
            raise ssl.SSLError("证书与连接地址不匹配")
        return super().wrap_bio(*args, server_hostname=self.service_name, **kwargs)


def _local_context(grant):
    # 只信任部署时核验的单张本机终端证书。管理页面不能录入证书，也不能关闭验证。
    try:
        address = grant["host"]
        if not ip_address(address).is_loopback or not grant["tls_name"]:
            raise ValueError
        cert = x509.load_pem_x509_certificate(grant["tls_certificate"].encode("ascii"))
        if cert.issuer != cert.subject or cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError
        ctx = _LocalPostgresTLS(ssl.PROTOCOL_TLS_CLIENT)
        ctx.address = address
        ctx.service_name = normalize_host(grant["tls_name"])
        ctx.load_verify_locations(cadata=cert.public_bytes(Encoding.PEM).decode("ascii"))
        return ctx
    except (ValueError, ssl.SSLError, x509.ExtensionNotFound):
        raise ValueError("本机数据库证书登记无效，请联系部署管理员") from None


def _key(aid, host, port):
    return sa.and_(targets.c.app_id == aid, targets.c.host == host, targets.c.port == port)


def _authorize(aid, cfg, grant):
    if grant and not grant["enabled"]:
        raise ValueError("此地址已停用，请在数据源访问授权中核对")
    check_target(aid, cfg, database_grant=bool(grant))


async def authorize(aid, cfg):
    """在解密凭据、发起外部连接前按当前授权重新判断，不复用上次验证结果。"""
    async with database.require_session_factory()() as db:
        grant = (await db.execute(sa.select(targets).where(_key(aid, normalize_host(cfg["host"]), cfg["port"])))).mappings().first()
    _authorize(aid, cfg, grant)
    if grant and grant["tls_certificate"]:
        if cfg.get("connection") != "postgresql":
            raise ValueError("本机专用证书仅用于已登记的 PostgreSQL 数据库")
        return await run_in_threadpool(_local_context, grant)
    return None


def _status(aid, host, port, grant):
    deployment = bool(os.getenv("SC_DATA_TARGETS"))
    policy = dict(host=host, port=port, tls=True)
    allowed = True
    try:
        check_target(aid, policy, database_grant=True)
    except ValueError:
        allowed = False
    try:
        _authorize(aid, policy, grant)
        active = True
    except ValueError:
        active = False
    return dict(host=host, port=port, revision=grant["revision"] if grant else 0, enabled=bool(grant["enabled"]) if grant else active, active=active, blocked=deployment and not allowed)


def _endpoint(source):
    if source.get("kind") == "database" and source.get("connection") in EXTERNAL_DATABASES and source.get("host") and source.get("port"):
        return (normalize_host(source["host"]), source["port"])
    return None


async def annotate(db, apps):
    """一次读取全部状态，访问授权列表不包含凭据和证书。"""
    grouped = {}
    for grant in (await db.execute(sa.select(targets.c.app_id, targets.c.host, targets.c.port, targets.c.enabled, targets.c.revision))).mappings():
        grouped.setdefault(grant["app_id"], {})[grant["host"], grant["port"]] = grant
    checks = {r["source_id"]: dict(r) for r in (await db.execute(sa.select(database_checks))).mappings()}
    for aid, app in apps.items():
        endpoints = grouped.get(aid, {})
        for source in app["sources"]:
            if source["kind"] != "database":
                continue
            source["last_check"] = checks.get(source["id"])
            key = _endpoint(source)
            if key:
                endpoints.setdefault(key, None)
        app["database_targets"] = [_status(aid, *key, endpoints[key]) for key in sorted(endpoints)]


async def decide(aid, body: DatabaseTarget):
    host, port = normalize_host(body.host), body.port
    async with database.require_session_factory()() as db, db.begin():
        sources = sa.select(app_sources.c.id, app_sources.c.config).where(app_sources.c.app_id == aid, app_sources.c.kind == "database")
        rows = (await db.execute(sources.order_by(app_sources.c.id).with_for_update())).all()
        matched = [sid for sid, cfg in rows if _endpoint({**cfg, "kind": "database"}) == (host, port)]
        if not matched and (body.enabled or not body.revision):
            raise ValueError("请先保存使用此地址的数据库连接")
        if body.enabled and _status(aid, host, port, None)["blocked"]:
            raise ValueError("超出部署清单范围，请联系部署管理员核对应用和目标地址")
        values = dict(enabled=body.enabled, revision=body.revision + 1)
        if body.revision:
            update = targets.update().where(_key(aid, host, port), targets.c.revision == body.revision)
            if not (await db.execute(update.values(**values))).rowcount:
                raise HTTPException(409, "授权已变更，请刷新后重试")
        else:
            try:
                await db.execute(targets.insert().values(app_id=aid, host=host, port=port, **values))
            except IntegrityError:
                raise HTTPException(409, "授权已变更，请刷新后重试") from None
        # 地址授权与连接状态一起提交。变更前发起的验证和学习即使稍后完成，也不能覆盖新状态。
        if matched:
            await db.execute(app_sources.update().where(app_sources.c.app_id == aid, app_sources.c.id.in_(matched)).values(revision=app_sources.c.revision + 1))
            await db.execute(database_checks.delete().where(database_checks.c.source_id.in_(matched)))
        await audit(db, "数据库访问授权", aid, 主机=host, 端口=port, 启用=body.enabled, 版本=values["revision"])
        return _status(aid, host, port, values)
