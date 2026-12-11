"""Tests for ``deerflow.persistence.bootstrap.bootstrap_schema``.

Covers the three-branch decision table:

| DB state                              | Action                                  |
|---------------------------------------|-----------------------------------------|
| empty                                 | create_all + stamp head                 |
| legacy (DeerFlow tables, no alembic_version) | create_all (baseline tables only, backfill) + stamp baseline + upgrade head |
| versioned                             | upgrade head                            |

Each test seeds a temp SQLite to the relevant pre-state, runs
``bootstrap_schema``, and asserts both the resulting schema and the
``alembic_version`` row.

The legacy branch is exercised across three scenarios: token-usage column
missing, token-usage column already present, and a baseline-era table
missing entirely (the ``channel_*`` backfill case). The first two prove the
column-level idempotent helpers handle both sub-cases; the third proves the
table-level backfill works.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from support.postgres import asyncpg_test_url

# 进口前的模型在靴子之前就已经有人居住了 Base.metadata。
import deerflow.persistence.models  # noqa: F401
from deerflow.persistence.base import Base
from deerflow.persistence.bootstrap import (
    _BASELINE_INDEX_NAMES,
    _BASELINE_TABLE_NAMES,
    _decide_state,
    _get_alembic_config,
    _get_head_revision,
    _run_baseline_create_all_sync,
    _upgrade,
    bootstrap_schema,
)
from deerflow.persistence.migrations._helpers import _normalize_default
from deerflow.persistence.postgres_schema import build_asyncpg_connect_args

# 仅通过下面的装饰器标记自动同步测试。模块级的pytestmark
# 会假意地警告同步 ``TestDecideState`` 案例。
asyncio_test = pytest.mark.asyncio


HEAD = _get_head_revision()
BASELINE = "0001_baseline"


def _url(tmp_path: Path, name: str = "test.db") -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"


async def _table_names(engine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: set(sa.inspect(c).get_table_names()))


async def _table_columns(engine, table_name: str) -> dict[str, dict]:
    async with engine.connect() as conn:
        columns = await conn.run_sync(lambda c: sa.inspect(c).get_columns(table_name))
    return {column["name"]: column for column in columns}


async def _runs_columns(engine) -> set[str]:
    return set(await _table_columns(engine, "runs"))


async def _runs_column_meta(engine, column_name: str) -> dict:
    async with engine.connect() as conn:
        cols = await conn.run_sync(lambda c: sa.inspect(c).get_columns("runs"))
    for c in cols:
        if c["name"] == column_name:
            return c
    raise AssertionError(f"column {column_name!r} not found in runs")


async def _runs_index_names(engine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: {ix["name"] for ix in sa.inspect(c).get_indexes("runs")})


async def _alembic_version(engine) -> str | None:
    async with engine.connect() as conn:
        row = await conn.execute(sa.text("SELECT version_num FROM alembic_version"))
        return row.scalar()


async def _seed_legacy_without_column(engine) -> None:
    """Build the pre-#3658 schema: create_all, then drop the new column."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with engine.begin() as conn:
        # SQLite 支持从3.35.0起 DROP COLUMN;试跑杆的
        # 接发针最近 Python 将一个3.40+平板接发，所以这个是安全的。
        await conn.execute(sa.text("ALTER TABLE runs DROP COLUMN token_usage_by_model"))


async def _seed_legacy_with_column(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def _seed_legacy_missing_channel_tables(engine) -> None:
    """Build a pre-#1930 schema: baseline tables exist but ``channel_*`` do not.

    Models the worst-case legacy DB the bootstrap layer has to repair -- a
    user who upgraded across multiple releases and never had the channel_*
    tables provisioned in the first place. We achieve it by running the full
    ``create_all`` and then dropping the channel_* tables in FK-dependency
    order (credentials/conversations reference channel_connections).
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with engine.begin() as conn:
        for table in (
            "channel_credentials",
            "channel_conversations",
            "channel_oauth_states",
            "channel_connections",
        ):
            await conn.execute(sa.text(f"DROP TABLE IF EXISTS {table}"))


# ---------------------------------------------------------------------------
# 第1分会:空 DB
# ---------------------------------------------------------------------------


@asyncio_test
async def test_empty_branch_creates_all_and_stamps_head(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        await bootstrap_schema(engine, backend="sqlite")
        tables = await _table_names(engine)
        for required in {
            "runs",
            "threads_meta",
            "feedback",
            "users",
            "run_events",
            "channel_connections",
            "channel_credentials",
            "channel_conversations",
            "channel_oauth_states",
            "alembic_version",
        }:
            assert required in tables, f"missing table: {required}"
        assert "token_usage_by_model" in await _runs_columns(engine)
        assert "cancel_action" in await _runs_columns(engine)
        assert "cancel_requested_at" in await _runs_columns(engine)
        thread_columns = await _table_columns(engine, "threads_meta")
        task_columns = await _table_columns(engine, "mcp_tasks")
        assert thread_columns["incarnation"]["nullable"] is True
        assert task_columns["thread_incarnation"]["nullable"] is True
        operation_kind = await _runs_column_meta(engine, "operation_kind")
        assert operation_kind["nullable"] is False
        assert await _alembic_version(engine) == HEAD
        # 部分独有的 thread_id WHERE 地位 IN 待发/
        # 运行的指数必须存在于新鲜 DB 上，因为空分行邮票头没有运行
        # 迁移，所以该指数必须来自 ``Base.metadata``.
        indexes = await _runs_index_names(engine)
        assert "uq_runs_thread_active" in indexes, indexes
        assert "ix_runs_lease" in indexes, indexes
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 第2分会:遗产 DB,不 token_usage_by_model
# ---------------------------------------------------------------------------


@asyncio_test
async def test_legacy_without_column_branch_upgrades(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        await _seed_legacy_without_column(engine)
        assert "token_usage_by_model" not in await _runs_columns(engine)
        assert "alembic_version" not in await _table_names(engine)

        await bootstrap_schema(engine, backend="sqlite")

        assert "token_usage_by_model" in await _runs_columns(engine)
        assert await _alembic_version(engine) == HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 遗留回填: a DB,在日期之前为后加的基线表 e.g. 来自 PR #
# 1930的 ``channel_*`` 表，最后必须用所有基准表来取出后拖
# 带，否则通道 API )500s与 ``no such table``.
# 固定运行 ``create_all`` 幂等在 ``stamp 0001_baseline``
# 之前，所以缺失的基准表会用其当前 ORM 的 schema回填。
# ---------------------------------------------------------------------------


@asyncio_test
async def test_legacy_missing_channel_tables_get_backfilled(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        await _seed_legacy_missing_channel_tables(engine)
        tables = await _table_names(engine)
        # Sanity检查种子前状态: ``runs`` 触发了遗产
        # 分支 has_deerflow_tables = True,
        # 没有 alembic_version,而频道QQ表则缺席。
        assert "runs" in tables
        assert "alembic_version" not in tables
        for missing in {
            "channel_connections",
            "channel_credentials",
            "channel_conversations",
            "channel_oauth_states",
        }:
            assert missing not in tables, f"seed should not have {missing}"

        await bootstrap_schema(engine, backend="sqlite")

        tables = await _table_names(engine)
        for required in {
            "channel_connections",
            "channel_credentials",
            "channel_conversations",
            "channel_oauth_states",
        }:
            assert required in tables, f"legacy backfill missed: {required}"
        assert await _alembic_version(engine) == HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 第3分会:遗产 DB 说 ALREADY 有一栏( 后
# #3658 create_all,或用户应用手册
# ALTER)分支与遗产-无柱子案例-靴子套章基线相同，并试
# 图升级。 幂等修订帮助( E)``safe_add_column``)
# 在列出现时默而跳出，因此"计划"不变。
# ---------------------------------------------------------------------------


@asyncio_test
async def test_legacy_with_column_branch_upgrade_is_idempotent(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        await _seed_legacy_with_column(engine)
        assert "token_usage_by_model" in await _runs_columns(engine)
        assert "alembic_version" not in await _table_names(engine)
        cols_before = await _runs_columns(engine)

        await bootstrap_schema(engine, backend="sqlite")

        cols_after = await _runs_columns(engine)
        assert cols_after == cols_before, "idempotent upgrade should not alter schema"
        assert await _alembic_version(engine) == HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 漂流警告后卫:由手册重新添加一列 ALTER (e.g。该数字 #3682
# 工作)在遗产分支生存下来，因为 ``safe_add_column``
# 名键，但帮助者必须 ``logger.warning`` 因此操作员会
# 注意到剩余无效性 / server_default / 类型从模型漂移。
# 两种情况被固定:(1) 无效 JSON 工作绕行 -- -- 无效+
# server_default 漂流火，类型火柴;(2) ``TEXT NOT NULL DEFAULT '{}'``
# 工作绕行 -- -- 仅可进行漂流，必须 STILL 火力，
# 因为 JSON / TEXT 家庭检查 ``_type_equivalent``。
# ---------------------------------------------------------------------------


@asyncio_test
async def test_legacy_with_manual_workaround_column_warns_on_drift(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        # 预#3658 带有工作轮式再添加的图案: 无效 JSON,没有服务器默
        # 认值 -- 与模型的区别 NOT NULL DEFAULT '{}'.
        # 类型相配 JSON vs JSON ),所以类型等同性检查保持
        # 安静，警告火完全在可失效性上+ server_default.
        await _seed_legacy_without_column(engine)
        async with engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE runs ADD COLUMN token_usage_by_model JSON"))

        with caplog.at_level("WARNING", logger="deerflow.persistence.migrations._helpers"):
            await bootstrap_schema(engine, backend="sqlite")

        # 靴子仍然完成——帮助者不会阻挡漂移。
        assert await _alembic_version(engine) == HEAD
        # 而手动加载的柱子则活了下来(没有自动修复).
        col = await _runs_column_meta(engine, "token_usage_by_model")
        assert col["nullable"] is True

        drift_warnings = [r for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers" and "safe_add_column" in r.getMessage() and "token_usage_by_model" in r.getMessage()]
        assert drift_warnings, "expected safe_add_column to warn about the drifted column"
        msg = drift_warnings[0].getMessage()
        assert "nullable" in msg
        assert "server_default" in msg
        # 类型信息总是在请求数据分解上下文中相呼应。
        assert "actual_type=" in msg and "desired_type=" in msg, f"warning missing type info: {msg!r}"
        # JSON ≈ JSON,所以等同性检查必须 NOT 在此生成一个“ 类型”
        # diff 条目—— 这将是一个 false 正在对齐类型大小写进行正切。
        assert "type actual=" not in msg, f"unexpected type drift on matching JSON column: {msg!r}"
        helper_warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers"]
        assert helper_warnings == [msg], f"expected only the token_usage_by_model drift, got: {helper_warnings!r}"
    finally:
        await engine.dispose()


@asyncio_test
async def test_legacy_with_wrong_type_workaround_warns_on_type_drift(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The precise reviewer scenario: nullability + server_default match the
    model, only the type is wrong. Pre-family-check, this returned zero
    warning (silent JSON-vs-TEXT drift). The family check in
    ``_type_equivalent`` must catch this while leaving JSON/JSONB pairs
    equivalent so Postgres dialect synonyms don't false-positive."""
    engine = create_async_engine(_url(tmp_path))
    try:
        # 审校的精确工作: 右出错/ 默认， 错误类型。
        await _seed_legacy_without_column(engine)
        async with engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE runs ADD COLUMN token_usage_by_model TEXT NOT NULL DEFAULT '{}'"))

        with caplog.at_level("WARNING", logger="deerflow.persistence.migrations._helpers"):
            await bootstrap_schema(engine, backend="sqlite")

        assert await _alembic_version(engine) == HEAD
        # 无自动修补: TEXT 一栏活下来，这
        # 样操作员就可以自己决定是否 ALTER.
        col = await _runs_column_meta(engine, "token_usage_by_model")
        assert col["nullable"] is False

        drift_warnings = [r for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers" and "safe_add_column" in r.getMessage() and "token_usage_by_model" in r.getMessage()]
        assert drift_warnings, "expected safe_add_column to warn about pure type drift (was silent before the family check)"
        msg = drift_warnings[0].getMessage()
        # 漂移条目必须明确列出类型不匹配的词
        # ——这是在家庭检查存在之前缺失的。
        assert "type actual=" in msg and "desired=" in msg, f"warning missing type drift entry: {msg!r}"
        assert "TEXT" in msg and "JSON" in msg, f"warning missing TEXT/JSON in payload: {msg!r}"
        # 可忽略性+ server_default 与模型相匹配——没有其他diff.
        assert "nullable" not in msg, f"unexpected nullability drift on matching column: {msg!r}"
        assert "server_default" not in msg, f"unexpected server_default drift on matching column: {msg!r}"
        # 种子是完整的模型图图减去这个一列，所以其
        # 他一列修正发现已经与模型相匹配，而真实
        # 漂移决不能被埋入 false 个正数).
        helper_warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers"]
        assert helper_warnings == [msg], f"expected only the token_usage_by_model drift, got: {helper_warnings!r}"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 迁移检查应容许两种数据库报告不同的类型拼写。模型使用
# sa.String、sa.BigInteger、sa.DateTime、
# server_default 和 sa.false
# () 等通用写法，反射可返回 VARCHAR、BIGINT
# 或 PostgreSQL TIMESTAMP 等拼写。
# 所以比较者必须先通过方言使模型侧出。
# ---------------------------------------------------------------------------


async def _drift_engine(tmp_path: Path, backend: str):
    if backend == "sqlite":
        return create_async_engine(_url(tmp_path)), ""
    uri = os.environ.get("TEST_POSTGRES_URI")
    if not uri:
        pytest.skip("requires TEST_POSTGRES_URI (real Postgres drift reflection)")
    schema = f"drift_{uuid.uuid4().hex}"
    engine = create_async_engine(asyncpg_test_url(uri), connect_args=build_asyncpg_connect_args(schema))
    async with engine.begin() as conn:
        await conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    return engine, schema


def _seed_at_revision(revision: str, *, drop_version_row: bool):
    async def seed(engine, schema: str) -> None:
        await asyncio.to_thread(_upgrade, _get_alembic_config(engine, postgres_schema=schema), revision)
        if drop_version_row:
            async with engine.begin() as conn:
                await conn.execute(sa.text("DROP TABLE alembic_version"))

    return seed


async def _seed_model_schema_without_version_row(engine, schema: str) -> None:
    # 空分行在它印出头前 ``create_all``
    # 承诺。一个在叶子之间完全死亡的过程，下一个开
    # 始将遗留分行取出每个已存在的修订结果的柱子上。
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def _seed_model_schema_with_text_token_usage(engine, schema: str) -> None:
    await _seed_model_schema_without_version_row(engine, schema)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE runs DROP COLUMN token_usage_by_model"))
        await conn.execute(sa.text("ALTER TABLE runs ADD COLUMN token_usage_by_model TEXT NOT NULL DEFAULT '{}'"))


@asyncio_test
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize(
    ("seed", "expected_drift"),
    [
        pytest.param(_seed_at_revision(BASELINE, drop_version_row=True), [], id="pre_alembic_baseline"),
        # 0025重跑0023's ``safe_add_column`` 为 ``runs.change_seq``.
        pytest.param(_seed_at_revision("0022_scheduled_occurrence_seq", drop_version_row=False), [], id="upgrade_across_change_seq_repair"),
        pytest.param(_seed_model_schema_without_version_row, [], id="model_schema_without_version_row"),
        pytest.param(_seed_model_schema_with_text_token_usage, ["runs.token_usage_by_model"], id="real_drift_only"),
    ],
)
async def test_bootstrap_warns_only_on_columns_that_really_drift(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    backend: str,
    seed,
    expected_drift: list[str],
) -> None:
    engine, schema = await _drift_engine(tmp_path, backend)
    try:
        await seed(engine, schema)

        with caplog.at_level("WARNING", logger="deerflow.persistence.migrations._helpers"):
            await bootstrap_schema(engine, backend=backend, postgres_schema=schema)

        assert await _alembic_version(engine) == HEAD
        warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers"]
        assert [m.removeprefix("safe_add_column: ").split(" ", 1)[0] for m in warned] == expected_drift, f"unexpected drift warnings: {warned!r}"
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


# ---------------------------------------------------------------------------
# _type_equivalent 单位测试: 标出 JSON/JSONB
# 等同性所以 Postgres 方言同义词保持安静，并固
# 定 TEXT/JSON 差异，所以审查员的错误类型情景继续开火。
# ---------------------------------------------------------------------------


def test_type_equivalent_matches_known_dialect_synonyms() -> None:
    from deerflow.persistence.migrations._helpers import _type_equivalent

    # JSON QQ JSONB (后方言差异， 业
    # 务上可以交换我们的方案)。 双向， 并通过生弦。
    assert _type_equivalent(sa.JSON(), "JSONB()") is True
    assert _type_equivalent("JSON", "JSONB") is True
    assert _type_equivalent("JSONB", "JSON") is True


def test_type_equivalent_catches_wholesale_type_mismatch() -> None:
    from deerflow.persistence.migrations._helpers import _type_equivalent

    # 评审员设想: TEXT NOT NULL DEFAULT 工作在周围。
    assert _type_equivalent("TEXT", "JSON") is False
    assert _type_equivalent("TEXT", "JSONB") is False
    # 无关家庭也不会意外地对接。
    assert _type_equivalent("INTEGER", "JSON") is False


def test_type_equivalent_ignores_type_parameters() -> None:
    """Length / precision differences are out of scope for this helper --
    the goal is wholesale-type drift, not dialect-rendered size defaults."""
    from deerflow.persistence.migrations._helpers import _type_equivalent

    assert _type_equivalent("VARCHAR(255)", "VARCHAR(500)") is True
    assert _type_equivalent("NUMERIC(10,2)", "NUMERIC(20,4)") is True


def test_type_equivalent_returns_true_on_missing_info() -> None:
    """Missing reflected info must not false-positive into a noisy warning."""
    from deerflow.persistence.migrations._helpers import _type_equivalent

    assert _type_equivalent(None, sa.JSON()) is True
    assert _type_equivalent(sa.JSON(), None) is True
    assert _type_equivalent("", "JSON") is True


def test_type_equivalent_renders_model_types_through_the_dialect() -> None:
    """The model's generic types meet reflection's dialect types on equal terms."""
    from sqlalchemy.dialects import postgresql, sqlite

    from deerflow.persistence.migrations._helpers import _type_equivalent

    sqlite_dialect = sqlite.dialect()
    postgres_dialect = postgresql.dialect()
    # 左侧反射出(实际),右侧为模型(所希望).
    assert _type_equivalent(sa.VARCHAR(length=128), sa.String(length=128), sqlite_dialect) is True
    assert _type_equivalent(sa.BIGINT(), sa.BigInteger(), sqlite_dialect) is True
    assert _type_equivalent(sqlite.DATETIME(), sa.DateTime(timezone=True), sqlite_dialect) is True
    assert _type_equivalent(sa.VARCHAR(length=64), sa.String(length=64), postgres_dialect) is True
    assert _type_equivalent(sa.BIGINT(), sa.BigInteger(), postgres_dialect) is True
    assert _type_equivalent(postgresql.TIMESTAMP(timezone=True), sa.DateTime(timezone=True), postgres_dialect) is True
    assert _type_equivalent(postgresql.JSONB(), sa.JSON(), postgres_dialect) is True
    # 精度是像长度一样的参数。时区后缀不是。
    assert _type_equivalent(postgresql.TIMESTAMP(timezone=True, precision=3), sa.DateTime(timezone=True), postgres_dialect) is True
    assert _type_equivalent(postgresql.TIMESTAMP(timezone=False, precision=3), sa.DateTime(timezone=True), postgres_dialect) is False
    # 双方的相互影响绝不能掩盖真正的不匹配。
    assert _type_equivalent(sa.TEXT(), sa.JSON(), sqlite_dialect) is False
    assert _type_equivalent(sa.TEXT(), sa.JSON(), postgres_dialect) is False
    assert _type_equivalent(postgresql.TIMESTAMP(timezone=False), sa.DateTime(timezone=True), postgres_dialect) is False
    assert _type_equivalent(sa.INTEGER(), sa.BigInteger(), postgres_dialect) is False
    # SQLite 反映了一种未被确认的被宣布为 NullType
    # 的类型，没有方言可以渲染出:缺少信息，不是漂移。
    assert _type_equivalent(sa.types.NullType(), sa.String(length=64), sqlite_dialect) is True


def test_normalize_default_renders_model_defaults_like_reflection() -> None:
    """``server_default="0"`` / ``sa.false()`` compare equal to how each dialect reflects them."""
    from sqlalchemy.dialects import postgresql, sqlite

    sqlite_dialect = sqlite.dialect()
    postgres_dialect = postgresql.dialect()
    string_zero = sa.Column("c", sa.Integer(), server_default="0").server_default
    false_default = sa.Column("c", sa.Boolean(), server_default=sa.false()).server_default

    # SQLite 反映所引用的 ``DEFAULT '0'``;Postgres
    # 在整数列上和 ``'0'::bigint`` 重分列上都显示其裸露。
    assert _normalize_default(string_zero, sqlite_dialect) == _normalize_default("'0'", sqlite_dialect) == "0"
    assert _normalize_default(string_zero, postgres_dialect) == _normalize_default("0", postgres_dialect) == "0"
    assert _normalize_default("'0'::bigint", postgres_dialect) == "0"
    assert _normalize_default(false_default, sqlite_dialect) == _normalize_default("0", sqlite_dialect)
    assert _normalize_default(false_default, postgres_dialect) == _normalize_default("false", postgres_dialect)
    assert _normalize_default(sa.text("'{}'")) == _normalize_default("'{}'::jsonb") == "{}"
    # 不同的默认值仍然不同。
    assert _normalize_default(string_zero, sqlite_dialect) != _normalize_default("'1'", sqlite_dialect)
    assert _normalize_default(false_default, postgres_dialect) != _normalize_default("true", postgres_dialect)

    # 明确的空弦默认是默认，而不是缺一。
    empty_string = sa.Column("c", sa.Text(), server_default="").server_default
    assert _normalize_default(empty_string, sqlite_dialect) == _normalize_default("''", sqlite_dialect) == ""
    assert _normalize_default("''::text", postgres_dialect) == ""
    assert _normalize_default(None) is None


@asyncio_test
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_empty_string_default_stays_distinct_from_no_default(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    backend: str,
) -> None:
    """``DEFAULT ''`` and no default drift from each other, through real reflection."""
    from deerflow.persistence.migrations._helpers import _check_column_drift

    engine, schema = await _drift_engine(tmp_path, backend)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE drift_defaults (empty_default TEXT DEFAULT '', no_default TEXT)"))

        def check(sync_conn) -> None:
            inspector = sa.inspect(sync_conn)
            columns = {column["name"]: column for column in inspector.get_columns("drift_defaults")}
            _check_column_drift("drift_defaults", sa.Column("no_default", sa.Text(), server_default=""), columns["no_default"], inspector.dialect)
            _check_column_drift("drift_defaults", sa.Column("empty_default", sa.Text()), columns["empty_default"], inspector.dialect)
            # 匹配空字符串默认值时保持安静。
            _check_column_drift("drift_defaults", sa.Column("empty_default", sa.Text(), server_default=""), columns["empty_default"], inspector.dialect)

        with caplog.at_level("WARNING", logger="deerflow.persistence.migrations._helpers"):
            async with engine.connect() as conn:
                await conn.run_sync(check)

        warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and r.name == "deerflow.persistence.migrations._helpers"]
        assert len(warned) == 2, f"expected exactly the two mismatched defaults, got: {warned!r}"
        assert "drift_defaults.no_default" in warned[0] and "server_default actual=None desired=''" in warned[0], warned[0]
        assert "drift_defaults.empty_default" in warned[1] and "server_default actual='' desired=None" in warned[1], warned[1]
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


# ---------------------------------------------------------------------------
# 第4分会:已版本 DB
# ---------------------------------------------------------------------------


@asyncio_test
async def test_versioned_branch_is_noop_at_head(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        # 第一次拖带我们穿过了空的树枝
        await bootstrap_schema(engine, backend="sqlite")
        cols_before = await _runs_columns(engine)
        # 第二通呼叫打入了版本分行。
        await bootstrap_schema(engine, backend="sqlite")
        cols_after = await _runs_columns(engine)
        assert cols_after == cols_before
        assert await _alembic_version(engine) == HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 斯克马-帕里特卫: 被提升的遗产 DB 在迁移所触及的柱子上必
# 须最终结构上与新鲜 DB 完全相同。 这是捕获到
# ``Base.metadata`` 和 ``0002`` 之间漂移的财产
# DDL ——完全就是原始#3682虫的故障模式，只是处于不同的层。
# ---------------------------------------------------------------------------


@asyncio_test
async def test_token_usage_column_parity_between_fresh_and_upgraded(tmp_path: Path) -> None:
    fresh = create_async_engine(_url(tmp_path, "fresh.db"))
    upgraded = create_async_engine(_url(tmp_path, "upgraded.db"))
    try:
        # 新鲜 DB ->空分枝-> create_all
        await bootstrap_schema(fresh, backend="sqlite")
        fresh_col = await _runs_column_meta(fresh, "token_usage_by_model")

        # 遗留 DB - > 邮票基线+0002升级
        await _seed_legacy_without_column(upgraded)
        await bootstrap_schema(upgraded, backend="sqlite")
        upgraded_col = await _runs_column_meta(upgraded, "token_usage_by_model")

        # 固定合同:柱子必须具有相同的无效性 AND server_default,在两
        # 个靴子路径之后。如果0002从模型的
        # ``Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'"))``
        # i.e 中漂出的话
        # ``nullable=False`` 加上 ``'{}'`` DB -侧默认),这种火灾。
        assert fresh_col["nullable"] == upgraded_col["nullable"], f"nullability drift: fresh={fresh_col['nullable']} upgraded={upgraded_col['nullable']}"
        # 该模型宣布Mapped[dit](非可选)-> NOT NULL。
        assert fresh_col["nullable"] is False
        assert upgraded_col["nullable"] is False
        # 通过同样的帮助器使漂移警告正常化，这样方言的夸克(outer
        # parens, ``::cast`` )不会引起 false 负数。
        assert _normalize_default(fresh_col.get("default")) == _normalize_default(upgraded_col.get("default")), f"server_default drift: fresh={fresh_col.get('default')!r} upgraded={upgraded_col.get('default')!r}"
    finally:
        await fresh.dispose()
        await upgraded.dispose()


# ---------------------------------------------------------------------------
# 完全的对等计划 : ``Base.metadata.create_all``
# 财务报告和已审计财务报表
# ``alembic upgrade base->head`` MUST 两者都是这个编码
# 库中同一条规则的独立来源 -- -- 新鲜的DB由前者提供(空分
# 行),历史/升级的DB由后者提供(变相分行和后遗分行的活字尾).
# 两种不同的，两个运行同一应用程序版本的用户最终会不同 DB
# 结构: 正好是交叉部署漂移到这里 PR 已经存在，可以杀死。
#
# 检查被故意限制在×栏(可忽略， server_default
# ),而不是全类型/index/ FK 反射。这些是迄今
# 为止所看到的漂移模式的两个最高标志属性#3682是无效错
# 配。审查待办事宜6是错配 server_default )
# 类型、指数和 FK 不同方言的反射都足够不同，需要小心。
# 不需要引入的正常化帮助者 PR 的范围;
# 参见评论"第七号"关于更广泛的计划。
# ---------------------------------------------------------------------------


def _reflect_columns_sync(sync_conn) -> dict[str, dict[str, dict]]:
    insp = sa.inspect(sync_conn)
    out: dict[str, dict[str, dict]] = {}
    for table in insp.get_table_names():
        # ``alembic_version`` 是阿伦比克自
        # 己的记账表，不是我们计划的一部分——一条路径创造(
        # 升级)它，而另一条路径不创造 create_all,
        # 因此比较它就能产生保证 false 的每跑一跑正数。
        if table == "alembic_version":
            continue
        out[table] = {c["name"]: c for c in insp.get_columns(table)}
    return out


async def _reflect_columns(engine) -> dict[str, dict[str, dict]]:
    async with engine.connect() as conn:
        return await conn.run_sync(_reflect_columns_sync)


@asyncio_test
async def test_create_all_and_alembic_upgrade_produce_same_schema(tmp_path: Path) -> None:
    fresh = create_async_engine(_url(tmp_path, "fresh.db"))
    upgraded = create_async_engine(_url(tmp_path, "upgraded.db"))
    try:
        # 路径A: ``Base.metadata.create_all`` -空分行码道。
        async with fresh.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # 路径 B:纯 alembic ``upgrade base->head``。
        # 注意我们故意绕过这一边的 ``bootstrap_schema``
        # — — 它的空分支用途 ``create_all``,而不是
        # alembic 链 — — 来锻炼一个版本的- DB 升级实际需要的路径。
        cfg = _get_alembic_config(upgraded)
        await asyncio.to_thread(_upgrade, cfg, "head")

        fresh_tables = await _reflect_columns(fresh)
        upgraded_tables = await _reflect_columns(upgraded)

        # 相同的表格。 这里的不匹配表示
        # ``Base.metadata`` 或创建
        # / 丢弃一个没有匹配模式变化的表格。
        assert set(fresh_tables) == set(upgraded_tables), f"table-set drift between create_all and alembic upgrade: only-in-create_all={set(fresh_tables) - set(upgraded_tables)} only-in-alembic={set(upgraded_tables) - set(fresh_tables)}"

        for table in sorted(fresh_tables):
            fresh_cols = fresh_tables[table]
            upgraded_cols = upgraded_tables[table]
            assert set(fresh_cols) == set(upgraded_cols), f"{table}: column-set drift only-in-create_all={set(fresh_cols) - set(upgraded_cols)} only-in-alembic={set(upgraded_cols) - set(fresh_cols)}"
            for col_name in sorted(fresh_cols):
                f_col = fresh_cols[col_name]
                u_col = upgraded_cols[col_name]
                assert f_col["nullable"] == u_col["nullable"], f"{table}.{col_name}: nullable drift create_all={f_col['nullable']} alembic={u_col['nullable']}"
                # 通由 ``_normalize_default``
                # 来吸收否则会造成 false 阳性的方言发作的夸克(
                # outer parens, ``::cast`` ).
                f_default = _normalize_default(f_col.get("default"))
                u_default = _normalize_default(u_col.get("default"))
                assert f_default == u_default, f"{table}.{col_name}: server_default drift create_all={f_col.get('default')!r} alembic={u_col.get('default')!r}"
    finally:
        await fresh.dispose()
        await upgraded.dispose()


# ---------------------------------------------------------------------------
# 基线表限制警卫。遗产分支回填必须创建*只创建基线时代的表
# 格，而不是完整的表格 ``Base.metadata``。
# 否则，它将预先阻止对新添加的模型
# ``op.create_table`` 进行修改(修订将与
# ``relation already exists`` 相撞)。
#
# 1. ``_BASELINE_TABLE_NAMES`` 被钉住在
#    ``0001_baseline`` 实际创造的东西上——
#    编辑0001,不更新这里的恒定起火，迫使开发者保持两者同步。
# 2. 倒放为漏出本身:常数外出一幻
#    相表 NOT 由回填助道所造。
# ---------------------------------------------------------------------------


@asyncio_test
async def test_baseline_table_names_constant_matches_0001(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        # 运行时只达到基线(不是头)并反映其产生的。
        await asyncio.to_thread(_upgrade, cfg, BASELINE)

        async with engine.connect() as conn:
            reflected = await conn.run_sync(lambda c: set(sa.inspect(c).get_table_names()))
        # ``alembic_version`` 是Alembic的记账表，不
        # 是我们计划的一部分——常数大约 DeerFlow ——拥有的基准表。
        reflected.discard("alembic_version")

        assert reflected == _BASELINE_TABLE_NAMES, f"_BASELINE_TABLE_NAMES drifted from 0001_baseline.upgrade()'s output: only-in-0001={sorted(reflected - _BASELINE_TABLE_NAMES)} only-in-constant={sorted(_BASELINE_TABLE_NAMES - reflected)}"
    finally:
        await engine.dispose()


@asyncio_test
async def test_baseline_index_names_constant_matches_0001(tmp_path: Path) -> None:
    """Guard: ``_BASELINE_INDEX_NAMES`` must match the set of indexes that
    ``0001_baseline.upgrade()`` actually creates. Editing 0001 (or adding an
    index to the ORM model without a corresponding migration guard) without
    updating this constant fires this test.
    """
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "0001_baseline")

        async with engine.connect() as conn:
            all_indexes: set[str] = set()
            for table_name in _BASELINE_TABLE_NAMES:
                indexes = await conn.run_sync(lambda c, t=table_name: {ix["name"] for ix in sa.inspect(c).get_indexes(t)})
                all_indexes.update(indexes)

        # alembic_version 还从阿伦比克自己的表格中获得了一个
        # 索引——像表卫过滤器 alembic_version 一样过滤出。
        all_indexes.discard("ix_alembic_version")

        assert all_indexes == _BASELINE_INDEX_NAMES, (
            f"_BASELINE_INDEX_NAMES drifted from 0001_baseline.upgrade()'s output:\nonly-in-0001={sorted(all_indexes - _BASELINE_INDEX_NAMES)}\nonly-in-constant={sorted(_BASELINE_INDEX_NAMES - all_indexes)}"
        )
    finally:
        await engine.dispose()


@asyncio_test
async def test_legacy_backfill_skips_non_baseline_tables(tmp_path: Path) -> None:
    """Regression: legacy backfill must not create tables outside the baseline
    set, because a later ``op.create_table`` revision for the same name would
    fail. We synthesise a phantom table on ``Base.metadata`` (modelling a
    future model addition), run the backfill helper, and assert the phantom
    is absent from the resulting DB.
    """
    phantom_name = "phantom_future_table_for_test"
    phantom = sa.Table(
        phantom_name,
        Base.metadata,
        sa.Column("id", sa.Integer, primary_key=True),
    )
    try:
        engine = create_async_engine(_url(tmp_path))
        try:
            async with engine.begin() as conn:
                await conn.run_sync(_run_baseline_create_all_sync)

            async with engine.connect() as conn:
                tables = await conn.run_sync(lambda c: set(sa.inspect(c).get_table_names()))

            assert phantom_name not in tables, f"legacy backfill leaked {phantom_name!r}; a future ``op.create_table({phantom_name!r})`` revision would now collide"
            # 疗养:由回填助药所创建的基准表 ARE.
            assert "runs" in tables
            assert "channel_connections" in tables
        finally:
            await engine.dispose()
    finally:
        Base.metadata.remove(phantom)


# ---------------------------------------------------------------------------
# 遗留回填:表首次提供后，在 ORM 模型中添加的指数也必须
# 由回填帮助者创建，不仅当表本身缺失时， ``create_all``
# 与 ``checkfirst=True``
# 跳过一个表，当表已经存在时，所有 ``Index`` 对
# 象(它只检查表，而不是每个索引),因此回填必须创建每个表。
# 基线表的指数明确，包括表内的情况，但其
# 指数之一是在后来的模型变化中被添加的。
# ---------------------------------------------------------------------------


async def _channel_connections_index_names(engine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: {ix["name"] for ix in sa.inspect(c).get_indexes("channel_connections")})


@asyncio_test
async def test_legacy_backfill_creates_missing_index_on_existing_table(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        # 模拟一个遗产 DB,在模型中添加
        # ``uq_channel_connection_active_identity``
        # 部分独有指数之前提供了 ``channel_connections``
        # ——创造一切，然后只降低这个指数。
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with engine.begin() as conn:
            await conn.execute(sa.text("DROP INDEX IF EXISTS uq_channel_connection_active_identity"))

        # 确认指数不见了
        indexes_before = await _channel_connections_index_names(engine)
        assert "uq_channel_connection_active_identity" not in indexes_before, indexes_before

        # 运行回填帮助器——这是遗产分支所说的。
        async with engine.begin() as conn:
            await conn.run_sync(_run_baseline_create_all_sync)

        # 指数现在必须存在。
        indexes_after = await _channel_connections_index_names(engine)
        assert "uq_channel_connection_active_identity" in indexes_after, indexes_after
    finally:
        await engine.dispose()


@asyncio_test
async def test_legacy_backfill_idempotent_when_index_already_exists(tmp_path: Path) -> None:
    """The explicit index-creation pass must not raise when the index is already present."""
    engine = create_async_engine(_url(tmp_path))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        indexes_before = await _channel_connections_index_names(engine)
        assert "uq_channel_connection_active_identity" in indexes_before

        # 运行回填帮助器，以覆盖一个已经正确 DB,必须成功。
        async with engine.begin() as conn:
            await conn.run_sync(_run_baseline_create_all_sync)

        indexes_after = await _channel_connections_index_names(engine)
        assert "uq_channel_connection_active_identity" in indexes_after
    finally:
        await engine.dispose()


@asyncio_test
async def test_legacy_backfill_rejects_post_baseline_indexes(tmp_path: Path) -> None:
    """Regression: the index loop must not create post-baseline indexes (e.g.
    ``uq_runs_thread_active`` from 0004) that have data prerequisites. If the
    backfill creates a partial unique index before the owning revision runs its
    dedup step, duplicate rows in the legacy DB raise ``IntegrityError`` and
    crash bootstrap.

    We seed two active (status='pending') runs on the same thread -- the exact
    case revision 0004's ``_dedupe_active_runs_per_thread`` was written for --
    and assert the backfill helper succeeds without error, then confirm
    0004 still runs correctly (dedup + index creation) during upgrade.
    """
    engine = create_async_engine(_url(tmp_path))
    try:
        # 1. 模拟一个遗留 DB:创建基线计划
        #    (仅0001个),然后种子违反
        #    后基线部分独有指数会拒绝的数据。
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "0001_baseline")

        async with engine.begin() as conn:
            # 插入两个相同会话的待执行运行 -- -- 违反了0004加起来的部
            # 分 UNIQUE 约束 uq_runs_thread_active。
            for i in range(2):
                await conn.execute(
                    sa.text(
                        "INSERT INTO runs "
                        "(run_id, thread_id, user_id, assistant_id, status, "
                        "multitask_strategy, metadata_json, kwargs_json, "
                        "message_count, total_input_tokens, total_output_tokens, "
                        "total_tokens, llm_call_count, lead_agent_tokens, "
                        "subagent_tokens, middleware_tokens, token_usage_by_model, "
                        "created_at, updated_at) "
                        "VALUES (:run_id, 'thread-1', 'u1', 'asst-1', 'pending', "
                        "'reject', '{}', '{}', 0, 0, 0, 0, 0, 0, 0, 0, '{}', "
                        ":created_at, :updated_at)"
                    ),
                    {
                        "run_id": f"run-{i}",
                        "created_at": f"2026-01-01T00:00:0{i}",
                        "updated_at": f"2026-01-01T00:00:0{i}",
                    },
                )

        # 2. 运行回填帮助器 -- 必须在重复数据上崩溃 NOT。
        async with engine.begin() as conn:
            await conn.run_sync(_run_baseline_create_all_sync)

        # 3. 印章基线和升级到头 -- 0004
        #    应去除去后再干净地创建指数。
        await asyncio.to_thread(_upgrade, cfg, "0001_baseline")  # 类似印花: 0001 已运行
        await asyncio.to_thread(_upgrade, cfg, "head")

        # 4. 升级后，指数必须存在，并且只应保留一个
        #    活跑(0004的去掉取消另一个活跑).
        async with engine.connect() as conn:
            indexes = await conn.run_sync(lambda c: {ix["name"] for ix in sa.inspect(c).get_indexes("runs")})
            assert "uq_runs_thread_active" in indexes, "0004 should have created uq_runs_thread_active after dedup"

            # 0004的去除取消全部但1的运行 / 会话。
            remaining = (await conn.execute(sa.text("SELECT COUNT(*) FROM runs WHERE thread_id='thread-1' AND status='pending'"))).scalar()
            assert remaining == 1, f"Expected 1 pending run after 0004 dedup, got {remaining}"
    finally:
        await engine.dispose()


@asyncio_test
async def test_legacy_backfill_duplicate_channel_connections_does_not_crash(
    tmp_path: Path,
) -> None:
    """The target index ``uq_channel_connection_active_identity`` is a baseline
    partial UNIQUE. Seeding duplicate non-revoked channel connections must
    NOT crash the backfill with ``IntegrityError``, since no revision dedupes
    channel connections (unlike runs). A crash would brick bootstrap with no
    self-heal path.

    The backfill catches the creation error and logs a warning; the operator
    must fix the duplicate data and re-run.
    """
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "0001_baseline")

        # 放下指数，回填号还有工作要做。
        async with engine.begin() as conn:
            await conn.execute(sa.text("DROP INDEX IF EXISTS uq_channel_connection_active_identity"))

        # 种子重复了与同一身份的不重发连接。
        async with engine.begin() as conn:
            for i in range(2):
                await conn.execute(
                    sa.text(
                        "INSERT INTO channel_connections "
                        "(id, owner_user_id, provider, status, external_account_id, "
                        "workspace_id, scopes_json, capabilities_json, metadata_json, "
                        "created_at, updated_at) "
                        "VALUES (:cid, :owner, 'slack', 'active', 'ext-1', 'ws-1', "
                        "'[]', '{}', '{}', :created_at, :updated_at)"
                    ),
                    {
                        "cid": f"cc-{i}",
                        # 基线所有者+身份独有的制约要求不
                        # 同的所有者。部分活性身份指数则不。
                        "owner": f"u{i}",
                        "created_at": "2026-01-01T00:00:00",
                        "updated_at": "2026-01-01T00:00:00",
                    },
                )

        # 回填即使出现重复数据，也不得崩溃。
        async with engine.begin() as conn:
            await conn.run_sync(_run_baseline_create_all_sync)

        # 索引将不存在(重复数据阻止创建),但靴子
        # 一定活了下来——操作员可以固定数据并重试。
        async with engine.connect() as conn:
            indexes = await conn.run_sync(lambda c: {ix["name"] for ix in sa.inspect(c).get_indexes("channel_connections")})
        # 数据违反约束时，预计会缺少索引。
        # 回填号记录了警告而不是坠入。
        assert "uq_channel_connection_active_identity" not in indexes
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# _decide_state 单位测试(纯功能，无 DB 需要)
# ---------------------------------------------------------------------------


class TestDecideState:
    def test_empty(self):
        assert _decide_state({"has_alembic_version": False, "has_deerflow_tables": False}) == "empty"

    def test_empty_with_unrelated_tables(self):
        # LangGraph 检查点存储器表现为但 DeerFlow 尚无。
        # ``has_deerflow_tables``
        # 由生产中的元数据相交而来，因
        # 此决定功能唯一需要的是"bul"本身。
        assert _decide_state({"has_alembic_version": False, "has_deerflow_tables": False}) == "empty"

    def test_legacy(self):
        assert _decide_state({"has_alembic_version": False, "has_deerflow_tables": True}) == "legacy"

    def test_versioned(self):
        assert _decide_state({"has_alembic_version": True, "has_deerflow_tables": True}) == "versioned"

    def test_versioned_takes_precedence_over_empty(self):
        # 病理: alembic_version 行存在，但还没有管理好的表格
        # e.g. 有人从备份中只恢复了 alembic_version 表。
        # 我们仍然在升级头部，这是正确的事情:
        # alembic 会从基地运行所有修改。
        assert _decide_state({"has_alembic_version": True, "has_deerflow_tables": False}) == "versioned"


# ---------------------------------------------------------------------------
# Sanity: 头部修改是本单元所期望的
# ---------------------------------------------------------------------------


def test_head_revision_is_expected() -> None:
    assert _get_head_revision() == HEAD


def test_baseline_revision_id_is_known() -> None:
    """Detect a baseline rename: the bootstrap code hardcodes ``0001_baseline``
    as the stamp target for the legacy branch, so a rename would silently
    break that branch unless caught here."""
    from pathlib import Path  # noqa: PLC0415

    from alembic.config import Config  # noqa: PLC0415
    from alembic.script import ScriptDirectory  # noqa: PLC0415

    migrations_dir = Path(__file__).resolve().parents[1] / "packages/harness/deerflow/persistence/migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    script = ScriptDirectory.from_config(cfg)
    all_ids = {rev.revision for rev in script.walk_revisions()}
    assert BASELINE in all_ids, f"baseline revision id {BASELINE!r} not found in {all_ids}"
