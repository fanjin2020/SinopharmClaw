"""固定运行阶段的公开参数和职责边界，避免将处理流程重新合回单一入口。"""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("module", "entry", "parameters"),
    [
        ("packages/harness/sinopharm/tools/builtins/task_tool.py", "task_tool", ["runtime", "prompt", "subagent_type", "tool_call_id", "acceptance_criteria", "description", "context_mode", "model_name"]),
        ("packages/harness/sinopharm/agents/lead_agent/agent.py", "_assemble_lead_agent", ["config", "app_config"]),
        ("packages/harness/sinopharm/agents/memory/backends/deermem/deermem/core/updater.py", "_apply_updates", ["self", "current_memory", "update_data", "thread_id", "metrics", "signals", "agent_name", "user_id", "capacity_decisions"]),
        ("packages/harness/sinopharm/subagents/executor.py", "_aexecute_admitted", ["self", "task", "result_holder"]),
        ("app/gateway/app.py", "_gateway_lifespan", ["app"]),
        ("packages/harness/sinopharm/client.py", "_stream_turn", ["self", "message", "thread_id"]),
        ("app/gateway/deps.py", "langgraph_runtime", ["app", "startup_config"]),
        ("app/gateway/routers/browser.py", "browser_stream", ["websocket", "thread_id"]),
        (
            "packages/harness/sinopharm/agents/lead_agent/agent.py",
            "build_middlewares",
            [
                "config",
                "model_name",
                "agent_name",
                "custom_middlewares",
                "available_skills",
                "assigned_skills",
                "memory_enabled",
                "owns_agent_skill_projection",
                "app_config",
                "deferred_setup",
                "mcp_routing_middleware",
                "user_id",
                "authorization_provider",
                "skill_authorization",
                "extensions",
                "subagent_execution_capacity",
            ],
        ),
    ],
)
def test_runtime_stage_contract(module, entry, parameters):
    tree = ast.parse((BACKEND / module).read_text(encoding="utf8"))
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    (target,) = [n for n in functions if n.name == entry]
    assert [arg.arg for arg in (*target.args.posonlyargs, *target.args.args, *target.args.kwonlyargs)] == parameters
    # 连同新增的辅助函数一起检查，防止只把原有长函数挪到不同名字下。
    assert not [(n.name, n.lineno) for n in functions if n.end_lineno - n.lineno + 1 > 300]
