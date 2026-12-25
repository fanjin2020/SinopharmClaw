"""Stage 1 hardening tests: PostgreSQL pool defaults, external DB protocol-level READ ONLY locks, and trimmed core dependencies."""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.applications import connectors
from sinopharm.config.database_config import DatabaseConfig
from sinopharm.persistence import engine as engine_mod

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_postgres_pool_production_defaults_and_env_overrides(monkeypatch) -> None:
    cfg = DatabaseConfig()
    assert cfg.pool_size == 20
    assert cfg.max_overflow == 20
    assert cfg.pool_timeout == 10

    kwargs = engine_mod._postgres_engine_kwargs(echo=False, pool_size=cfg.pool_size)
    assert kwargs["pool_size"] == 20
    assert kwargs["max_overflow"] == 20
    assert kwargs["pool_timeout"] == 10


@pytest.mark.asyncio
async def test_init_engine_from_config_honors_sc_db_pool_env_overrides(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_init_engine(backend: str, **kwargs):
        captured["backend"] = backend
        captured.update(kwargs)

    monkeypatch.setattr(engine_mod, "init_engine", fake_init_engine)
    monkeypatch.setenv("SC_DB_POOL_SIZE", "32")
    monkeypatch.setenv("SC_DB_MAX_OVERFLOW", "48")
    monkeypatch.setenv("SC_DB_POOL_TIMEOUT", "15")

    cfg = DatabaseConfig(backend="postgres", postgres_url="postgresql://u:p@localhost:5432/sinopharm")
    await engine_mod.init_engine_from_config(cfg)

    assert captured["backend"] == "postgres"
    assert captured["pool_size"] == 32
    assert captured["max_overflow"] == 48
    assert captured["pool_timeout"] == 15.0


@pytest.mark.parametrize(
    ("dialect", "expected_prefix"),
    [
        ("postgresql", "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"),
        ("vastbase", "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"),
        ("mysql", "SET SESSION TRANSACTION READ ONLY"),
        ("oracle", "SET TRANSACTION READ ONLY"),
        ("dameng", "SET TRANSACTION READ ONLY"),
        ("sqlite", "PRAGMA query_only = ON"),
    ],
)
def test_readonly_session_statements_cover_supported_external_dialects(dialect: str, expected_prefix: str) -> None:
    stmts = connectors.readonly_session_statements(dialect)
    assert stmts[0] == expected_prefix


@pytest.mark.asyncio
async def test_apply_readonly_session_blocks_sql_mutations_at_engine_level(tmp_path: Path) -> None:
    db_file = tmp_path / "external_erp.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        async with engine.begin() as setup_conn:
            await setup_conn.execute(sa.text("CREATE TABLE erp_revenue (id INTEGER PRIMARY KEY, amount INTEGER)"))
            await setup_conn.execute(sa.text("INSERT INTO erp_revenue (id, amount) VALUES (1, 500)"))

        async with engine.connect() as ro_conn:
            await connectors.apply_readonly_session(ro_conn, "sqlite")
            val = await ro_conn.scalar(sa.text("SELECT amount FROM erp_revenue WHERE id = 1"))
            assert val == 500

            with pytest.raises(OperationalError):
                await ro_conn.execute(sa.text("INSERT INTO erp_revenue (id, amount) VALUES (2, 999)"))
            with pytest.raises(OperationalError):
                await ro_conn.execute(sa.text("DELETE FROM erp_revenue WHERE id = 1"))
    finally:
        await engine.dispose()


def test_core_dependencies_trimmed_to_optional_extras(tmp_path: Path) -> None:
    backend_pyproject = tomllib.loads((REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    harness_pyproject = tomllib.loads((REPO_ROOT / "backend" / "packages" / "harness" / "pyproject.toml").read_text(encoding="utf-8"))

    core_deps = " ".join(backend_pyproject["project"]["dependencies"])
    harness_core_deps = " ".join(harness_pyproject["project"]["dependencies"])
    for trimmed in ("slack-sdk", "python-telegram-bot", "e2b-code-interpreter", "markdown-to-mrkdwn"):
        assert trimmed not in core_deps
        assert trimmed not in harness_core_deps

    extras = backend_pyproject["project"]["optional-dependencies"]
    assert "slack" in extras
    assert "telegram" in extras
    assert "e2b" in extras

    spec = importlib.util.spec_from_file_location("detect_uv_extras_stage1", REPO_ROOT / "scripts" / "detect_uv_extras.py")
    assert spec and spec.loader
    detect_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(detect_mod)

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "database:\n  backend: postgres\nsandbox:\n  use: sinopharm.community.e2b_sandbox:E2BSandboxProvider\nchannels:\n  slack:\n    enabled: true\n  telegram:\n    enabled: true\n",
        encoding="utf-8",
    )
    assert detect_mod.detect_from_config(cfg) == ["e2b", "postgres", "slack", "telegram"]
