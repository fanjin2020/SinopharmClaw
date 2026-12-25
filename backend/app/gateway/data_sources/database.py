"""管理当前应用库和管理员登记的外部只读数据库。"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator
from sqlalchemy import Column, MetaData, Table, insert, select, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.concurrency import run_in_threadpool

from app.data_targets import normalize_host
from sinopharm.config.credentials_key import CredentialsDecryptError, CredentialsKeyError, get_credentials_cipher
from sinopharm.persistence.engine import get_session_factory
from sinopharm.persistence.organization.database_sources import hr_database_sources, hr_system_database_sources
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.organization.personnel import personnel_records

SYSTEM_HR_SOURCE_ID = "system-hr"
ORGANIZATION_UNITS = OrganizationUnitRow.__table__
ORGANIZATION_COLUMNS = ("id", "kind", "code", "name", "parent_id", "company_id", "active")
PERSONNEL_COLUMNS = (
    "record_id",
    "psncode",
    "psnname",
    "begindate",
    "enddate",
    "postname",
    "ismainjob",
    "effstatus",
    "trnsevent",
    "statename",
    "jobname",
    "company_unit_id",
    "department_unit_id",
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")]


class DatabaseConnection(BaseModel):
    """外部人力 PostgreSQL 连接与已发布的两张只读视图。"""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    host: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[A-Za-z0-9:._-]+$")]
    port: int = Field(default=5432, ge=1, le=65535)
    database: NonEmpty
    db_schema: Identifier = "public"
    organization_view: Identifier = "hr_organization_units"
    personnel_view: Identifier = "hr_personnel_records"
    username: NonEmpty
    password: SecretStr = Field(min_length=1, max_length=1024)
    tls: bool = True

    @field_validator("host", mode="before")
    @classmethod
    def parse_host(cls, value):
        if isinstance(value, str):
            value = value.strip()
        return normalize_host(value) if value else value


class DatabaseSourceSummary(BaseModel):
    id: str
    name: str
    kind: Literal["system", "postgresql"]
    registered: bool = True
    engine: str | None = None
    host: str | None = None
    database: str | None = None


class DatabaseSourceError(ValueError):
    """提供可以安全展示给操作员的连接错误。"""


class DatabaseSourceConflict(DatabaseSourceError):
    """数据源名称发生冲突。"""


SYSTEM_HR_SOURCE = DatabaseSourceSummary(id=SYSTEM_HR_SOURCE_ID, name="系统人力数据库", kind="system")


def require_session_factory():
    """业务操作必须具备已初始化的 SQL 会话工厂，调用方决定事务边界。"""
    sessions = get_session_factory()
    if sessions is None:
        raise DatabaseSourceError("当前部署未启用应用数据库")
    return sessions


async def _system_source_registered(session: AsyncSession) -> bool:
    table = hr_system_database_sources
    return await session.scalar(select(table.c.id).where(table.c.id == SYSTEM_HR_SOURCE_ID)) is not None


async def _system_source_summary(session: AsyncSession) -> DatabaseSourceSummary:
    return SYSTEM_HR_SOURCE.model_copy(update={"engine": session.get_bind().dialect.name, "registered": await _system_source_registered(session)})


async def list_database_sources() -> list[DatabaseSourceSummary]:
    async with require_session_factory()() as session:
        rows = await session.execute(select(hr_database_sources.c.id, hr_database_sources.c.name, hr_database_sources.c.host, hr_database_sources.c.database).order_by(hr_database_sources.c.name))
        return [await _system_source_summary(session), *(DatabaseSourceSummary(kind="postgresql", **row) for row in rows.mappings())]


async def verify_system_database_source() -> DatabaseSourceSummary:
    """用应用已有连接验证人力查询依赖的表和字段。"""
    async with require_session_factory()() as session:
        try:
            for table, columns in ((ORGANIZATION_UNITS, ORGANIZATION_COLUMNS), (personnel_records, PERSONNEL_COLUMNS)):
                await session.execute(select(*(table.c[column] for column in columns)).limit(0))
            return await _system_source_summary(session)
        except SQLAlchemyError:
            raise DatabaseSourceError("系统人力数据库无法读取组织或人员数据，请检查网关的数据库配置和迁移状态") from None


async def save_system_database_source() -> DatabaseSourceSummary:
    """核验系统连接后保存登记。重复保存沿用同一个数据源标识。"""
    source = await verify_system_database_source()
    if source.registered:
        return source
    sessions = require_session_factory()
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(hr_system_database_sources).values(id=source.id))
    except IntegrityError:
        async with sessions() as session:
            if not await _system_source_registered(session):
                raise DatabaseSourceError("系统人力数据库连接未能保存，请重试") from None
    except SQLAlchemyError:
        raise DatabaseSourceError("系统人力数据库连接未能保存，请重试") from None
    return source.model_copy(update={"registered": True})


async def check_database_sources(source_ids: list[str]) -> None:
    if not source_ids:
        return
    external = set(source_ids) - {SYSTEM_HR_SOURCE_ID}
    async with require_session_factory()() as session:
        if SYSTEM_HR_SOURCE_ID in source_ids and not await _system_source_registered(session):
            raise DatabaseSourceError("请先在能力中心保存系统人力数据库连接")
        if not external:
            return
        available = set(await session.scalars(select(hr_database_sources.c.id).where(hr_database_sources.c.id.in_(external))))
    if available != external:
        raise DatabaseSourceError("有数据源不存在，请刷新后重新选择")


async def load_external_source(source_id: str) -> tuple[DatabaseSourceSummary, DatabaseConnection]:
    async with require_session_factory()() as session:
        record = (await session.execute(select(hr_database_sources).where(hr_database_sources.c.id == source_id))).mappings().one_or_none()
    if record is None:
        raise DatabaseSourceError("这个数据库连接已不可用")
    try:
        password = await run_in_threadpool(lambda: get_credentials_cipher().decrypt_text(record["encrypted_password"]))
    except (CredentialsKeyError, CredentialsDecryptError):
        raise DatabaseSourceError("数据库连接的凭据无法读取，请联系管理员") from None
    return (
        DatabaseSourceSummary(id=source_id, name=record["name"], kind="postgresql", host=record["host"], database=record["database"]),
        DatabaseConnection(
            name=record["name"],
            host=record["host"],
            port=record["port"],
            database=record["database"],
            db_schema=record["schema"],
            organization_view=record["organization_view"],
            personnel_view=record["personnel_view"],
            username=record["username"],
            password=SecretStr(password),
            tls=record["tls"],
        ),
    )


def source_tables(connection: DatabaseConnection) -> tuple[Table, Table]:
    """只声明发布视图的查询字段及类型，范围计算使用其中的组织编码。"""
    metadata = MetaData()
    org = Table(
        connection.organization_view,
        metadata,
        *(Column(name, ORGANIZATION_UNITS.c[name].type) for name in ORGANIZATION_COLUMNS),
        schema=connection.db_schema,
    )
    people = Table(
        connection.personnel_view,
        metadata,
        *(Column(name, personnel_records.c[name].type) for name in PERSONNEL_COLUMNS),
        schema=connection.db_schema,
    )
    return org, people


@asynccontextmanager
async def external_read_connection(profile: DatabaseConnection, *, trusted_context: ssl.SSLContext | None = None) -> AsyncIterator[AsyncConnection]:
    """每次调用使用限定超时的只读事务。"""
    from app.gateway.applications.targets import resolve_data_addresses

    try:
        async with asyncio.timeout(5):
            # 特许本机连接由预先登记的服务证书校验。
            addresses = await run_in_threadpool(resolve_data_addresses, profile.host, allow_loopback=trusted_context is not None)
    except ValueError as exc:
        raise DatabaseSourceError(str(exc)) from None
    address = addresses[0]
    tls_context = trusted_context or (await run_in_threadpool(connection_tls, address, profile.host) if profile.tls else False)
    engine = create_async_engine(
        URL.create(
            "postgresql+asyncpg",
            username=profile.username,
            password=profile.password.get_secret_value(),
            host=address,
            port=profile.port,
            database=profile.database,
        ),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "timeout": 5,
            "command_timeout": 8,
            "ssl": tls_context,
            "server_settings": {"default_transaction_read_only": "on"},
        },
    )
    try:
        async with engine.begin() as connection:
            # 协议启动参数已锁定 default_transaction_read_only=on；会话内同时固化可重复读与只读事务属性。
            await connection.execute(text("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"))
            await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            yield connection
    finally:
        await engine.dispose()


class _PinnedTLS(ssl.SSLContext):
    """按已核验地址连接，仍按原服务名验证证书。"""

    def _verified_hostname(self, server_hostname):
        # Oracle Thin 可能不传 SNI 并自行调整 check_hostname，实际 TLS 握手仍验证原服务名。
        if server_hostname != self.address and not (self.allow_missing_hostname and server_hostname is None):
            raise ssl.SSLError("证书核验目标与连接地址不匹配")
        if self.verify_mode != ssl.CERT_REQUIRED:
            raise ssl.SSLError("数据库连接必须验证证书")
        self.check_hostname = True
        return self.service_name

    def wrap_bio(self, incoming, outgoing, server_side=False, server_hostname=None, session=None):
        return super().wrap_bio(incoming, outgoing, server_side=server_side, server_hostname=self._verified_hostname(server_hostname), session=session)

    def wrap_socket(self, sock, server_side=False, do_handshake_on_connect=True, suppress_ragged_eofs=True, server_hostname=None, session=None):
        return super().wrap_socket(sock, server_side=server_side, do_handshake_on_connect=do_handshake_on_connect, suppress_ragged_eofs=suppress_ragged_eofs, server_hostname=self._verified_hostname(server_hostname), session=session)


def connection_tls(address, service_name, *, cadata=None, allow_missing_hostname=False):
    if address == service_name and cadata is None and not allow_missing_hostname:
        return ssl.create_default_context()
    context = _PinnedTLS(ssl.PROTOCOL_TLS_CLIENT)
    context.address = address
    context.service_name = service_name
    context.allow_missing_hostname = allow_missing_hostname
    if cadata is None:
        context.load_default_certs()
    else:
        context.load_verify_locations(cadata=cadata)
    return context


def check_hr_target(profile: DatabaseConnection):
    from app.gateway.applications.targets import check_target

    try:
        check_target("hr", dict(host=profile.host, port=profile.port, tls=profile.tls))
    except ValueError as exc:
        raise DatabaseSourceError(str(exc)) from None


async def register_database_source(profile: DatabaseConnection) -> DatabaseSourceSummary:
    if profile.organization_view == profile.personnel_view:
        raise DatabaseSourceError("组织视图和人员视图需要分别填写")
    check_hr_target(profile)
    org, people = source_tables(profile)
    try:
        async with asyncio.timeout(16):
            async with external_read_connection(profile) as connection:
                await connection.execute(select(org).limit(0))
                await connection.execute(select(people).limit(0))
    except (TimeoutError, OSError, SQLAlchemyError, ImportError):
        raise DatabaseSourceError("数据库连接或视图验证失败，请核对连接信息、只读权限和视图字段") from None

    try:
        encrypted = await run_in_threadpool(lambda: get_credentials_cipher().encrypt_text(profile.password.get_secret_value()))
    except CredentialsKeyError:
        raise DatabaseSourceError("数据库凭据加密不可用，请联系管理员") from None
    source_id = str(uuid4())
    values: Mapping[str, object] = {
        **profile.model_dump(exclude={"password", "db_schema"}),
        "schema": profile.db_schema,
        "id": source_id,
        "encrypted_password": encrypted,
    }
    try:
        async with require_session_factory()() as session, session.begin():
            await session.execute(insert(hr_database_sources).values(**values))
    except IntegrityError:
        raise DatabaseSourceConflict("该数据源名称已存在") from None
    return DatabaseSourceSummary(id=source_id, name=profile.name, kind="postgresql", host=profile.host, database=profile.database)
