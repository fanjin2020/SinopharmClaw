"""End-to-end: the subagent deferral recipe hides then promotes an MCP tool (#3341).

#3272 wired deferred MCP loading into the lead agent only. #3341 extends it to
subagents. This locks the *subagent build recipe* - the shared helpers the
executor now calls (``assemble_deferred_tools`` + ``get_deferred_tools_prompt_section``)
plus the ``DeferredToolFilterMiddleware`` that ``build_subagent_runtime_middlewares``
attaches - composing into the same hide/promote loop the lead has, under the
subagent's build shape (``system_prompt=None`` + a single ``SystemMessage``).

The hide/promote mechanics themselves are also covered for the lead path by
tests/test_deferred_promotion_integration.py; this asserts the subagent recipe
produces an equivalent loop without binding MCP schemas before promotion.

A second test (``test_subagent_builder_emits_working_deferred_filter``) closes the
remaining seam: it sources the filter from the *real* ``build_subagent_runtime_middlewares``
(the exact call ``executor._create_agent`` makes) rather than hand-constructing it, so a
regression in how the builder wires the setup into the filter - wrong catalog hash,
dropped filter, wrong deferred set - is caught at runtime. (Running the full real stack
is intentionally avoided: the other runtime middlewares need sandbox/thread infra to
execute, which would make the test flaky; their attachment + ordering is locked in
tests/test_tool_error_handling_middleware.py instead.)
"""

import asyncio

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool as as_tool

from deerflow.agents.middlewares.deferred_tool_filter_middleware import DeferredToolFilterMiddleware
from deerflow.agents.thread_state import ThreadState
from deerflow.tools.builtins.tool_search import assemble_deferred_tools, get_deferred_tools_prompt_section
from deerflow.tools.mcp_metadata import tag_mcp_tool


@as_tool
def active_tool(x: str) -> str:
    "An always-active tool."
    return x


@as_tool
def mcp_calc(expression: str) -> str:
    "Evaluate arithmetic."
    return expression


@as_tool
def mcp_other(x: str) -> str:
    "Another deferred MCP tool."
    return x


def test_subagent_deferral_recipe_hides_then_promotes():
    bound: list[list[str]] = []

    class RecordingModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            bound.append([getattr(t, "name", None) for t in tools])
            return self

    # 电话子智能体构建路径( E)executor._build_initial_state: 政策过滤工
    # 具 - > assemble_deferred_tools 附录 tool_search,失败关闭。
    filtered = [active_tool, tag_mcp_tool(mcp_calc), tag_mcp_tool(mcp_other)]
    final_tools, setup = assemble_deferred_tools(filtered, enabled=True)
    assert "tool_search" in [t.name for t in final_tools]
    assert setup.deferred_names == frozenset({"mcp_calc", "mcp_other"})

    # 电话子智能体将区域注入其单项 SystemMessage.
    section = get_deferred_tools_prompt_section(deferred_names=setup.deferred_names)
    assert "<available-deferred-tools>" in section
    assert "mcp_calc" in section and "mcp_other" in section

    turn1 = AIMessage(content="", tool_calls=[{"name": "tool_search", "args": {"query": "select:mcp_calc"}, "id": "c1", "type": "tool_call"}])
    turn2 = AIMessage(content="done")
    model = RecordingModel(messages=iter([turn1, turn2]))

    # 中间器件 DeferredToolFilterMiddleware 正是
    # build_subagent_runtime_middlewares 为这种设置所附加的(被测试/
    # test_tool_error_handling_middleware.py 所锁); 子智能体所建出行口 system_prompt
    # = None 所接通的 state_schema = ThreadState 所接通的。
    graph = create_agent(
        model=model,
        tools=final_tools,
        middleware=[DeferredToolFilterMiddleware(setup.deferred_names, setup.catalog_hash)],
        system_prompt=None,
        state_schema=ThreadState,
    )

    result = asyncio.run(graph.ainvoke({"messages": [SystemMessage(content=section), HumanMessage(content="use the deferred calculator", id="user-1")]}))

    assert len(bound) >= 2, f"expected >=2 model binds, got {bound}"
    # 转一:两个被推迟 MCP 的工具都隐藏在子智能体的模型装订上。
    assert "mcp_calc" not in bound[0] and "mcp_other" not in bound[0]
    # 转二:被搜索工具被推广。被未搜索工具被隐藏。
    assert "mcp_calc" in bound[1]
    assert "mcp_other" not in bound[1]
    # 晋升记录为图态，范围由目录散列所决定。
    assert result["promoted"] == {
        "catalog_hash": setup.catalog_hash,
        "names": ["mcp_calc"],
        "turn_id": "user-1",
    }


def test_subagent_builder_emits_working_deferred_filter():
    """The real build path the executor calls - ``build_subagent_runtime_middlewares`` -
    must emit a ``DeferredToolFilterMiddleware`` that actually hides/promotes through a
    graph. The recipe test above hand-builds the filter; this sources it from the real
    builder given a real setup, so a regression in the builder's wiring is caught: a
    wrong catalog hash silently stops promotion (turn 2 would keep mcp_calc hidden), a
    dropped filter stops hiding (turn 1 would bind mcp_calc)."""
    from deerflow.agents.middlewares.tool_error_handling_middleware import build_subagent_runtime_middlewares
    from deerflow.config.app_config import AppConfig, CircuitBreakerConfig
    from deerflow.config.guardrails_config import GuardrailsConfig
    from deerflow.config.model_config import ModelConfig
    from deerflow.config.sandbox_config import SandboxConfig

    bound: list[list[str]] = []

    class RecordingModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            bound.append([getattr(t, "name", None) for t in tools])
            return self

    filtered = [active_tool, tag_mcp_tool(mcp_calc), tag_mcp_tool(mcp_other)]
    final_tools, setup = assemble_deferred_tools(filtered, enabled=True)
    section = get_deferred_tools_prompt_section(deferred_names=setup.deferred_names)

    app_config = AppConfig(
        models=[
            ModelConfig(
                name="test-model",
                display_name="test-model",
                description=None,
                use="langchain_openai:ChatOpenAI",
                model="test-model",
                supports_vision=False,
            )
        ],
        sandbox=SandboxConfig(use="test"),
        guardrails=GuardrailsConfig(enabled=False),
        circuit_breaker=CircuitBreakerConfig(failure_threshold=7, recovery_timeout_sec=11),
    )

    # 准确的呼叫 executor._create_agent,
    # 将所生产的(不是手卷的)构建器的过滤器拉出， 因此
    # 它的线线线- 推迟集 + 分类散列 - 是正在测试的。
    middlewares = build_subagent_runtime_middlewares(app_config=app_config, model_name="test-model", deferred_setup=setup)
    deferred_filters = [m for m in middlewares if isinstance(m, DeferredToolFilterMiddleware)]
    assert len(deferred_filters) == 1, f"builder must emit exactly one deferred filter, got {[type(m).__name__ for m in middlewares]}"

    turn1 = AIMessage(content="", tool_calls=[{"name": "tool_search", "args": {"query": "select:mcp_calc"}, "id": "c1", "type": "tool_call"}])
    turn2 = AIMessage(content="done")
    model = RecordingModel(messages=iter([turn1, turn2]))

    # 只运行构建器生产的过滤器( 测试中的组件)。 其它运行时中件需要
    # 沙盒/ 线程到 * 执行 *, 因此在此运行整个堆栈会是片状的。
    # 在安全性被锁定在测试/ test_tool_error_handling_middleware.py
    # 之前， 它们的附件+ 命令。
    graph = create_agent(
        model=model,
        tools=final_tools,
        middleware=deferred_filters,
        system_prompt=None,
        state_schema=ThreadState,
    )
    result = asyncio.run(graph.ainvoke({"messages": [SystemMessage(content=section), HumanMessage(content="use the deferred calculator", id="user-1")]}))

    assert len(bound) >= 2, f"expected >=2 model binds, got {bound}"
    # 第1回:两个被推迟 MCP 的工具都隐藏着——由构建器出产的滤波器是活性的。
    assert "mcp_calc" not in bound[0] and "mcp_other" not in bound[0]
    # 转二:搜索工具被推广 - 证明建筑者将目录散列线线接通
    # 正确(错误的散列会留到这里隐藏 mcp_calc ).
    assert "mcp_calc" in bound[1]
    assert "mcp_other" not in bound[1]
    assert result["promoted"] == {
        "catalog_hash": setup.catalog_hash,
        "names": ["mcp_calc"],
        "turn_id": "user-1",
    }
