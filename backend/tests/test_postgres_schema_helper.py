"""Tests for the PostgreSQL schema helpers (Issue #3380)."""

import asyncio
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from sinopharm.persistence.postgres_schema import (
    build_asyncpg_connect_args,
    build_psycopg_options,
    create_schema_sql,
    dsn_with_search_path,
    ensure_postgres_schema_async,
    normalize_libpq_dsn,
)


class TestBuildAsyncpgConnectArgs:
    def test_sets_search_path_for_schema(self):
        assert build_asyncpg_connect_args("sinopharm") == {"server_settings": {"search_path": "sinopharm"}}

    def test_empty_schema_returns_empty_dict(self):
        assert build_asyncpg_connect_args("") == {}


class TestBuildPsycopgOptions:
    def test_builds_libpq_options(self):
        assert build_psycopg_options("sinopharm") == "-c search_path=sinopharm"

    def test_empty_schema_returns_none(self):
        assert build_psycopg_options("") is None


class TestCreateSchemaSql:
    def test_builds_create_schema_statement(self):
        assert create_schema_sql("sinopharm") == 'CREATE SCHEMA IF NOT EXISTS "sinopharm"'

    def test_empty_schema_returns_none(self):
        assert create_schema_sql("") is None

    @pytest.mark.parametrize("schema", ['a"; DROP SCHEMA public; --', "MySchema", "a b", "sinopharm\n"])
    def test_rejects_non_plain_identifier(self, schema):
        # 防御深度: SQL - 出界重新验证这样绕过
        # pydantic 配置验证器的调用器无法注入。
        with pytest.raises(ValueError):
            create_schema_sql(schema)


class TestDsnWithSearchPath:
    def test_empty_schema_returns_dsn_unchanged(self):
        dsn = "postgresql://u:p@h:5432/db"
        assert dsn_with_search_path(dsn, "") == dsn

    def test_empty_schema_still_drops_driver_suffix(self):
        assert dsn_with_search_path("postgresql+asyncpg://u:p@h:5432/db", "") == "postgresql://u:p@h:5432/db"

    def test_appends_options_query_encoded(self):
        dsn = "postgresql://u:p@h:5432/db"
        out = dsn_with_search_path(dsn, "sinopharm")
        # libpq 只解码%XX 内 URI 查询值。 “ +” 是 NOT
        # 将空格当作空格。 MUST 因此，编码为% 20, 而不是“ +”。
        assert "+" not in out
        assert "options=-c%20search_path%3Dsinopharm" in out
        parts = urlsplit(out)
        query = parse_qs(parts.query)
        assert query["options"] == ["-c search_path=sinopharm"]

    def test_merges_with_existing_query(self):
        dsn = "postgresql://u:p@h:5432/db?sslmode=require"
        out = dsn_with_search_path(dsn, "sinopharm")
        query = parse_qs(urlsplit(out).query)
        assert query["sslmode"] == ["require"]
        assert query["options"] == ["-c search_path=sinopharm"]

    @staticmethod
    def _raw_query(out: str) -> dict[str, str]:
        # 将对子读回未编码: parse_qs 应用了将"+"转换为空格的
        # HTML -形式规则，这恰恰是libpq所应用的规则 NOT.
        return dict(pair.split("=", 1) for pair in urlsplit(out).query.split("&") if pair)

    def test_preserves_plus_in_existing_query_value(self):
        # 参数值中的"+"是一个libpq的字面加法，所以将
        # 它重写为"%20",悄悄地更改了服务器收到的值:
        # "web+app"将以"webapp"的形式到达。
        dsn = "postgresql://u:p@h:5432/db?application_name=web+app"
        out = dsn_with_search_path(dsn, "sinopharm")
        assert self._raw_query(out)["application_name"] == "web+app"
        assert parse_qs(urlsplit(out).query)["options"] == ["-c search_path=sinopharm"]

    def test_preserves_plus_in_existing_options_value(self):
        dsn = "postgresql://u:p@h:5432/db?options=-c%20timezone%3DUTC+8"
        out = dsn_with_search_path(dsn, "sinopharm")
        assert self._raw_query(out)["options"] == "-c%20timezone%3DUTC%2B8%20-c%20search_path%3Dsinopharm"
        assert parse_qs(urlsplit(out).query, keep_blank_values=True)["options"] == ["-c timezone=UTC+8 -c search_path=sinopharm"]

    def test_does_not_double_encode_an_existing_percent_escape(self):
        dsn = "postgresql://u:p@h:5432/db?application_name=web%2Bapp"
        out = dsn_with_search_path(dsn, "sinopharm")
        assert self._raw_query(out)["application_name"] == "web%2Bapp"

    def test_replaces_existing_options_query(self):
        dsn = "postgresql://u:p@h:5432/db?options=-c%20search_path%3Dpublic"
        out = dsn_with_search_path(dsn, "sinopharm")
        query = parse_qs(urlsplit(out).query)
        assert query["options"] == ["-c search_path=sinopharm"]

    def test_preserves_existing_options_query(self):
        dsn = "postgresql://u:p@h:5432/db?options=-c%20statement_timeout%3D5000"
        out = dsn_with_search_path(dsn, "sinopharm")
        query = parse_qs(urlsplit(out).query)
        assert query["options"] == ["-c statement_timeout=5000 -c search_path=sinopharm"]

    def test_replaces_only_existing_search_path_option(self):
        dsn = "postgresql://u:p@h:5432/db?options=-c%20statement_timeout%3D5000%20-c%20search_path%3Dpublic"
        out = dsn_with_search_path(dsn, "sinopharm")
        query = parse_qs(urlsplit(out).query)
        assert query["options"] == ["-c statement_timeout=5000 -c search_path=sinopharm"]

    def test_supports_keyword_dsn(self):
        pytest.importorskip("psycopg")
        from psycopg.conninfo import conninfo_to_dict

        dsn = "host=localhost dbname=sinopharm user=postgres"
        out = dsn_with_search_path(dsn, "sinopharm")
        assert conninfo_to_dict(out) == {
            "host": "localhost",
            "dbname": "sinopharm",
            "user": "postgres",
            "options": "-c search_path=sinopharm",
        }

    def test_preserves_keyword_dsn_options(self):
        pytest.importorskip("psycopg")
        from psycopg.conninfo import conninfo_to_dict

        dsn = "host=localhost dbname=sinopharm options='-c statement_timeout=5000'"
        out = dsn_with_search_path(dsn, "sinopharm")
        assert conninfo_to_dict(out)["options"] == "-c statement_timeout=5000 -c search_path=sinopharm"

    def test_normalizes_sqlalchemy_driver_scheme(self):
        # DatabaseConfig. postgres_url 可能携带+asyncpg后缀。为
        # psycopg所生产的libpq DSN 必须放下驱动器并仍然注射 search_path.
        dsn = "postgresql+asyncpg://u:p@h:5432/db"
        out = dsn_with_search_path(dsn, "sinopharm")
        parts = urlsplit(out)
        assert parts.scheme == "postgresql"
        query = parse_qs(parts.query)
        assert query["options"] == ["-c search_path=sinopharm"]

    def test_rejects_non_postgres_url_scheme(self):
        try:
            dsn_with_search_path("mysql://localhost/db", "sinopharm")
        except ValueError as exc:
            assert "Unsupported PostgreSQL DSN scheme" in str(exc)
        else:
            raise AssertionError("Expected ValueError")

    def test_roundtrip_preserves_host_and_db(self):
        dsn = "postgresql://u:p@h:5432/db"
        out = dsn_with_search_path(dsn, "sinopharm")
        parts = urlsplit(out)
        assert parts.hostname == "h"
        assert parts.port == 5432
        assert parts.path == "/db"

    def test_preserves_option_value_containing_space(self):
        # libpq 选项参数在空格上将参数区分开来， 除非它们被反
        # 斜- escaped. shlex.join 会发出单引号，
        # libpq 将它作为字元处理， 并会损坏选项。 带空格的
        # 符符必须作为单回斜- escaped sords来回行走。
        from sinopharm.persistence.postgres_schema import _merge_search_path_option

        merged = _merge_search_path_option(r"-c application_name=My\ App", "sinopharm")
        assert "'" not in merged
        assert r"application_name=My\ App" in merged
        assert merged.endswith("-c search_path=sinopharm")

    def test_preserves_option_value_containing_tab(self):
        # 已存在的出逃信物内的非空地白相 TAB / CR /
        # LF 也必须在再接回后被重新逃出，否则libpq
        # 会将赤白相间的字节上重新接通，而来回行走会是失落的。
        from sinopharm.persistence.postgres_schema import (
            _merge_search_path_option,
            _split_libpq_options,
        )

        merged = _merge_search_path_option("-c application_name=My\\\tApp", "sinopharm")
        assert "'" not in merged
        # 标签值必须回转到一个单一的符号。
        tokens = _split_libpq_options(merged)
        assert "application_name=My\tApp" in tokens
        assert merged.endswith("-c search_path=sinopharm")


class TestNormalizeLibpqDsn:
    def test_strips_asyncpg_driver_suffix(self):
        assert normalize_libpq_dsn("postgresql+asyncpg://u:p@h:5432/db") == "postgresql://u:p@h:5432/db"

    def test_leaves_bare_postgres_scheme_unchanged(self):
        dsn = "postgresql://u:p@h:5432/db"
        assert normalize_libpq_dsn(dsn) == dsn

    def test_leaves_keyword_dsn_unchanged(self):
        dsn = "host=localhost dbname=sinopharm"
        assert normalize_libpq_dsn(dsn) == dsn

    def test_rejects_non_postgres_scheme(self):
        with pytest.raises(ValueError, match="Unsupported PostgreSQL DSN scheme"):
            normalize_libpq_dsn("mysql://localhost/db")


@pytest.mark.asyncio
async def test_async_schema_close_drains_across_repeated_cancellation(monkeypatch) -> None:
    class _BlockingConnection:
        def __init__(self) -> None:
            self.execute_started = asyncio.Event()
            self.allow_execute = asyncio.Event()
            self.close_started = asyncio.Event()
            self.allow_close = asyncio.Event()
            self.close_finished = asyncio.Event()

        async def execute(self, _statement: str) -> None:
            self.execute_started.set()
            await self.allow_execute.wait()

        async def close(self) -> None:
            self.close_started.set()
            await self.allow_close.wait()
            self.close_finished.set()

    conn = _BlockingConnection()

    class _AsyncConnection:
        @staticmethod
        async def connect(_dsn: str, *, autocommit: bool):
            assert autocommit is True
            return conn

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(AsyncConnection=_AsyncConnection))
    task: asyncio.Task[None] | None = None

    try:
        task = asyncio.create_task(
            ensure_postgres_schema_async(
                "postgresql://user:pass@localhost/sinopharm",
                "sinopharm",
                install_hint="install postgres extras",
            )
        )
        await asyncio.wait_for(conn.execute_started.wait(), timeout=1)

        task.cancel()
        await asyncio.wait_for(conn.close_started.wait(), timeout=1)

        task.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done(), "schema setup returned before psycopg connection close finished"
        assert not conn.close_finished.is_set()

        conn.allow_close.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert conn.close_finished.is_set()
    finally:
        conn.allow_execute.set()
        conn.allow_close.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
