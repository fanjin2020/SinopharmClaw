"""Tests for the Postgres URL / ConfigParser pitfalls in ``bootstrap``.

Two failure modes the ``_alembic_safe_url`` helper exists to prevent:

1. ``str(engine.url)`` (and the default ``URL.render_as_string()``) masks the
   password as ``***``. The live engine would still work because it carries
   the password in-memory, but alembic ``stamp`` / ``upgrade`` (which open
   their own connection from the URL we pass in) would authenticate with
   garbage and fail at runtime.
2. ``alembic.config.Config.set_main_option`` forwards to ``ConfigParser.set``,
   which performs ``%(name)s``-style interpolation on the value. A URL-encoded
   password containing ``%`` (e.g. ``p%40ss`` for ``p@ss``) raises
   ``InterpolationSyntaxError``. Every literal ``%`` must be doubled.
"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy.engine.url import make_url

from sinopharm.persistence.bootstrap import _alembic_safe_url, _escape_url_for_alembic, _get_alembic_config


def _fake_engine(url: str) -> SimpleNamespace:
    """Build a minimal stand-in for ``AsyncEngine`` so we don't need a real
    driver (e.g. asyncpg) installed just to exercise the URL path."""
    return SimpleNamespace(url=make_url(url))


def test_safe_url_preserves_password_for_postgres() -> None:
    engine = _fake_engine("postgresql://alice:s3cret@db.example.com/app")
    safe = _alembic_safe_url(engine)
    assert "s3cret" in safe, "password got masked: alembic would auth with garbage"
    assert "***" not in safe


def test_safe_url_escapes_percent_for_configparser() -> None:
    # URL- 编码 ``@`` 密码 - > 原始 ``%40``
    # 内 URL -> ConfigParser 把它当作插入标记
    engine = _fake_engine("postgresql://alice:p%40ss@db.example.com/app")
    safe = _alembic_safe_url(engine)
    assert "p%%40ss" in safe, f"percent not doubled, ConfigParser will fail: {safe}"


def test_alembic_config_accepts_url_with_percent_and_round_trips() -> None:
    # 整点: build_config 不应起取出， URL
    # alembic 读取回取出应同原(单 ``%``,正密码)相匹配。
    original = "postgresql://alice:p%40ss@db.example.com/app"
    engine = _fake_engine(original)
    cfg = _get_alembic_config(engine)
    roundtrip = cfg.get_main_option("sqlalchemy.url")
    assert roundtrip == original, f"alembic sees a different URL than we set: {roundtrip}"


def test_sqlite_url_does_not_double_percent_unnecessarily() -> None:
    # 在 URL 中% - > 没有需要的逃出 - > 输出等于输入。
    engine = _fake_engine("sqlite+aiosqlite:///tmp/db.sqlite")
    safe = _alembic_safe_url(engine)
    assert safe == "sqlite+aiosqlite:///tmp/db.sqlite"


def test_escape_url_for_alembic_doubles_only_percent_signs() -> None:
    # 双方使用的共用助手 ``bootstrap._alembic_safe_url`` 和
    # ``scripts/_autogen_revision._alembic_config`` --
    # -- 定出往返规则，因此任何未来 URL / ConfigParser 角箱固定在一个地方。
    assert _escape_url_for_alembic("postgresql://a:p%40ss@h/d") == "postgresql://a:p%%40ss@h/d"
    assert _escape_url_for_alembic("sqlite:///x.db") == "sqlite:///x.db"
    # 幂等性是故意的 NOT 财产 -- -- 双倍是单向的;
    # 调用员必须在进入 set_main_option 的路上逃出一次。
    assert _escape_url_for_alembic("a%%b") == "a%%%%b"


def test_alembic_config_forwards_postgres_schema_option() -> None:
    # 定制的schema必须到达 env.py,这样，由 alembic-spawnd引擎可
    # 以将它 search_path 钉住。否则 alembic_version +迁移
    # DDL 在 ``public`` 中着陆而 ORM 在定制的schema中会将地表固定。
    engine = _fake_engine("postgresql://a:b@h/d")
    cfg = _get_alembic_config(engine, postgres_schema="sinopharm")
    assert cfg.get_main_option("deerflow_pg_schema") == "sinopharm"


def test_alembic_config_omits_schema_option_when_unset() -> None:
    engine = _fake_engine("postgresql://a:b@h/d")
    cfg = _get_alembic_config(engine)
    assert cfg.get_main_option("deerflow_pg_schema") is None


def test_env_module_pins_search_path_from_schema_option() -> None:
    """env.py must read ``deerflow_pg_schema`` and pin the alembic-spawned
    engine's search_path. That engine is built from the bare URL and does not
    inherit the app engine's asyncpg ``server_settings``, so without this both
    ``alembic_version`` and migration DDL would land in ``public`` while the
    ORM tables land in the custom schema. Source-parity check mirroring
    ``test_env_module_wires_busy_timeout_for_sqlite``.
    """
    from pathlib import Path

    env_path = Path(__file__).resolve().parents[1] / "packages/harness/sinopharm/persistence/migrations/env.py"
    src = env_path.read_text(encoding="utf-8")
    assert 'get_main_option("deerflow_pg_schema")' in src, "env.py must read the deerflow_pg_schema option set by _get_alembic_config"
    assert "build_asyncpg_connect_args" in src, "env.py must pin the alembic engine's search_path via build_asyncpg_connect_args"
