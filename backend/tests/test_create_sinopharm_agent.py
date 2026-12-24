"""Tests for create_sinopharm_agent SDK entry point."""

from typing import get_type_hints
from unittest.mock import MagicMock, patch

import pytest
from langchain.agents import AgentState
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.channels import DeltaChannel
from langgraph.checkpoint.memory import InMemorySaver

from sinopharm.agents.factory import create_sinopharm_agent
from sinopharm.agents.features import Next, Prev, RuntimeFeatures
from sinopharm.agents.middlewares.summarization_middleware import SinopharmSummarizationMiddleware
from sinopharm.agents.middlewares.view_image_middleware import ViewImageMiddleware
from sinopharm.agents.thread_state import DeltaThreadState, ThreadState
from sinopharm.config.pii_redaction_config import PiiRedactionConfig
from sinopharm.config.subagent_batches_config import SubagentBatchesConfig
from sinopharm.config.subagent_runtime_config import SubagentRuntimeConfig
from sinopharm.subagents import SubagentRuntime


def _make_mock_model():
    return MagicMock(name="mock_model")


class _FakeModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        return self


class _CustomState(AgentState):
    custom_value: str


def _make_mock_tool(name: str = "my_tool"):
    tool = MagicMock(name=name)
    tool.name = name
    return tool


# ---------------------------------------------------------------------------
# 1. 最小创建——只创建模型
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_minimal_creation(mock_create_agent):
    mock_create_agent.return_value = MagicMock(name="compiled_graph")
    model = _make_mock_model()

    result = create_sinopharm_agent(model)

    mock_create_agent.assert_called_once()
    assert result is mock_create_agent.return_value
    call_kwargs = mock_create_agent.call_args[1]
    assert call_kwargs["model"] is model
    assert call_kwargs["system_prompt"] is None
    assert call_kwargs["state_schema"] is ThreadState


@patch("sinopharm.agents.factory.create_agent")
def test_delta_creation_selects_delta_state_and_copies_middleware(mock_create_agent):
    mock_create_agent.return_value = MagicMock(name="compiled_graph")
    middleware = ViewImageMiddleware()
    original_schema = middleware.state_schema

    create_sinopharm_agent(
        _make_mock_model(),
        middleware=[middleware],
        checkpoint_channel_mode="delta",
    )

    call_kwargs = mock_create_agent.call_args.kwargs
    assert call_kwargs["state_schema"] is DeltaThreadState
    assert call_kwargs["middleware"][0] is not middleware
    assert middleware.state_schema is original_schema


@patch("sinopharm.agents.factory.create_agent")
def test_custom_state_schema_is_preserved_in_full_mode_and_adapted_in_delta_mode(mock_create_agent):
    mock_create_agent.return_value = MagicMock(name="compiled_graph")

    create_sinopharm_agent(_make_mock_model(), state_schema=_CustomState)
    assert mock_create_agent.call_args.kwargs["state_schema"] is _CustomState

    create_sinopharm_agent(
        _make_mock_model(),
        state_schema=_CustomState,
        checkpoint_channel_mode="delta",
    )
    adapted = mock_create_agent.call_args.kwargs["state_schema"]
    hints = get_type_hints(adapted, include_extras=True)
    assert "custom_value" in hints
    assert any(isinstance(item, DeltaChannel) for item in hints["messages"].__metadata__)


def test_delta_checkpointer_combination_is_rejected_before_any_persistence():
    """Mixed-mode corruption guard: delta + checkpointer must fail loudly at
    construction, before any state is read or written through the ungated graph."""
    saver = InMemorySaver()
    with pytest.raises(ValueError, match="checkpoint_channel_mode='delta'"):
        create_sinopharm_agent(
            _FakeModel(responses=[AIMessage(content="ok")]),
            checkpoint_channel_mode="delta",
            checkpointer=saver,
        )
    assert list(saver.list(None)) == []


def test_compiled_factory_graph_selects_full_and_delta_message_channels():
    full_graph = create_sinopharm_agent(
        _FakeModel(responses=[AIMessage(id="full-response", content="done")]),
    )
    delta_graph = create_sinopharm_agent(
        _FakeModel(responses=[AIMessage(id="delta-response", content="done")]),
        checkpoint_channel_mode="delta",
    )

    assert type(full_graph.channels["messages"]).__name__ == "BinaryOperatorAggregate"
    assert isinstance(delta_graph.channels["messages"], DeltaChannel)


# ---------------------------------------------------------------------------
# 2. 工具工具
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_with_tools(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    model = _make_mock_model()
    tool = _make_mock_tool("search")

    create_sinopharm_agent(model, tools=[tool])

    call_kwargs = mock_create_agent.call_args[1]
    tool_names = [t.name for t in call_kwargs["tools"]]
    assert "search" in tool_names


# ---------------------------------------------------------------------------
# 3. 与 system_prompt
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_with_system_prompt(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    prompt = "You are a helpful assistant."

    create_sinopharm_agent(_make_mock_model(), system_prompt=prompt)

    call_kwargs = mock_create_agent.call_args[1]
    assert call_kwargs["system_prompt"] == prompt


# ---------------------------------------------------------------------------
# 4. 特性模式——自动装配中件链
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_features_mode(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(sandbox=True, auto_title=True)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    assert len(middleware) > 0
    mw_types = [type(m).__name__ for m in middleware]
    assert "ThreadDataMiddleware" in mw_types
    assert "SandboxMiddleware" in mw_types
    assert "TitleMiddleware" in mw_types
    assert "ClarificationMiddleware" in mw_types


@patch("sinopharm.agents.factory.create_agent")
def test_factory_threads_pii_redaction_config(mock_create_agent):
    """#5577 review: the SDK-path wiring must not silently drop the knob —
    both MemoryMiddleware and DurableContextMiddleware carry the config."""
    mock_create_agent.return_value = MagicMock()
    pii = PiiRedactionConfig(enabled=True, token_secret="sdk-path-pii-redaction-secret")

    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(memory=True), pii_redaction_config=pii)

    middleware = mock_create_agent.call_args[1]["middleware"]
    memory_mw = next(m for m in middleware if type(m).__name__ == "MemoryMiddleware")
    durable_mw = next(m for m in middleware if type(m).__name__ == "DurableContextMiddleware")
    pii_mw = next(m for m in middleware if type(m).__name__ == "PiiRedactionMiddleware")
    assert memory_mw._pii_redaction_config is pii
    assert durable_mw._pii_redaction_config is pii

    # 模型调用回归:集合 SDK 链实际将用户内
    # 容在模型边界上进行编辑(回合-10审查).
    class _Req:
        def __init__(self, messages):
            self.messages = list(messages)

        def override(self, **kwargs):
            copy = object.__new__(type(self))
            copy.messages = kwargs.get("messages", self.messages)
            return copy

    captured = {}
    pii_mw.wrap_model_call(_Req([HumanMessage("reach alice@example.com")]), lambda req: captured.update(messages=req.messages) or "r")
    assert "alice@example.com" not in str(captured["messages"][0].content)


@patch("sinopharm.agents.factory.create_agent")
def test_factory_defaults_to_redaction_off(mock_create_agent):
    mock_create_agent.return_value = MagicMock()

    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(memory=True))

    middleware = mock_create_agent.call_args[1]["middleware"]
    memory_mw = next(m for m in middleware if type(m).__name__ == "MemoryMiddleware")
    assert memory_mw._pii_redaction_config is None


# ---------------------------------------------------------------------------
# 5. 中件全被收购
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_middleware_takeover(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    custom_mw = MagicMock(name="custom_middleware")
    custom_mw.name = "custom"

    create_sinopharm_agent(_make_mock_model(), middleware=[custom_mw])

    call_kwargs = mock_create_agent.call_args[1]
    assert call_kwargs["middleware"] == [custom_mw]


# ---------------------------------------------------------------------------
# 6. 冲突——中件+特性提升 ValueError
# ---------------------------------------------------------------------------
def test_middleware_and_features_conflict():
    with pytest.raises(ValueError, match="Cannot specify both"):
        create_sinopharm_agent(
            _make_mock_model(),
            middleware=[MagicMock()],
            features=RuntimeFeatures(),
        )


# ---------------------------------------------------------------------------
# 7. 视线特性自动注入 view_image_tool,当有数据会话时
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_vision_injects_view_image_tool(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(vision=True, sandbox=True)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    tool_names = [t.name for t in call_kwargs["tools"]]
    assert "view_image" in tool_names


@patch("sinopharm.agents.factory.create_agent")
def test_vision_without_sandbox_does_not_inject_view_image_tool(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(vision=True, sandbox=False)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    tool_names = [t.name for t in call_kwargs["tools"]]
    assert "view_image" not in tool_names


def test_view_image_middleware_preserves_viewed_images_reducer():
    middleware_hints = get_type_hints(ViewImageMiddleware.state_schema, include_extras=True)
    thread_hints = get_type_hints(ThreadState, include_extras=True)

    assert middleware_hints["viewed_images"] == thread_hints["viewed_images"]


# ---------------------------------------------------------------------------
# 8. 子智能体特性自动注入 task_tool
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_subagent_injects_task_tool(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(subagent=True, sandbox=False)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    tool_names = [t.name for t in call_kwargs["tools"]]
    assert "task" in tool_names


@patch("sinopharm.agents.factory.create_agent")
def test_explicit_subagent_runtime_aligns_factory_middleware_and_tools(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    submitter = MagicMock()
    runtime = SubagentRuntime(
        SubagentRuntimeConfig(max_running=7),
        max_total_per_run=12,
        batch_submitter=submitter,
    )

    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(subagent=True, sandbox=False),
        subagent_runtime=runtime,
    )

    call_kwargs = mock_create_agent.call_args.kwargs
    limit = next(middleware for middleware in call_kwargs["middleware"] if type(middleware).__name__ == "SubagentLimitMiddleware")
    assert limit.max_concurrent == 7
    assert limit.max_total == 12
    tool_names = {tool.name for tool in call_kwargs["tools"]}
    assert {"task", "batch_task", "batch_status", "cancel_batch", "read_batch_result"} <= tool_names


def test_explicit_subagent_runtime_requires_the_subagent_feature() -> None:
    runtime = SubagentRuntime(SubagentRuntimeConfig(max_running=4))

    with pytest.raises(ValueError, match="subagent_runtime.*features.subagent"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(subagent=False, sandbox=False),
            subagent_runtime=runtime,
        )


def test_factory_rejects_configured_batch_runtime_before_worker_start() -> None:
    runtime = SubagentRuntime(
        SubagentRuntimeConfig(max_running=4),
        batch_repository=MagicMock(),
        batch_config=SubagentBatchesConfig(enabled=True),
        app_config=MagicMock(),
    )

    with pytest.raises(RuntimeError, match="await subagent_runtime.start"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(subagent=True, sandbox=False),
            subagent_runtime=runtime,
        )


# ---------------------------------------------------------------------------
# 9. 中件订单—— ClarificationMiddleware 总是最后
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_clarification_always_last(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(sandbox=True, memory=True, vision=True)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    last_mw = middleware[-1]
    assert type(last_mw).__name__ == "ClarificationMiddleware"


# ---------------------------------------------------------------------------
# 10. RuntimeFeatures 默认值
# ---------------------------------------------------------------------------
def test_agent_features_defaults():
    f = RuntimeFeatures()
    assert f.sandbox is True
    assert f.memory is False
    assert f.summarization is False
    assert f.subagent is False
    assert f.vision is False
    assert f.auto_title is False
    assert f.guardrail is False
    assert f.loop_detection is True


# ---------------------------------------------------------------------------
# 11. 工具分解——用户提供的工具优先使用
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_tool_deduplication(mock_create_agent):
    """If user provides a tool with the same name as an auto-injected one, no duplicate."""
    mock_create_agent.return_value = MagicMock()
    user_clarification = _make_mock_tool("ask_clarification")

    create_sinopharm_agent(_make_mock_model(), tools=[user_clarification], features=RuntimeFeatures(sandbox=False))

    call_kwargs = mock_create_agent.call_args[1]
    names = [t.name for t in call_kwargs["tools"]]
    assert names.count("ask_clarification") == 1
    # 第一个应该是用户提供的工具
    assert call_kwargs["tools"][0] is user_clarification


# ---------------------------------------------------------------------------
# 12. 已禁用沙箱-编号 ThreadData /上载/桑德克中件
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_sandbox_disabled(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(sandbox=False)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "ThreadDataMiddleware" not in mw_types
    assert "UploadsMiddleware" not in mw_types
    assert "SandboxMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 13. 检查点存储器通过
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_checkpointer_passthrough(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    cp = MagicMock(name="checkpointer")

    create_sinopharm_agent(_make_mock_model(), checkpointer=cp)

    call_kwargs = mock_create_agent.call_args[1]
    assert call_kwargs["checkpointer"] is cp


# ---------------------------------------------------------------------------
# 14. 自定义 AgentMiddleware 实例替换默认
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_custom_middleware_replaces_default(mock_create_agent):
    """Passing an AgentMiddleware instance uses it directly instead of the built-in default."""
    from langchain.agents.middleware import AgentMiddleware

    mock_create_agent.return_value = MagicMock()

    class MyMemoryMiddleware(AgentMiddleware):
        pass

    custom_memory = MyMemoryMiddleware()
    feat = RuntimeFeatures(sandbox=False, memory=custom_memory)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    assert custom_memory in middleware
    # 是否 NOT 有默认 MemoryMiddleware
    mw_types = [type(m).__name__ for m in middleware]
    assert "MemoryMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 15. 自定义沙箱中间软件组取代 3- middle 软件组
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_custom_sandbox_replaces_group(mock_create_agent):
    """Passing an AgentMiddleware for sandbox replaces ThreadData+Uploads+Sandbox with one."""
    from langchain.agents.middleware import AgentMiddleware

    mock_create_agent.return_value = MagicMock()

    class MySandbox(AgentMiddleware):
        pass

    custom_sb = MySandbox()
    feat = RuntimeFeatures(sandbox=custom_sb)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    assert custom_sb in middleware
    mw_types = [type(m).__name__ for m in middleware]
    assert "ThreadDataMiddleware" not in mw_types
    assert "UploadsMiddleware" not in mw_types
    assert "SandboxMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 16. 总是在错误中处理中间软件
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_always_on_error_handling(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    feat = RuntimeFeatures(sandbox=False)

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    assert "DanglingToolCallMiddleware" in mw_types
    assert "ToolErrorHandlingMiddleware" in mw_types
    tool_error_middleware = next(m for m in middleware if type(m).__name__ == "ToolErrorHandlingMiddleware")
    assert tool_error_middleware._app_config is None


# ---------------------------------------------------------------------------
# 17. 带有自定义中间软件的视觉遵循线程数据可用性
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_vision_custom_middleware_without_sandbox_does_not_inject_tool(mock_create_agent):
    """Custom vision middleware without thread data does not get view_image_tool auto-injected."""
    from langchain.agents.middleware import AgentMiddleware

    mock_create_agent.return_value = MagicMock()

    class MyVision(AgentMiddleware):
        pass

    feat = RuntimeFeatures(sandbox=False, vision=MyVision())

    create_sinopharm_agent(_make_mock_model(), features=feat)

    call_kwargs = mock_create_agent.call_args[1]
    tool_names = [t.name for t in call_kwargs["tools"]]
    assert "view_image" not in tool_names


# ===========================================================================
# @Next / @Prev decorators and extra_middleware insertion
# ===========================================================================


# ---------------------------------------------------------------------------
# 18. @ Next 装饰器集 _next_anchor
# ---------------------------------------------------------------------------
def test_next_decorator():
    from langchain.agents.middleware import AgentMiddleware

    class Anchor(AgentMiddleware):
        pass

    @Next(Anchor)
    class MyMW(AgentMiddleware):
        pass

    assert MyMW._next_anchor is Anchor


# ---------------------------------------------------------------------------
# 19. @ Prev 装饰器集 _prev_anchor
# ---------------------------------------------------------------------------
def test_prev_decorator():
    from langchain.agents.middleware import AgentMiddleware

    class Anchor(AgentMiddleware):
        pass

    @Prev(Anchor)
    class MyMW(AgentMiddleware):
        pass

    assert MyMW._prev_anchor is Anchor


# ---------------------------------------------------------------------------
# 20. extra_middleware,在主播后插入@ Next
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_extra_next_inserts_after_anchor(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

    mock_create_agent.return_value = MagicMock()

    @Next(DanglingToolCallMiddleware)
    class MyAudit(AgentMiddleware):
        pass

    audit = MyAudit()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False),
        extra_middleware=[audit],
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    dangling_idx = mw_types.index("DanglingToolCallMiddleware")
    audit_idx = mw_types.index("MyAudit")
    assert audit_idx == dangling_idx + 1


# ---------------------------------------------------------------------------
# 21. extra_middleware,在主播前插入 @ Prev
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_extra_prev_inserts_before_anchor(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware

    mock_create_agent.return_value = MagicMock()

    @Prev(ClarificationMiddleware)
    class MyFilter(AgentMiddleware):
        pass

    filt = MyFilter()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False),
        extra_middleware=[filt],
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    clar_idx = mw_types.index("ClarificationMiddleware")
    filt_idx = mw_types.index("MyFilter")
    assert filt_idx == clar_idx - 1


# ---------------------------------------------------------------------------
# 22. unanchured extra_middleware 之前 ClarificationMiddleware, 已经是了
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_extra_unanchored_before_clarification(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware

    mock_create_agent.return_value = MagicMock()

    class MyPlain(AgentMiddleware):
        pass

    plain = MyPlain()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False),
        extra_middleware=[plain],
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    assert mw_types[-1] == "ClarificationMiddleware"
    assert mw_types[-2] == "MyPlain"


# ---------------------------------------------------------------------------
# 23. 冲突:两个额外项目 @ Next same socket ~ ValueError
# ---------------------------------------------------------------------------
def test_extra_conflict_same_next_target():
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

    @Next(DanglingToolCallMiddleware)
    class MW1(AgentMiddleware):
        pass

    @Next(DanglingToolCallMiddleware)
    class MW2(AgentMiddleware):
        pass

    with pytest.raises(ValueError, match="Conflict"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[MW1(), MW2()],
        )


# ---------------------------------------------------------------------------
# 24. 冲突:两个额外项目 @ Prev 同台主播 ~ ValueError
# ---------------------------------------------------------------------------
def test_extra_conflict_same_prev_target():
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware

    @Prev(ClarificationMiddleware)
    class MW1(AgentMiddleware):
        pass

    @Prev(ClarificationMiddleware)
    class MW2(AgentMiddleware):
        pass

    with pytest.raises(ValueError, match="Conflict"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[MW1(), MW2()],
        )


# ---------------------------------------------------------------------------
# 25. @Next和@Prev 都在同一班上 ~ ValueError
# ---------------------------------------------------------------------------
def test_extra_both_next_and_prev_error():
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware
    from sinopharm.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

    class MW(AgentMiddleware):
        pass

    MW._next_anchor = DanglingToolCallMiddleware
    MW._prev_anchor = ClarificationMiddleware

    with pytest.raises(ValueError, match="both @Next and @Prev"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[MW()],
        )


# ---------------------------------------------------------------------------
# 26. 跨外部锚地:额外锚地到另一个
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_extra_cross_external_anchoring(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

    mock_create_agent.return_value = MagicMock()

    @Next(DanglingToolCallMiddleware)
    class First(AgentMiddleware):
        pass

    @Next(First)
    class Second(AgentMiddleware):
        pass

    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False),
        extra_middleware=[Second(), First()],  # 故意倒置的( 以美元计)
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    dangling_idx = mw_types.index("DanglingToolCallMiddleware")
    first_idx = mw_types.index("First")
    second_idx = mw_types.index("Second")
    assert first_idx == dangling_idx + 1
    assert second_idx == first_idx + 1


# ---------------------------------------------------------------------------
# 27. 无法解决的锚- ValueError
# ---------------------------------------------------------------------------
def test_extra_unresolvable_anchor():
    from langchain.agents.middleware import AgentMiddleware

    class Ghost(AgentMiddleware):
        pass

    @Next(Ghost)
    class MW(AgentMiddleware):
        pass

    with pytest.raises(ValueError, match="Cannot resolve"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[MW()],
        )


# ---------------------------------------------------------------------------
# 28. extra_middleware + 中件(完全接管) → ValueError
# ---------------------------------------------------------------------------
def test_extra_with_middleware_takeover_conflict():
    with pytest.raises(ValueError, match="full takeover"):
        create_sinopharm_agent(
            _make_mock_model(),
            middleware=[MagicMock()],
            extra_middleware=[MagicMock()],
        )


# ===========================================================================
# LoopDetection, TodoMiddleware, GuardrailMiddleware
# ===========================================================================


# ---------------------------------------------------------------------------
# 29. LoopDetectionMiddleware 总是在现场
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_loop_detection_always_present(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(sandbox=False))

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "LoopDetectionMiddleware" in mw_types


# ---------------------------------------------------------------------------
# 30. LoopDetection,在澄清之前
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_loop_detection_before_clarification(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(sandbox=False))

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    loop_idx = mw_types.index("LoopDetectionMiddleware")
    clar_idx = mw_types.index("ClarificationMiddleware")
    assert loop_idx < clar_idx
    # 读取时间消毒器在澄清前拥有了位置。
    assert mw_types[clar_idx - 1] == "ModelContentCompatibilityMiddleware"
    assert loop_idx == clar_idx - 2


# ---------------------------------------------------------------------------
# 30b. loop_detection = False 跳过 LoopDetectionMiddleware
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_loop_detection_disabled(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False, loop_detection=False),
    )

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "LoopDetectionMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 30c. loop_detection * = 海关 AgentMiddleware > 替换默认
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_loop_detection_custom_middleware(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware as AM

    mock_create_agent.return_value = MagicMock()

    class MyLoopDetection(AM):
        pass

    custom = MyLoopDetection()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False, loop_detection=custom),
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    assert custom in middleware
    mw_types = [type(m).__name__ for m in middleware]
    # 默认 LoopDetectionMiddleware 也不得出现。
    assert "LoopDetectionMiddleware" not in mw_types
    # 自定义替换坐落在 TokenBudgetMiddleware 的槽后，它和
    # ClarificationMiddleware 之间只有读取时间的消毒器。
    assert mw_types[-1] == "ClarificationMiddleware"
    assert mw_types[-2] == "ModelContentCompatibilityMiddleware"
    assert mw_types[-3] == "MyLoopDetection"


# ---------------------------------------------------------------------------
# 31. plan_mode = True 加上 TodoMiddleware
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_plan_mode_adds_todo_middleware(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(sandbox=False), plan_mode=True)

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "TodoMiddleware" in mw_types


# ---------------------------------------------------------------------------
# 32. plan_mode = False (违约)-号 TodoMiddleware
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_plan_mode_default_no_todo(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(sandbox=False))

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "TodoMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 33. 总数= True,无型号 − ValueError
# ---------------------------------------------------------------------------
def test_summarization_true_raises():
    with pytest.raises(ValueError, match="requires a custom AgentMiddleware"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False, summarization=True),
        )


# ---------------------------------------------------------------------------
# 34. 护栏= True,不设于内 → ValueError
# ---------------------------------------------------------------------------
def test_guardrail_true_raises():
    with pytest.raises(ValueError, match="requires a custom AgentMiddleware"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False, guardrail=True),
        )


# ---------------------------------------------------------------------------
# 34. 由自定义 AgentMiddleware 取代默认
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_guardrail_custom_middleware(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware as AM

    mock_create_agent.return_value = MagicMock()

    class MyGuardrail(AM):
        pass

    custom = MyGuardrail()
    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False, guardrail=custom),
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    assert custom in middleware
    mw_types = [type(m).__name__ for m in middleware]
    assert "GuardrailMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 35. 护栏= False (违约)——号 GuardrailMiddleware
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_guardrail_default_off(mock_create_agent):
    mock_create_agent.return_value = MagicMock()
    create_sinopharm_agent(_make_mock_model(), features=RuntimeFeatures(sandbox=False))

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]
    assert "GuardrailMiddleware" not in mw_types


# ---------------------------------------------------------------------------
# 36. 全链顺序匹配 make_lead_agent ( 所有特性都打开)
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_full_chain_order(mock_create_agent):
    from langchain.agents.middleware import AgentMiddleware as AM

    mock_create_agent.return_value = MagicMock()

    class MyGuardrail(AM):
        pass

    class MySummarization(AM):
        pass

    feat = RuntimeFeatures(
        sandbox=True,
        memory=True,
        summarization=MySummarization(),
        subagent=True,
        vision=True,
        auto_title=True,
        guardrail=MyGuardrail(),
    )
    create_sinopharm_agent(_make_mock_model(), features=feat, plan_mode=True)

    call_kwargs = mock_create_agent.call_args[1]
    mw_types = [type(m).__name__ for m in call_kwargs["middleware"]]

    expected_order = [
        "ThreadDataMiddleware",
        "UploadsMiddleware",
        "SandboxMiddleware",
        "DanglingToolCallMiddleware",
        "MyGuardrail",
        "ToolErrorHandlingMiddleware",
        "DurableContextMiddleware",
        "SystemMessageCoalescingMiddleware",
        "MySummarization",
        "TodoMiddleware",
        "TitleMiddleware",
        "MemoryMiddleware",
        "ViewImageMiddleware",
        "SubagentLimitMiddleware",
        "LoopDetectionMiddleware",
        "ModelContentCompatibilityMiddleware",
        "ClarificationMiddleware",
    ]
    assert mw_types == expected_order


# ---------------------------------------------------------------------------
# 37. @Next ( ClarificationMiddleware ) 尾巴不会断裂
# ---------------------------------------------------------------------------
@patch("sinopharm.agents.factory.create_agent")
def test_next_clarification_preserves_tail_invariant(mock_create_agent):
    """Even with @Next(ClarificationMiddleware), Clarification stays last."""
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware

    mock_create_agent.return_value = MagicMock()

    @Next(ClarificationMiddleware)
    class AfterClar(AgentMiddleware):
        pass

    create_sinopharm_agent(
        _make_mock_model(),
        features=RuntimeFeatures(sandbox=False),
        extra_middleware=[AfterClar()],
    )

    call_kwargs = mock_create_agent.call_args[1]
    middleware = call_kwargs["middleware"]
    mw_types = [type(m).__name__ for m in middleware]
    assert mw_types[-1] == "ClarificationMiddleware"
    assert "AfterClar" in mw_types


# ---------------------------------------------------------------------------
# 38. @Next(X)+ @Prev(X) 在同一锚上， 来自不同的额外 ~ ValueError
# ---------------------------------------------------------------------------
def test_extra_opposite_direction_same_anchor_conflict():
    from langchain.agents.middleware import AgentMiddleware

    from sinopharm.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

    @Next(DanglingToolCallMiddleware)
    class AfterDangling(AgentMiddleware):
        pass

    @Prev(DanglingToolCallMiddleware)
    class BeforeDangling(AgentMiddleware):
        pass

    with pytest.raises(ValueError, match="cross-anchoring"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[AfterDangling(), BeforeDangling()],
        )


# ===========================================================================
# 输入验证和错误消息加固
# ===========================================================================


# ---------------------------------------------------------------------------
# 39. @Next with no- AgentMiddleware 主播~ TypeError
# ---------------------------------------------------------------------------
def test_next_bad_anchor_type():
    with pytest.raises(TypeError, match="AgentMiddleware subclass"):

        @Next(str)  # type: ignore[arg-type]
        class MW:
            pass


# ---------------------------------------------------------------------------
# 40. @Prev with no- AgentMiddleware 主播~ TypeError 互联网档案馆的存檔，存档日期2013-10-02.
# ---------------------------------------------------------------------------
def test_prev_bad_anchor_type():
    with pytest.raises(TypeError, match="AgentMiddleware subclass"):

        @Prev(42)  # type: ignore[arg-type]
        class MW:
            pass


# ---------------------------------------------------------------------------
# 41. extra_middleware,非 AgentMiddleware 项 − TypeError
# ---------------------------------------------------------------------------
def test_extra_middleware_bad_type():
    with pytest.raises(TypeError, match="AgentMiddleware instances"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[object()],  # type: ignore[list-item]
        )


# ---------------------------------------------------------------------------
# 42. 额外消息中的循环依赖 ~ 清除错误消息
# ---------------------------------------------------------------------------
def test_extra_circular_dependency():
    from langchain.agents.middleware import AgentMiddleware

    class MW_A(AgentMiddleware):
        pass

    class MW_B(AgentMiddleware):
        pass

    MW_A._next_anchor = MW_B  # type: ignore[attr-defined]
    MW_B._next_anchor = MW_A  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match="Circular dependency"):
        create_sinopharm_agent(
            _make_mock_model(),
            features=RuntimeFeatures(sandbox=False),
            extra_middleware=[MW_A(), MW_B()],
        )


# ===========================================================================
# 代表团分类账和工厂制作的图表中的压缩汇总
# ===========================================================================


class _RecordingFakeModel(_FakeModel):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        object.__setattr__(self, "received", [])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.received.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@tool("task")
def _fake_task(description: str, prompt: str, subagent_type: str) -> str:
    """Fake task tool."""
    return f"Task Succeeded. Result: {description}"


def _task_turn(call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "task", "args": {"description": call_id, "prompt": "do it", "subagent_type": "general-purpose"}, "id": call_id, "type": "tool_call"}],
    )


# ---------------------------------------------------------------------------
# 43. 每跑子智能体的总次数跨模型转弯
# ---------------------------------------------------------------------------
def test_subagent_total_per_run_holds_across_model_turns():
    model = _FakeModel(responses=[_task_turn("call-1"), _task_turn("call-2"), _task_turn("call-3"), AIMessage(content="done")])
    runtime = SubagentRuntime(SubagentRuntimeConfig(max_running=3), max_total_per_run=2)
    graph = create_sinopharm_agent(
        model,
        tools=[_fake_task],
        features=RuntimeFeatures(subagent=True, sandbox=False),
        subagent_runtime=runtime,
    )

    result = graph.invoke({"messages": [HumanMessage(content="delegate three pieces of work")]}, context={"run_id": "run-1"})

    ran = [message.tool_call_id for message in result["messages"] if isinstance(message, ToolMessage) and message.name == "task"]
    assert ran == ["call-1", "call-2"]


# ---------------------------------------------------------------------------
# 44. 模型仍然看到总结之后的总结压缩历史
# ---------------------------------------------------------------------------
def test_summarization_feature_keeps_the_summary_in_model_requests():
    summarizer = SinopharmSummarizationMiddleware(
        model=_FakeModel(responses=[AIMessage(content="compressed summary")]),
        trigger=("messages", 4),
        keep=("messages", 2),
        token_counter=len,
    )
    model = _RecordingFakeModel(responses=[AIMessage(content="one"), AIMessage(content="two"), AIMessage(content="three")])
    graph = create_sinopharm_agent(
        model,
        system_prompt="You are a test agent.",
        features=RuntimeFeatures(summarization=summarizer, sandbox=False),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "factory-summary"}}

    for text in ("first", "second", "third"):
        result = graph.invoke({"messages": [HumanMessage(content=text)]}, config)

    assert result["summary_text"] == "compressed summary"
    assert "first" not in [message.content for message in result["messages"]]
    request = model.received[-1]
    assert any("compressed summary" in str(message.content) for message in request)
    # 耐用文本授权合同不得以提供方为第二 SystemMessage 达到。
    assert [index for index, message in enumerate(request) if isinstance(message, SystemMessage)] == [0]
    assert "You are a test agent." in request[0].content


# ---------------------------------------------------------------------------
# 45. token_budget = True 强制执行默认预算
# ---------------------------------------------------------------------------
def test_token_budget_true_enforces_the_default_budget():
    @tool("bash")
    def bash(command: str) -> str:
        """Run a fake shell command."""
        return "ok"

    over_budget = AIMessage(
        content="",
        tool_calls=[{"name": "bash", "args": {"command": "ls"}, "id": "call-1", "type": "tool_call"}],
        usage_metadata={"input_tokens": 250_000, "output_tokens": 0, "total_tokens": 250_000},
    )
    graph = create_sinopharm_agent(
        _FakeModel(responses=[over_budget, AIMessage(content="done")]),
        tools=[bash],
        features=RuntimeFeatures(token_budget=True, sandbox=False),
    )
    context = {"run_id": "run-1"}

    result = graph.invoke({"messages": [HumanMessage(content="go")]}, context=context)

    assert not any(isinstance(message, ToolMessage) for message in result["messages"])
    assert "TOKEN BUDGET EXCEEDED" in result["messages"][-1].content
    assert context["stop_reason"] == "token_capped"
