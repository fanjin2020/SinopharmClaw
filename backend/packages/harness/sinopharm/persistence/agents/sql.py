"""SQL-backed agent store (synchronous).

Serves the ``agent_storage.backend: db`` path. It is intentionally synchronous
and uses its own small engine (see :mod:`sinopharm.persistence.agents.base` for
why the store is sync). The engine points at the same database the async
persistence layer manages — the ``agents`` table is created by that layer's
Alembic bootstrap (migration ``0006``); this store only reads and writes rows.

Both the sqlite (stdlib) and postgres (psycopg) sync drivers already ship with
the app, so this adds no dependency.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import uuid
from collections.abc import Hashable
from datetime import UTC, datetime

from sqlalchemy import Engine, create_engine, delete, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sinopharm.config.agents_config import AgentConfig, assigned_agent_id
from sinopharm.config.paths import get_paths
from sinopharm.persistence.agents.base import (
    AgentDeleteOutcome,
    AgentExistsError,
    AgentStore,
    parse_agent_config,
)
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.runtime.user_context import get_effective_user_id

logger = logging.getLogger(__name__)

# 缓存同步引擎由 URL:商店按需要在多地网
# 关道，图厂)建造，每个过程应再用一引擎/池
# 来进行再利用，而不是每次呼叫打开连接。 锁
# 上保留了两个会话先触同型的连接 URL,从
# 建造到——并在重复引擎上注册连接的收听器。
_engines: dict[str, Engine] = {}
_engines_lock = threading.Lock()


def _build_engine(url: str) -> Engine:
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, future=True, pool_pre_ping=True, connect_args=connect_args)
    if url.startswith("sqlite"):
        # 镜像自动引擎的每台连接 PRAGMAs(持久性/ engine.py.
        # journal_mode = WAL 持续在 DB 文件上(Aync
        # board sets it), 但同步和 busy_timeout 是每
        # 通: 没有这个同步连接运行为同步= FULL 和 pysqlite 默
        # 认的5s busy_timeout 而不是 Aync 引擎的 NORMAL
        # + 30s. 匹配它们，所以两个引擎的行为都与共享 DB 和并发。
        # 编剧最多等待30多分，而不是在锁争论的早期失败。
        @event.listens_for(engine, "connect")
        def _enable_sqlite_pragmas(dbapi_conn, _record):  # noqa: ARG001 — SQLAlchemy contract
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=30000;")
            finally:
                cursor.close()

    return engine


def get_sync_sessionmaker(url: str) -> sessionmaker[Session]:
    """Return the process-wide synchronous session factory for ``url``.

    Managed subagents use the same SQL engine because both stores are read by
    synchronous graph construction code as well as Gateway worker threads.
    """
    engine = _engines.get(url)
    if engine is None:
        with _engines_lock:
            engine = _engines.get(url)
            if engine is None:
                engine = _build_engine(url)
                _engines[url] = engine
    return sessionmaker(engine, expire_on_commit=False)


# 现有内部调用方的相容性。新的共享商店使用上方的公用名。
_get_sessionmaker = get_sync_sessionmaker


def _config_document(config: dict) -> dict:
    """Strip the natural key from the stored document (``name`` is its own column)."""
    return {k: v for k, v in config.items() if k != "name"}


class SqlAgentStore(AgentStore):
    def __init__(self, url: str) -> None:
        self._Session = get_sync_sessionmaker(url)
        self.grants = AgentGrantStore(self._Session)

    def _row(self, session: Session, name: str, user_id: str) -> AgentRow | None:
        stmt = select(AgentRow).where(AgentRow.user_id == user_id, AgentRow.name == name.lower())
        return session.execute(stmt).scalar_one_or_none()

    def get(self, name: str, *, user_id: str | None = None) -> AgentConfig:
        effective_user = user_id or get_effective_user_id()
        with self._Session() as session:
            row = self._row(session, name, effective_user)
        if row is None:
            raise FileNotFoundError(f"Agent config not found: {name} (user {effective_user})")
        return parse_agent_config(row.config or {}, row.name)

    def exists(self, name: str, *, user_id: str | None = None) -> bool:
        effective_user = user_id or get_effective_user_id()
        with self._Session() as session:
            return self._row(session, name, effective_user) is not None

    def get_soul(self, name: str, *, user_id: str | None = None) -> str | None:
        effective_user = user_id or get_effective_user_id()
        with self._Session() as session:
            row = self._row(session, name, effective_user)
        if row is None:
            return None
        return row.soul or None

    def list(self, *, user_id: str | None = None) -> list[AgentConfig]:
        effective_user = user_id or get_effective_user_id()
        stmt = select(AgentRow).where(AgentRow.user_id == effective_user).order_by(AgentRow.name.asc())
        with self._Session() as session:
            rows = list(session.execute(stmt).scalars())
        return [parse_agent_config(r.config or {}, r.name) for r in rows]

    def list_all(self) -> list[tuple[str, AgentConfig]]:
        stmt = select(AgentRow).order_by(AgentRow.user_id.asc(), AgentRow.name.asc())
        with self._Session() as session:
            rows = list(session.execute(stmt).scalars())
        return [(r.user_id, parse_agent_config(r.config or {}, r.name)) for r in rows]

    def create(self, name: str, config: dict, soul: str, *, user_id: str | None = None) -> None:
        if assigned_agent_id(name):
            raise ValueError("该名称用于已分配智能体，请使用其他名称")
        effective_user = user_id or get_effective_user_id()
        now = datetime.now(UTC)
        row = AgentRow(
            id=uuid.uuid4().hex,
            user_id=effective_user,
            name=name.lower(),
            config=_config_document(config),
            soul=soul or "",
            created_at=now,
            updated_at=now,
        )
        try:
            with self._Session() as session:
                session.add(row)
                session.commit()
        except IntegrityError as e:
            # UNIQUE(user_id, name) 将当时的检查- 写作比赛变成干净的冲突。
            raise AgentExistsError(f"Agent '{name}' already exists for user '{effective_user}'") from e

    def update(self, name: str, config: dict | None, soul: str | None, *, user_id: str | None = None) -> None:
        if assigned_agent_id(name):
            raise ValueError("已分配的智能体由创建者维护")
        effective_user = user_id or get_effective_user_id()
        with self._Session() as session:
            row = self._row(session, name, effective_user)
            if row is not None:
                self._apply_update(row, config, soul)
                session.commit()
                return
            # 上行: setup_agent 和任何第一次写作的地块。两次
            # 同时进行的首次更新 e.g,两次 setup_agent 握手
            # 可以看到行是 None,两条都插入。 UNIQUE user_id,
            # 名字)拒绝输家。 重新调整胜者行并应用更新，而不是让生
            # 者 IntegrityError 表面为500-a true
            # 上调， 与创建( ) 冲突处理对称。
            row = AgentRow(
                id=uuid.uuid4().hex,
                user_id=effective_user,
                name=name.lower(),
                config=_config_document(config or {}),
                soul=soul or "",
            )
            session.add(row)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = self._row(session, name, effective_user)
                if existing is None:
                    raise
                self._apply_update(existing, config, soul)
                session.commit()

    @staticmethod
    def _apply_update(row: AgentRow, config: dict | None, soul: str | None) -> None:
        if config is not None:
            row.config = _config_document(config)
        if soul is not None:
            row.soul = soul

    def delete(self, name: str, *, user_id: str | None = None, expected_id: str | None = None, expected_time: datetime | None = None) -> AgentDeleteOutcome:
        effective_user = user_id or get_effective_user_id()
        with self._Session() as session:
            stmt = delete(AgentRow).where(AgentRow.user_id == effective_user, AgentRow.name == name.lower())
            if expected_id is not None:
                stmt = stmt.where(AgentRow.id == expected_id)
            if expected_time is not None:
                stmt = stmt.where(AgentRow.updated_at == expected_time)
            result = session.execute(stmt)
            session.commit()
            row_deleted = result.rowcount > 0
        agent_dir = get_paths().user_agent_dir(effective_user, name)
        if row_deleted:
            # 智能体作为一行存在。去掉任何位于磁盘上的共同位置
            # 记忆(鹿姆文件后端),所以它不是孤儿。 镜像文
            # 件后端的rmtree,它将配置+灵魂+记忆捆绑。
            if agent_dir.exists():
                shutil.rmtree(agent_dir)
            return "deleted"
        # 编号智能体行。 光碟上目录这里只持有内存/事实数据
        # (以db模式，配置活在行中，而不是磁盘上),所以
        # 保存它而不是删除用户的记忆#4279-不要被树上。
        if agent_dir.exists():
            return "not-custom-agent"
        return "missing"

    def signature(self) -> Hashable:
        # GitHub 登记器使用这个符号来决定缓存
        # 智能体绑定符是否仍然流畅。 仅是时标是不
        # 够的，因为有两条可以再用同一种数据库时标。
        # 电子计算摘要只读取登记册缓存-新鲜度检查中的小
        # 智能体表。如果智能体计数或 Webhook 的
        # 交付率增长足以使扫描成为实质性的，则重新审视。
        with self._Session() as session:
            rows = session.execute(
                select(
                    AgentRow.user_id,
                    AgentRow.name,
                    AgentRow.config,
                    AgentRow.soul,
                ).order_by(AgentRow.user_id, AgentRow.name)
            ).all()

        payload = [
            {
                "user_id": user_id,
                "name": name,
                "config": config or {},
                "soul": soul or "",
            }
            for user_id, name, config, soul in rows
        ]
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
