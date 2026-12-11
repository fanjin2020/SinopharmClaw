"""Unit tests for the inbound dedupe store (issue #4120).

Covers config resolution (memory / postgres / auto), the multi-worker
misconfiguration WARNING, and the Postgres store's atomic insert / fail-open
behavior with a mocked session factory.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.channels.dedupe_store import (
    MemoryInboundDedupeStore,
    PostgresInboundDedupeStore,
    make_inbound_dedupe_store,
)


@pytest.fixture(autouse=True)
def isolated_worker_env(monkeypatch):
    """Keep config-resolution tests independent of the invoking shell.

    ``WEB_CONCURRENCY`` is a common ambient convention on uvicorn/gunicorn/PaaS hosts,
    and it now decides whether a deployment counts as multi-worker here too. The tests
    that exercise that path set the spelling they mean to exercise.
    """
    monkeypatch.delenv("GATEWAY_WORKERS", raising=False)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("DEER_FLOW_MULTI_INSTANCE", raising=False)


class _FakeDedupe:
    def __init__(self, backend: str) -> None:
        self.backend = backend  # 平面字符串， 相模 DedupeStorageBackend. value


class _FakeDb:
    def __init__(self, backend: str) -> None:
        self.backend = backend


class _FakeApp:
    def __init__(self, dedupe: str, db: str) -> None:
        self.dedupe_storage = _FakeDedupe(dedupe)
        self.database = _FakeDb(db)


def test_factory_default_is_memory():
    assert isinstance(make_inbound_dedupe_store(None), MemoryInboundDedupeStore)


def test_factory_explicit_memory_is_memory():
    app = _FakeApp("memory", "sqlite")
    assert isinstance(make_inbound_dedupe_store(app), MemoryInboundDedupeStore)


def test_factory_auto_with_sqlite_resolves_memory():
    app = _FakeApp("auto", "sqlite")
    assert isinstance(make_inbound_dedupe_store(app), MemoryInboundDedupeStore)


def test_factory_auto_with_postgres_and_multi_worker_resolves_postgres_store(monkeypatch):
    # 'auto' 分享 Postgres 状态， 只要 DB 是 Postgres,
    # 即使只有一名工人: 一般的 K8s 案例是 N socks x 1
    # 工人共享 DB, 而粘贴在 pod 工人的计数上会静静地禁用交叉 pod
    # dedupe。 请参看 sible..._ 不论_ 工人的测试中记录的行为。
    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    app = _FakeApp("auto", "postgres")
    assert isinstance(make_inbound_dedupe_store(app), PostgresInboundDedupeStore)


def test_factory_auto_with_postgres_resolves_postgres_store_regardless_of_workers():
    # 数据库为 PostgreSQL 时，auto 模式共享去
    # 重状态。多个 Kubernetes Pod 即使分别只运
    # 行一个 worker（GATEWAY_WORKERS=1）
    # ，也能使用同一数据库做跨 Pod 去重（#4120）。
    app = _FakeApp("auto", "postgres")
    assert isinstance(make_inbound_dedupe_store(app), PostgresInboundDedupeStore)


def test_factory_explicit_postgres_resolves_postgres_store():
    app = _FakeApp("postgres", "postgres")
    assert isinstance(make_inbound_dedupe_store(app), PostgresInboundDedupeStore)


def test_factory_explicit_postgres_without_postgres_db_falls_back_to_memory_and_warns(monkeypatch, caplog):
    import logging

    # 明确"postgres",但应用程序 DB 不是postgres:
    # 必须警告并倒回在程序商店，而不是默默地去除dupe.
    app = _FakeApp("postgres", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("dedupe_storage=postgres requires database.backend='postgres'" in r.message for r in caplog.records)


def test_factory_warns_when_memory_explicit_under_multi_worker(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    app = _FakeApp("memory", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("dedupe_storage=memory with GATEWAY_WORKERS>1" in r.message for r in caplog.records)


def test_factory_warns_when_memory_explicit_under_a_declared_multi_instance_deployment(monkeypatch, caplog):
    """Kubernetes replicas run one worker each and declare their peers instead of a worker count."""
    import logging

    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "1")
    app = _FakeApp("memory", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("dedupe_storage=memory with DEER_FLOW_MULTI_INSTANCE=1" in r.message for r in caplog.records)


def test_factory_warns_when_auto_resolves_memory_under_a_declared_multi_instance_deployment(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "true")
    app = _FakeApp("auto", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("Multi-worker deployment detected but dedupe_storage=auto" in r.message for r in caplog.records)


def test_factory_warns_when_auto_resolves_memory_under_multi_worker(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    app = _FakeApp("auto", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("Multi-worker deployment detected but dedupe_storage=auto" in r.message for r in caplog.records)


def test_factory_warns_under_the_uvicorn_worker_fallback(monkeypatch, caplog):
    import logging

    # 后端/ Dockerfile和脚本/ serve.sh 以没有 -- -- 工人开始乌
    # 维克纳，所以 WEB_CONCURRENCY 是决定有多少进程共享没有去dupe状态的。
    monkeypatch.delenv("GATEWAY_WORKERS", raising=False)
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    app = _FakeApp("memory", "sqlite")
    with caplog.at_level(logging.WARNING):
        store = make_inbound_dedupe_store(app)
    assert isinstance(store, MemoryInboundDedupeStore)
    assert any("dedupe_storage=memory with WEB_CONCURRENCY>1" in r.message for r in caplog.records)


def test_factory_warns_when_an_unparsable_knob_hides_the_fallback_count(monkeypatch, caplog):
    import logging

    # GATEWAY_WORKERS 发射装置上通过 " 不 " --
    # -- 工人 " 的装置上从未达到乌维克纳，因此，在
    # WEB_CONCURRENCY 仍然开始进程的同时，不能以单工身份报告部署情况。
    monkeypatch.setenv("GATEWAY_WORKERS", "abc")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    app = _FakeApp("memory", "sqlite")
    with caplog.at_level(logging.WARNING):
        make_inbound_dedupe_store(app)
    assert any("dedupe_storage=memory with WEB_CONCURRENCY>1" in r.message for r in caplog.records)


def test_factory_prefers_the_documented_knob_when_both_are_set(monkeypatch, caplog):
    import logging

    # docker-compose forwards GATEWAY_WORKERS as --workers, which outranks the
    # WEB_CONCURRENCY 乌维克涅尔本会读出。
    monkeypatch.setenv("GATEWAY_WORKERS", "1")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    app = _FakeApp("memory", "sqlite")
    with caplog.at_level(logging.WARNING):
        make_inbound_dedupe_store(app)
    assert not any("dedupe_storage=memory with" in r.message for r in caplog.records)


def test_factory_treats_a_blank_gateway_workers_as_unset(monkeypatch, caplog):
    import logging

    # 命令 Compose 拼写为回退 ${GATEWAY_WORKERS:-1}
    # ,所以输出出的一个空值表示"被打倒",而不是"没有工人".
    monkeypatch.setenv("GATEWAY_WORKERS", "   ")
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    app = _FakeApp("auto", "sqlite")
    with caplog.at_level(logging.WARNING):
        make_inbound_dedupe_store(app)
    assert any("Multi-worker deployment detected" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# PostgresInboundDedupeStore (单位，模拟的会场工厂)
# ---------------------------------------------------------------------------


def _fake_session_factory(*, insert_rowcount: int = 1, execute_raises: BaseException | None = None):
    """Build a fake async session factory whose single session returns the
    given upsert result (fetchone -> a row when admitted, None on live conflict)
    or raises for ``execute``.

    ``try_record`` issues up to two executes: (0) the conditional upsert
    ``INSERT ... ON CONFLICT DO UPDATE ... RETURNING`` (admitted -> row returned)
    and, only when admitted, (1) the cross-table lazy cleanup ``DELETE``. On a
    live conflict only the upsert runs (no row returned -> no cleanup).
    """
    insert_result = MagicMock()
    insert_result.rowcount = insert_rowcount
    # 真相取出(feelingone)是指键被接纳(新
    # 交付或过期行被重新接纳); None 是指活相冲突
    # (重复). 镜像 RETURNING 频道合同。
    insert_result.fetchone.return_value = ("c",)
    session = AsyncMock()
    if execute_raises is not None:
        session.execute = AsyncMock(side_effect=execute_raises)
    else:
        session.execute = AsyncMock(
            side_effect=[
                insert_result,  # 有条件的升起结果( 切通 - > 输入时的行)
                MagicMock(),  # 懒散清理 DELETE 结果(仅在被录取时)
            ]
        )
    begin_cm = AsyncMock()
    begin_cm.__aenter__ = AsyncMock(return_value=None)
    begin_cm.__aexit__ = AsyncMock(return_value=False)
    session.begin = MagicMock(return_value=begin_cm)

    factory_cm = AsyncMock()
    factory_cm.__aenter__ = AsyncMock(return_value=session)
    factory_cm.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock()
    factory.return_value = factory_cm
    return factory, session


@pytest.mark.asyncio
async def test_postgres_try_record_new_then_conflict():
    factory, session = _fake_session_factory(insert_rowcount=1)
    store = PostgresInboundDedupeStore(session_factory=factory)
    key = ("github", "repo", "repo", "d1:uA:agentX")
    # 第一次交付插入 - > 继续(不是重复)。
    assert await store.try_record(key) is False
    # 静态行重放(同键): ON CONFLICT - > DO UPDATE
    # WHERE 失败 - > 无行返回 - > 重复 - > 下降。只有上升运行。
    session.execute.side_effect = [MagicMock(fetchone=MagicMock(return_value=None))]
    assert await store.try_record(key) is True


@pytest.mark.asyncio
async def test_postgres_try_record_uses_atomic_on_conflict_and_lazy_cleanup():
    factory, session = _fake_session_factory()
    store = PostgresInboundDedupeStore(session_factory=factory)
    await store.try_record(("slack", "T1", "C1", "123.456"))
    # 调用 0: 有条件的升降( N)INSERT ... ON CONFLICT DO UPDATE ... WHERE TTL);
    # 拨打1:懒惰的交叉表清理(只在录取时).
    upsert_sql = session.execute.call_args_list[0].args[0].text
    cleanup_sql = session.execute.call_args_list[1].args[0].text
    assert "ON CONFLICT" in upsert_sql
    assert "DO UPDATE SET first_seen = now()" in upsert_sql
    assert "first_seen < now()" in upsert_sql  # TTL 开垦条件
    assert "RETURNING" in upsert_sql
    assert "make_interval" in cleanup_sql


@pytest.mark.asyncio
async def test_postgres_try_record_reclaims_expired_unreleased_row():
    # 转载 P1 缺陷: 键行已经通过。 TTL 但从未获释(第3条)e.g。随
    # 着有条件的上升，冲突起火 DO UPDATE (WHERE first_seen
    # < TTL 实值 true),刷新点 first_seen 财务报告
    # 和已审计财务报表 RETURNS,所以重送的被重新接收(已收到，没有丢弃).
    factory, session = _fake_session_factory()
    store = PostgresInboundDedupeStore(session_factory=factory)
    key = ("slack", "T1", "C1", "123.456")
    # 上行结果返回， 表示已过期行被重
    # 新接收( 已复制， 而非重复)。
    assert await store.try_record(key) is False

    upsert_sql = session.execute.call_args_list[0].args[0].text
    # 开垦是原子上升的一部分:一个被门口位于 TTL 上的条件 DO
    # UPDATE,而不是一个单独的 PK -被扫描 DELETE.
    assert "ON CONFLICT" in upsert_sql
    assert "DO UPDATE SET first_seen = now()" in upsert_sql
    assert "first_seen < now() - make_interval" in upsert_sql
    # 完全执行两个:上行(被接受/再活= True )+懒散清理。
    assert len(session.execute.call_args_list) == 2


@pytest.mark.asyncio
async def test_postgres_try_record_alive_row_still_deduped_without_cleanup():
    # 此密钥的静态行( 未过期) 必须保持重复， 因为没
    # 有返回行， 懒惰的清理被跳过( 只有 1 执行)。
    factory, session = _fake_session_factory()
    store = PostgresInboundDedupeStore(session_factory=factory)
    key = ("slack", "T1", "C1", "123.456")
    session.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=None)),  # 升: 冲突现场， 无行
    ]
    assert await store.try_record(key) is True
    assert len(session.execute.call_args_list) == 1


@pytest.mark.asyncio
async def test_postgres_try_record_fail_open_on_exception():
    factory, _ = _fake_session_factory(execute_raises=RuntimeError("db down"))
    store = PostgresInboundDedupeStore(session_factory=factory)
    # 存储出错必须 NOT 将 Webhook: 失败时允许访问 = 进行(返回 False ).
    assert await store.try_record(("discord", "G1", "C1", "111")) is False


@pytest.mark.asyncio
async def test_postgres_release_deletes_key():
    factory, session = _fake_session_factory()
    store = PostgresInboundDedupeStore(session_factory=factory)
    await store.release(("telegram", "chat1", "chat1", "55"))
    sql = session.execute.call_args_list[0].args[0].text
    assert "DELETE FROM webhook_deliveries WHERE channel = " in sql
    assert "AND message_id = " in sql


@pytest.mark.asyncio
async def test_postgres_try_record_fail_open_when_no_session_factory(monkeypatch):
    # 当Postgres被选中但没有会话工厂可用时，商店必
    # 须失败时允许访问 (允许消息) 而不是崩溃启动/处理。
    import deerflow.persistence.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session_factory", lambda: None)
    store = PostgresInboundDedupeStore()  # 任何注入工厂 - > 溶解的懒惰状态，第 DB 号可用 NOT
    # 必须放弃信息:失败时允许访问=继续(返回 False )。
    assert await store.try_record(("discord", "G1", "C1", "111")) is False


def test_factory_resolves_postgres_store_when_db_is_postgres():
    app = _FakeApp("postgres", "postgres")
    store = make_inbound_dedupe_store(app)
    assert isinstance(store, PostgresInboundDedupeStore)
