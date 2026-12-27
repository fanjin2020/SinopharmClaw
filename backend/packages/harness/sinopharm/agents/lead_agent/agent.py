"""主智能体工厂。

Langfuse 和 LangSmith 的回调在图调用根节点加入 ``config["callbacks"]``。
图内创建模型时必须传入 ``attach_tracing=False``，以免产生重复追踪，
也让 Langfuse 在根节点传递 ``session_id`` 和 ``user_id``。

适用位置包括网页草稿、引导创建、普通主智能体、摘要中间件、
``TitleMiddleware`` 的异步路径，以及 ``skill_manage`` 工具调用技能扫描的路径。
独立运行的扫描继续使用默认行为。新增图内模型调用时一并更新此处。
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.runnables import RunnableConfig

from sinopharm.agents.interaction_policy import resolve_run_interaction_policy
from sinopharm.agents.lead_agent.draft_prompt import AGENT_DRAFT_PROMPT
from sinopharm.agents.lead_agent.prompt import apply_lead_prompt_overlay, apply_prompt_template, has_bash_tool
from sinopharm.agents.middlewares.clarification_middleware import ClarificationMiddleware
from sinopharm.agents.middlewares.configured_extensions import load_configured_extension_middlewares
from sinopharm.agents.middlewares.dispatch_clarification import DispatchClarificationMiddleware
from sinopharm.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware
from sinopharm.agents.middlewares.memory_middleware import MemoryMiddleware
from sinopharm.agents.middlewares.model_content_compatibility_middleware import ModelContentCompatibilityMiddleware
from sinopharm.agents.middlewares.model_length_finish_reason_middleware import ModelLengthFinishReasonMiddleware
from sinopharm.agents.middlewares.safety_finish_reason_middleware import SafetyFinishReasonMiddleware
from sinopharm.agents.middlewares.subagent_limit_middleware import SubagentLimitMiddleware
from sinopharm.agents.middlewares.summarization_middleware import SinopharmSummarizationMiddleware, create_summarization_middleware
from sinopharm.agents.middlewares.terminal_response_middleware import TerminalResponseMiddleware
from sinopharm.agents.middlewares.title_middleware import TitleMiddleware
from sinopharm.agents.middlewares.todo_middleware import TodoMiddleware
from sinopharm.agents.middlewares.token_usage_middleware import CompletedSubagentUsageMiddleware, TokenUsageMiddleware
from sinopharm.agents.middlewares.tool_declarations import layer_one_outcome, narrow_declared_tools, verify_declared_tool_view
from sinopharm.agents.middlewares.tool_error_handling_middleware import build_lead_runtime_middlewares, build_restricted_runtime_middlewares
from sinopharm.agents.middlewares.view_image_middleware import ViewImageMiddleware
from sinopharm.agents.task_continuity.tools import append_task_continuity_tools
from sinopharm.agents.thread_state import get_thread_state_schema, normalize_middleware_state_schemas
from sinopharm.authz.principal import build_principal_from_context
from sinopharm.authz.provider import AuthzDecision, AuthzRequest
from sinopharm.authz.runtime import resolve_authorization_provider
from sinopharm.authz.tool_filter import apply_tool_authorization
from sinopharm.config.agents_config import agent_memory_allowed, load_runnable_agent_soul, validate_agent_name
from sinopharm.config.agents_config import load_runnable_agent_config as load_agent_config
from sinopharm.config.app_config import AppConfig, get_app_config
from sinopharm.config.browser_run_preferences import DispatchPreferences, browser_run_preferences
from sinopharm.config.memory_config import should_use_memory_tools
from sinopharm.config.subagents_config import (
    effective_subagent_concurrency,
    effective_total_subagents_per_run,
)
from sinopharm.models import create_chat_model
from sinopharm.models.reasoning import resolve_reasoning_contract, resolve_reasoning_request
from sinopharm.runtime.checkpoint_mode import (
    INTERNAL_CHECKPOINT_MODE_KEY,
    freeze_checkpoint_channel_mode,
    freeze_checkpoint_snapshot_frequency,
    frozen_checkpoint_channel_mode,
    inject_checkpoint_mode,
)
from sinopharm.scheduler.runtime import SCHEDULER_CAPABILITY_CONTEXT_KEY, is_scheduler_capability
from sinopharm.skills.types import Skill
from sinopharm.subagents.capacity import configured_subagent_max_running
from sinopharm.tools.hr_database import HR_DATABASE_PROMPT, HRDatabaseHistoryMiddleware, hr_database_reader, query_hr_database
from sinopharm.tracing import build_tracing_callbacks

logger = logging.getLogger(__name__)

_BOOTSTRAP_SKILL_NAMES = {"bootstrap"}

# 收发消息来自无信外评论员(任何人在 a GitHub 仓库等) 上),因此其运行环境对于像 ``update_agent`` 这样的被管理的工具来说不安全的通道。 相应的闸口位于:
# `_make_lead_agent`; 通道名称本身被被: ``run_context`` 所覆盖。
# ``ChannelManager._resolve_run_params``.
_WEBHOOK_CHANNELS: frozenset[str] = frozenset({"github"})


@dataclass(frozen=True)
class LeadAgentAssembly:
    """The compiled graph plus what it was assembled from.

    ``descriptor`` is typed loosely on purpose: this module is imported during
    LangGraph Server startup and must not pull the extension contract package
    into that import path.
    """

    graph: Any
    descriptor: Any
    effective_model: str | None = None


def unwrap_agent_graph(agent_result: Any) -> Any:
    """Unwrap a lead assembly, leaving any other factory result untouched.

    The Gateway factory returns ``LeadAgentAssembly(graph, descriptor)``, but a
    third-party or test factory may still return a bare graph. Type-checking
    the result rather than duck-typing ``.graph`` keeps both contracts valid.

    Lives beside the dataclass so "what counts as an assembly, and which
    attribute holds the graph" is answered in one place. Callers that must
    survive this module failing to import (the runtime worker, the Gateway's
    state accessor — both of which have to keep serving custom factories that
    never produce an assembly) guard the import and fall back to the result
    unchanged.
    """
    return agent_result.graph if isinstance(agent_result, LeadAgentAssembly) else agent_result


def _subagent_release_policy(
    app_config: AppConfig,
    *,
    enabled: bool,
    max_concurrent: int,
    max_total: int,
    allowed_subagents: list[str] | None = None,
) -> dict[str, object]:
    """Delegation limits as the run will actually enforce them.

    The per-type turn/timeout caps are read here rather than left implicit
    because a subagent config edit changes what the lead agent can spend
    without changing anything visible in the lead's own configuration.
    """
    policy: dict[str, object] = {
        "enabled": enabled,
        "max_concurrent": max_concurrent,
        "max_total": max_total,
        "type_allowlist": [],
        "runtime_limits": {},
    }
    if not enabled:
        return policy

    from sinopharm.subagents import get_available_subagent_names, get_subagent_config

    type_allowlist = sorted(set(get_available_subagent_names(app_config=app_config, allowed_subagents=allowed_subagents)))
    runtime_limits: dict[str, object] = {}
    for name in type_allowlist:
        subagent_config = get_subagent_config(name, app_config=app_config)
        if subagent_config is None:
            continue
        runtime_limits[name] = {
            "max_turns": subagent_config.max_turns,
            "timeout_seconds": subagent_config.timeout_seconds,
        }
    policy["type_allowlist"] = type_allowlist
    policy["runtime_limits"] = runtime_limits
    return policy


def _resolve_runtime_option(cfg: dict, key: str, agent_value, default):
    """Resolve a runtime option with ``request > agent config > default`` precedence.

    ``key in cfg`` (not ``cfg.get(key)``) distinguishes "request omitted the
    field" from "request set it to a falsy value", so a request-supplied
    ``thinking_enabled: false`` is honored instead of falling through to the
    agent default. ``agent_value`` is used only when it is not ``None`` (a
    custom agent's unset field means "do not override" — issue #4336).
    """
    if key in cfg:
        return cfg[key]
    if agent_value is not None:
        return agent_value
    return default


def _append_named_tools_without_conflicts(tools: list, new_tools: list, *, kind: str) -> None:
    """Append tools without dropping unrelated duplicate-named tools."""
    existing_names = {getattr(tool, "name", None) for tool in tools}
    for new_tool in new_tools:
        if new_tool.name in existing_names:
            logger.warning("%s tool name %r already exists and was skipped.", kind, new_tool.name)
            continue
        tools.append(new_tool)
        existing_names.add(new_tool.name)


def _append_memory_tools_without_name_conflicts(tools: list) -> None:
    """Append memory tools without dropping unrelated duplicate-named tools."""
    from sinopharm.agents.memory.tools import get_memory_tools

    _append_named_tools_without_conflicts(tools, get_memory_tools(), kind="Memory")


def _append_project_document_tools_if_pinned(tools: list, cfg: dict) -> None:
    """Append the project shelf tools only for runs with a pinned project context.

    Registration follows the admission-pinned ``PROJECT_CONTEXT_KEY`` and
    nothing else (`10.11): a non-project run never pays the tools' schema
    tokens and never sees them, while a project run keeps them even when
    instructions and shelf are both empty. The tools themselves read the same
    pinned key at call time and fail closed without it.
    """
    from sinopharm.runtime.context_keys import PROJECT_CONTEXT_KEY

    if PROJECT_CONTEXT_KEY not in cfg:
        return
    from sinopharm.projects.tools import get_project_document_tools

    _append_named_tools_without_conflicts(tools, get_project_document_tools(), kind="Project document")


def _get_runtime_config(config: RunnableConfig) -> dict:
    """Merge legacy configurable options with LangGraph runtime context."""
    cfg = dict(config.get("configurable", {}) or {})
    context = config.get("context", {}) or {}
    if isinstance(context, dict):
        cfg.update(context)
    return cfg


def _resolve_model_name(requested_model_name: str | None = None, *, app_config: AppConfig | None = None) -> str:
    """Resolve a runtime model name safely, falling back to default if invalid. Returns None if no models are configured."""
    app_config = app_config or get_app_config()
    default_model_name = app_config.models[0].name if app_config.models else None
    if default_model_name is None:
        raise ValueError("No chat models are configured. Please configure at least one model in config.yaml.")

    if requested_model_name and app_config.get_model_config(requested_model_name):
        return requested_model_name

    if requested_model_name and requested_model_name != default_model_name:
        logger.warning(f"Model '{requested_model_name}' not found in config; fallback to default model '{default_model_name}'.")
    return default_model_name


def _authorize_model_name(
    model_name: str,
    *,
    context: Mapping[str, Any],
    app_config: AppConfig,
) -> str:
    """Enforce ``model:use`` authorization on the resolved model name.

    When ``authorization.enabled`` is false this is a no-op (returns
    *model_name* unchanged). When enabled, the resolved model is checked
    against the provider's policy via ``authorize("model", "use")`` so the
    runtime path and the Gateway ``get_model`` route enforce the same
    action-scoped contract (matters for custom providers that distinguish
    ``list`` from ``use``). On deny, a graceful fallback to the first
    ``filter_resources``-allowed model is attempted (RFC `9: "fall back to an
    allowed default, not error, to avoid breaking runs"). If no model is
    allowed and ``fail_closed`` is true, ``ValueError`` is raised (matching
    the existing "no models configured" contract); fail-open returns the
    original name.

    Mirrors the Principal/provider pattern of ``apply_tool_authorization`` so
    the tool path and the model path share one identity source.
    """
    authz_config = app_config.authorization
    if authz_config.enabled is not True:
        return model_name

    provider = resolve_authorization_provider(authz_config)
    if provider is None:
        return model_name

    principal = build_principal_from_context(context, default_role=authz_config.default_role)
    all_names = [m.name for m in app_config.models]

    # 对照行动范围 ``model:use`` 政策检查已解决的模型。
    # 此与网关 ``get_model`` 路径， 也检查
    # ``authorize("model", "use")``。用于内置 RBAC 提供方
    # (忽略了 ``action``这相当于会员资格检查。对于惯例而言提
    # 供方区分 ``list`` 从 ``use``,它防止一个模型通过
    # ``filter_resources`` 但却被拒绝 ``use`` 从
    # 默默地选择在运行时。
    try:
        decision = provider.authorize(AuthzRequest(principal=principal, resource="model", action="use", target=model_name))
        if not isinstance(decision, AuthzDecision):
            raise TypeError("AuthorizationProvider.authorize must return AuthzDecision")
        if decision.allow:
            return model_name
    except Exception:
        logger.warning("Authorization provider failed while checking model:use for '%s'", model_name, exc_info=True)
        if authz_config.fail_closed:
            raise ValueError("No models are authorized for the current role (authorization provider error).")
        return model_name

    # 被否定-优雅回退:取出 ``filter_resources`` 说是
    # 可见 AND 的第一种也经过了 ``authorize("model", "use")``
    # 的型号。 对于内置 RBAC 提供方(忽略了
    # ``action`` ),这相当于取出第一个可见名。对于区分 ``list``
    # 和 ``use`` 的习惯提供方，它确保了回退实际上可以使用。
    try:
        allowed_names = provider.filter_resources(principal, "model", all_names)
        if not isinstance(allowed_names, list) or any(not isinstance(n, str) for n in allowed_names):
            raise TypeError("AuthorizationProvider.filter_resources must return list[str]")
    except Exception:
        logger.warning("Authorization provider failed while resolving allowed models", exc_info=True)
        if authz_config.fail_closed:
            raise ValueError("No models are authorized for the current role (authorization provider error).")
        return model_name

    for candidate in allowed_names:
        if candidate == model_name:
            continue  # 上文已否认
        try:
            cb_decision = provider.authorize(AuthzRequest(principal=principal, resource="model", action="use", target=candidate))
            if isinstance(cb_decision, AuthzDecision) and cb_decision.allow:
                logger.warning(
                    "Model '%s' is not authorized for the current role; fallback to '%s'.",
                    model_name,
                    candidate,
                )
                return candidate
        except Exception:
            logger.warning(
                "Authorization provider failed while checking model:use fallback for '%s'",
                candidate,
                exc_info=True,
            )
            if authz_config.fail_closed:
                raise ValueError("No models are authorized for the current role (authorization provider error).")
            return model_name
    if authz_config.fail_closed:
        raise ValueError("No models are authorized for the current role.")
    logger.warning("No models are authorized for the current role; fail_open allows '%s'.", model_name)
    return model_name


def _create_summarization_middleware(
    *,
    app_config: AppConfig | None = None,
    run_model_name: str | None = None,
    skip_memory_flush: bool = False,
    extensions=None,
) -> SinopharmSummarizationMiddleware | None:
    """Create and configure the summarization middleware from config.

    ``run_model_name`` is the resolved run model; it is the source of truth for
    ``model_name: null`` summarization and the explicit-summary-model fallback, so a
    custom agent's model is used instead of ``config.models[0]``.
    """
    return create_summarization_middleware(
        app_config=app_config,
        run_model_name=run_model_name,
        skip_memory_flush=skip_memory_flush,
        extensions=extensions,
    )


def _create_todo_list_middleware(is_plan_mode: bool) -> TodoMiddleware | None:
    """Create and configure the TodoList middleware.

    Args:
        is_plan_mode: Whether to enable plan mode with TodoList middleware.

    Returns:
        TodoMiddleware instance if plan mode is enabled, None otherwise.
    """
    if not is_plan_mode:
        return None

    # 自定义匹配 Sinopharm 样式的提示
    system_prompt = """
<todo_list_system>
You have access to the `write_todos` tool to help you manage and track complex multi-step objectives.

**CRITICAL RULES:**
- Mark todos as completed IMMEDIATELY after finishing each step - do NOT batch completions
- Keep EXACTLY ONE task as `in_progress` at any time (unless tasks can run in parallel)
- Update the todo list in REAL-TIME as you work - this gives users visibility into your progress
- DO NOT use this tool for simple tasks (< 3 steps) - just complete them directly

**When to Use:**
This tool is designed for complex objectives that require systematic tracking:
- Complex multi-step tasks requiring 3+ distinct steps
- Non-trivial tasks needing careful planning and execution
- User explicitly requests a todo list
- User provides multiple tasks (numbered or comma-separated list)
- The plan may need revisions based on intermediate results

**When NOT to Use:**
- Single, straightforward tasks
- Trivial tasks (< 3 steps)
- Purely conversational or informational requests
- Simple tool calls where the approach is obvious

**Best Practices:**
- Break down complex tasks into smaller, actionable steps
- Use clear, descriptive task names
- Remove tasks that become irrelevant
- Add new tasks discovered during implementation
- Don't be afraid to revise the todo list as you learn more

**Task Management:**
Writing todos takes time and tokens - use it when helpful for managing complex problems, not for simple requests.
</todo_list_system>
"""

    tool_description = """Use this tool to create and manage a structured task list for complex work sessions.

**IMPORTANT: Only use this tool for complex tasks (3+ steps). For simple requests, just do the work directly.**

## When to Use

Use this tool in these scenarios:
1. **Complex multi-step tasks**: When a task requires 3 or more distinct steps or actions
2. **Non-trivial tasks**: Tasks requiring careful planning or multiple operations
3. **User explicitly requests todo list**: When the user directly asks you to track tasks
4. **Multiple tasks**: When users provide a list of things to be done
5. **Dynamic planning**: When the plan may need updates based on intermediate results

## When NOT to Use

Skip this tool when:
1. The task is straightforward and takes less than 3 steps
2. The task is trivial and tracking provides no benefit
3. The task is purely conversational or informational
4. It's clear what needs to be done and you can just do it

## How to Use

1. **Starting a task**: Mark it as `in_progress` BEFORE beginning work
2. **Completing a task**: Mark it as `completed` IMMEDIATELY after finishing
3. **Updating the list**: Add new tasks, remove irrelevant ones, or update descriptions as needed
4. **Multiple updates**: You can make several updates at once (e.g., complete one task and start the next)

## Task States

- `pending`: Task not yet started
- `in_progress`: Currently working on (can have multiple if tasks run in parallel)
- `completed`: Task finished successfully

## Task Completion Requirements

**CRITICAL: Only mark a task as completed when you have FULLY accomplished it.**

Never mark a task as completed if:
- There are unresolved issues or errors
- Work is partial or incomplete
- You encountered blockers preventing completion
- You couldn't find necessary resources or dependencies
- Quality standards haven't been met

If blocked, keep the task as `in_progress` and create a new task describing what needs to be resolved.

## Best Practices

- Create specific, actionable items
- Break complex tasks into smaller, manageable steps
- Use clear, descriptive task names
- Update task status in real-time as you work
- Mark tasks complete IMMEDIATELY after finishing (don't batch completions)
- Remove tasks that are no longer relevant
- **IMPORTANT**: When you write the todo list, mark your first task(s) as `in_progress` immediately
- **IMPORTANT**: Unless all tasks are completed, always have at least one task `in_progress` to show progress

Being proactive with task management demonstrates thoroughness and ensures all requirements are completed successfully.

**Remember**: If you only need a few tool calls to complete a task and it's clear what to do, it's better to just do the task directly and NOT use this tool at all.
"""

    return TodoMiddleware(system_prompt=system_prompt, tool_description=tool_description)


# ThreadDataMiddleware 必须先于 SandboxMiddleware 确保 thread_id
# 提供 UploadsMiddleware 后于 ThreadDataMiddleware 后于 thread_id
# DanglingToolCallMiddleware 补丁缺失 ToolMessages 后于模型看到历
# 史 SummarizationMiddleware 后于(98730) 更早减少上下文后于
# ClarificationMiddleware 后于(98730) 后于其他处理 TodoListMiddleware 后允许管理做
# TitleMiddleware 在第一次交换 MemoryMiddleware 排队对话后生成标题，用于记忆更
# 新 TitleMiddleware 后 ViewImageMiddleware 应在 ClarificationMiddleware
# 前，在 LLM 后 ToolErrorHandlingMiddleware 在
# ClarificationMiddleware 前，将工具例外转换为 ToolMessages 后，即应注入图像细节。
# 发送给模型前处理其不支持的 URL 内容块，保留会话中原始消息。
def _run_limit_middlewares(app_config: AppConfig) -> list[AgentMiddleware]:
    """普通运行、草稿和人力查询共用部署方配置的重复调用与令牌预算限制。"""
    limits: list[AgentMiddleware] = []
    if app_config.loop_detection.enabled:
        limits.append(LoopDetectionMiddleware.from_config(app_config.loop_detection))
    if app_config.token_budget.enabled:
        from sinopharm.agents.middlewares.token_budget_middleware import TokenBudgetMiddleware

        limits.append(TokenBudgetMiddleware.from_config(app_config.token_budget))
    return limits


def _append_conversation_middlewares(middlewares, config, resolved_app_config, resolved_extensions, model_name, agent_name, memory_enabled):
    """在持久上下文之后依次处理摘要、计划、计量、标题、记忆和图片。"""
    summarization_middleware = _create_summarization_middleware(
        app_config=resolved_app_config,
        run_model_name=model_name,
        skip_memory_flush=not memory_enabled,
        extensions=resolved_extensions,
    )
    if summarization_middleware is not None:
        middlewares.append(summarization_middleware)

    cfg = _get_runtime_config(config)
    is_plan_mode = cfg.get("is_plan_mode", False)
    todo_list_middleware = _create_todo_list_middleware(is_plan_mode)
    if todo_list_middleware is not None:
        middlewares.append(todo_list_middleware)

    if resolved_app_config.token_usage.enabled:
        middlewares.append(TokenUsageMiddleware())

    middlewares.append(
        TitleMiddleware(
            app_config=resolved_app_config,
            extensions=resolved_extensions,
        )
    )

    if memory_enabled:
        if should_use_memory_tools(resolved_app_config.memory):
            from sinopharm.agents.memory.manager import backend_requires_passive_writes_in_tool_mode

            if backend_requires_passive_writes_in_tool_mode(resolved_app_config.memory.manager_class):
                middlewares.append(
                    MemoryMiddleware(
                        agent_name=agent_name,
                        memory_config=resolved_app_config.memory,
                        pii_redaction_config=getattr(resolved_app_config, "pii_redaction", None),
                    )
                )
        else:
            if resolved_app_config.memory.mode == "tool" and not resolved_app_config.memory.enabled:
                logger.warning("memory.mode is 'tool' but memory.enabled is false; memory tools will not be registered.")
            middlewares.append(
                MemoryMiddleware(
                    agent_name=agent_name,
                    memory_config=resolved_app_config.memory,
                    pii_redaction_config=getattr(resolved_app_config, "pii_redaction", None),
                )
            )

    model_config = resolved_app_config.get_model_config(model_name) if model_name else None
    if model_config is not None and model_config.supports_vision:
        middlewares.append(ViewImageMiddleware())
    return cfg


def _append_routing_and_limits(middlewares, cfg, resolved_app_config, deferred_setup, mcp_routing_middleware, subagent_execution_capacity):
    """工具路由先于延迟过滤，子任务计量在预算检查所需的位置接入。"""
    if mcp_routing_middleware is not None:
        middlewares.append(mcp_routing_middleware)

    if deferred_setup is not None and deferred_setup.deferred_names:
        from sinopharm.agents.middlewares.deferred_tool_filter_middleware import DeferredToolFilterMiddleware

        middlewares.append(DeferredToolFilterMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))
        from sinopharm.agents.middlewares.mcp_routing_middleware import assert_mcp_routing_before_deferred_filter

        assert_mcp_routing_before_deferred_filter(middlewares)

    from sinopharm.agents.middlewares.system_message_coalescing_middleware import SystemMessageCoalescingMiddleware

    middlewares.append(SystemMessageCoalescingMiddleware())

    subagent_enabled = cfg.get("subagent_enabled", False)
    effective_max_subagents_per_run: int | None = None
    if subagent_enabled:
        max_concurrent_subagents = effective_subagent_concurrency(
            cfg.get("max_concurrent_subagents"),
            resolved_app_config,
            execution_capacity=subagent_execution_capacity,
        )
        max_total_subagents = effective_total_subagents_per_run(cfg.get("max_total_subagents"), resolved_app_config)
        effective_max_subagents_per_run = max_total_subagents
        middlewares.append(SubagentLimitMiddleware(max_concurrent=max_concurrent_subagents, max_total=max_total_subagents))

    middlewares.extend(_run_limit_middlewares(resolved_app_config))
    token_budget_config = resolved_app_config.token_budget

    if token_budget_config.enabled and resolved_app_config.token_usage.enabled:
        middlewares.append(CompletedSubagentUsageMiddleware())

    middlewares.append(ModelContentCompatibilityMiddleware())
    return token_budget_config, effective_max_subagents_per_run


def _compose_lead_middlewares(middlewares, custom_middlewares, resolved_app_config, resolved_extensions, agent_name, model_name, token_budget_config, effective_max_subagents_per_run):
    """固定自定义中间件和终态检查的相对顺序，扩展只接收投影后的策略。"""
    if custom_middlewares:
        middlewares.extend(custom_middlewares)

    configured_middlewares = load_configured_extension_middlewares(resolved_app_config)
    if configured_middlewares:
        middlewares.extend(configured_middlewares)

    middlewares.append(TerminalResponseMiddleware())

    middlewares.append(ModelLengthFinishReasonMiddleware())

    safety_config = resolved_app_config.safety_finish_reason
    if safety_config.enabled:
        middlewares.append(SafetyFinishReasonMiddleware.from_config(safety_config))

    middlewares.append(ClarificationMiddleware())

    from sinopharm_extension_api import AgentScope

    from sinopharm.extensions.stack import compose_with_extensions

    if not resolved_extensions.has_middleware_contributors:
        return compose_with_extensions(middlewares, AgentScope.LEAD, None, resolved_extensions)

    from sinopharm_extension_api import AgentBuildContext

    from sinopharm.extensions.policy import project_host_policy

    return compose_with_extensions(
        middlewares,
        AgentScope.LEAD,
        AgentBuildContext(
            scope=AgentScope.LEAD,
            agent_name=agent_name,
            model_name=model_name,
            policy=project_host_policy(
                resolved_app_config,
                token_budget_config=token_budget_config,
                max_subagents_per_run=effective_max_subagents_per_run,
            ),
        ),
        resolved_extensions,
    )


def build_middlewares(
    config: RunnableConfig,
    model_name: str | None,
    agent_name: str | None = None,
    custom_middlewares: list[AgentMiddleware] | None = None,
    *,
    available_skills: set[str] | None = None,
    assigned_skills: dict[str, str] | None = None,
    memory_enabled: bool = True,
    owns_agent_skill_projection: bool = True,
    app_config: AppConfig | None = None,
    deferred_setup=None,
    mcp_routing_middleware: AgentMiddleware | None = None,
    user_id: str | None = None,
    authorization_provider=None,
    skill_authorization=None,
    extensions=None,
    subagent_execution_capacity: int | None = None,
):
    """Build the lead-agent middleware chain based on runtime configuration.

    Public entry point for the lead agent's full middleware composition. Used by
    ``make_lead_agent`` and by the embedded ``SinopharmClient`` (a lead-agent variant
    that needs the identical chain). Keep this name stable: it is imported across a
    module boundary, so renames/signature changes ripple into ``client.py``.

    Args:
        config: Runtime configuration containing configurable options like is_plan_mode.
        model_name: Resolved runtime model name; gates vision-only middleware.
        agent_name: If provided, MemoryMiddleware will use per-agent memory storage.
        memory_enabled: Whether this agent may read or write memory. The date-only
            dynamic context remains installed when memory is disabled.
        custom_middlewares: Optional list of custom middlewares to inject into the chain.
        owns_agent_skill_projection: Whether this lead middleware chain owns the
            thread's physical skill projection. Prompt-only bootstrap agents do
            not; their narrow skill set must not replace the thread view.
        app_config: Explicit AppConfig; falls back to ``get_app_config()`` when omitted.
        deferred_setup: Optional deferred-MCP-tool setup that attaches
            ``DeferredToolFilterMiddleware`` when ``tool_search`` is enabled.
        mcp_routing_middleware: Optional PR2 middleware that auto-promotes
            deferred MCP schemas before the deferred filter runs.
        user_id: Effective user ID for user-scoped skill loading. Passed through
            to ``SkillActivationMiddleware`` so it can resolve per-user custom skills.
        authorization_provider: Provider already resolved for assembly-time
            filtering. Reused by the execution-time authorization middleware.
        skill_authorization: Provider + principal already resolved for the
            skill visibility filter. Passed through to
            ``SkillActivationMiddleware`` so explicit slash activation also
            enforces the action-scoped ``skill:activate`` decision (custom
            providers may distinguish visibility from activation).
        subagent_execution_capacity: Startup-frozen process capacity used to
            keep advertised and enforced task concurrency aligned after reloads.
        extensions: Loaded extensions whose middleware contributions are merged
            into the final stack. Defaults to the process-wide set.

    Returns:
        List of middleware instances.
    """
    resolved_app_config = app_config or get_app_config()
    from sinopharm.extensions import get_agent_build_extensions

    resolved_extensions = extensions if extensions is not None else get_agent_build_extensions()
    runtime_middleware_kwargs = {
        "app_config": resolved_app_config,
        "lazy_init": True,
    }
    if available_skills is not None:
        runtime_middleware_kwargs["available_skills"] = available_skills
    if not owns_agent_skill_projection:
        runtime_middleware_kwargs["owns_agent_skill_projection"] = False
    if authorization_provider is not None:
        runtime_middleware_kwargs["authorization_provider"] = authorization_provider
    if skill_authorization is not None:
        runtime_middleware_kwargs["skill_authorization"] = skill_authorization
    if user_id is not None:
        runtime_middleware_kwargs["user_id"] = user_id
    if authorization_provider is not None and deferred_setup is not None:
        runtime_middleware_kwargs["deferred_setup"] = deferred_setup
    middlewares = build_lead_runtime_middlewares(**runtime_middleware_kwargs)
    preferences = browser_run_preferences(config.get("context"))
    if preferences is not None and user_id:
        if isinstance(preferences, DispatchPreferences):
            middlewares.insert(0, DispatchClarificationMiddleware(preferences.clarify))
    if preferences is not None and preferences.chat_history_turns is not None:
        from sinopharm.agents.middlewares.chat_history_window_middleware import ChatHistoryWindowMiddleware

        middlewares.insert(0, ChatHistoryWindowMiddleware(preferences.chat_history_turns))

    from sinopharm.agents.middlewares.dynamic_context_middleware import DynamicContextMiddleware

    middlewares.append(
        DynamicContextMiddleware(
            agent_name=agent_name,
            app_config=resolved_app_config,
            memory_enabled=memory_enabled,
        )
    )

    from sinopharm.agents.middlewares.skill_activation_middleware import SkillActivationMiddleware

    # 激活和上下文持久化共享本轮标记，防止把其他来源的技能标记混入本轮。
    slash_source_owner_token = secrets.token_urlsafe(24)
    middlewares.append(
        SkillActivationMiddleware(
            available_skills=available_skills,
            assigned_skills=assigned_skills,
            app_config=resolved_app_config,
            user_id=user_id,
            # 激活和上下文持久化共享本轮标记，防止把其他来源的技能标记混入本轮。
            slash_source_owner_token=slash_source_owner_token,
            skill_authorization=skill_authorization,
        )
    )

    if deferred_setup is not None and deferred_setup.deferred_names:
        from sinopharm.agents.middlewares.tool_promotion_audit_middleware import DeferredToolPromotionAuditMiddleware

        middlewares.append(DeferredToolPromotionAuditMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))

    from sinopharm.agents.middlewares.durable_context_middleware import DurableContextMiddleware

    middlewares.append(
        DurableContextMiddleware(
            skills_container_path=resolved_app_config.skills.container_path,
            skill_file_read_tool_names=resolved_app_config.summarization.skill_file_read_tool_names,
            inject_tool_artifacts=resolved_app_config.tool_artifacts.enabled and resolved_app_config.tool_artifacts.inject_model_context,
            task_continuity_enabled=getattr(getattr(resolved_app_config, "task_continuity", None), "enabled", False) is True,
            pii_redaction_config=getattr(resolved_app_config, "pii_redaction", None),
            skill_authorization=skill_authorization,
            entry_decisions_owner_token=slash_source_owner_token,
        )
    )

    cfg = _append_conversation_middlewares(middlewares, config, resolved_app_config, resolved_extensions, model_name, agent_name, memory_enabled)
    budget, max_subagents = _append_routing_and_limits(middlewares, cfg, resolved_app_config, deferred_setup, mcp_routing_middleware, subagent_execution_capacity)
    return _compose_lead_middlewares(middlewares, custom_middlewares, resolved_app_config, resolved_extensions, agent_name, model_name, budget, max_subagents)


def _available_skill_names(agent_config, is_bootstrap: bool) -> set[str] | None:
    if is_bootstrap:
        return set(_BOOTSTRAP_SKILL_NAMES)
    if agent_config and agent_config.skills is not None:
        return set(agent_config.skills)
    return None


def _load_enabled_available_skills(available_skills: set[str] | None, *, app_config: AppConfig, user_id: str | None = None) -> list[Skill]:
    try:
        from sinopharm.agents.lead_agent.prompt import get_enabled_skills_for_config

        skills = get_enabled_skills_for_config(app_config, user_id=user_id)
    except Exception:
        logger.exception("Failed to load enabled skills")
        raise

    if available_skills is None:
        return skills
    return [skill for skill in skills if skill.name in available_skills]


def make_lead_agent(config: RunnableConfig):
    """LangGraph graph factory; keep the signature compatible with LangGraph Server."""
    return assemble_lead_agent(config).graph


def assemble_lead_agent(
    config: RunnableConfig,
    *,
    app_config: AppConfig | None = None,
) -> LeadAgentAssembly:
    """Return the compiled lead graph together with its assembly descriptor.

    Gateway workers use this explicit assembly result so what the agent was
    built from does not have to be recovered from LangGraph private runtime
    keys or mutable graph attributes. ``make_lead_agent`` remains the
    graph-only LangGraph Server ABI declared in ``langgraph.json``.
    """
    runtime_config = _get_runtime_config(config)
    runtime_app_config = app_config or runtime_config.get("app_config")
    if not isinstance(runtime_app_config, AppConfig):
        runtime_app_config = get_app_config()
    # 检查点模式的优先级由 test_checkpoint_mode.py 覆盖。
    # 首次初始化以应用配置为准，忽略客户端提交的同名配置。
    # 进程已选定模式后，网关或工作进程注入的模式必须与之相符。
    frozen_mode = frozen_checkpoint_channel_mode()
    if frozen_mode is None:
        requested_mode = runtime_app_config.database.checkpoint_channel_mode
    else:
        requested_mode = (config.get("configurable", {}) or {}).get(
            INTERNAL_CHECKPOINT_MODE_KEY,
            runtime_app_config.database.checkpoint_channel_mode,
        )
    mode = freeze_checkpoint_channel_mode(requested_mode)
    # 快照间隔与检查点模式一起固定，修改后需要重启进程。
    freeze_checkpoint_snapshot_frequency(runtime_app_config.database.checkpoint_delta.snapshot_frequency)
    inject_checkpoint_mode(config, mode)
    return _assemble_lead_agent(config, app_config=runtime_app_config)


def _make_lead_agent(config: RunnableConfig, *, app_config: AppConfig):
    """Internal graph-only entry point.

    Kept as a graph-returning wrapper because callers inside the harness (and
    the model-resolution tests) want the compiled graph without the mode
    freeze that :func:`assemble_lead_agent` performs.
    """
    return _assemble_lead_agent(config, app_config=app_config).graph


def _complete_assembly(
    *,
    config: RunnableConfig,
    graph: Any,
    namespace: str,
    agent_name: str,
    requested_model: str | None,
    effective_model: str,
    model_config: object,
    model_overrides: dict[str, object] | None = None,
    thinking_enabled: bool,
    reasoning_effort: object,
    rendered_base_prompt: str,
    tools: list[object],
    middlewares: list[object],
    deferred_names: frozenset[str],
    enabled_skills: list[object],
    effective_policies: dict[str, object],
) -> LeadAgentAssembly:
    """Describe the finished graph and hand the description to observers.

    The recursion limit is folded in here rather than at either call site: it
    is a per-invocation budget the Gateway clamps, so it belongs to the
    assembly even though nothing inside the factory chose it.

    Building the descriptor hashes every tool's description and JSON schema
    and probes every middleware — real work on every assembly. Skipped
    entirely when no observer is registered to receive it, mirroring
    ``notify_agent_assembled``'s own zero-observer fast path.
    """
    from sinopharm.extensions import get_agent_build_extensions

    resolved_extensions = get_agent_build_extensions()
    from sinopharm.runtime.assembly_evidence import capture_requested

    if not resolved_extensions.has_agent_assembly_observers and not capture_requested():
        return LeadAgentAssembly(graph=graph, descriptor=None, effective_model=effective_model)

    from sinopharm.agents.assembly_descriptor import build_assembly_descriptor
    from sinopharm.extensions.notify import notify_agent_assembled

    resolved_policies = dict(effective_policies)
    resolved_policies.setdefault(
        "recursion_limit",
        config.get("recursion_limit", "framework-default"),
    )
    descriptor = build_assembly_descriptor(
        namespace=namespace,
        agent_name=agent_name,
        requested_model=requested_model,
        effective_model=effective_model,
        model_config=model_config,
        model_overrides=model_overrides,
        thinking_enabled=thinking_enabled,
        reasoning_effort=reasoning_effort,
        rendered_base_prompt=rendered_base_prompt,
        tools=tools,
        middlewares=middlewares,
        deferred_names=deferred_names,
        enabled_skills=enabled_skills,
        effective_policies=resolved_policies,
    )
    notify_agent_assembled(descriptor, resolved_extensions)
    return LeadAgentAssembly(graph=graph, descriptor=descriptor, effective_model=effective_model)


class _LeadAgentBuilder:
    """每次装配创建一个实例，隔离用户、可见技能和模型选择，不在会话间缓存。"""

    def __init__(self, config: RunnableConfig, app_config: AppConfig):
        self.config = config
        self.resolved_app_config = app_config
        self.cfg = _get_runtime_config(self.config)
        self.mode = (self.config.get("configurable", {}) or {}).get(
            INTERNAL_CHECKPOINT_MODE_KEY,
            self.resolved_app_config.database.checkpoint_channel_mode,
        )

        from sinopharm.runtime.user_context import resolve_config_user_id

        self.resolved_user_id = resolve_config_user_id(self.config)

        self.requested_model_name: str | None = self.cfg.get("model_name") or self.cfg.get("model")
        self.is_bootstrap = self.cfg.get("is_bootstrap", False)
        self.is_bootstrap_draft = self.is_bootstrap is True and self.cfg.get("bootstrap_draft") is True
        self.is_plan_mode = not self.is_bootstrap_draft and self.cfg.get("is_plan_mode", False)
        requested_subagent_enabled = self.cfg.get("subagent_enabled", False)
        self.subagent_execution_capacity = configured_subagent_max_running()
        self.max_concurrent_subagents = effective_subagent_concurrency(
            self.cfg.get("max_concurrent_subagents"),
            self.resolved_app_config,
            execution_capacity=self.subagent_execution_capacity,
        )
        self.max_total_subagents = effective_total_subagents_per_run(self.cfg.get("max_total_subagents"), self.resolved_app_config)
        self.interaction_policy = resolve_run_interaction_policy(self.config)
        self.non_interactive = not self.interaction_policy.allows_clarification
        self.runtime_context = self.config.get("context")
        self.scheduler_capability = self.runtime_context.get(SCHEDULER_CAPABILITY_CONTEXT_KEY) if isinstance(self.runtime_context, Mapping) else None
        if self.is_bootstrap or self.cfg.get("is_subagent") or not is_scheduler_capability(self.scheduler_capability) or self.scheduler_capability.mode != self.interaction_policy.mode.value:
            self.scheduler_capability = None
        self.agent_name = validate_agent_name(self.cfg.get("agent_name"))

        self.agent_config = load_agent_config(self.agent_name, user_id=self.resolved_user_id) if not self.is_bootstrap else None
        self.skill_plan = getattr(hr_database_reader(self.runtime_context), "__dict__", {}).get("skill_plan")
        self.is_database_agent = bool(getattr(self.agent_config, "database_source_ids", [])) or self.skill_plan is not None
        self.is_restricted_run = self.is_bootstrap_draft or self.is_database_agent
        self.is_plan_mode = self.is_plan_mode and not self.is_database_agent
        self.memory_enabled = not self.is_bootstrap_draft and agent_memory_allowed(self.agent_config)
        self.allowed_subagents = getattr(self.agent_config, "allowed_subagents", None) if self.agent_config is not None else None
        self.subagent_enabled = bool(not self.is_restricted_run and requested_subagent_enabled and self.allowed_subagents != [])
        self.config.setdefault("configurable", {})["subagent_enabled"] = self.subagent_enabled
        if isinstance(self.config.get("context"), dict):
            self.config["context"]["subagent_enabled"] = self.subagent_enabled
        if self.is_database_agent:
            self.available_skills = set(self.agent_config.skills or [])
        else:
            self.available_skills = set() if self.is_bootstrap_draft else _available_skill_names(self.agent_config, self.is_bootstrap)

    def _authorize_skills(self):
        """即使智能体没有显式限制技能，也先按当前用户的授权过滤候选项。"""
        from sinopharm.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization

        self.skill_authorization = resolve_skill_authorization(self.cfg, self.resolved_app_config)
        candidate_skill_names = None
        if self.available_skills is None and self.skill_authorization is not None:
            try:
                from sinopharm.agents.lead_agent.prompt import get_enabled_skills_for_config

                candidate_skill_names = [s.name for s in get_enabled_skills_for_config(self.resolved_app_config, user_id=self.resolved_user_id)]
            except Exception:
                logger.warning("Failed to pre-load enabled skills for authorization candidates", exc_info=True)

        self.available_skills = filter_available_skills_by_authorization(
            self.available_skills,
            context=self.cfg,
            app_config=self.resolved_app_config,
            user_id=self.resolved_user_id,
            candidate_skill_names=candidate_skill_names,
            authorization=self.skill_authorization,
        )

    def _resolve_model(self):
        """分别校验用户明确选择的模型和默认模型，再按模型能力约束推理选项。"""
        self.agent_model_name = self.agent_config.model if self.agent_config and self.agent_config.model else None

        agent_thinking = getattr(self.agent_config, "thinking_enabled", None) if self.agent_config else None
        agent_reasoning = getattr(self.agent_config, "reasoning_effort", None) if self.agent_config else None
        self.thinking_enabled = bool(_resolve_runtime_option(self.cfg, "thinking_enabled", agent_thinking, True))
        self.reasoning_effort = _resolve_runtime_option(self.cfg, "reasoning_effort", agent_reasoning, None)

        agent_model_settings = getattr(self.agent_config, "model_settings", None) if self.agent_config else None
        self.agent_model_overrides = agent_model_settings.model_dump(exclude_none=True) if agent_model_settings else None

        self.model_name = _resolve_model_name(self.requested_model_name or self.agent_model_name, app_config=self.resolved_app_config)

        explicit_selection = self.cfg.get("model_selection_requested")
        if explicit_selection is not None:
            from sinopharm.models.selection import authorize_selected_model

            if not isinstance(explicit_selection, str) or explicit_selection != self.requested_model_name:
                raise ValueError("An explicit model selection must carry the same model_name.")
            if explicit_selection != self.model_name:
                raise ValueError("The explicitly selected model is not configured.")
            authorize_selected_model(self.model_name, context=self.cfg, app_config=self.resolved_app_config)
        else:
            self.model_name = _authorize_model_name(self.model_name, context=self.cfg, app_config=self.resolved_app_config)

        self.model_config = self.resolved_app_config.get_model_config(self.model_name)

        if self.model_config is None:
            raise ValueError("No chat model could be resolved. Please configure at least one model in config.yaml or provide a valid 'model_name'/'model' in the request.")
        reasoning_contract = resolve_reasoning_contract(self.model_config)
        resolved_reasoning = resolve_reasoning_request(reasoning_contract, thinking_enabled=self.thinking_enabled, reasoning_effort=self.reasoning_effort)
        if "thinking_unsupported" in resolved_reasoning.adjustments:
            logger.warning(f"Thinking mode is enabled but model '{self.model_name}' does not support it; fallback to non-thinking mode.")
        elif resolved_reasoning.adjustments:
            logger.info("Model '%s': reasoning request adjusted by its capability contract (%s)", self.model_name, ", ".join(resolved_reasoning.adjustments))
        self.thinking_enabled = resolved_reasoning.thinking_enabled
        if reasoning_contract.source == "contract":
            self.reasoning_effort = resolved_reasoning.reasoning_effort

        logger.info(
            "Create Agent(%s) -> thinking_enabled: %s, reasoning_effort: %s, model_name: %s, is_plan_mode: %s, subagent_enabled: %s, max_concurrent_subagents: %s, max_total_subagents: %s",
            self.agent_name or "default",
            self.thinking_enabled,
            self.reasoning_effort,
            self.model_name,
            self.is_plan_mode,
            self.subagent_enabled,
            self.max_concurrent_subagents,
            self.max_total_subagents,
        )

    def _prepare_metadata(self):
        """仅使用已授权的创建者技能，其他能力和追踪元数据沿用当前请求身份。"""
        from sinopharm.authz.skill_filter import skill_activation_allowed

        self.assigned_skills = {}
        owner_id = getattr(self.agent_config, "_assigned_owner_id", None)
        if not self.is_database_agent and owner_id and self.agent_config.skills is not None and self.available_skills:
            from sinopharm.agents.lead_agent.prompt import load_bound_skill_guidance

            preferences = browser_run_preferences(self.runtime_context)
            bound, self.assigned_skills, oversized = load_bound_skill_guidance(
                {name for name in self.available_skills if skill_activation_allowed(self.skill_authorization, name)},
                app_config=self.resolved_app_config,
                user_id=owner_id,
                max_context_bytes=preferences.skill_context_bytes if preferences is not None else None,
                custom_only=True,
            )
            if oversized:
                logger.info("已分配技能超过本轮上下文上限，跳过 %d 项", len(oversized))
            self.available_skills = {skill.name for skill in bound} - self.assigned_skills.keys()

        if "metadata" not in self.config:
            self.config["metadata"] = {}

        self.config["metadata"].update(
            {
                "agent_name": self.agent_name or "default",
                "model_name": self.model_name or "default",
                "thinking_enabled": self.thinking_enabled,
                "reasoning_effort": self.reasoning_effort,
                "is_plan_mode": self.is_plan_mode,
                "subagent_enabled": self.subagent_enabled,
                "tool_groups": self.agent_config.tool_groups if self.agent_config else None,
                "mcp_plugins": getattr(self.agent_config, "mcp_plugins", None),
                "available_skills": sorted(self.available_skills) if self.available_skills is not None else None,
                "allowed_subagents": list(self.allowed_subagents) if self.allowed_subagents is not None else None,
                "memory_enabled": self.memory_enabled,
            }
        )

        tracing_callbacks = build_tracing_callbacks()
        if tracing_callbacks:
            existing = self.config.get("callbacks") or []
            if not isinstance(existing, list):
                existing = list(existing)
            self.config["callbacks"] = [*existing, *tracing_callbacks]

    def _build_restricted(self) -> LeadAgentAssembly:
        """草稿与数据库智能体只装配允许的工具，不进入通用工具发现流程。"""
        from sinopharm.authz.skill_filter import skill_activation_allowed

        chat_model = create_chat_model(
            name=self.model_name,
            thinking_enabled=self.thinking_enabled,
            reasoning_effort=self.reasoning_effort,
            app_config=self.resolved_app_config,
            attach_tracing=False,
            **({"model_overrides": self.agent_model_overrides} if self.is_database_agent and self.agent_model_overrides else {}),
        )
        middlewares: list[AgentMiddleware] = []
        scoped_tools = []
        authorization_provider = None
        enabled_skills: list[Skill] = []
        system_prompt = AGENT_DRAFT_PROMPT
        if self.is_database_agent:
            preferences = browser_run_preferences(self.runtime_context)
            db_options = getattr(self.agent_config, "database_capabilities", None)
            if hr_database_reader(self.runtime_context) is not None and (db_options is None or db_options.data_query):
                scoped_tools, authorization_provider = apply_tool_authorization([query_hr_database], context=self.cfg, app_config=self.resolved_app_config)
            profile_reader = hr_database_reader(self.runtime_context) if preferences is not None and self.resolved_user_id and scoped_tools else None
            if preferences is not None and self.resolved_user_id:
                if isinstance(preferences, DispatchPreferences):
                    middlewares.insert(0, DispatchClarificationMiddleware(preferences.clarify))
            soul = load_runnable_agent_soul(self.agent_name, user_id=self.resolved_user_id) or ""
            documents = {}
            oversized = []
            if self.skill_plan is None and scoped_tools and self.available_skills and (db_options is None or db_options.skill_guidance):
                from sinopharm.agents.lead_agent.prompt import load_bound_skill_guidance

                allowed_skills = {name for name in self.available_skills if skill_activation_allowed(self.skill_authorization, name)}
                selection = getattr(profile_reader, "__dict__", {}).get("dispatch_selection")
                if selection is not None:
                    allowed_skills &= {selection.skill} if selection.skill else set()
                enabled_skills, documents, oversized = load_bound_skill_guidance(
                    allowed_skills,
                    app_config=self.resolved_app_config,
                    user_id=self.agent_config._assigned_owner_id or self.resolved_user_id,
                    max_context_bytes=preferences.skill_context_bytes if preferences is not None else None,
                )
            system_prompt = HR_DATABASE_PROMPT
            if self.skill_plan is not None:
                from sinopharm.tools.skill_plan import SkillPlanMiddleware, query_skill_plan

                if scoped_tools and profile_reader:
                    scoped_tools, authorization_provider = apply_tool_authorization([query_skill_plan], context=self.cfg, app_config=self.resolved_app_config)
                else:
                    scoped_tools = []
                middlewares.append(
                    SkillPlanMiddleware(
                        self.skill_plan.guidance,
                        [step.step_id for step in self.skill_plan.plan.steps],
                        self.skill_plan.verify,
                        studio=bool(getattr(self.skill_plan, "studio", None)),
                        scheduled_report=bool(getattr(self.skill_plan, "scheduled_report", None)),
                    )
                )
            else:
                middlewares.append(
                    HRDatabaseHistoryMiddleware(
                        reader=profile_reader,
                        guidance=soul,
                        skill_documents=documents,
                        oversized_skills=oversized,
                        capabilities=db_options,
                        thread_id=(self.runtime_context or {}).get("thread_id", ""),
                        follow_up_context=self.agent_config.database_follow_up_context,
                        history_turns=preferences.chat_history_turns if preferences is not None else None,
                    )
                )
            if not scoped_tools:
                system_prompt += "\n当前运行没有数据查询权限。不得声称查询过数据库。"
        system_prompt = apply_lead_prompt_overlay(system_prompt, self.resolved_app_config)
        middlewares.extend(build_restricted_runtime_middlewares(app_config=self.resolved_app_config, authorization_provider=authorization_provider, has_tools=bool(scoped_tools)))
        middlewares.extend(_run_limit_middlewares(self.resolved_app_config))
        if self.resolved_app_config.token_usage.enabled:
            middlewares.append(TokenUsageMiddleware())
        middlewares.extend(
            [
                TitleMiddleware(app_config=self.resolved_app_config),
                ModelContentCompatibilityMiddleware(),
                TerminalResponseMiddleware(),
                ModelLengthFinishReasonMiddleware(),
            ]
        )
        if self.resolved_app_config.safety_finish_reason.enabled:
            middlewares.append(SafetyFinishReasonMiddleware.from_config(self.resolved_app_config.safety_finish_reason))
        bound_middlewares = normalize_middleware_state_schemas(middlewares, self.mode)
        graph = create_agent(
            model=chat_model,
            tools=scoped_tools,
            middleware=bound_middlewares,
            system_prompt=system_prompt,
            state_schema=get_thread_state_schema(self.mode),
            context_schema=dict,
        )
        return _complete_assembly(
            config=self.config,
            graph=graph,
            namespace="sinopharm",
            agent_name="bootstrap" if self.is_bootstrap_draft else self.agent_name,
            requested_model=self.requested_model_name or self.agent_model_name,
            effective_model=self.model_name,
            model_overrides=self.agent_model_overrides if self.is_database_agent else None,
            model_config=self.model_config,
            thinking_enabled=self.thinking_enabled,
            reasoning_effort=self.reasoning_effort,
            rendered_base_prompt=system_prompt,
            tools=scoped_tools,
            middlewares=bound_middlewares,
            deferred_names=frozenset(),
            enabled_skills=enabled_skills,
            effective_policies={"bootstrap": True, "bootstrap_draft": True} if self.is_bootstrap_draft else {"hr_database": True},
        )

    def _build_bootstrap(self, enabled_skills, skill_search_enabled, container_base_path) -> LeadAgentAssembly:
        """配置智能体时使用初始化工具和初始化技能清单。"""
        from sinopharm.skills.describe import build_skill_search_setup
        from sinopharm.tools import get_available_tools
        from sinopharm.tools.builtins import setup_agent
        from sinopharm.tools.builtins.tool_search import assemble_deferred_tools, build_mcp_routing_middleware

        bootstrap_skills = [s for s in enabled_skills if s.name in _BOOTSTRAP_SKILL_NAMES]
        skill_setup = build_skill_search_setup(
            bootstrap_skills,
            enabled=skill_search_enabled,
            container_base_path=container_base_path,
            skill_authorization=self.skill_authorization,
        )
        chat_model = create_chat_model(name=self.model_name, thinking_enabled=self.thinking_enabled, app_config=self.resolved_app_config, attach_tracing=False)
        raw_tools = get_available_tools(model_name=self.model_name, subagent_enabled=self.subagent_enabled, app_config=self.resolved_app_config, chat_model=chat_model) + [setup_agent]
        configured_tools = raw_tools
        configured_tools = [tool for tool in configured_tools if tool.name not in self.interaction_policy.disabled_tool_names]
        authorization_candidates = [*configured_tools]
        if skill_setup.describe_skill_tool:
            authorization_candidates.append(skill_setup.describe_skill_tool)
        if self.memory_enabled and should_use_memory_tools(self.resolved_app_config.memory):
            _append_memory_tools_without_name_conflicts(authorization_candidates)
        _append_project_document_tools_if_pinned(authorization_candidates, self.cfg)
        append_task_continuity_tools(authorization_candidates, self.resolved_app_config)
        configured_tool_ids = {id(tool) for tool in configured_tools}
        authorized_tools, _authz_provider = apply_tool_authorization(
            authorization_candidates,
            context=self.cfg,
            app_config=self.resolved_app_config,
        )
        layer_one = layer_one_outcome(authorization_candidates, authorized_tools)
        configured_tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
        late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]
        final_tools, setup = assemble_deferred_tools(configured_tools, enabled=self.resolved_app_config.tool_search.enabled)
        final_tools.extend(late_tools)
        mcp_routing_middleware = build_mcp_routing_middleware(
            final_tools,
            setup,
            top_k=self.resolved_app_config.tool_search.auto_promote_top_k,
        )
        middlewares = build_middlewares(
            self.config,
            model_name=self.model_name,
            agent_name=self.agent_name,
            available_skills=self.available_skills,
            memory_enabled=self.memory_enabled,
            owns_agent_skill_projection=False,
            app_config=self.resolved_app_config,
            deferred_setup=setup,
            mcp_routing_middleware=mcp_routing_middleware,
            user_id=self.resolved_user_id,
            authorization_provider=_authz_provider,
            skill_authorization=self.skill_authorization,
            subagent_execution_capacity=self.subagent_execution_capacity,
        )
        middlewares, declared_authorized = narrow_declared_tools(
            middlewares,
            outcome=layer_one,
            context=self.cfg,
            app_config=self.resolved_app_config,
            authorization_provider=_authz_provider,
        )
        system_prompt = apply_prompt_template(
            subagent_enabled=self.subagent_enabled,
            max_concurrent_subagents=self.max_concurrent_subagents,
            max_total_subagents=self.max_total_subagents,
            available_skills=self.available_skills,
            app_config=self.resolved_app_config,
            deferred_names=setup.deferred_names,
            user_id=self.resolved_user_id,
            skill_names=skill_setup.skill_names if skill_search_enabled else None,
            allowed_subagents=self.allowed_subagents,
            subagent_execution_capacity=self.subagent_execution_capacity,
            interaction_policy=self.interaction_policy,
            memory_enabled=self.memory_enabled,
            bash_available=has_bash_tool(authorized_tools),
        )
        bound_middlewares = normalize_middleware_state_schemas(middlewares, self.mode)
        verify_declared_tool_view(bound_middlewares, authorized_names=declared_authorized)
        graph = create_agent(
            model=chat_model,
            tools=final_tools,
            middleware=bound_middlewares,
            system_prompt=system_prompt,
            state_schema=get_thread_state_schema(self.mode),
            context_schema=dict,
        )
        return _complete_assembly(
            config=self.config,
            graph=graph,
            namespace="sinopharm",
            agent_name="bootstrap",
            requested_model=self.requested_model_name or self.agent_model_name,
            effective_model=self.model_name,
            model_config=self.model_config,
            thinking_enabled=self.thinking_enabled,
            reasoning_effort=None,
            rendered_base_prompt=system_prompt,
            tools=final_tools,
            middlewares=middlewares,
            deferred_names=setup.deferred_names,
            enabled_skills=bootstrap_skills,
            effective_policies={
                "bootstrap": True,
                "non_interactive": self.non_interactive,
                "plan_mode": self.is_plan_mode,
                "subagents": _subagent_release_policy(
                    self.resolved_app_config,
                    enabled=self.subagent_enabled,
                    max_concurrent=self.max_concurrent_subagents,
                    max_total=self.max_total_subagents,
                    allowed_subagents=self.allowed_subagents,
                ),
                "deferred_tools": {
                    "enabled": self.resolved_app_config.tool_search.enabled,
                    "catalog_hash": setup.catalog_hash,
                },
                "deferred_skills": skill_search_enabled,
            },
        )

    def _build_standard(self, enabled_skills, skill_search_enabled, container_base_path) -> LeadAgentAssembly:
        """常规模式下按账号范围装配工具，显式选择的子模型另行授权。"""
        from sinopharm.skills.describe import build_skill_search_setup
        from sinopharm.tools import get_available_tools
        from sinopharm.tools.builtins import update_agent
        from sinopharm.tools.builtins.tool_search import assemble_deferred_tools, build_mcp_routing_middleware, get_mcp_routing_hints_prompt_section
        from sinopharm.tools.conversation import CONVERSATION_READER_CONTEXT_KEY

        skill_setup = build_skill_search_setup(
            enabled_skills,
            enabled=skill_search_enabled,
            container_base_path=container_base_path,
            skill_authorization=self.skill_authorization,
        )
        channel_name = self.cfg.get("channel_name")
        is_webhook_channel = channel_name in _WEBHOOK_CHANNELS
        extra_tools = [update_agent] if self.agent_name and not is_webhook_channel else []
        chat_model = create_chat_model(
            name=self.model_name, thinking_enabled=self.thinking_enabled, reasoning_effort=self.reasoning_effort, app_config=self.resolved_app_config, attach_tracing=False, model_overrides=self.agent_model_overrides
        )
        raw_tools = get_available_tools(
            model_name=self.model_name,
            groups=self.agent_config.tool_groups if self.agent_config else None,
            mcp_plugins=getattr(self.agent_config, "mcp_plugins", None),
            subagent_enabled=self.subagent_enabled,
            include_conversation_reader=callable(self.cfg.get(CONVERSATION_READER_CONTEXT_KEY)) and not bool(self.cfg.get("is_subagent")),
            **({"scheduler_capability": self.scheduler_capability} if self.scheduler_capability is not None else {}),
            app_config=self.resolved_app_config,
            chat_model=chat_model,
        )
        selected_child_model = self.cfg.get("subagent_model_name")
        if selected_child_model is not None:
            from sinopharm.models.selection import authorize_selected_model, bind_selected_task_model

            if not self.subagent_enabled or not isinstance(selected_child_model, str):
                raise ValueError("A child model selection requires enabled subagents and a configured model name.")
            authorize_selected_model(selected_child_model, context=self.cfg, app_config=self.resolved_app_config)
            raw_tools = bind_selected_task_model(raw_tools, selected_child_model)
        configured_tools = raw_tools + extra_tools
        configured_tools = [tool for tool in configured_tools if tool.name not in self.interaction_policy.disabled_tool_names]
        authorization_candidates = [*configured_tools]
        if skill_setup.describe_skill_tool:
            authorization_candidates.append(skill_setup.describe_skill_tool)
        if self.memory_enabled and should_use_memory_tools(self.resolved_app_config.memory):
            _append_memory_tools_without_name_conflicts(authorization_candidates)
        _append_project_document_tools_if_pinned(authorization_candidates, self.cfg)
        append_task_continuity_tools(authorization_candidates, self.resolved_app_config)
        configured_tool_ids = {id(tool) for tool in configured_tools}
        authorized_tools, _authz_provider = apply_tool_authorization(
            authorization_candidates,
            context=self.cfg,
            app_config=self.resolved_app_config,
        )
        layer_one = layer_one_outcome(authorization_candidates, authorized_tools)
        configured_tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
        late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]
        final_tools, setup = assemble_deferred_tools(configured_tools, enabled=self.resolved_app_config.tool_search.enabled)
        final_tools.extend(late_tools)
        mcp_routing_middleware = build_mcp_routing_middleware(
            final_tools,
            setup,
            top_k=self.resolved_app_config.tool_search.auto_promote_top_k,
        )
        mcp_routing_hints_section = get_mcp_routing_hints_prompt_section(authorized_tools, deferred_names=setup.deferred_names)
        middlewares = build_middlewares(
            self.config,
            model_name=self.model_name,
            agent_name=self.agent_name,
            available_skills=self.available_skills,
            assigned_skills=self.assigned_skills,
            memory_enabled=self.memory_enabled,
            app_config=self.resolved_app_config,
            deferred_setup=setup,
            mcp_routing_middleware=mcp_routing_middleware,
            user_id=self.resolved_user_id,
            authorization_provider=_authz_provider,
            skill_authorization=self.skill_authorization,
            subagent_execution_capacity=self.subagent_execution_capacity,
        )
        middlewares, declared_authorized = narrow_declared_tools(
            middlewares,
            outcome=layer_one,
            context=self.cfg,
            app_config=self.resolved_app_config,
            authorization_provider=_authz_provider,
        )
        system_prompt = apply_prompt_template(
            subagent_enabled=self.subagent_enabled,
            max_concurrent_subagents=self.max_concurrent_subagents,
            max_total_subagents=self.max_total_subagents,
            agent_name=self.agent_name,
            available_skills=self.available_skills,
            app_config=self.resolved_app_config,
            deferred_names=setup.deferred_names,
            mcp_routing_hints_section=mcp_routing_hints_section,
            user_id=self.resolved_user_id,
            skill_names=skill_setup.skill_names or None,
            allowed_subagents=self.allowed_subagents,
            subagent_execution_capacity=self.subagent_execution_capacity,
            interaction_policy=self.interaction_policy,
            memory_enabled=self.memory_enabled,
            bash_available=has_bash_tool(authorized_tools),
        )
        bound_middlewares = normalize_middleware_state_schemas(middlewares, self.mode)
        verify_declared_tool_view(bound_middlewares, authorized_names=declared_authorized)
        graph = create_agent(
            model=chat_model,
            tools=final_tools,
            middleware=bound_middlewares,
            system_prompt=system_prompt,
            state_schema=get_thread_state_schema(self.mode),
            context_schema=dict,
        )
        return _complete_assembly(
            config=self.config,
            graph=graph,
            namespace="sinopharm",
            agent_name=self.agent_name or "lead-agent",
            requested_model=self.requested_model_name or self.agent_model_name,
            effective_model=self.model_name,
            model_config=self.model_config,
            model_overrides=self.agent_model_overrides,
            thinking_enabled=self.thinking_enabled,
            reasoning_effort=self.reasoning_effort,
            rendered_base_prompt=system_prompt,
            tools=final_tools,
            middlewares=middlewares,
            deferred_names=setup.deferred_names,
            enabled_skills=enabled_skills,
            effective_policies={
                "bootstrap": False,
                "non_interactive": self.non_interactive,
                "plan_mode": self.is_plan_mode,
                "subagents": _subagent_release_policy(
                    self.resolved_app_config,
                    enabled=self.subagent_enabled,
                    max_concurrent=self.max_concurrent_subagents,
                    max_total=self.max_total_subagents,
                    allowed_subagents=self.allowed_subagents,
                ),
                "deferred_tools": {
                    "enabled": self.resolved_app_config.tool_search.enabled,
                    "catalog_hash": setup.catalog_hash,
                },
                "deferred_skills": skill_search_enabled,
            },
        )

    def build(self) -> LeadAgentAssembly:
        self._authorize_skills()
        self._resolve_model()
        self._prepare_metadata()
        if self.is_restricted_run:
            return self._build_restricted()
        enabled_skills = _load_enabled_available_skills(self.available_skills, app_config=self.resolved_app_config, user_id=self.resolved_user_id)
        settings = self.resolved_app_config.skills
        if self.is_bootstrap:
            return self._build_bootstrap(enabled_skills, settings.deferred_discovery, settings.container_path)
        return self._build_standard(enabled_skills, settings.deferred_discovery, settings.container_path)


def _assemble_lead_agent(config: RunnableConfig, *, app_config: AppConfig) -> LeadAgentAssembly:
    """按本轮授权和装配方式创建独立的智能体图。"""
    return _LeadAgentBuilder(config, app_config).build()
