"""SqlAgentStore — the db agent-storage backend.

Exercises the synchronous SQL store against a real sqlite file: CRUD, the
config-document round trip (name excluded from the JSON, restored on read),
per-user isolation, the UNIQUE(user_id, name) conflict, and the change-token
signature the GitHub registry keys its cache off.
"""

from __future__ import annotations

from datetime import datetime
from unittest import mock

import pytest
from sqlalchemy import create_engine

import sinopharm.persistence.agents.model as agent_model
from sinopharm.config.agents_config import AgentConfig
from sinopharm.persistence.agents.base import AgentExistsError
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.agents.sql import SqlAgentStore
from sinopharm.persistence.base import Base


@pytest.fixture()
def store(tmp_path):
    # 每测试一个独特的文件 —— 商店的每- URL 引擎缓存从不相撞。
    url = f"sqlite:///{tmp_path}/agents.db"
    create_engine(url)  # 触摸文件
    engine = create_engine(url)
    Base.metadata.create_all(engine, tables=[AgentRow.__table__])
    engine.dispose()
    return SqlAgentStore(url)


def test_create_and_get_round_trips_config_and_soul(store):
    store.create("reviewer", {"name": "reviewer", "description": "reviews code", "model": "gpt-x"}, "You review.", user_id="u1")

    cfg = store.get("reviewer", user_id="u1")
    assert isinstance(cfg, AgentConfig)
    assert cfg.name == "reviewer"
    assert cfg.description == "reviews code"
    assert cfg.model == "gpt-x"
    assert store.get_soul("reviewer", user_id="u1") == "You review."


def test_display_name_is_config_data_not_storage_identity(store):
    store.create("reviewer", {"name": "reviewer", "display_name": "代码审查助手"}, "Soul", user_id="u1")
    assert store.get("reviewer", user_id="u1").display_name == "代码审查助手"
    assert store.list(user_id="u1")[0].display_name == "代码审查助手"
    assert not store.exists("reviewer", user_id="u2")
    store.update("reviewer", {"name": "reviewer", "display_name": "新名称"}, None, user_id="u1")
    assert store.get("reviewer", user_id="u1").display_name == "新名称"
    assert store.get_soul("reviewer", user_id="u1") == "Soul"


def test_name_is_stored_lowercase_and_excluded_from_document(store):
    store.create("Mixed", {"name": "Mixed", "description": "d"}, "s", user_id="u1")
    # 存储的小写(匹配了上盘布局),
    # 而 JSON 文档不重复名称列。
    with store._Session() as session:
        row = session.query(AgentRow).one()
    assert row.name == "mixed"
    assert "name" not in row.config
    assert store.get("mixed", user_id="u1").name == "mixed"


def test_get_missing_raises_file_not_found(store):
    # 历史的合同路由器/工具依赖的是一个404 /"不存在".
    with pytest.raises(FileNotFoundError):
        store.get("nope", user_id="u1")
    assert store.get_soul("nope", user_id="u1") is None
    assert store.exists("nope", user_id="u1") is False


def test_create_duplicate_raises_agent_exists(store):
    store.create("dup", {"name": "dup"}, "s", user_id="u1")
    with pytest.raises(AgentExistsError):
        store.create("dup", {"name": "dup"}, "s2", user_id="u1")


def test_update_is_upsert_and_partial(store):
    # Upsert: 缺少智能体的更新创建了它。
    store.update("a", {"name": "a", "description": "first"}, "soul1", user_id="u1")
    assert store.get("a", user_id="u1").description == "first"

    # 相接= None 留下相接未受触动，只有灵魂会改变。
    store.update("a", None, "soul2", user_id="u1")
    assert store.get("a", user_id="u1").description == "first"
    assert store.get_soul("a", user_id="u1") == "soul2"

    # 灵魂= None 使灵魂不受影响，只有相貌变化。
    store.update("a", {"name": "a", "description": "second"}, None, user_id="u1")
    assert store.get("a", user_id="u1").description == "second"
    assert store.get_soul("a", user_id="u1") == "soul2"


def test_update_insert_race_recovers_via_upsert(store):
    """update()'s insert-on-missing branch is a true upsert under a write race.

    Two concurrent first-time writes (e.g. two ``setup_agent`` handshakes) both
    see ``row is None`` and both insert; ``UNIQUE(user_id, name)`` rejects the
    loser. The loser must re-fetch the winner's row and apply its update rather
    than surfacing the raw ``IntegrityError`` as a 500. Simulated deterministically
    by making the first ``_row`` probe (the check-then-insert window) miss the
    already-committed winner, forcing the ``IntegrityError`` recovery path.
    """
    store.create("a", {"name": "a", "description": "winner"}, "winner-soul", user_id="u1")
    real_row = store._row  # 补丁前捕获的绑定方法
    seen = {"n": 0}

    def racing_row(session, name, user_id):
        seen["n"] += 1
        # 首通调用是"插入前"探测器:假装胜利者还没有到场。
        return None if seen["n"] == 1 else real_row(session, name, user_id)

    with mock.patch.object(store, "_row", side_effect=racing_row):
        # 不得提高:输家恢复到 true 上升(最后写成胜出).
        store.update("a", {"name": "a", "description": "loser"}, "loser-soul", user_id="u1")

    assert store.get("a", user_id="u1").description == "loser"
    assert store.get_soul("a", user_id="u1") == "loser-soul"


def test_list_and_list_all(store):
    store.create("b-agent", {"name": "b-agent"}, "s", user_id="u1")
    store.create("a-agent", {"name": "a-agent"}, "s", user_id="u1")
    store.create("c-agent", {"name": "c-agent"}, "s", user_id="u2")

    u1 = store.list(user_id="u1")
    assert [c.name for c in u1] == ["a-agent", "b-agent"]  # 按名称排序
    assert store.list(user_id="u2") == store.list(user_id="u2")
    assert [c.name for c in store.list(user_id="u2")] == ["c-agent"]

    all_agents = store.list_all()
    assert sorted((uid, cfg.name) for uid, cfg in all_agents) == [
        ("u1", "a-agent"),
        ("u1", "b-agent"),
        ("u2", "c-agent"),
    ]


def test_user_isolation(store):
    store.create("shared-name", {"name": "shared-name", "description": "u1's"}, "s1", user_id="u1")
    # 不同用户下的同名是相异的智能体(没有冲突).
    store.create("shared-name", {"name": "shared-name", "description": "u2's"}, "s2", user_id="u2")

    assert store.get("shared-name", user_id="u1").description == "u1's"
    assert store.get("shared-name", user_id="u2").description == "u2's"
    with pytest.raises(FileNotFoundError):
        store.get("shared-name", user_id="u3")


def test_delete_reports_outcome(store):
    store.create("gone", {"name": "gone"}, "s", user_id="u1")
    assert store.delete("gone", user_id="u1") == "deleted"
    assert store.delete("gone", user_id="u1") == "missing"
    with pytest.raises(FileNotFoundError):
        store.get("gone", user_id="u1")


def test_signature_changes_on_mutation(store):
    empty = store.signature()
    store.create("x", {"name": "x"}, "s", user_id="u1")
    after_create = store.signature()
    assert after_create != empty

    # 不可读读不会改变符号。
    assert store.signature() == after_create

    store.update("x", {"name": "x", "description": "changed"}, None, user_id="u1")
    assert store.signature() != after_create


def test_signature_changes_when_update_reuses_timestamp(store, monkeypatch):
    store.create(
        "x",
        {"name": "x", "description": "before"},
        "s",
        user_id="u1",
    )
    after_create = store.signature()

    with store._Session() as session:
        frozen_timestamp = session.query(AgentRow).one().updated_at

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_timestamp

    monkeypatch.setattr(agent_model, "datetime", FrozenDateTime)

    store.update(
        "x",
        {"name": "x", "description": "changed"},
        None,
        user_id="u1",
    )

    assert store.get("x", user_id="u1").description == "changed"
    assert store.signature() != after_create


def test_sync_engine_mirrors_async_pragmas(tmp_path):
    # db后端同步引擎必须设置相同的每相接 SQLite PRAGMAs ASync引
    # 擎所完成(持久性/ engine.py ),不留同步= FULL 和pysqlite
    # 默认为5s busy_timeout. WAL 的相接状态在文件中是持续的。.
    # 同步 / busy_timeout 的每条连接，必须在此重新应用。
    from sqlalchemy import text

    from sinopharm.persistence.agents.sql import _get_sessionmaker

    url = f"sqlite:///{tmp_path}/pragma.db"
    Session = _get_sessionmaker(url)
    with Session() as session:
        busy_timeout = session.execute(text("PRAGMA busy_timeout")).scalar()
        synchronous = session.execute(text("PRAGMA synchronous")).scalar()
        journal_mode = session.execute(text("PRAGMA journal_mode")).scalar()

    assert busy_timeout == 30000
    assert synchronous == 1  # NORMAL
    assert str(journal_mode).lower() == "wal"


def test_engine_cache_is_reused_per_url(tmp_path):
    # 同为 URL 的两家商店共用一款缓存引擎(锁护
    # 双检查缓存),因此我们从未建造过重复的引擎/池。
    from sinopharm.persistence.agents.sql import _get_sessionmaker

    url = f"sqlite:///{tmp_path}/reuse.db"
    first = _get_sessionmaker(url)
    second = _get_sessionmaker(url)
    assert first.kw["bind"] is second.kw["bind"]


def test_delete_preserves_memory_only_dir_when_no_row(store, tmp_path, monkeypatch):
    # #4279 被带入db后端的不常数:有没有智能体
    # 行),光碟上目录只持有内存/事实数据(以db模式
    # 在行中配置活活口),所以删除必须保存并报告"非客
    # 户代理",而不是Rmtree-ing用户的记忆。
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    from sinopharm.config import paths as paths_module

    monkeypatch.setattr(paths_module, "_paths", None)

    from sinopharm.config.paths import get_paths

    facts_dir = get_paths().user_agent_dir("u1", "ghost") / "facts"
    facts_dir.mkdir(parents=True)
    fact = facts_dir / "fact_keep.md"
    fact.write_text("memory data", encoding="utf-8")

    assert store.delete("ghost", user_id="u1") == "not-custom-agent"
    assert fact.read_text(encoding="utf-8") == "memory data"


def test_delete_removes_memory_dir_when_row_exists(store, tmp_path, monkeypatch):
    # 补:当智能体行存在时，其同
    # 地盘上记忆与行一起被清理。
    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path))
    from sinopharm.config import paths as paths_module

    monkeypatch.setattr(paths_module, "_paths", None)

    from sinopharm.config.paths import get_paths

    store.create("real", {"name": "real"}, "s", user_id="u1")
    mem_dir = get_paths().user_agent_dir("u1", "real")
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "memory.json").write_text("{}", encoding="utf-8")

    assert store.delete("real", user_id="u1") == "deleted"
    assert not mem_dir.exists()


def test_knowledge_defaults_round_trip_and_stay_owner_scoped(store):
    from sinopharm.knowledge_scope import canonicalize_knowledge_scope

    scope = {"version": 1, "mode": "selected", "dataset_ids": ["policies"]}
    store.create("researcher", {"knowledge_scope": scope}, "Soul", user_id="u1")
    store.create("researcher", {"knowledge_scope": {"version": 1, "mode": "disabled"}}, "Soul", user_id="u2")
    assert canonicalize_knowledge_scope(store.get("researcher", user_id="u1").knowledge_scope) == scope
    assert store.get("researcher", user_id="u2").knowledge_scope.mode == "disabled"
