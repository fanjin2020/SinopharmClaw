"""Fail closed when an embedded process lacks the enrolled owner's runtime.

Enrollment belongs to the application database, not the current plugin list or
process. Do not cache negative lookups: a Gateway can enroll an owner after an
SDK client has already been constructed. Probes never create/migrate a database.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from sinopharm_extension_api.host_capabilities import HostCapabilityError
from sqlalchemy import create_engine, inspect, select, union_all
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from sinopharm.persistence.skill_mutations.model import SkillAssetRow, SkillOwnerRow


def require_unenrolled(storage, *, global_scope: bool = False) -> None:
    config = getattr(storage, "_app_config", None)
    database = getattr(config, "database", None)
    if database is None or database.backend == "memory":
        return
    owner_id = getattr(storage, "user_id", None)
    if owner_id is None and not global_scope:
        return
    engine = None
    try:
        url = make_url(database.app_sync_sqlalchemy_url)
        if database.backend == "sqlite":
            path = Path(database.sqlite_path)
            if not path.exists():
                return
            # URI 只读模式关闭了已存在/连接创建种族，并避免
            # 了未初始化 SDK 过程中的日记/schema变化。
            url = url.set(database="file:" + quote(str(path), safe="/"), query={"mode": "ro", "uri": "true"})
            args = {"timeout": 5}
        else:
            from sinopharm.persistence.postgres_schema import build_psycopg_options

            options = build_psycopg_options(database.postgres_schema) or ""
            args = {"connect_timeout": 5, "options": f"{options} -c lock_timeout=5000 -c statement_timeout=5000".strip()}
        # 短寿命的连接没有全过程 SDK 的拆解
        # 要求，无法保留以后技能呼叫的入学快照。
        engine = create_engine(url, connect_args=args, poolclass=NullPool)
        with engine.connect() as connection:
            schema = inspect(connection)
            queries = []
            for model in (SkillOwnerRow, SkillAssetRow):
                if schema.has_table(model.__tablename__):
                    query = select(model.owner_id)
                    queries.append(query if global_scope else query.where(model.owner_id == owner_id))
            enrolled = bool(queries) and connection.execute(union_all(*queries).limit(1)).first() is not None
        if enrolled:
            raise HostCapabilityError("MUTATION_RUNTIME_REQUIRED", "Use the Gateway for enrolled skill access; this process has no durable mutation runtime")
    except (SQLAlchemyError, OSError) as exc:
        # 无法获取的入学不是无法管理写作的证明。 请不要
        # 曝光一个 DB URL 或驾驶员诊断公众例外。
        raise HostCapabilityError("UNAVAILABLE", "Cannot verify durable skill enrollment") from exc
    finally:
        if engine is not None:
            engine.dispose()
