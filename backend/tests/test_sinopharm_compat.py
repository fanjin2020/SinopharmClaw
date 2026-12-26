"""Public import identity, old configuration and persisted data compatibility."""

import importlib

import pytest


@pytest.mark.parametrize("suffix", ["config.paths", "config.app_config", "runtime.user_context", "persistence.base", "client", "agents.factory", "sandbox.local"])
def test_legacy_imports_share_module_state(suffix):
    assert importlib.import_module(f"deerflow.{suffix}") is importlib.import_module(f"sinopharm.{suffix}")


def test_public_names():
    from deerflow.agents import create_deerflow_agent
    from deerflow.client import DeerFlowClient
    from deerflow_extension_api import PluginContribution as Legacy
    from sinopharm_extension_api import PluginContribution

    from sinopharm.agents import create_sinopharm_agent
    from sinopharm.client import SinopharmClient

    assert create_deerflow_agent is create_sinopharm_agent
    assert DeerFlowClient is SinopharmClient
    assert Legacy is PluginContribution


def test_legacy_data(tmp_path, monkeypatch):
    from sinopharm.config.runtime_paths import runtime_home

    for key in ("SINOPHARM_HOME", "SINOPHARM_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SINOPHARM_PROJECT_ROOT", str(tmp_path))
    legacy = tmp_path / ".deer-flow"
    legacy.mkdir()
    assert runtime_home() == legacy
    current = tmp_path / ".sinopharm"
    current.mkdir()
    assert runtime_home() == current
    monkeypatch.setenv("SINOPHARM_HOME", str(legacy))
    assert runtime_home() == legacy
    monkeypatch.setenv("SINOPHARM_HOME", str(current))
    assert runtime_home() == current


def test_backup_status_explicit_paths(tmp_path, monkeypatch):
    from app.gateway.routers.admin_ops import _read_backup_status

    monkeypatch.delenv("SC_BACKUP_STATUS_PATH", raising=False)
    monkeypatch.setenv("SC_BACKUP_DIR", str(tmp_path))
    (tmp_path / "latest_backup.json").write_text('{"ok":true,"filename":"dir.dump"}', encoding="utf-8")
    assert _read_backup_status()["filename"] == "dir.dump"
    override = tmp_path / "override.json"
    override.write_text('{"ok":false,"filename":"override.dump"}', encoding="utf-8")
    monkeypatch.setenv("SC_BACKUP_STATUS_PATH", str(override))
    assert _read_backup_status()["filename"] == "override.dump"
    assert not _read_backup_status()["ok"]
