"""Tests for lead agent runtime model resolution behavior."""

from __future__ import annotations

import asyncio
import inspect
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, create_autospec

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

from sinopharm.agents.lead_agent import agent as lead_agent_module
from sinopharm.agents.middlewares import summarization_middleware as summarization_middleware_module
from sinopharm.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware
from sinopharm.agents.middlewares.subagent_limit_middleware import SubagentLimitMiddleware
from sinopharm.agents.middlewares.view_image_middleware import ViewImageMiddleware
from sinopharm.agents.thread_state import DeltaThreadState, ThreadState
from sinopharm.config.agents_config import AgentConfig
from sinopharm.config.app_config import AppConfig
from sinopharm.config.extensions_config import ExtensionsConfig
from sinopharm.config.loop_detection_config import LoopDetectionConfig
from sinopharm.config.memory_config import MemoryConfig
from sinopharm.config.model_config import ModelConfig
from sinopharm.config.sandbox_config import SandboxConfig
from sinopharm.config.subagents_config import SubagentsAppConfig
from sinopharm.config.summarization_config import SummarizationConfig
from sinopharm.constants import HR_DATABASE_READER_KEY
from sinopharm.runtime.checkpoint_mode import INTERNAL_CHECKPOINT_MODE_KEY
from sinopharm.skills.types import Skill, SkillCategory


def _make_app_config(models: list[ModelConfig], loop_detection: LoopDetectionConfig | None = None) -> AppConfig:
    return AppConfig(
        models=models,
        sandbox=SandboxConfig(use="sinopharm.sandbox.local:LocalSandboxProvider"),
        loop_detection=loop_detection or LoopDetectionConfig(),
    )


def _make_model(name: str, *, supports_thinking: bool) -> ModelConfig:
    return ModelConfig(
        name=name,
        display_name=name,
        description=None,
        use="langchain_openai:ChatOpenAI",
        model=name,
        supports_thinking=supports_thinking,
        supports_vision=False,
    )


@pytest.fixture
def model_control_assembly(monkeypatch):
    import sinopharm.models.selection as selection
    import sinopharm.tools as tools

    app_config = _make_app_config([_make_model(name, supports_thinking=False) for name in ("default", "chosen")])
    strict = MagicMock()
    fallback = MagicMock(side_effect=lambda name, **kwargs: name)
    model_factory = MagicMock(return_value=object())
    monkeypatch.setattr(selection, "authorize_selected_model", strict)
    monkeypatch.setattr(lead_agent_module, "_authorize_model_name", fallback)
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", lambda **kwargs: "system prompt")
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [])
    monkeypatch.setattr(lead_agent_module, "create_chat_model", model_factory)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    monkeypatch.setattr(tools, "get_available_tools", lambda **kwargs: [])
    return app_config, strict, fallback, model_factory


@pytest.mark.parametrize("requested,selected,reason", [("default", "chosen", "same model_name"), (None, "default", "same model_name"), ("missing", "missing", "not configured")])
def test_assembly_rejects_invalid_explicit_model_selection(model_control_assembly, requested, selected, reason):
    app_config, strict, fallback, model_factory = model_control_assembly
    with pytest.raises(ValueError, match=reason):
        lead_agent_module._make_lead_agent({"context": {"model_name": requested, "model_selection_requested": selected}}, app_config=app_config)
    strict.assert_not_called()
    fallback.assert_not_called()
    model_factory.assert_not_called()


@pytest.mark.parametrize("denied", [False, True])
def test_assembly_explicit_model_never_uses_default_fallback(model_control_assembly, denied):
    app_config, strict, fallback, model_factory = model_control_assembly
    if denied:
        strict.side_effect = ValueError("Model use denied")
        with pytest.raises(ValueError, match="Model use denied"):
            lead_agent_module._make_lead_agent({"context": {"model_name": "chosen", "model_selection_requested": "chosen"}}, app_config=app_config)
        model_factory.assert_not_called()
    else:
        lead_agent_module._make_lead_agent({"context": {"model_name": "chosen", "model_selection_requested": "chosen"}}, app_config=app_config)
        assert model_factory.call_args.kwargs["name"] == "chosen"
    assert strict.call_args.args == ("chosen",)
    fallback.assert_not_called()


@pytest.mark.parametrize("enabled", [False, True])
def test_assembly_child_selection_requires_enabled_subagents(model_control_assembly, enabled):
    app_config, strict, fallback, model_factory = model_control_assembly
    config = {"context": {"subagent_enabled": enabled, "subagent_model_name": "chosen"}}
    if enabled:
        lead_agent_module._make_lead_agent(config, app_config=app_config)
        assert strict.call_args.args == ("chosen",)
        assert model_factory.call_args.kwargs["name"] == "default"
    else:
        with pytest.raises(ValueError, match="requires enabled subagents"):
            lead_agent_module._make_lead_agent(config, app_config=app_config)
        strict.assert_not_called()
    assert fallback.call_args.args == ("default",)


class ConfiguredGuardMiddleware(AgentMiddleware):
    pass


class ConfiguredAuditMiddleware(AgentMiddleware):
    pass


class ConfiguredInitFailureMiddleware(AgentMiddleware):
    def __init__(self) -> None:
        raise RuntimeError("configured middleware init failed")


class ConfiguredNonMiddleware:
    pass


def test_make_lead_agent_signature_matches_langgraph_server_factory_abi():
    assert list(inspect.signature(lead_agent_module.make_lead_agent).parameters) == ["config"]


@pytest.mark.parametrize(
    ("reader", "is_subagent", "is_bootstrap", "expected"),
    [
        (None, False, False, False),
        ({"allowed_ids": ["other-thread"]}, False, False, False),
        (lambda: None, False, False, True),
        (lambda: None, True, False, False),
        (lambda: None, False, True, False),
    ],
)
def test_lead_conversation_tool_requires_callable_host_reader(monkeypatch, reader, is_subagent, is_bootstrap, expected):
    import sinopharm.tools as tools_module

    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    get_available_tools = MagicMock(return_value=[])
    monkeypatch.setattr(tools_module, "get_available_tools", get_available_tools)
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", lambda **kwargs: "system prompt")
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [])

    lead_agent_module._make_lead_agent(
        {"context": {"__conversation_reader": reader, "is_subagent": is_subagent, "is_bootstrap": is_bootstrap}},
        app_config=app_config,
    )

    kwargs = get_available_tools.call_args.kwargs
    if is_bootstrap:
        assert "include_conversation_reader" not in kwargs
    else:
        assert kwargs["include_conversation_reader"] is expected


def test_make_lead_agent_uses_server_auth_identity_for_all_user_scoped_inputs(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    captured: dict[str, object] = {}

    import sinopharm.tools as tools_module

    def _load_agent_config(name, *, user_id=None):
        captured["agent_config_user_id"] = user_id
        return AgentConfig(name=name)

    def _load_skills(available_skills, *, app_config, user_id=None):
        captured["skills_user_id"] = user_id
        return []

    def _build_middlewares(config, model_name, agent_name=None, **kwargs):
        captured["middleware_user_id"] = kwargs.get("user_id")
        return []

    def _apply_prompt_template(**kwargs):
        captured["prompt_user_id"] = kwargs.get("user_id")
        return "system prompt"

    monkeypatch.setattr(lead_agent_module, "load_agent_config", _load_agent_config)
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", _load_skills)
    monkeypatch.setattr(lead_agent_module, "build_middlewares", _build_middlewares)
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", _apply_prompt_template)
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [])
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])

    lead_agent_module._make_lead_agent(
        {
            "configurable": {
                "agent_name": "researcher",
                "langgraph_auth_user_id": "authenticated-user",
                "user_id": "spoofed-configurable-user",
            },
            "context": {
                "user_id": "spoofed-context-user",
            },
        },
        app_config=app_config,
    )

    assert captured == {
        "agent_config_user_id": "authenticated-user",
        "skills_user_id": "authenticated-user",
        "middleware_user_id": "authenticated-user",
        "prompt_user_id": "authenticated-user",
    }


def test_make_lead_agent_applies_custom_agent_memory_opt_out(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    app_config.memory = MemoryConfig(enabled=True, mode="tool")
    captured: dict[str, object] = {"memory_tool_appends": 0}

    import sinopharm.tools as tools_module

    monkeypatch.setattr(
        lead_agent_module,
        "load_agent_config",
        lambda name, *, user_id=None: AgentConfig(name=name, memory_enabled=False),
    )
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda available_skills, *, app_config, user_id=None: [])

    def _build_middlewares(*args, **kwargs):
        captured["middleware_memory_enabled"] = kwargs.get("memory_enabled")
        return []

    def _apply_prompt_template(**kwargs):
        captured["prompt_memory_enabled"] = kwargs.get("memory_enabled")
        return "system prompt"

    def _append_memory_tools(_tools):
        captured["memory_tool_appends"] = int(captured["memory_tool_appends"]) + 1

    monkeypatch.setattr(lead_agent_module, "build_middlewares", _build_middlewares)
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", _apply_prompt_template)
    monkeypatch.setattr(lead_agent_module, "_append_memory_tools_without_name_conflicts", _append_memory_tools)
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [])
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])

    lead_agent_module._make_lead_agent(
        {"configurable": {"agent_name": "stateless-worker"}},
        app_config=app_config,
    )

    assert captured == {
        "memory_tool_appends": 0,
        "middleware_memory_enabled": False,
        "prompt_memory_enabled": False,
    }


def test_make_lead_agent_scopes_bootstrap_middlewares_to_custom_agent(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    middleware_calls: list[dict[str, object]] = []
    prompt_calls: list[dict[str, object]] = []

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda *args, **kwargs: middleware_calls.append(kwargs) or [])
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", lambda **kwargs: prompt_calls.append(kwargs) or "system prompt")
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [])
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])

    lead_agent_module._make_lead_agent(
        {"configurable": {"agent_name": "game", "is_bootstrap": True}},
        app_config=app_config,
    )

    assert len(middleware_calls) == 1
    assert middleware_calls[0]["agent_name"] == "game"
    assert middleware_calls[0]["available_skills"] == {"bootstrap"}
    assert middleware_calls[0]["owns_agent_skill_projection"] is False
    assert len(prompt_calls) == 1


@pytest.mark.parametrize(("bootstrap", "draft"), [(True, True), (True, False), (False, True)])
def test_web_agent_draft_has_no_tools_and_preserves_legacy_bootstrap(model_control_assembly, bootstrap, draft):
    app_config, _, _, model_factory = model_control_assembly
    graph = lead_agent_module._make_lead_agent(
        {"context": {"is_bootstrap": bootstrap, "bootstrap_draft": draft}},
        app_config=app_config,
    )

    assert model_factory.call_args.kwargs["attach_tracing"] is False
    if bootstrap and draft:
        assert graph["system_prompt"] == lead_agent_module.AGENT_DRAFT_PROMPT
        assert graph["state_schema"] is ThreadState
        assert graph["tools"] == []
        assert any(type(item).__name__ == "InputSanitizationMiddleware" for item in graph["middleware"])
        assert all(not getattr(middleware, "tools", []) for middleware in graph["middleware"])
    else:
        assert graph["system_prompt"] == "system prompt"
        assert [tool.name for tool in graph["tools"]] == (["setup_agent"] if bootstrap else [])


def test_make_lead_agent_attaches_tracing_callbacks_at_graph_root(monkeypatch):
    """Regression guard: tracing handlers must be appended to
    ``config["callbacks"]`` (graph invocation root), and every in-graph
    ``create_chat_model`` call must pass ``attach_tracing=False``.

    Catches future contributors who forget the flag when adding new
    in-graph model creation, which would silently produce duplicate
    spans and break Langfuse session/user propagation.
    """
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    sentinel_handler = object()
    monkeypatch.setattr(lead_agent_module, "build_tracing_callbacks", lambda: [sentinel_handler])

    seen_attach_tracing: list[bool] = []

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        seen_attach_tracing.append(attach_tracing)
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    config: dict = {"configurable": {"model_name": "safe-model"}}
    lead_agent_module._make_lead_agent(config, app_config=app_config)

    # Handler必须降落在图上引用的配置，所以Langfuse CallbackHandler
    # 大火 ``on_chain_start(parent_run_id=None)``
    # 和向上传播 ``session_id`` / ``user_id``.
    assert sentinel_handler in (config.get("callbacks") or []), "build_tracing_callbacks output must be appended to config['callbacks']"

    # 每一次内调 create_chat_model
    # 必须选择退出模型级追踪，以避免重复跨度。
    assert seen_attach_tracing, "_make_lead_agent did not call create_chat_model"
    assert all(flag is False for flag in seen_attach_tracing), f"in-graph create_chat_model must pass attach_tracing=False; got {seen_attach_tracing}"


def test_internal_make_lead_agent_uses_explicit_app_config(monkeypatch):
    app_config = _make_app_config([_make_model("explicit-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    def _raise_get_app_config():
        raise AssertionError("ambient get_app_config() must not be used when app_config is explicit")

    monkeypatch.setattr(lead_agent_module, "get_app_config", _raise_get_app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["name"] = name
        captured["app_config"] = app_config
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module._make_lead_agent(
        {"configurable": {"model_name": "explicit-model"}},
        app_config=app_config,
    )

    assert captured == {
        "name": "explicit-model",
        "app_config": app_config,
    }
    assert result["model"] is not None


@pytest.mark.parametrize(
    ("runtime_options", "expected_effort"),
    [
        pytest.param({}, "high", id="request-leaves-effort-unset"),
        pytest.param({"reasoning_effort": "low"}, "low", id="request-chooses-effort"),
    ],
)
def test_internal_make_lead_agent_builds_model_whose_profile_sets_reasoning_effort(monkeypatch, runtime_options, expected_effort):
    """The regular lead-agent build forwards ``reasoning_effort`` even when it is
    None, so the real factory must merge it with a profile-level value instead of
    handing the constructor the keyword twice (which raised ``TypeError``)."""
    model = ModelConfig(
        name="effort-model",
        display_name="effort-model",
        description=None,
        use="langchain_openai:ChatOpenAI",
        model="effort-model",
        api_key="test-key",
        reasoning_effort="high",
        supports_thinking=False,
        supports_reasoning_effort=True,
        supports_vision=False,
    )
    app_config = _make_app_config([model])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module._make_lead_agent(
        {"configurable": {"model_name": "effort-model", **runtime_options}},
        app_config=app_config,
    )

    assert result["model"].reasoning_effort == expected_effort


@pytest.mark.parametrize("is_bootstrap", [False, True])
def test_internal_make_lead_agent_selects_and_normalizes_delta_state(monkeypatch, is_bootstrap):
    app_config = _make_app_config([_make_model("delta-model", supports_thinking=False)])
    middleware = ViewImageMiddleware()
    original_schema = middleware.state_schema

    import sinopharm.tools as tools_module

    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(
        lead_agent_module,
        "build_middlewares",
        lambda config, model_name, agent_name=None, **kwargs: [middleware],
    )
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module._make_lead_agent(
        {
            "configurable": {
                "model_name": "delta-model",
                "is_bootstrap": is_bootstrap,
                INTERNAL_CHECKPOINT_MODE_KEY: "delta",
            }
        },
        app_config=app_config,
    )

    assert result["state_schema"] is DeltaThreadState
    assert result["middleware"][0] is not middleware
    assert middleware.state_schema is original_schema


def test_internal_make_lead_agent_does_not_take_mode_from_runtime_context(monkeypatch):
    app_config = _make_app_config([_make_model("full-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "_load_enabled_available_skills", lambda *args, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module._make_lead_agent(
        {
            "configurable": {
                "model_name": "full-model",
                INTERNAL_CHECKPOINT_MODE_KEY: "full",
            },
            "context": {INTERNAL_CHECKPOINT_MODE_KEY: "delta"},
        },
        app_config=app_config,
    )

    assert result["state_schema"] is ThreadState


def test_public_make_lead_agent_does_not_take_mode_from_runtime_context(monkeypatch):
    from sinopharm.runtime import checkpoint_mode

    app_config = _make_app_config([_make_model("full-model", supports_thinking=False)])
    captured: dict[str, object] = {}

    monkeypatch.setattr(checkpoint_mode, "_frozen_checkpoint_channel_mode", None)

    def _capture(config, *, app_config):
        captured["config"] = config
        captured["app_config"] = app_config
        return lead_agent_module.LeadAgentAssembly(graph=object(), descriptor=object())

    monkeypatch.setattr(lead_agent_module, "_assemble_lead_agent", _capture)
    config = {
        "configurable": {"model_name": "full-model"},
        "context": {
            "app_config": app_config,
            INTERNAL_CHECKPOINT_MODE_KEY: "delta",
        },
    }

    lead_agent_module.make_lead_agent(config)

    assert config["configurable"][INTERNAL_CHECKPOINT_MODE_KEY] == "full"
    assert captured["app_config"] is app_config


def test_make_lead_agent_uses_runtime_app_config_from_context_without_global_read(monkeypatch):
    app_config = _make_app_config([_make_model("context-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    def _raise_get_app_config():
        raise AssertionError("ambient get_app_config() must not be used when runtime context already carries app_config")

    monkeypatch.setattr(lead_agent_module, "get_app_config", _raise_get_app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["name"] = name
        captured["app_config"] = app_config
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module.make_lead_agent(
        {
            "context": {
                "model_name": "context-model",
                "app_config": app_config,
            }
        }
    )

    assert captured == {
        "name": "context-model",
        "app_config": app_config,
    }
    assert result["model"] is not None


def test_resolve_model_name_falls_back_to_default(monkeypatch, caplog):
    app_config = _make_app_config(
        [
            _make_model("default-model", supports_thinking=False),
            _make_model("other-model", supports_thinking=True),
        ]
    )

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)

    with caplog.at_level("WARNING"):
        resolved = lead_agent_module._resolve_model_name("missing-model")

    assert resolved == "default-model"
    assert "fallback to default model 'default-model'" in caplog.text


def test_resolve_model_name_uses_default_when_none(monkeypatch):
    app_config = _make_app_config(
        [
            _make_model("default-model", supports_thinking=False),
            _make_model("other-model", supports_thinking=True),
        ]
    )

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)

    resolved = lead_agent_module._resolve_model_name(None)

    assert resolved == "default-model"


def test_resolve_model_name_raises_when_no_models_configured(monkeypatch):
    app_config = _make_app_config([])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)

    with pytest.raises(
        ValueError,
        match="No chat models are configured",
    ):
        lead_agent_module._resolve_model_name("missing-model")


def test_make_lead_agent_disables_thinking_when_model_does_not_support_it(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["name"] = name
        captured["thinking_enabled"] = thinking_enabled
        captured["reasoning_effort"] = reasoning_effort
        captured["app_config"] = app_config
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module.make_lead_agent(
        {
            "configurable": {
                "model_name": "safe-model",
                "thinking_enabled": True,
                "is_plan_mode": False,
                "subagent_enabled": False,
            }
        }
    )

    assert captured["name"] == "safe-model"
    assert captured["thinking_enabled"] is False
    assert captured["app_config"] is app_config
    assert result["model"] is not None


def test_make_lead_agent_reads_runtime_options_from_context(monkeypatch):
    app_config = _make_app_config(
        [
            _make_model("default-model", supports_thinking=False),
            _make_model("context-model", supports_thinking=True),
        ]
    )

    import sinopharm.tools as tools_module

    get_available_tools = MagicMock(return_value=[])
    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", get_available_tools)
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["name"] = name
        captured["thinking_enabled"] = thinking_enabled
        captured["reasoning_effort"] = reasoning_effort
        captured["app_config"] = app_config
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module.make_lead_agent(
        {
            "context": {
                "model_name": "context-model",
                "thinking_enabled": False,
                "reasoning_effort": "high",
                "is_plan_mode": True,
                "subagent_enabled": True,
                "max_concurrent_subagents": 7,
            }
        }
    )

    assert captured == {
        "name": "context-model",
        "thinking_enabled": False,
        "reasoning_effort": "high",
        "app_config": app_config,
    }
    get_available_tools.assert_called_once_with(model_name="context-model", groups=None, subagent_enabled=True, mcp_plugins=None, include_conversation_reader=False, app_config=app_config, chat_model=result["model"])
    assert result["model"] is not None


@pytest.mark.parametrize("is_bootstrap", [False, True])
def test_make_lead_agent_filters_clarification_tool_for_non_interactive_runs(monkeypatch, is_bootstrap):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    def _named_tool(name: str):
        tool = MagicMock()
        tool.name = name
        return tool

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(
        tools_module,
        "get_available_tools",
        lambda **kwargs: [_named_tool("ask_clarification"), _named_tool("bash")],
    )
    captured_prompt_policy = {}
    monkeypatch.setattr(lead_agent_module, "build_middlewares", create_autospec(lead_agent_module.build_middlewares, return_value=[]))

    def _capture_prompt_policy(**kwargs):
        captured_prompt_policy["policy"] = kwargs["interaction_policy"]
        return "prompt"

    monkeypatch.setattr(
        lead_agent_module,
        "apply_prompt_template",
        _capture_prompt_policy,
    )
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    result = lead_agent_module.make_lead_agent(
        {
            "context": {
                "model_name": "safe-model",
                "thinking_enabled": False,
                "subagent_enabled": False,
                "non_interactive": True,
                "is_bootstrap": is_bootstrap,
            }
        }
    )

    assert [tool.name for tool in result["tools"]] == (["bash", "setup_agent"] if is_bootstrap else ["bash"])
    assert captured_prompt_policy["policy"].mode.value == "scheduled"


def test_make_lead_agent_rejects_invalid_bootstrap_agent_name(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)

    with pytest.raises(ValueError, match="Invalid agent name"):
        lead_agent_module.make_lead_agent(
            {
                "configurable": {
                    "model_name": "safe-model",
                    "thinking_enabled": False,
                    "is_plan_mode": False,
                    "subagent_enabled": False,
                    "is_bootstrap": True,
                    "agent_name": "../../../tmp/evil",
                }
            }
        )


def test_build_middlewares_uses_resolved_model_name_for_vision(monkeypatch):
    app_config = _make_app_config(
        [
            _make_model("stale-model", supports_thinking=False),
            ModelConfig(
                name="vision-model",
                display_name="vision-model",
                description=None,
                use="langchain_openai:ChatOpenAI",
                model="vision-model",
                supports_thinking=False,
                supports_vision=True,
            ),
        ]
    )

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"model_name": "stale-model", "is_plan_mode": False, "subagent_enabled": False}},
        model_name="vision-model",
        custom_middlewares=[MagicMock()],
        app_config=app_config,
    )

    assert any(isinstance(m, lead_agent_module.ViewImageMiddleware) for m in middlewares)
    # 校验自定义中间软件的注入正确。
    # 借助此测试默认的安全配置，尾部顺序为:
    #   ...,"风俗"," TerminalResponseMiddleware ","
    #   ModelLengthFinishReasonMiddleware "," SafetyFinishReasonMiddleware
    #   "," ClarificationMiddleware ","故"风俗"模拟以"索引"为单位相接。
    assert len(middlewares) > 0 and isinstance(middlewares[-5], MagicMock)

    from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware
    from sinopharm.agents.middlewares.model_length_finish_reason_middleware import ModelLengthFinishReasonMiddleware
    from sinopharm.agents.middlewares.safety_finish_reason_middleware import SafetyFinishReasonMiddleware
    from sinopharm.agents.middlewares.terminal_response_middleware import TerminalResponseMiddleware

    assert isinstance(middlewares[-4], TerminalResponseMiddleware)
    assert isinstance(middlewares[-3], ModelLengthFinishReasonMiddleware)
    assert isinstance(middlewares[-2], SafetyFinishReasonMiddleware)
    assert isinstance(middlewares[-1], ClarificationMiddleware)


def test_build_middlewares_custom_agent_memory_opt_out_keeps_dynamic_date_only(monkeypatch):
    from sinopharm.agents.middlewares.dynamic_context_middleware import DynamicContextMiddleware
    from sinopharm.agents.middlewares.memory_middleware import MemoryMiddleware

    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    summarization_kwargs: dict[str, object] = {}
    monkeypatch.setattr(
        lead_agent_module,
        "_create_summarization_middleware",
        lambda **kwargs: summarization_kwargs.update(kwargs) or None,
    )
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        agent_name="stateless-worker",
        memory_enabled=False,
        app_config=app_config,
    )

    dynamic_context = next(middleware for middleware in middlewares if isinstance(middleware, DynamicContextMiddleware))
    assert dynamic_context._memory_enabled is False
    assert summarization_kwargs["skip_memory_flush"] is True
    assert not any(isinstance(middleware, MemoryMiddleware) for middleware in middlewares)


def test_build_middlewares_prefers_startup_execution_capacity_after_reload(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    app_config.subagent_runtime.max_running = 12
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {
            "configurable": {
                "model_name": "safe-model",
                "is_plan_mode": False,
                "subagent_enabled": True,
                "max_concurrent_subagents": 10,
            }
        },
        model_name="safe-model",
        app_config=app_config,
        subagent_execution_capacity=3,
    )

    limiter = next(middleware for middleware in middlewares if isinstance(middleware, lead_agent_module.SubagentLimitMiddleware))
    assert limiter.max_concurrent == 3


def test_build_middlewares_passes_explicit_app_config_to_shared_factory(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    captured: dict[str, object] = {}

    def _raise_get_app_config():
        raise AssertionError("ambient get_app_config() must not be used when app_config is explicit")

    provider = object()

    def _fake_build_lead_runtime_middlewares(*, app_config, lazy_init, authorization_provider):
        captured["app_config"] = app_config
        captured["lazy_init"] = lazy_init
        captured["authorization_provider"] = authorization_provider
        return ["base-middleware"]

    monkeypatch.setattr(lead_agent_module, "get_app_config", _raise_get_app_config)
    monkeypatch.setattr(
        lead_agent_module,
        "build_lead_runtime_middlewares",
        _fake_build_lead_runtime_middlewares,
    )
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)
    monkeypatch.setattr(
        lead_agent_module,
        "TitleMiddleware",
        lambda *, app_config, extensions: captured.setdefault("title_app_config", app_config) or "title-middleware",
    )
    monkeypatch.setattr(
        lead_agent_module,
        "MemoryMiddleware",
        lambda agent_name=None, *, memory_config, pii_redaction_config=None: captured.setdefault("memory_config", memory_config) or "memory-middleware",
    )

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        app_config=app_config,
        authorization_provider=provider,
    )

    assert captured == {
        "app_config": app_config,
        "lazy_init": True,
        "authorization_provider": provider,
        "title_app_config": app_config,
        "memory_config": app_config.memory,
    }
    assert middlewares[0] == "base-middleware"


def test_build_middlewares_passes_run_model_name_to_summarization(monkeypatch):
    """The resolved run model (e.g. a custom agent's model, distinct from models[0])
    is threaded into the summarization factory, so null-model compaction summarizes
    with it rather than config.models[0]. Production-shaped: the model reaches the
    factory as an argument, not via runtime.context."""
    app_config = _make_app_config(
        [
            _make_model("default-model", supports_thinking=False),
            _make_model("custom-agent-model", supports_thinking=False),
        ]
    )
    captured: dict[str, object] = {}

    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init: ["base-middleware"])
    monkeypatch.setattr(
        lead_agent_module,
        "_create_summarization_middleware",
        lambda **kwargs: captured.update(kwargs) or None,
    )
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)
    monkeypatch.setattr(lead_agent_module, "TitleMiddleware", lambda *, app_config, extensions: "title-middleware")
    monkeypatch.setattr(lead_agent_module, "MemoryMiddleware", lambda agent_name=None, *, memory_config, pii_redaction_config=None: "memory-middleware")

    lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="custom-agent-model",
        app_config=app_config,
    )

    assert captured["run_model_name"] == "custom-agent-model"


def test_build_middlewares_orders_skill_activation_before_durable_context(monkeypatch):
    from sinopharm.agents.middlewares.durable_context_middleware import DurableContextMiddleware
    from sinopharm.agents.middlewares.skill_activation_middleware import SkillActivationMiddleware

    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        app_config=app_config,
    )

    activation_idx = next(i for i, middleware in enumerate(middlewares) if isinstance(middleware, SkillActivationMiddleware))
    durable_idx = next(i for i, middleware in enumerate(middlewares) if isinstance(middleware, DurableContextMiddleware))
    assert durable_idx == activation_idx + 1


def test_build_middlewares_places_mcp_routing_before_deferred_filter(monkeypatch):
    from sinopharm.agents.middlewares.deferred_tool_filter_middleware import DeferredToolFilterMiddleware
    from sinopharm.agents.middlewares.mcp_routing_middleware import McpRoutingMiddleware
    from sinopharm.agents.middlewares.tool_promotion_audit_middleware import DeferredToolPromotionAuditMiddleware
    from sinopharm.tools.builtins.tool_search import DeferredToolSetup

    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)], loop_detection=LoopDetectionConfig(enabled=False))
    routing = McpRoutingMiddleware({"mcp_thing": {"priority": 100, "keywords": ["orders"]}}, "hash123", 3)
    setup = DeferredToolSetup(object(), frozenset({"mcp_thing"}), "hash123")

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        app_config=app_config,
        deferred_setup=setup,
        mcp_routing_middleware=routing,
    )

    routing_idx = next(i for i, middleware in enumerate(middlewares) if isinstance(middleware, McpRoutingMiddleware))
    filter_idx = next(i for i, middleware in enumerate(middlewares) if isinstance(middleware, DeferredToolFilterMiddleware))
    audit_idx = next(i for i, middleware in enumerate(middlewares) if isinstance(middleware, DeferredToolPromotionAuditMiddleware))
    assert routing_idx < filter_idx
    assert audit_idx < filter_idx


def test_build_middlewares_uses_loop_detection_config(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(
            warn_threshold=7,
            hard_limit=9,
            window_size=30,
            max_tracked_threads=40,
            tool_freq_warn=50,
            tool_freq_hard_limit=60,
        ),
    )

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        app_config=app_config,
    )

    loop_detection = next(m for m in middlewares if isinstance(m, LoopDetectionMiddleware))
    assert loop_detection.warn_threshold == 7
    assert loop_detection.hard_limit == 9
    assert loop_detection.window_size == 30
    assert loop_detection.max_tracked_threads == 40
    assert loop_detection.tool_freq_warn == 50
    assert loop_detection.tool_freq_hard_limit == 60


def test_build_middlewares_omits_loop_detection_when_disabled(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        app_config=app_config,
    )

    assert not any(isinstance(m, LoopDetectionMiddleware) for m in middlewares)


def test_build_middlewares_injects_configured_extension_middlewares(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.extensions = ExtensionsConfig(
        middlewares=[
            f"{__name__}:ConfiguredGuardMiddleware",
            f"{__name__}:ConfiguredAuditMiddleware",
        ]
    )
    manual_middleware = MagicMock()

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
        model_name="safe-model",
        custom_middlewares=[manual_middleware],
        app_config=app_config,
    )

    middleware_types = [type(m).__name__ for m in middlewares]
    assert middleware_types[-6:] == [
        "ConfiguredGuardMiddleware",
        "ConfiguredAuditMiddleware",
        "TerminalResponseMiddleware",
        "ModelLengthFinishReasonMiddleware",
        "SafetyFinishReasonMiddleware",
        "ClarificationMiddleware",
    ]
    assert middlewares[middleware_types.index("ConfiguredGuardMiddleware") - 1] is manual_middleware


def test_build_middlewares_passes_subagent_total_limit_from_app_config(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.subagents = SubagentsAppConfig(max_total_per_run=7)

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {"configurable": {"is_plan_mode": False, "subagent_enabled": True, "max_concurrent_subagents": 3}},
        model_name="safe-model",
        app_config=app_config,
    )

    limit = next(m for m in middlewares if isinstance(m, SubagentLimitMiddleware))
    assert limit.max_concurrent == 3
    assert limit.max_total == 7


def test_build_middlewares_allows_runtime_subagent_total_limit_override(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.subagents = SubagentsAppConfig(max_total_per_run=7)

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {
            "configurable": {
                "is_plan_mode": False,
                "subagent_enabled": True,
                "max_concurrent_subagents": 3,
                "max_total_subagents": 5,
            }
        },
        model_name="safe-model",
        app_config=app_config,
    )

    limit = next(m for m in middlewares if isinstance(m, SubagentLimitMiddleware))
    assert limit.max_total == 5


def test_build_middlewares_falls_back_to_app_config_for_null_subagent_total_limit(monkeypatch):
    # API 客户端可能发送 ``"max_total_subagents": null``;键已存在，
    # 因此 ``dict.get(key, default)`` 单是将 ``None`` 手交给中件。
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.subagents = SubagentsAppConfig(max_total_per_run=7)

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    middlewares = lead_agent_module.build_middlewares(
        {
            "configurable": {
                "is_plan_mode": False,
                "subagent_enabled": True,
                "max_total_subagents": None,
            }
        },
        model_name="safe-model",
        app_config=app_config,
    )

    limit = next(m for m in middlewares if isinstance(m, SubagentLimitMiddleware))
    assert limit.max_total == 7


def test_make_lead_agent_falls_back_to_app_config_for_null_subagent_total_limit(monkeypatch):
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    app_config.subagents = SubagentsAppConfig(max_total_per_run=7)

    import sinopharm.tools as tools_module

    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    prompt_calls: list[dict] = []
    monkeypatch.setattr(lead_agent_module, "apply_prompt_template", lambda **kwargs: prompt_calls.append(kwargs) or "system prompt")

    lead_agent_module._make_lead_agent(
        {"configurable": {"model_name": "safe-model", "subagent_enabled": True, "max_total_subagents": None}},
        app_config=app_config,
    )

    assert prompt_calls[0]["max_total_subagents"] == 7


def test_build_middlewares_rejects_invalid_configured_extension_middleware(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.extensions = ExtensionsConfig(middlewares=[f"{__name__}:_make_model"])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    with pytest.raises(ValueError, match="not an instance of type"):
        lead_agent_module.build_middlewares(
            {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
            model_name="safe-model",
            app_config=app_config,
        )


def test_build_middlewares_rejects_configured_extension_class_with_wrong_base(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.extensions = ExtensionsConfig(middlewares=[f"{__name__}:ConfiguredNonMiddleware"])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    with pytest.raises(ValueError, match="is not a subclass of AgentMiddleware"):
        lead_agent_module.build_middlewares(
            {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
            model_name="safe-model",
            app_config=app_config,
        )


def test_build_middlewares_reraises_configured_extension_instantiation_failure(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.extensions = ExtensionsConfig(middlewares=[f"{__name__}:ConfiguredInitFailureMiddleware"])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    with pytest.raises(RuntimeError, match="configured middleware init failed"):
        lead_agent_module.build_middlewares(
            {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
            model_name="safe-model",
            app_config=app_config,
        )


def test_build_middlewares_rejects_missing_configured_extension_module(monkeypatch):
    app_config = _make_app_config(
        [_make_model("safe-model", supports_thinking=False)],
        loop_detection=LoopDetectionConfig(enabled=False),
    )
    app_config.extensions = ExtensionsConfig(middlewares=["definitely_missing_pkg.middlewares_typo:GuardMiddleware"])

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(lead_agent_module, "build_lead_runtime_middlewares", lambda *, app_config, lazy_init=True: [])
    monkeypatch.setattr(lead_agent_module, "_create_summarization_middleware", lambda **_kwargs: None)
    monkeypatch.setattr(lead_agent_module, "_create_todo_list_middleware", lambda is_plan_mode: None)

    with pytest.raises(ImportError, match="Could not import module definitely_missing_pkg.middlewares_typo"):
        lead_agent_module.build_middlewares(
            {"configurable": {"is_plan_mode": False, "subagent_enabled": False}},
            model_name="safe-model",
            app_config=app_config,
        )


def test_create_summarization_middleware_uses_configured_model_alias(monkeypatch):
    app_config = _make_app_config([_make_model("model-masswork", supports_thinking=False)])
    app_config.summarization = SummarizationConfig(enabled=True, model_name="model-masswork")
    app_config.memory = MemoryConfig(enabled=False)

    from unittest.mock import MagicMock

    captured: dict[str, object] = {}
    fake_model = MagicMock()
    fake_model.with_config.return_value = fake_model

    def _fake_create_chat_model(*, name=None, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["name"] = name
        captured["thinking_enabled"] = thinking_enabled
        captured["reasoning_effort"] = reasoning_effort
        captured["app_config"] = app_config
        return fake_model

    def _raise_get_app_config():
        raise AssertionError("ambient get_app_config() must not be used when app_config is explicit")

    monkeypatch.setattr(summarization_middleware_module, "get_app_config", _raise_get_app_config)
    monkeypatch.setattr(summarization_middleware_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(summarization_middleware_module, "SinopharmSummarizationMiddleware", lambda **kwargs: kwargs)

    middleware = lead_agent_module._create_summarization_middleware(app_config=app_config)

    assert captured["name"] == "model-masswork"
    assert captured["thinking_enabled"] is False
    assert captured["app_config"] is app_config
    assert middleware["model"] is fake_model
    fake_model.with_config.assert_called_once_with(tags=["middleware:summarize"])


def test_create_summarization_middleware_uses_default_when_unconfigured(monkeypatch):
    """Null summary config with no supplied run model builds the anchor from the default
    model — now with an explicit name rather than relying on create_chat_model's internal
    default, so the factory has no implicit models[0] dependency. Same resulting model."""
    app_config = _make_app_config([_make_model("default-model", supports_thinking=False)])
    app_config.summarization = SummarizationConfig(enabled=True, model_name=None)
    app_config.memory = MemoryConfig(enabled=False)

    captured: dict[str, object] = {}
    fake_model = MagicMock()
    fake_model.with_config.return_value = fake_model

    def _fake_create_chat_model(**kwargs):
        captured.update(kwargs)
        return fake_model

    monkeypatch.setattr(summarization_middleware_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(summarization_middleware_module, "SinopharmSummarizationMiddleware", lambda **kwargs: kwargs)

    middleware = lead_agent_module._create_summarization_middleware(app_config=app_config)

    assert captured["name"] == "default-model"
    assert captured["thinking_enabled"] is False
    assert captured["app_config"] is app_config
    assert middleware["model"] is fake_model
    assert middleware["anchor_model_name"] == "default-model"


def test_create_summarization_middleware_threads_run_model_name(monkeypatch):
    """A custom agent's resolved model reaches the middleware as run_model_name (the
    model-ownership source of truth), while configured_model_name stays None for a
    null summarization config."""
    app_config = _make_app_config(
        [
            _make_model("default-model", supports_thinking=False),
            _make_model("custom-agent-model", supports_thinking=False),
        ]
    )
    app_config.summarization = SummarizationConfig(enabled=True, model_name=None)
    app_config.memory = MemoryConfig(enabled=False)

    fake_model = MagicMock()
    fake_model.with_config.return_value = fake_model
    monkeypatch.setattr(summarization_middleware_module, "create_chat_model", lambda **kwargs: fake_model)
    monkeypatch.setattr(summarization_middleware_module, "SinopharmSummarizationMiddleware", lambda **kwargs: kwargs)

    middleware = lead_agent_module._create_summarization_middleware(app_config=app_config, run_model_name="custom-agent-model")

    assert middleware["run_model_name"] == "custom-agent-model"
    assert middleware["configured_model_name"] is None


def test_create_summarization_middleware_uses_frontend_supported_update_key(monkeypatch):
    """LangGraph update keys use the middleware class name plus hook name."""

    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])
    app_config.summarization = SummarizationConfig(enabled=True)
    app_config.memory = MemoryConfig(enabled=False)

    fake_model = MagicMock()
    fake_model.with_config.return_value = fake_model
    monkeypatch.setattr(summarization_middleware_module, "create_chat_model", lambda **kwargs: fake_model)

    middleware = lead_agent_module._create_summarization_middleware(app_config=app_config)

    assert middleware is not None
    update_key = f"{type(middleware).__name__}.before_model"
    assert update_key == "SinopharmSummarizationMiddleware.before_model"


def test_create_summarization_middleware_threads_resolved_app_config_to_model(monkeypatch):
    fallback_app_config = _make_app_config([_make_model("fallback-model", supports_thinking=False)])
    fallback_app_config.summarization = SummarizationConfig(enabled=True, model_name="fallback-model")
    fallback_app_config.memory = MemoryConfig(enabled=False)

    from unittest.mock import MagicMock

    captured: dict[str, object] = {}
    fake_model = MagicMock()
    fake_model.with_config.return_value = fake_model

    def _fake_create_chat_model(*, name=None, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["app_config"] = app_config
        return fake_model

    monkeypatch.setattr(summarization_middleware_module, "get_app_config", lambda: fallback_app_config)
    monkeypatch.setattr(summarization_middleware_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(summarization_middleware_module, "SinopharmSummarizationMiddleware", lambda **kwargs: kwargs)

    lead_agent_module._create_summarization_middleware()

    assert captured["app_config"] is fallback_app_config


def test_memory_middleware_uses_explicit_memory_config_without_global_read(monkeypatch):
    from sinopharm.agents.middlewares import memory_middleware as memory_middleware_module
    from sinopharm.agents.middlewares.memory_middleware import MemoryMiddleware

    def _raise_get_memory_config():
        raise AssertionError("ambient get_memory_config() must not be used when memory_config is explicit")

    monkeypatch.setattr(memory_middleware_module, "get_memory_config", _raise_get_memory_config)

    middleware = MemoryMiddleware(memory_config=MemoryConfig(enabled=False))

    assert middleware.after_agent({"messages": []}, runtime=MagicMock(context={"thread_id": "thread-1"})) is None


def test_memory_middleware_async_path_uses_async_manager_call(monkeypatch):
    from sinopharm.agents.middlewares import memory_middleware as memory_middleware_module
    from sinopharm.agents.middlewares.memory_middleware import MemoryMiddleware

    manager = SimpleNamespace(aadd=AsyncMock(), add=MagicMock(side_effect=AssertionError("sync add must not run")))
    monkeypatch.setattr(memory_middleware_module, "get_memory_manager", lambda: manager)
    middleware = MemoryMiddleware(memory_config=MemoryConfig(enabled=True))
    runtime = MagicMock(context={"thread_id": "thread-1", "user_id": "user-1"})

    result = asyncio.run(middleware.aafter_agent({"messages": [HumanMessage(content="hello")]}, runtime=runtime))

    assert result is None
    manager.aadd.assert_awaited_once()
    assert manager.aadd.await_args.kwargs["user_id"] == "user-1"
    manager.add.assert_not_called()


# ---------------------------------------------------------------------------
# 代理模型设置(问题#4336)
# ---------------------------------------------------------------------------


def test_resolve_runtime_option_precedence():
    # 请求值获胜， 即使是 falsy
    assert lead_agent_module._resolve_runtime_option({"thinking_enabled": False}, "thinking_enabled", True, True) is False
    # 智能体请求省略密钥时使用的值
    assert lead_agent_module._resolve_runtime_option({}, "thinking_enabled", True, False) is True
    # 既未请求，也未设定智能体时默认
    assert lead_agent_module._resolve_runtime_option({}, "thinking_enabled", None, False) is False


def _make_agent_config(**kwargs):
    from sinopharm.config.agents_config import AgentConfig

    return AgentConfig(name="researcher", **kwargs)


def test_database_agent_reuses_runtime_controls_without_adding_tools(model_control_assembly, monkeypatch):
    """检查实际装配顺序，避免受限分支只在公布工具列表时校验一次授权。"""
    from sinopharm.authz import skill_filter
    from sinopharm.guardrails.middleware import GuardrailMiddleware

    app_config, _, _, _ = model_control_assembly
    app_config.pii_redaction.token_secret = "local-test-only-key"
    app_config.pii_redaction.enabled = True
    app_config.loop_detection.enabled = True
    app_config.token_budget.enabled = True
    app_config.lead_prompt_overlay.prepend = "部署方要求"
    app_config.authorization.enabled = True
    provider = MagicMock()
    agent_config = _make_agent_config(database_source_ids=["system-hr"], skills=[])
    monkeypatch.setattr(skill_filter, "resolve_skill_authorization", lambda *args, **kwargs: None)
    monkeypatch.setattr(lead_agent_module, "apply_tool_authorization", lambda tools, **kwargs: (tools, provider))
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: agent_config)
    monkeypatch.setattr(lead_agent_module, "load_runnable_agent_soul", lambda *args, **kwargs: "")
    config = {"context": {"agent_name": "researcher", "user_id": "recipient", HR_DATABASE_READER_KEY: AsyncMock()}}
    graph = lead_agent_module._make_lead_agent(config, app_config=app_config)
    assert graph["system_prompt"].startswith("部署方要求\n\n")
    assert [tool.name for tool in graph["tools"]] == ["query_hr_database"]
    assert all(not getattr(item, "tools", []) for item in graph["middleware"])
    names = [type(item).__name__ for item in graph["middleware"]]
    assert names.index("HRDatabaseHistoryMiddleware") < names.index("InputSanitizationMiddleware") < names.index("PiiRedactionMiddleware")
    assert names.index("GuardrailMiddleware") < names.index("ToolErrorHandlingMiddleware")
    assert "TokenBudgetMiddleware" in names and "LoopDetectionMiddleware" in names
    guard = next(item for item in graph["middleware"] if isinstance(item, GuardrailMiddleware))
    assert guard.provider._provider is provider


@pytest.mark.asyncio
async def test_personal_route_never_reads_without_a_dedicated_skill(model_control_assembly, monkeypatch):
    """本人 Skill 尚未开放，即便账号具有普通业务工具权限，也不能用账号档案直答。"""
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage, HumanMessage

    from sinopharm.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY, BrowserRunPreferences
    from sinopharm.tools.hr_database import HRDatabaseHistoryMiddleware

    app_config, _, _, _ = model_control_assembly
    agent_config = _make_agent_config(database_source_ids=["system-hr"], skills=[])
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: agent_config)
    monkeypatch.setattr(lead_agent_module, "load_runnable_agent_soul", lambda *args, **kwargs: "")
    reader = AsyncMock(return_value={"my_profile": {"姓名": "本人员工", "最高学历": "硕士"}, "as_of": "2026-12-13"})
    config = {"context": {"agent_name": "researcher", "user_id": "recipient", HR_DATABASE_READER_KEY: reader, BROWSER_RUN_PREFERENCES_KEY: BrowserRunPreferences(chat_history_turns=50)}}
    for authorized in (True, False):
        monkeypatch.setattr(lead_agent_module, "apply_tool_authorization", lambda tools, **kwargs: (tools if authorized else [], None))
        graph = lead_agent_module._make_lead_agent(config, app_config=app_config)
        mid = next(item for item in graph["middleware"] if isinstance(item, HRDatabaseHistoryMiddleware))
        request = ModelRequest(model=object(), messages=[HumanMessage("你是谁？"), AIMessage("旧档案"), HumanMessage("你把我的个人基本信息介绍下")], tools=graph["tools"])
        result = await mid.awrap_model_call(request, AsyncMock(side_effect=AssertionError("本人档案问题不应触发模型")))
        assert result.result[0].additional_kwargs["delivery_blocked"] is True
        assert "本人员工" not in result.result[0].text and "旧档案" not in result.result[0].text
        reader.assert_not_awaited()


def test_assigned_database_agent_reads_selected_owner_skill_only(model_control_assembly, monkeypatch, tmp_path):
    from langchain.agents.middleware.types import ModelRequest

    from sinopharm.agents.lead_agent import prompt
    from sinopharm.authz import skill_filter
    from sinopharm.skills.mutations import guard

    app_config, _, _, _ = model_control_assembly
    agent_config = _make_agent_config(database_source_ids=["system-hr"], skills=["statistics", "denied", "disabled"])
    agent_config._assigned_owner_id = "owner"

    def saved_skill(name, guidance):
        parent = tmp_path / name
        parent.mkdir()
        path = parent / "SKILL.md"
        path.write_text(guidance, encoding="utf-8")
        return Skill(name, name, None, parent, path, parent.relative_to(tmp_path), SkillCategory.CUSTOM, enabled=True)

    storage = MagicMock()
    storage.load_skills.return_value = [
        saved_skill("denied", "无激活权限的口径"),
        saved_skill("statistics", "按最高学历和性别交叉统计"),
        saved_skill("unselected", "未勾选的口径"),
    ]
    storage.validate_skill_file_path.side_effect = lambda path: path
    owner_storage = MagicMock(return_value=storage)
    monkeypatch.setattr(prompt, "get_or_new_user_skill_storage", owner_storage)
    monkeypatch.setattr(guard, "managed_read", lambda _: nullcontext())
    monkeypatch.setattr(skill_filter, "skill_activation_allowed", lambda authorization, name: name != "denied")
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: agent_config)
    monkeypatch.setattr(lead_agent_module, "load_runnable_agent_soul", lambda *args, **kwargs: "人力系统指令")

    config = {"context": {"agent_name": "researcher", "user_id": "recipient", HR_DATABASE_READER_KEY: AsyncMock()}}
    graph = lead_agent_module._make_lead_agent(config, app_config=app_config)
    assert [tool.name for tool in graph["tools"]] == ["query_hr_database"]
    owner_storage.assert_called_once_with("owner", app_config=app_config)
    storage.load_skills.assert_called_once_with(enabled_only=True)
    storage.validate_skill_file_path.assert_called_once_with(tmp_path / "statistics" / "SKILL.md")
    assert "按最高学历和性别交叉统计" not in graph["system_prompt"]
    assert "人力系统指令" not in graph["system_prompt"]
    middleware = next(item for item in graph["middleware"] if isinstance(item, lead_agent_module.HRDatabaseHistoryMiddleware))
    request = ModelRequest(model=object(), messages=[HumanMessage("本轮问题")])
    assert "按最高学历和性别交叉统计" not in middleware._current_data_view(request).messages[0].content
    projected = middleware._current_data_view(request, selected=["statistics"]).messages[0].content
    assert "按最高学历和性别交叉统计" in projected and "人力系统指令" in projected
    assert "无激活权限的口径" not in projected
    assert "未勾选的口径" not in projected
    assert request.messages[0].content == "本轮问题"

    owner_storage.reset_mock()
    agent_config.skills = None
    without_skill = lead_agent_module._make_lead_agent(config, app_config=app_config)
    assert "按最高学历和性别交叉统计" not in without_skill["system_prompt"]
    no_skill_view = next(item for item in without_skill["middleware"] if isinstance(item, lead_agent_module.HRDatabaseHistoryMiddleware))
    assert "按最高学历和性别交叉统计" not in no_skill_view._current_data_view(request).messages[0].content
    owner_storage.assert_not_called()


def test_assigned_agent_uses_owner_guidance_without_mounting_owner_files(model_control_assembly, monkeypatch, tmp_path):
    from langchain.agents.middleware.types import ModelRequest

    from sinopharm.agents.lead_agent import prompt
    from sinopharm.agents.middlewares.skill_activation_middleware import SkillActivationMiddleware
    from sinopharm.skills.mutations import guard

    app_config, _, _, _ = model_control_assembly
    cfg = _make_agent_config(skills=["monthly", "disabled", "public-one"])
    cfg._assigned_owner_id = "owner"
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: cfg)
    monkeypatch.setattr(guard, "managed_read", lambda _: nullcontext())
    source = tmp_path / "SKILL.md"
    source.write_text("按月汇总人员变动", encoding="utf-8")
    owner = MagicMock()
    owner.load_skills.return_value = [
        Skill(name, name, None, tmp_path, source, Path(name), category, enabled=True) for name, category in (("monthly", SkillCategory.CUSTOM), ("private", SkillCategory.CUSTOM), ("public-one", SkillCategory.PUBLIC))
    ]
    owner.validate_skill_file_path.side_effect = lambda path: path
    factory = MagicMock(return_value=owner)
    monkeypatch.setattr(prompt, "get_or_new_user_skill_storage", factory)
    captured = {}
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda *args, **kwargs: captured.update(kwargs) or [])
    run = {"context": {"agent_name": "researcher", "user_id": "reader"}}
    graph = lead_agent_module._make_lead_agent(run, app_config=app_config)
    assert run["metadata"]["available_skills"] == ["public-one"]
    factory.assert_called_once_with("owner", app_config=app_config)
    assert captured["user_id"] == "reader" and captured["available_skills"] == {"public-one"}
    assert captured["assigned_skills"] == {"monthly": "按月汇总人员变动"}
    assert "按月汇总人员变动" not in graph["system_prompt"]
    middleware = SkillActivationMiddleware(user_id="reader", slash_source_owner_token="test", available_skills={"public-one"}, assigned_skills=captured["assigned_skills"])
    personal = MagicMock()
    personal.load_skills.return_value = [owner.load_skills.return_value[0]]
    monkeypatch.setattr(middleware, "_storage", lambda: personal)
    for question in (HumanMessage("/monthly 出报告"), HumanMessage("出报告", additional_kwargs={"skill_references": ["monthly"]}), HumanMessage("汇总最近一个月")):
        request = ModelRequest(model=object(), messages=[question])
        prepared, activated = middleware._handle_model_request(request, hook="wrap_model_call")
        assert "按月汇总人员变动" in prepared.messages[0].content
        assert str(tmp_path) not in prepared.messages[0].content
        assert request.messages == [question]
        if activated:
            assert not activated.editable and not activated.required_secrets
    personal.load_skills.assert_not_called()
    assert middleware._resolve_activation("/private").failure_message
    assert middleware._resolve_activation("/disabled").failure_message


def test_make_lead_agent_applies_agent_model_settings(monkeypatch):
    """A custom agent's model_settings flow into create_chat_model as
    model_overrides, and its thinking/reasoning defaults apply when the request
    omits them (issue #4336)."""
    app_config = _make_app_config([_make_model("agent-model", supports_thinking=True)])
    agent_config = _make_agent_config(
        model="agent-model",
        model_settings={"temperature": 0.2, "max_tokens": 12000},
        thinking_enabled=False,
        reasoning_effort="high",
    )

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda name, *, user_id=None: agent_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["thinking_enabled"] = thinking_enabled
        captured["reasoning_effort"] = reasoning_effort
        captured["model_overrides"] = model_overrides
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    lead_agent_module._make_lead_agent({"context": {"agent_name": "researcher"}}, app_config=app_config)

    assert captured["model_overrides"] == {"temperature": 0.2, "max_tokens": 12000}
    assert captured["thinking_enabled"] is False  # 调取智能体配置
    assert captured["reasoning_effort"] == "high"  # 调取智能体配置


def test_request_thinking_overrides_agent_default(monkeypatch):
    """An explicit request thinking_enabled wins over the agent's default."""
    app_config = _make_app_config([_make_model("agent-model", supports_thinking=True)])
    agent_config = _make_agent_config(model="agent-model", thinking_enabled=False)

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda name, *, user_id=None: agent_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["thinking_enabled"] = thinking_enabled
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    lead_agent_module._make_lead_agent(
        {"context": {"agent_name": "researcher", "thinking_enabled": True}},
        app_config=app_config,
    )

    assert captured["thinking_enabled"] is True  # 请求胜出智能体's False


@pytest.mark.parametrize("mcp_plugins", [None, [], ["installed-plugin"]])
def test_empty_allowed_subagents_disables_requested_delegation(monkeypatch, mcp_plugins):
    """A request switch cannot widen an explicit Custom Agent hard deny."""
    app_config = _make_app_config([_make_model("agent-model", supports_thinking=False)])
    agent_config = _make_agent_config(model="agent-model", allowed_subagents=[])
    agent_config.mcp_plugins = mcp_plugins

    import sinopharm.tools as tools_module

    get_available_tools = MagicMock(return_value=[])
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda name, *, user_id=None: agent_config)
    monkeypatch.setattr(tools_module, "get_available_tools", get_available_tools)
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_chat_model", lambda **kwargs: object())
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    config = {
        "context": {
            "agent_name": "researcher",
            "subagent_enabled": True,
        }
    }
    lead_agent_module._make_lead_agent(config, app_config=app_config)

    get_available_tools.assert_called_once_with(
        model_name="agent-model",
        groups=None,
        mcp_plugins=mcp_plugins,
        subagent_enabled=False,
        include_conversation_reader=False,
        app_config=app_config,
        chat_model=ANY,
    )
    assert config["context"]["subagent_enabled"] is False
    assert config["configurable"]["subagent_enabled"] is False
    assert config["metadata"]["allowed_subagents"] == []
    assert config["metadata"]["mcp_plugins"] == mcp_plugins


def test_make_lead_agent_no_agent_settings_passes_none_overrides(monkeypatch):
    """Without a custom agent, model_overrides is None (no behavior change)."""
    app_config = _make_app_config([_make_model("safe-model", supports_thinking=False)])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["model_overrides"] = model_overrides
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    lead_agent_module._make_lead_agent({"context": {"model_name": "safe-model"}}, app_config=app_config)

    assert captured["model_overrides"] is None


def test_internal_make_lead_agent_applies_the_required_thinking_contract(monkeypatch):
    """A required-thinking model (issue #5073) turns a ``thinking_enabled=False`` request
    back on and maps the generic effort through the contract *before* the factory
    runs, so the assembly metadata and the model see the same effective policy."""
    model = ModelConfig(
        name="glm-5.3-flash",
        display_name="GLM-5.3-Flash",
        description=None,
        use="langchain_openai:ChatOpenAI",
        model="glm-5.3-flash",
        supports_vision=False,
        reasoning={
            "thinking": "required",
            "dialect": "openai_extra_body",
            "effort": {"values": ["low", "high", "max"], "default": "max", "aliases": {"minimal": "low", "medium": "high"}},
        },
    )
    app_config = _make_app_config([model])

    import sinopharm.tools as tools_module

    monkeypatch.setattr(lead_agent_module, "get_app_config", lambda: app_config)
    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])

    captured: dict[str, object] = {}

    def _fake_create_chat_model(*, name, thinking_enabled, reasoning_effort=None, app_config=None, attach_tracing=True, model_overrides=None):
        captured["thinking_enabled"] = thinking_enabled
        captured["reasoning_effort"] = reasoning_effort
        return object()

    monkeypatch.setattr(lead_agent_module, "create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)

    config: dict = {"configurable": {"model_name": "glm-5.3-flash", "thinking_enabled": False, "reasoning_effort": "minimal"}}
    lead_agent_module._make_lead_agent(config, app_config=app_config)

    assert captured == {"thinking_enabled": True, "reasoning_effort": "low"}
    assert config["metadata"]["thinking_enabled"] is True
    assert config["metadata"]["reasoning_effort"] == "low"


def test_composed_database_agent_exposes_only_authorized_plan_tool(model_control_assembly, monkeypatch):
    """组合请求必须同时满足数据库和组合工具授权，不能把通用工具并入本轮。"""
    from sinopharm.config.browser_run_preferences import BROWSER_RUN_PREFERENCES_KEY, BrowserRunPreferences

    app_config, _, _, _ = model_control_assembly
    agent_config = _make_agent_config(database_source_ids=["system-hr"], skills=[])
    monkeypatch.setattr(lead_agent_module, "load_agent_config", lambda *args, **kwargs: agent_config)
    monkeypatch.setattr(lead_agent_module, "load_runnable_agent_soul", lambda *args, **kwargs: "")
    requests = []

    def check(tools, **kwargs):
        requests.append([tool.name for tool in tools])
        return tools, None

    monkeypatch.setattr(lead_agent_module, "apply_tool_authorization", check)
    reader = AsyncMock()
    reader.skill_plan = SimpleNamespace(guidance="授权技能", plan=SimpleNamespace(steps=[SimpleNamespace(step_id=s) for s in ("s1", "s2")]), verify=AsyncMock())
    config = {"context": {"agent_name": "researcher", "user_id": "recipient", HR_DATABASE_READER_KEY: reader, BROWSER_RUN_PREFERENCES_KEY: BrowserRunPreferences()}}
    graph = lead_agent_module._make_lead_agent(config, app_config=app_config)
    assert requests == [["query_hr_database"], ["query_skill_plan"]]
    assert [tool.name for tool in graph["tools"]] == ["query_skill_plan"]
    names = [type(item).__name__ for item in graph["middleware"]]
    assert "SkillPlanMiddleware" in names and "HRDatabaseHistoryMiddleware" not in names
    monkeypatch.setattr(lead_agent_module, "apply_tool_authorization", lambda *args, **kwargs: ([], None))
    assert not lead_agent_module._make_lead_agent(config, app_config=app_config)["tools"]
