"""Explicit ``reload_app_config(config_path)`` must pin that file for later reads.

Mirrors the ``_extensions_config_source`` contract: once an explicit path is
reloaded, ``get_app_config()`` (and therefore ``SinopharmClient(config_path=...)``)
must keep following that file instead of ambient default resolution.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

import sinopharm.config.app_config as app_config_module
from sinopharm.client import SinopharmClient
from sinopharm.config.acp_config import load_acp_config_from_dict
from sinopharm.config.agents_api_config import load_agents_api_config_from_dict
from sinopharm.config.app_config import (
    AppConfig,
    get_app_config,
    reload_app_config,
    reset_app_config,
    set_app_config,
)
from sinopharm.config.checkpointer_config import load_checkpointer_config_from_dict
from sinopharm.config.extensions_config import reset_extensions_config
from sinopharm.config.guardrails_config import load_guardrails_config_from_dict
from sinopharm.config.memory_config import load_memory_config_from_dict
from sinopharm.config.stream_bridge_config import load_stream_bridge_config_from_dict
from sinopharm.config.subagents_config import load_subagents_config_from_dict
from sinopharm.config.summarization_config import load_summarization_config_from_dict
from sinopharm.config.title_config import load_title_config_from_dict
from sinopharm.config.tool_search_config import load_tool_search_config_from_dict
from sinopharm.runtime.checkpointer import reset_checkpointer
from sinopharm.runtime.store import reset_store
from sinopharm.storage import reset_blob_store


def _reset_singletons() -> None:
    reset_extensions_config()
    load_title_config_from_dict({})
    load_summarization_config_from_dict({})
    load_memory_config_from_dict({})
    load_agents_api_config_from_dict({})
    load_subagents_config_from_dict({})
    load_tool_search_config_from_dict({})
    load_guardrails_config_from_dict({})
    load_checkpointer_config_from_dict(None)
    load_stream_bridge_config_from_dict(None)
    load_acp_config_from_dict({})
    reset_checkpointer()
    reset_store()
    reset_blob_store()
    reset_app_config()


def _write_config(path: Path, *, model_name: str) -> None:
    path.write_text(
        yaml.safe_dump(
            {
                "sandbox": {"use": "sinopharm.sandbox.local:LocalSandboxProvider"},
                "models": [
                    {
                        "name": model_name,
                        "use": "langchain_openai:ChatOpenAI",
                        "model": "gpt-test",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _model_names(config: AppConfig) -> list[str]:
    return [model.name for model in config.models]


@pytest.fixture
def isolated_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point ambient resolution at an empty tmp project root (no config.yaml)."""
    monkeypatch.delenv("SINOPHARM_CONFIG_PATH", raising=False)
    monkeypatch.setenv("SINOPHARM_PROJECT_ROOT", str(tmp_path))
    # 避免留下的单列候选人发现离职 config.yaml.
    monkeypatch.setattr(
        app_config_module,
        "_legacy_config_candidates",
        lambda: (),
    )
    _reset_singletons()
    yield tmp_path
    _reset_singletons()


def test_get_app_config_follows_explicit_reload_without_ambient(isolated_project: Path) -> None:
    custom = isolated_project / "custom" / "config.yaml"
    custom.parent.mkdir()
    _write_config(custom, model_name="custom-model")

    reload_app_config(str(custom))
    cfg = get_app_config()
    assert _model_names(cfg) == ["custom-model"]


def test_client_config_path_overrides_sibling_default(isolated_project: Path) -> None:
    _write_config(isolated_project / "config.yaml", model_name="default-model")
    custom = isolated_project / "custom.yaml"
    _write_config(custom, model_name="custom-model")

    client = SinopharmClient(config_path=str(custom))
    assert _model_names(client._app_config) == ["custom-model"]
    assert _model_names(get_app_config()) == ["custom-model"]


def test_client_config_path_works_with_no_default_config(isolated_project: Path) -> None:
    custom = isolated_project / "only-custom.yaml"
    _write_config(custom, model_name="custom-model")

    client = SinopharmClient(config_path=str(custom))
    assert _model_names(client._app_config) == ["custom-model"]
    assert _model_names(get_app_config()) == ["custom-model"]


def test_explicit_pin_revalidates_edits_and_clears_on_reset(isolated_project: Path) -> None:
    custom = isolated_project / "pinned.yaml"
    _write_config(custom, model_name="first-model")
    reload_app_config(str(custom))
    assert _model_names(get_app_config()) == ["first-model"]

    _write_config(custom, model_name="edited-model")
    assert _model_names(get_app_config()) == ["edited-model"]

    other = isolated_project / "other.yaml"
    _write_config(other, model_name="other-model")
    reload_app_config(str(other))
    assert _model_names(get_app_config()) == ["other-model"]
    assert app_config_module._app_config_source == str(other)

    # 重新装入失败保留了前一个接头。
    missing = isolated_project / "missing.yaml"
    with pytest.raises(FileNotFoundError):
        reload_app_config(str(missing))
    assert app_config_module._app_config_source == str(other)
    assert _model_names(get_app_config()) == ["other-model"]

    # 无参数重装清除了被指针( 此处失败: 没有环境文件)。
    with pytest.raises(FileNotFoundError):
        reload_app_config()
    assert app_config_module._app_config_source is None

    # 后取回平平，再重设清。
    reload_app_config(str(custom))
    assert app_config_module._app_config_source == str(custom)
    reset_app_config()
    assert app_config_module._app_config_source is None

    # set_app_config 清出出出针。
    reload_app_config(str(custom))
    injected = AppConfig.from_file(str(custom))
    set_app_config(injected)
    assert app_config_module._app_config_source is None
    assert get_app_config() is injected


@pytest.mark.parametrize("entrypoint", ["reload", "client"])
@pytest.mark.parametrize("has_decoy", [False, True])
def test_relative_explicit_pin_survives_working_directory_changes(isolated_project: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: str, has_decoy: bool) -> None:
    custom = isolated_project / "custom" / "config.yaml"
    custom.parent.mkdir()
    _write_config(custom, model_name="original-model")
    elsewhere = isolated_project / "elsewhere"
    elsewhere.mkdir()
    if has_decoy:
        decoy = elsewhere / "custom" / "config.yaml"
        decoy.parent.mkdir()
        _write_config(decoy, model_name="decoy-model")
    monkeypatch.chdir(isolated_project)
    if entrypoint == "client":
        SinopharmClient(config_path="custom/config.yaml")
    else:
        reload_app_config("custom/config.yaml")

    monkeypatch.chdir(elsewhere)

    assert _model_names(get_app_config()) == ["original-model"]
    assert app_config_module._app_config_source == str(custom)
    _write_config(custom, model_name="edited-model")
    assert _model_names(get_app_config()) == ["edited-model"]


@pytest.mark.parametrize("operation", ["get", "explicit-reload", "ambient-reload", "reset", "set"])
def test_explicit_reload_publishes_cache_and_pin_atomically(isolated_project: Path, monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    ambient = isolated_project / "config.yaml"
    first = isolated_project / "first.yaml"
    second = isolated_project / "second.yaml"
    third = isolated_project / "third.yaml"
    for path, name in [(ambient, "ambient-model"), (first, "first-model"), (second, "second-model"), (third, "third-model")]:
        _write_config(path, model_name=name)
    injected = AppConfig.from_file(str(third))
    reload_app_config(str(first))

    published = threading.Event()
    release = threading.Event()
    contender_reached = threading.Event()
    roles = threading.local()
    original_load = app_config_module._load_and_cache_app_config
    original_lock = getattr(app_config_module, "_app_config_lock", threading.RLock())

    class ObservedLock:
        def __enter__(self):
            if getattr(roles, "value", None) == "contender":
                contender_reached.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    def pause_after_cache_load(*args, **kwargs):
        loaded = original_load(*args, **kwargs)
        if getattr(roles, "value", None) == "writer":
            published.set()
            assert release.wait(10), "writer was not released"
        return loaded

    def writer():
        roles.value = "writer"
        return reload_app_config(str(second))

    def contender():
        roles.value = "contender"
        try:
            if operation == "get":
                return get_app_config()
            if operation == "explicit-reload":
                return reload_app_config(str(third))
            if operation == "ambient-reload":
                return reload_app_config()
            if operation == "reset":
                return reset_app_config()
            return set_app_config(injected)
        finally:
            # 无固定操作完成时没有批判的段。 注意这个
            # 边界，所以测试复制了比赛时没有计时睡眠。
            contender_reached.set()

    monkeypatch.setattr(app_config_module, "_load_and_cache_app_config", pause_after_cache_load)
    monkeypatch.setattr(app_config_module, "_app_config_lock", ObservedLock(), raising=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_writer = pool.submit(writer)
        try:
            assert published.wait(10), "writer did not publish its cache"
            pending_contender = pool.submit(contender)
            assert contender_reached.wait(10), "contender did not reach the cache operation"
        finally:
            release.set()
        assert _model_names(pending_writer.result(timeout=10)) == ["second-model"]
        contender_result = pending_contender.result(timeout=10)

    expected_source = {"get": str(second), "explicit-reload": str(third)}.get(operation)
    assert app_config_module._app_config_source == expected_source
    if operation == "get":
        assert _model_names(contender_result) == ["second-model"]
    if operation == "set":
        assert get_app_config() is injected
    if operation == "reset":
        assert app_config_module._app_config is None
    expected_model = {
        "get": "second-model",
        "explicit-reload": "third-model",
        "ambient-reload": "ambient-model",
        "reset": "ambient-model",
        "set": "third-model",
    }[operation]
    if operation != "reset":
        assert _model_names(app_config_module._app_config) == [expected_model]
    assert _model_names(get_app_config()) == [expected_model]
