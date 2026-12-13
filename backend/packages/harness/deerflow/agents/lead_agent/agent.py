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

from deerflow.agents.interaction_policy import resolve_run_interaction_policy
from deerflow.agents.lead_agent.draft_prompt import AGENT_DRAFT_PROMPT
from deerflow.agents.lead_agent.prompt import apply_lead_prompt_overlay, apply_prompt_template, has_bash_tool
from deerflow.agents.middlewares.account_identity import AccountIdentityMiddleware
from deerflow.agents.middlewares.clarification_middleware import ClarificationMiddleware
from deerflow.agents.middlewares.configured_extensions import load_configured_extension_middlewares
from deerflow.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware
from deerflow.agents.middlewares.memory_middleware import MemoryMiddleware
from deerflow.agents.middlewares.model_content_compatibility_middleware import ModelContentCompatibilityMiddleware
from deerflow.agents.middlewares.model_length_finish_reason_middleware import ModelLengthFinishReasonMiddleware
from deerflow.agents.middlewares.safety_finish_reason_middleware import SafetyFinishReasonMiddleware
from deerflow.agents.middlewares.subagent_limit_middleware import SubagentLimitMiddleware
from deerflow.agents.middlewares.summarization_middleware import DeerFlowSummarizationMiddleware, create_summarization_middleware
from deerflow.agents.middlewares.terminal_response_middleware import TerminalResponseMiddleware
from deerflow.agents.middlewares.title_middleware import TitleMiddleware
from deerflow.agents.middlewares.todo_middleware import TodoMiddleware
from deerflow.agents.middlewares.token_usage_middleware import CompletedSubagentUsageMiddleware, TokenUsageMiddleware
from deerflow.agents.middlewares.tool_declarations import layer_one_outcome, narrow_declared_tools, verify_declared_tool_view
from deerflow.agents.middlewares.tool_error_handling_middleware import build_lead_runtime_middlewares, build_restricted_runtime_middlewares
from deerflow.agents.middlewares.view_image_middleware import ViewImageMiddleware
from deerflow.agents.task_continuity.tools import append_task_continuity_tools
from deerflow.agents.thread_state import get_thread_state_schema, normalize_middleware_state_schemas
from deerflow.authz.principal import build_principal_from_context
from deerflow.authz.provider import AuthzDecision, AuthzRequest
from deerflow.authz.runtime import resolve_authorization_provider
from deerflow.authz.tool_filter import apply_tool_authorization
from deerflow.config.agents_config import agent_memory_allowed, load_runnable_agent_soul, validate_agent_name
from deerflow.config.agents_config import load_runnable_agent_config as load_agent_config
from deerflow.config.app_config import AppConfig, get_app_config
from deerflow.config.browser_run_preferences import browser_run_preferences
from deerflow.config.memory_config import should_use_memory_tools
from deerflow.config.subagents_config import (
    effective_subagent_concurrency,
    effective_total_subagents_per_run,
)
from deerflow.models import create_chat_model
from deerflow.models.reasoning import resolve_reasoning_contract, resolve_reasoning_request
from deerflow.runtime.checkpoint_mode import (
    INTERNAL_CHECKPOINT_MODE_KEY,
    freeze_checkpoint_channel_mode,
    freeze_checkpoint_snapshot_frequency,
    frozen_checkpoint_channel_mode,
    inject_checkpoint_mode,
)
from deerflow.scheduler.runtime import SCHEDULER_CAPABILITY_CONTEXT_KEY, is_scheduler_capability
from deerflow.skills.types import Skill
from deerflow.subagents.capacity import configured_subagent_max_running
from deerflow.tools.hr_database import HR_DATABASE_PROMPT, HRDatabaseHistoryMiddleware, hr_database_reader, query_hr_database
from deerflow.tracing import build_tracing_callbacks

logger = logging.getLogger(__name__)

_BOOTSTRAP_SKILL_NAMES = {"bootstrap"}

# 收发消息来自无信外评论员(任何人在 a GitHub 仓
# 库等) 上),因此其运行环境对于像 ``update_agent``
# 这样的被管理的工具来说不安全的频道。 相应的
# 闸口位于: `_make_lead_agent`; 频道
# 名称本身被被: ``run_context`` 所覆盖。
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

    from deerflow.subagents import get_available_subagent_names, get_subagent_config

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
    from deerflow.agents.memory.tools import get_memory_tools

    _append_named_tools_without_conflicts(tools, get_memory_tools(), kind="Memory")


def _append_project_document_tools_if_pinned(tools: list, cfg: dict) -> None:
    """Append the project shelf tools only for runs with a pinned project context.

    Registration follows the admission-pinned ``PROJECT_CONTEXT_KEY`` and
    nothing else (`10.11): a non-project run never pays the tools' schema
    tokens and never sees them, while a project run keeps them even when
    instructions and shelf are both empty. The tools themselves read the same
    pinned key at call time and fail closed without it.
    """
    from deerflow.runtime.context_keys import PROJECT_CONTEXT_KEY

    if PROJECT_CONTEXT_KEY not in cfg:
        return
    from deerflow.projects.tools import get_project_document_tools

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
) -> DeerFlowSummarizationMiddleware | None:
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

    # 自定义匹配 DeerFlow 样式的提示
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
# ModelContentCompatibilityMiddleware 在请求视图中将模型-兼容 URL 内容块进行消毒。
# 在结尾附近注册，以便看到近最后的电文清单 ClarificationMiddleware 在模型调用后最后应截取澄清请求
def _run_limit_middlewares(app_config: AppConfig) -> list[AgentMiddleware]:
    """普通运行、草稿和人力查询共用部署方配置的重复调用与令牌预算限制。"""
    limits: list[AgentMiddleware] = []
    if app_config.loop_detection.enabled:
        limits.append(LoopDetectionMiddleware.from_config(app_config.loop_detection))
    if app_config.token_budget.enabled:
        from deerflow.agents.middlewares.token_budget_middleware import TokenBudgetMiddleware

        limits.append(TokenBudgetMiddleware.from_config(app_config.token_budget))
    return limits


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
    ``make_lead_agent`` and by the embedded ``DeerFlowClient`` (a lead-agent variant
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
    from deerflow.extensions import get_agent_build_extensions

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
        # 与运行时链 ToolErrorHandlingMiddleware
        # 共享，将技能文件加载的印章盖入
        # 同一技能上:激活决定激活中间软件强制用于斜线命令。
        runtime_middleware_kwargs["skill_authorization"] = skill_authorization
    if user_id is not None:
        # ToolErrorHandlingMiddleware 通过激活
        # /政策中间软件使用的同一用户范围登记册，使技能阅读路径具有可读性。
        runtime_middleware_kwargs["user_id"] = user_id
    if authorization_provider is not None and deferred_setup is not None:
        runtime_middleware_kwargs["deferred_setup"] = deferred_setup
    middlewares = build_lead_runtime_middlewares(**runtime_middleware_kwargs)
    preferences = browser_run_preferences(config.get("context"))
    if preferences is not None and user_id:
        middlewares.insert(0, AccountIdentityMiddleware(user_id))
    if preferences is not None and preferences.chat_history_turns is not None:
        from deerflow.agents.middlewares.chat_history_window_middleware import ChatHistoryWindowMiddleware

        middlewares.insert(0, ChatHistoryWindowMiddleware(preferences.chat_history_turns))

    # 总是将当前日期(和可选的记忆)作为"系统重现器"注入到第一个
    # HumanMessage,使系统能及时被完全静态地用于前缀-切换再利用。
    from deerflow.agents.middlewares.dynamic_context_middleware import DynamicContextMiddleware

    middlewares.append(
        DynamicContextMiddleware(
            agent_name=agent_name,
            app_config=resolved_app_config,
            memory_enabled=memory_enabled,
        )
    )

    # 用户开始转弯时， 确定装入一个满 SKILL.md
    # /skill-name. This keeps the base system prompt metadata-only while giving
    # 用户激活的优先权明显高于模型侧关联性猜想。
    from deerflow.agents.middlewares.skill_activation_middleware import SkillActivationMiddleware

    slash_source_owner_token = secrets.token_urlsafe(24)
    middlewares.append(
        SkillActivationMiddleware(
            available_skills=available_skills,
            assigned_skills=assigned_skills,
            app_config=resolved_app_config,
            user_id=user_id,
            slash_source_owner_token=slash_source_owner_token,
            skill_authorization=skill_authorization,
        )
    )

    # 在每个内结果变压器运行后， 注意最后命令
    # tool_search。 工具包最外在，
    # 因此必须在下面的推迟过滤器之前注册。
    if deferred_setup is not None and deferred_setup.deferred_names:
        from deerflow.agents.middlewares.tool_promotion_audit_middleware import DeferredToolPromotionAuditMiddleware

        middlewares.append(DeferredToolPromotionAuditMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))

    # 在汇总之前先抓完成的任务代表团和装入的技
    # 能文件可以压缩，然后再将可持久上下文的
    # 通道(摘要+分类账+技能)注入模型调用。
    from deerflow.agents.middlewares.durable_context_middleware import DurableContextMiddleware

    middlewares.append(
        DurableContextMiddleware(
            skills_container_path=resolved_app_config.skills.container_path,
            skill_file_read_tool_names=resolved_app_config.summarization.skill_file_read_tool_names,
            inject_tool_artifacts=resolved_app_config.tool_artifacts.enabled and resolved_app_config.tool_artifacts.inject_model_context,
            task_continuity_enabled=getattr(getattr(resolved_app_config, "task_continuity", None), "enabled", False) is True,
            pii_redaction_config=getattr(resolved_app_config, "pii_redaction", None),
            # 已渲染的"主动技能"提醒隐藏了
            # 否认的提供方条目。决定由共享
            # 链符下激活的中间软件每步发布。
            skill_authorization=skill_authorization,
            entry_decisions_owner_token=slash_source_owner_token,
        )
    )

    # 如果启用， 则添加总和中间软件
    summarization_middleware = _create_summarization_middleware(
        app_config=resolved_app_config,
        run_model_name=model_name,
        skip_memory_flush=not memory_enabled,
        extensions=resolved_extensions,
    )
    if summarization_middleware is not None:
        middlewares.append(summarization_middleware)

    # 如果启用计划模式， 则添加 TodoList 中间软件
    cfg = _get_runtime_config(config)
    is_plan_mode = cfg.get("is_plan_mode", False)
    todo_list_middleware = _create_todo_list_middleware(is_plan_mode)
    if todo_list_middleware is not None:
        middlewares.append(todo_list_middleware)

    # 添加( E) TokenUsageMiddleware 当 token_usage 跟踪已启用
    if resolved_app_config.token_usage.enabled:
        middlewares.append(TokenUsageMiddleware())

    # Add TitleMiddleware
    middlewares.append(
        TitleMiddleware(
            app_config=resolved_app_config,
            extensions=resolved_extensions,
        )
    )

    # 在 TitleMiddleware 后添加 MemoryMiddleware. 工具模式通常跳过;
    # 对话 - 取出后端可能明确保留被动写作。
    if memory_enabled:
        if should_use_memory_tools(resolved_app_config.memory):
            from deerflow.agents.memory.manager import backend_requires_passive_writes_in_tool_mode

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

    # 只有在当前模型支持视觉时，才会添加 ViewImageMiddleware.
    # 使用已解运行时 model_name 从 make_lead_agent 中取出来来来避免被分解的配置值。
    model_config = resolved_app_config.get_model_config(model_name) if model_name else None
    if model_config is not None and model_config.supports_vision:
        middlewares.append(ViewImageMiddleware())

    # 推迟自动推广 MCP 的 PR1 出道元数据的
    # 计数器，然后才决定为这个模式调用藏出哪些计数器。
    if mcp_routing_middleware is not None:
        middlewares.append(mcp_routing_middleware)

    # 隐藏模型绑定的延迟工具计划，直到 tool_search 推广。
    # 被推迟的铅集 + 分类散列出自全建行 MCP 目录。
    # Skill `allowed-tools` 仅
    # 兼容性元数据。 智能体组装/执行授权拥有许可上限。
    if deferred_setup is not None and deferred_setup.deferred_names:
        from deerflow.agents.middlewares.deferred_tool_filter_middleware import DeferredToolFilterMiddleware

        middlewares.append(DeferredToolFilterMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))
        from deerflow.agents.middlewares.mcp_routing_middleware import assert_mcp_routing_before_deferred_filter

        assert_mcp_routing_before_deferred_filter(middlewares)

    # 将每 SystemMessage 个接入一个领先的单项，在请求到达提供方之前。 严格后端
    # vLLM,SGLang,Quen,Anthropic)拒绝非领先 SystemMessages.
    # 见 system_message_coalescing_middleware.py.
    from deerflow.agents.middlewares.system_message_coalescing_middleware import SystemMessageCoalescingMiddleware

    middlewares.append(SystemMessageCoalescingMiddleware())

    # 添加 SubagentLimitMiddleware 以切换超量并行任务呼叫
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

    # https://docs.langchain.com/oss/python/langchain/middleware/custom#execution-order
    # 预算执行前回填只完成儿童使用。在可改变
    # 的警卫之后，保留当前步骤的归属工具调用。
    if token_budget_config.enabled and resolved_app_config.token_usage.enabled:
        middlewares.append(CompletedSubagentUsageMiddleware())

    # 下级坚持 URL -出自Chat Reforms序列器拒绝
    # 的出自文件/图像块(前缀 MCP ResourceLink
    # 结果),因此会话在转换层修补器被读取时已平整好之前被砖砌。
    # 只请求视图: 状态和检查点从未写入。 每条内
    # 置内容转换后都会附加， 以便它能消化接近最后
    # 的信息列表， 而 MODEL_PHYSICAL
    # 扩展主锚的外侧则会保留其最后请求的保证。
    middlewares.append(ModelContentCompatibilityMiddleware())

    # 之前的 ClarificationMiddleware 输入自定义中间器件
    if custom_middlewares:
        middlewares.extend(custom_middlewares)

    configured_middlewares = load_configured_extension_middlewares(resolved_app_config)
    if configured_middlewares:
        middlewares.extend(configured_middlewares)

    # LLMErrorHandlingMiddleware 给出一
    # 个运行的模型-边界重试一个空站 true,保留一个终端回退，用
    # 于仍然没有用户可见文本的后工具响应，而无需添加图级恢复转折。
    middlewares.append(TerminalResponseMiddleware())

    # A 提供方也可能在模型输出限制时封顶最终的助手响应。
    # Detector- matched caps 印章 stop_reason
    # = model_length_capped, 压制该
    # 响应' 工具调用， 并在没有产生可见文本时附加一个长度通知。
    middlewares.append(ModelLengthFinishReasonMiddleware())

    # SafetyFinishReasonMiddleware
    # -当提供方安全终止了响应时，压制工具执行。 终端响应后注册
    # 的自定义/配置的中间器件如此 LangChain 的倒序
    # after_model 调度先运行安全。被清除
    # tool_calls 后通过剩余的会计/地心警卫而无需再发出警报。
    safety_config = resolved_app_config.safety_finish_reason
    if safety_config.enabled:
        middlewares.append(SafetyFinishReasonMiddleware.from_config(safety_config))

    # ClarificationMiddleware 永远是最后的
    middlewares.append(ClarificationMiddleware())

    # 扩展贡献仅在全堆存在后在此合并。
    # 内部 build_lead_runtime_middlewares
    # ()将 MODEL_PHYSICAL 捐款置于上文
    # 所附的铅特有中间件之上，从而改变“最后要求”对观察员的意义。
    from deerflow_extension_api import AgentScope

    from deerflow.extensions.stack import compose_with_extensions

    if not resolved_extensions.has_middleware_contributors:
        return compose_with_extensions(middlewares, AgentScope.LEAD, None, resolved_extensions)

    from deerflow_extension_api import AgentBuildContext

    from deerflow.extensions.policy import project_host_policy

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


def _available_skill_names(agent_config, is_bootstrap: bool) -> set[str] | None:
    if is_bootstrap:
        return set(_BOOTSTRAP_SKILL_NAMES)
    if agent_config and agent_config.skills is not None:
        return set(agent_config.skills)
    return None


def _load_enabled_available_skills(available_skills: set[str] | None, *, app_config: AppConfig, user_id: str | None = None) -> list[Skill]:
    try:
        from deerflow.agents.lead_agent.prompt import get_enabled_skills_for_config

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
    # 模式选择优先级， 由 test_checkpoint_mode.py 来决定:
    # - 第一次冻结:app配置拥有进程模式。客户端提供
    #   的可配置密钥被忽略，因此一个直接 LangGraph
    #   请求无法重新配置(或崩溃)一个新进程。
    # - 一旦被冻结:内部注入的密钥(运行工人 / 网关)或app配置必须
    #   匹配被冻结模式。 ``freeze_checkpoint_channel_mode``
    #   任何不匹配时都无法关闭，因此无论是被伪造的
    #   密钥还是 config.yaml 更改都不能默默地重新配置过程。
    frozen_mode = frozen_checkpoint_channel_mode()
    if frozen_mode is None:
        requested_mode = runtime_app_config.database.checkpoint_channel_mode
    else:
        requested_mode = (config.get("configurable", {}) or {}).get(
            INTERNAL_CHECKPOINT_MODE_KEY,
            runtime_app_config.database.checkpoint_channel_mode,
        )
    mode = freeze_checkpoint_channel_mode(requested_mode)
    # 即时快取会随模式而行:重启-需要，从app
    # 配置中被冻结，故意不能客户端-可插入
    # (伪造的可配置密钥也不得再编译频道表).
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
    from deerflow.extensions import get_agent_build_extensions

    resolved_extensions = get_agent_build_extensions()
    from deerflow.runtime.assembly_evidence import capture_requested

    if not resolved_extensions.has_agent_assembly_observers and not capture_requested():
        return LeadAgentAssembly(graph=graph, descriptor=None, effective_model=effective_model)

    from deerflow.agents.assembly_descriptor import build_assembly_descriptor
    from deerflow.extensions.notify import notify_agent_assembled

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


def _assemble_lead_agent(config: RunnableConfig, *, app_config: AppConfig) -> LeadAgentAssembly:
    # 懒惰导入以避免循环依赖
    from deerflow.tools import get_available_tools
    from deerflow.tools.builtins import setup_agent, update_agent
    from deerflow.tools.builtins.tool_search import assemble_deferred_tools, build_mcp_routing_middleware, get_mcp_routing_hints_prompt_section
    from deerflow.tools.conversation import CONVERSATION_READER_CONTEXT_KEY

    cfg = _get_runtime_config(config)
    resolved_app_config = app_config
    mode = (config.get("configurable", {}) or {}).get(
        INTERNAL_CHECKPOINT_MODE_KEY,
        resolved_app_config.database.checkpoint_channel_mode,
    )

    # 解决每个用户扫描的工厂输入的权威性身份。
    # 智能体服务器的预留的认证字段战胜了普通客户端提供的上下文/可
    # 配置值。嵌入式网关路径使用 context.user_id.
    from deerflow.runtime.user_context import resolve_config_user_id

    resolved_user_id = resolve_config_user_id(config)

    requested_model_name: str | None = cfg.get("model_name") or cfg.get("model")
    is_bootstrap = cfg.get("is_bootstrap", False)
    is_bootstrap_draft = is_bootstrap is True and cfg.get("bootstrap_draft") is True
    is_plan_mode = not is_bootstrap_draft and cfg.get("is_plan_mode", False)
    requested_subagent_enabled = cfg.get("subagent_enabled", False)
    subagent_execution_capacity = configured_subagent_max_running()
    max_concurrent_subagents = effective_subagent_concurrency(
        cfg.get("max_concurrent_subagents"),
        resolved_app_config,
        execution_capacity=subagent_execution_capacity,
    )
    max_total_subagents = effective_total_subagents_per_run(cfg.get("max_total_subagents"), resolved_app_config)
    interaction_policy = resolve_run_interaction_policy(config)
    non_interactive = not interaction_policy.allows_clarification
    # 现场主机能力从来不来自检查站的可配置数据。
    runtime_context = config.get("context")
    scheduler_capability = runtime_context.get(SCHEDULER_CAPABILITY_CONTEXT_KEY) if isinstance(runtime_context, Mapping) else None
    if is_bootstrap or cfg.get("is_subagent") or not is_scheduler_capability(scheduler_capability) or scheduler_capability.mode != interaction_policy.mode.value:
        scheduler_capability = None
    agent_name = validate_agent_name(cfg.get("agent_name"))

    agent_config = load_agent_config(agent_name, user_id=resolved_user_id) if not is_bootstrap else None
    is_database_agent = bool(getattr(agent_config, "database_source_ids", []))
    is_restricted_run = is_bootstrap_draft or is_database_agent
    is_plan_mode = is_plan_mode and not is_database_agent
    memory_enabled = not is_bootstrap_draft and agent_memory_allowed(agent_config)
    # 与轻量级 AgentConfig -由调用器-级别
    # 子智能体前所限制的集成体所使用形状物体保持相容性。
    allowed_subagents = getattr(agent_config, "allowed_subagents", None) if agent_config is not None else None
    # 请求切换可能禁用授权， 但绝对不能扩大服务器
    # 侧自定义代理政策。 明确的空列表是难以否认的。
    subagent_enabled = bool(not is_restricted_run and requested_subagent_enabled and allowed_subagents != [])
    config.setdefault("configurable", {})["subagent_enabled"] = subagent_enabled
    if isinstance(config.get("context"), dict):
        config["context"]["subagent_enabled"] = subagent_enabled
    if is_database_agent:
        # 数据库智能体只采用创建者明确选择的技能。
        available_skills = set(agent_config.skills or [])
    else:
        available_skills = set() if is_bootstrap_draft else _available_skill_names(agent_config, is_bootstrap)

    # 阶段3:执行技能授权(Layer 1) 过滤技能授权列表，通过提供方的
    # "技能"政策，所以被拒绝的技能永远不会出现在 < skill_index
    # >,永远不能出现 describe_skill 'd,也不能被斜线激
    # 活 SkillActivationMiddleware 检查此套。当授权
    # 被禁用时，这是禁用 ``available_skills=None``
    # 表示“没有代理级许可列表”(所有允许的技能);在这种情况下，
    # 授权仍然通过 filter_resources 加以限制。解密
    # 的提供者/主被线接入 ``SkillActivationMiddleware``,
    # 因此明确激活将额外执行
    # ``skill:activate`` 行动范围的决定(可见!=激活用于定制)
    # 提供方 ).
    from deerflow.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization, skill_activation_allowed

    skill_authorization = resolve_skill_authorization(cfg, resolved_app_config)
    # 通过缓存目录加载器解决过滤器的候选名称，而不是让过滤器重
    # 新扫描存储:下面的启用技能负载
    # ``_load_enabled_available_skills`` 使用相同
    # 的自定义身份缓存，所以当缓存冷却而温暖时没有技能行走时，
    # 一个建筑支付一个技能树行走的费用——过滤器自己未加载回退
    # 双倍付之于每块地(特别是成本为 NFS / CSI 根地上).
    candidate_skill_names = None
    if available_skills is None and skill_authorization is not None:
        try:
            from deerflow.agents.lead_agent.prompt import get_enabled_skills_for_config

            candidate_skill_names = [s.name for s in get_enabled_skills_for_config(resolved_app_config, user_id=resolved_user_id)]
        except Exception:
            logger.warning("Failed to pre-load enabled skills for authorization candidates", exc_info=True)
            # 离开 None:过滤器解决了候选人本身，
            # 并在解析也失败时应用其已失效的语义。

    available_skills = filter_available_skills_by_authorization(
        available_skills,
        context=cfg,
        app_config=resolved_app_config,
        user_id=resolved_user_id,
        candidate_skill_names=candidate_skill_names,
        authorization=skill_authorization,
    )
    # 自定义智能体模型从智能体配置( 如果有),或 None 允许 _resolve_model_name 选择默认值
    agent_model_name = agent_config.model if agent_config and agent_config.model else None

    # 思考/推理优先:请求 > 自定义智能体默认 > 运行时默认( 问题) #4336。见
    # ``_resolve_runtime_option`` 用于 falsy-vs-unset 的
    # handling.
    agent_thinking = getattr(agent_config, "thinking_enabled", None) if agent_config else None
    agent_reasoning = getattr(agent_config, "reasoning_effort", None) if agent_config else None
    thinking_enabled = bool(_resolve_runtime_option(cfg, "thinking_enabled", agent_thinking, True))
    reasoning_effort = _resolve_runtime_option(cfg, "reasoning_effort", agent_reasoning, None)

    # 被解析的模型剖面(问题#4336)上层的活性剂采样覆盖(温度
    # / max_tokens ). None 当智能体设置为无。
    agent_model_settings = getattr(agent_config, "model_settings", None) if agent_config else None
    agent_model_overrides = agent_model_settings.model_dump(exclude_none=True) if agent_model_settings else None

    # 模型名称依次采用请求参数、智能体配置和全局默认值，遇到未知名称时回退。
    model_name = _resolve_model_name(requested_model_name or agent_model_name, app_config=resolved_app_config)

    # 阶段3:执行模式:使用授权。 拒绝时，返回到第一个允许的模
    # 式( graceful) 而不是崩溃跑道 RFC 第9节。
    explicit_selection = cfg.get("model_selection_requested")
    if explicit_selection is not None:
        from deerflow.models.selection import authorize_selected_model

        if not isinstance(explicit_selection, str) or explicit_selection != requested_model_name:
            raise ValueError("An explicit model selection must carry the same model_name.")
        if explicit_selection != model_name:
            raise ValueError("The explicitly selected model is not configured.")
        authorize_selected_model(model_name, context=cfg, app_config=resolved_app_config)
    else:
        model_name = _authorize_model_name(model_name, context=cfg, app_config=resolved_app_config)

    model_config = resolved_app_config.get_model_config(model_name)

    if model_config is None:
        raise ValueError("No chat model could be resolved. Please configure at least one model in config.yaml or provide a valid 'model_name'/'model' in the request.")
    # 将请求与模型推理合同(问题#5073)相
    # 呼应正常化，因此跑元数据，编组描述符和工
    # 厂商定有效的政策:需要思考的模型会打开旗
    # 帜，一个不支持的模型会关闭旗帜，一个有限
    # 的努力词汇会将通用值映射到提供方自己的。
    reasoning_contract = resolve_reasoning_contract(model_config)
    resolved_reasoning = resolve_reasoning_request(reasoning_contract, thinking_enabled=thinking_enabled, reasoning_effort=reasoning_effort)
    if "thinking_unsupported" in resolved_reasoning.adjustments:
        logger.warning(f"Thinking mode is enabled but model '{model_name}' does not support it; fallback to non-thinking mode.")
    elif resolved_reasoning.adjustments:
        logger.info("Model '%s': reasoning request adjusted by its capability contract (%s)", model_name, ", ".join(resolved_reasoning.adjustments))
    thinking_enabled = resolved_reasoning.thinking_enabled
    if reasoning_contract.source == "contract":
        # 遗留情况简介不断转发原始请求(工厂剥离
        # 其无法完全尊重的特征，与以前一样);
        # 申报的合同将工厂的提供方价值交给他们。
        reasoning_effort = resolved_reasoning.reasoning_effort

    logger.info(
        "Create Agent(%s) -> thinking_enabled: %s, reasoning_effort: %s, model_name: %s, is_plan_mode: %s, subagent_enabled: %s, max_concurrent_subagents: %s, max_total_subagents: %s",
        agent_name or "default",
        thinking_enabled,
        reasoning_effort,
        model_name,
        is_plan_mode,
        subagent_enabled,
        max_concurrent_subagents,
        max_total_subagents,
    )

    assigned_skills = {}
    owner_id = getattr(agent_config, "_assigned_owner_id", None)
    if not is_database_agent and owner_id and agent_config.skills is not None and available_skills:
        from deerflow.agents.lead_agent.prompt import load_bound_skill_guidance

        # 只以创建者身份定位明确绑定的正文。工具、文件视图和授权主体始终属于接收者。
        preferences = browser_run_preferences(runtime_context)
        bound, assigned_skills, oversized = load_bound_skill_guidance(
            {name for name in available_skills if skill_activation_allowed(skill_authorization, name)},
            app_config=resolved_app_config,
            user_id=owner_id,
            max_context_bytes=preferences.skill_context_bytes if preferences is not None else None,
            custom_only=True,
        )
        if oversized:
            logger.info("已分配技能超过本轮上下文上限，跳过 %d 项", len(oversized))
        # 从本地文件白名单排除共享正文，避免个人同名技能、脚本或密钥替换创建者的版本。
        available_skills = {skill.name for skill in bound} - assigned_skills.keys()

    # 委派任务只能接收当前账号仍可使用的本地技能名。
    if "metadata" not in config:
        config["metadata"] = {}

    config["metadata"].update(
        {
            "agent_name": agent_name or "default",
            "model_name": model_name or "default",
            "thinking_enabled": thinking_enabled,
            "reasoning_effort": reasoning_effort,
            "is_plan_mode": is_plan_mode,
            "subagent_enabled": subagent_enabled,
            "tool_groups": agent_config.tool_groups if agent_config else None,
            "mcp_plugins": getattr(agent_config, "mcp_plugins", None),
            "available_skills": sorted(available_skills) if available_skills is not None else None,
            "allowed_subagents": list(allowed_subagents) if allowed_subagents is not None else None,
            "memory_enabled": memory_enabled,
        }
    )

    # 弹出追踪在图表引用根的回调， 所以是一个单 LangGraph 运行生成一个带有所有
    # 节点的微量 / LLM / 工具调用孩子们的身后， AND 兰福斯的处理者看到了
    # ``on_chain_start(parent_run_id=None)`` 并且实际上
    # 传播 ``langfuse_session_id`` / ``langfuse_user_id``
    # 从 ``config["metadata"]`` 中。没有根级附件，则
    # 模型是嵌入式观测和接取式条纹 ``langfuse_*`` 键。
    tracing_callbacks = build_tracing_callbacks()
    if tracing_callbacks:
        existing = config.get("callbacks") or []
        if not isinstance(existing, list):
            existing = list(existing)
        config["callbacks"] = [*existing, *tracing_callbacks]

    if is_restricted_run:
        # 草稿对话只生成文本；人力查询只使用宿主绑定的授权工具。
        chat_model = create_chat_model(
            name=model_name,
            thinking_enabled=thinking_enabled,
            reasoning_effort=reasoning_effort,
            app_config=resolved_app_config,
            attach_tracing=False,
            **({"model_overrides": agent_model_overrides} if is_database_agent and agent_model_overrides else {}),
        )
        middlewares: list[AgentMiddleware] = []
        scoped_tools = []
        authorization_provider = None
        enabled_skills: list[Skill] = []
        system_prompt = AGENT_DRAFT_PROMPT
        if is_database_agent:
            preferences = browser_run_preferences(runtime_context)
            db_options = getattr(agent_config, "database_capabilities", None)
            if hr_database_reader(runtime_context) is not None and (db_options is None or db_options.data_query):
                scoped_tools, authorization_provider = apply_tool_authorization([query_hr_database], context=cfg, app_config=resolved_app_config)
            # 只有网页会话及已通过工具授权的数据库智能体可以读取本人档案。
            profile_reader = hr_database_reader(runtime_context) if preferences is not None and resolved_user_id and scoped_tools else None
            if preferences is not None and resolved_user_id:
                middlewares.append(AccountIdentityMiddleware(resolved_user_id, reader=profile_reader, database_agent=True))
            soul = load_runnable_agent_soul(agent_name, user_id=resolved_user_id) or ""
            documents = {}
            oversized = []
            if scoped_tools and available_skills and (db_options is None or db_options.skill_guidance):
                from deerflow.agents.lead_agent.prompt import load_bound_skill_guidance

                allowed_skills = {name for name in available_skills if skill_activation_allowed(skill_authorization, name)}
                enabled_skills, documents, oversized = load_bound_skill_guidance(
                    allowed_skills,
                    app_config=resolved_app_config,
                    user_id=agent_config._assigned_owner_id or resolved_user_id,
                    max_context_bytes=preferences.skill_context_bytes if preferences is not None else None,
                )
            system_prompt = HR_DATABASE_PROMPT
            middlewares.append(
                HRDatabaseHistoryMiddleware(
                    reader=profile_reader,
                    guidance=soul,
                    skill_documents=documents,
                    oversized_skills=oversized,
                    capabilities=db_options,
                    thread_id=(runtime_context or {}).get("thread_id", ""),
                    follow_up_context=agent_config.database_follow_up_context,
                    history_turns=preferences.chat_history_turns if preferences is not None else None,
                )
            )
            if not scoped_tools:
                system_prompt += "\n当前运行没有数据查询权限。不得声称查询过数据库。"
        # 先构造包含本轮业务资料的视图，再统一处理输入与授权。系统提示仅允许框架和部署方提供。
        system_prompt = apply_lead_prompt_overlay(system_prompt, resolved_app_config)
        middlewares.extend(build_restricted_runtime_middlewares(app_config=resolved_app_config, authorization_provider=authorization_provider, has_tools=bool(scoped_tools)))
        middlewares.extend(_run_limit_middlewares(resolved_app_config))
        if resolved_app_config.token_usage.enabled:
            middlewares.append(TokenUsageMiddleware())
        middlewares.extend(
            [
                TitleMiddleware(app_config=resolved_app_config),
                ModelContentCompatibilityMiddleware(),
                TerminalResponseMiddleware(),
                ModelLengthFinishReasonMiddleware(),
            ]
        )
        if resolved_app_config.safety_finish_reason.enabled:
            middlewares.append(SafetyFinishReasonMiddleware.from_config(resolved_app_config.safety_finish_reason))
        bound_middlewares = normalize_middleware_state_schemas(middlewares, mode)
        graph = create_agent(
            model=chat_model,
            tools=scoped_tools,
            middleware=bound_middlewares,
            system_prompt=system_prompt,
            state_schema=get_thread_state_schema(mode),
            context_schema=dict,
        )
        return _complete_assembly(
            config=config,
            graph=graph,
            namespace="deerflow",
            agent_name="bootstrap" if is_bootstrap_draft else agent_name,
            requested_model=requested_model_name or agent_model_name,
            effective_model=model_name,
            model_overrides=agent_model_overrides if is_database_agent else None,
            model_config=model_config,
            thinking_enabled=thinking_enabled,
            reasoning_effort=reasoning_effort,
            rendered_base_prompt=system_prompt,
            tools=scoped_tools,
            middlewares=bound_middlewares,
            deferred_names=frozenset(),
            enabled_skills=enabled_skills,
            effective_policies={"bootstrap": True, "bootstrap_draft": True} if is_bootstrap_draft else {"hr_database": True},
        )

    enabled_skills = _load_enabled_available_skills(available_skills, app_config=resolved_app_config, user_id=resolved_user_id)

    # 构建技能搜索设置(被延迟的技能发现).
    # 由 skills.deferred_discovery 控制——独立于 tool_search.
    from deerflow.skills.describe import build_skill_search_setup

    skill_search_enabled = resolved_app_config.skills.deferred_discovery
    container_base_path = resolved_app_config.skills.container_path

    if is_bootstrap:
        # 特殊靴子智能体，初始定制的最小快取智能体
        # 创建流程保留有意缩小的靴子陷阱技能智能体创
        # 建在习惯存在之前仍具有决定性意义智能体。
        bootstrap_skills = [s for s in enabled_skills if s.name in _BOOTSTRAP_SKILL_NAMES]
        skill_setup = build_skill_search_setup(
            bootstrap_skills,
            enabled=skill_search_enabled,
            container_base_path=container_base_path,
            skill_authorization=skill_authorization,
        )
        chat_model = create_chat_model(name=model_name, thinking_enabled=thinking_enabled, app_config=resolved_app_config, attach_tracing=False)
        raw_tools = get_available_tools(model_name=model_name, subagent_enabled=subagent_enabled, app_config=resolved_app_config, chat_model=chat_model) + [setup_agent]
        configured_tools = raw_tools
        configured_tools = [tool for tool in configured_tools if tool.name not in interaction_policy.disabled_tool_names]
        authorization_candidates = [*configured_tools]
        if skill_setup.describe_skill_tool:
            authorization_candidates.append(skill_setup.describe_skill_tool)
        if memory_enabled and should_use_memory_tools(resolved_app_config.memory):
            _append_memory_tools_without_name_conflicts(authorization_candidates)
        _append_project_document_tools_if_pinned(authorization_candidates, cfg)
        append_task_continuity_tools(authorization_candidates, resolved_app_config)
        configured_tool_ids = {id(tool) for tool in configured_tools}
        authorized_tools, _authz_provider = apply_tool_authorization(
            authorization_candidates,
            context=cfg,
            app_config=resolved_app_config,
        )
        layer_one = layer_one_outcome(authorization_candidates, authorized_tools)
        configured_tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
        late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]
        final_tools, setup = assemble_deferred_tools(configured_tools, enabled=resolved_app_config.tool_search.enabled)
        final_tools.extend(late_tools)
        mcp_routing_middleware = build_mcp_routing_middleware(
            final_tools,
            setup,
            top_k=resolved_app_config.tool_search.auto_promote_top_k,
        )
        middlewares = build_middlewares(
            config,
            model_name=model_name,
            agent_name=agent_name,
            # 授权过滤的靴子套装，而不是原始的
            # _BOOTSTRAP_SKILL_NAMES:当政策否认"
            # 被包"时，这是一个空的套装，激活的中件的会籍
            # 门将它视为"没有技能的动作可操作"(生的{"被
            # 包"),会重新承认被剥夺的技能来被斜线活化。
            available_skills=available_skills,
            memory_enabled=memory_enabled,
            owns_agent_skill_projection=False,
            app_config=resolved_app_config,
            deferred_setup=setup,
            mcp_routing_middleware=mcp_routing_middleware,
            user_id=resolved_user_id,
            authorization_provider=_authz_provider,
            skill_authorization=skill_authorization,
            subagent_execution_capacity=subagent_execution_capacity,
        )
        middlewares, declared_authorized = narrow_declared_tools(
            middlewares,
            outcome=layer_one,
            context=cfg,
            app_config=resolved_app_config,
            authorization_provider=_authz_provider,
        )
        system_prompt = apply_prompt_template(
            subagent_enabled=subagent_enabled,
            max_concurrent_subagents=max_concurrent_subagents,
            max_total_subagents=max_total_subagents,
            # 与上面 build_middlewares
            # 相同的过滤器。
            # 遗留的快速路径也参考它,
            available_skills=available_skills,
            app_config=resolved_app_config,
            deferred_names=setup.deferred_names,
            user_id=resolved_user_id,
            # 保存( 可能空的) 索引， 当延迟发现时:
            # 将空的设定转换为 None 将进入遗
            # 留的全元数据提示，它重新装入存储中所有启用
            # 的技能，并重新发布被否定的技能。当延迟发
            # 现被关闭时， None 保持遗迹的渲染和
            # 上面的过滤器 available_skills 已经把它空出，以表示
            # denial.
            skill_names=skill_setup.skill_names if skill_search_enabled else None,
            allowed_subagents=allowed_subagents,
            subagent_execution_capacity=subagent_execution_capacity,
            interaction_policy=interaction_policy,
            memory_enabled=memory_enabled,
            bash_available=has_bash_tool(authorized_tools),
        )
        bound_middlewares = normalize_middleware_state_schemas(middlewares, mode)
        verify_declared_tool_view(bound_middlewares, authorized_names=declared_authorized)
        graph = create_agent(
            model=chat_model,
            tools=final_tools,
            middleware=bound_middlewares,
            system_prompt=system_prompt,
            state_schema=get_thread_state_schema(mode),
            context_schema=dict,
        )
        return _complete_assembly(
            config=config,
            graph=graph,
            namespace="deerflow",
            agent_name="bootstrap",
            requested_model=requested_model_name or agent_model_name,
            effective_model=model_name,
            model_config=model_config,
            thinking_enabled=thinking_enabled,
            reasoning_effort=None,
            rendered_base_prompt=system_prompt,
            tools=final_tools,
            middlewares=middlewares,
            deferred_names=setup.deferred_names,
            enabled_skills=bootstrap_skills,
            effective_policies={
                "bootstrap": True,
                "non_interactive": non_interactive,
                "plan_mode": is_plan_mode,
                "subagents": _subagent_release_policy(
                    resolved_app_config,
                    enabled=subagent_enabled,
                    max_concurrent=max_concurrent_subagents,
                    max_total=max_total_subagents,
                    allowed_subagents=allowed_subagents,
                ),
                "deferred_tools": {
                    "enabled": resolved_app_config.tool_search.enabled,
                    "catalog_hash": setup.catalog_hash,
                },
                "deferred_skills": skill_search_enabled,
            },
        )

    # 自定义智能体可以更新自己的 SOUL.md / 配置通过 update_agent.
    # 默认智能体(否 agent_name ) 不见此工具。
    # 从代理可用的技能构建技能搜索设置。 相同的许可列表
    # 由运行时政策解析器执行， 因此 describe_skill
    # 不能曝光此自定义智能体不允许激活的技能。
    skill_setup = build_skill_search_setup(
        enabled_skills,
        enabled=skill_search_enabled,
        container_base_path=container_base_path,
        skill_authorization=skill_authorization,
    )
    #
    # 由 Webhook 频道所触发的运行 ``update_agent``
    # 的不守旧(目前只有 ``github`` ) Webhook
    # 提示来自任意的外部评论家——任何人只要能在配置的仓库和类型
    # ``@<bot>`` 上张贴，就可以清除触发门。 在那里曝光工具
    # 让评论家有一个变异智能体的路径 ``tool_groups``.
    # / ``SOUL.md`` / ``model``, and the change persists for every
    # 自动调试属于操作员信任的表面(聊天 UI, HTTP,
    # API ),而不是 Webhook 扇出。
    #
    # 频道名称被 ``run_context`` 所通通
    # ``ChannelManager._resolve_run_params``;靴子和直接
    # 引用使其不设，所以 ``update_agent`` 在那里仍然可用。
    channel_name = cfg.get("channel_name")
    is_webhook_channel = channel_name in _WEBHOOK_CHANNELS
    extra_tools = [update_agent] if agent_name and not is_webhook_channel else []
    # 一旦模型被这样工具引导，解析就会使用同样的有效设置。
    chat_model = create_chat_model(name=model_name, thinking_enabled=thinking_enabled, reasoning_effort=reasoning_effort, app_config=resolved_app_config, attach_tracing=False, model_overrides=agent_model_overrides)
    raw_tools = get_available_tools(
        model_name=model_name,
        groups=agent_config.tool_groups if agent_config else None,
        mcp_plugins=getattr(agent_config, "mcp_plugins", None),
        subagent_enabled=subagent_enabled,
        include_conversation_reader=callable(cfg.get(CONVERSATION_READER_CONTEXT_KEY)) and not bool(cfg.get("is_subagent")),
        **({"scheduler_capability": scheduler_capability} if scheduler_capability is not None else {}),
        app_config=resolved_app_config,
        chat_model=chat_model,
    )
    selected_child_model = cfg.get("subagent_model_name")
    if selected_child_model is not None:
        from deerflow.models.selection import authorize_selected_model, bind_selected_task_model

        if not subagent_enabled or not isinstance(selected_child_model, str):
            raise ValueError("A child model selection requires enabled subagents and a configured model name.")
        authorize_selected_model(selected_child_model, context=cfg, app_config=resolved_app_config)
        raw_tools = bind_selected_task_model(raw_tools, selected_child_model)
    configured_tools = raw_tools + extra_tools
    configured_tools = [tool for tool in configured_tools if tool.name not in interaction_policy.disabled_tool_names]
    authorization_candidates = [*configured_tools]
    if skill_setup.describe_skill_tool:
        authorization_candidates.append(skill_setup.describe_skill_tool)
    if memory_enabled and should_use_memory_tools(resolved_app_config.memory):
        _append_memory_tools_without_name_conflicts(authorization_candidates)
    _append_project_document_tools_if_pinned(authorization_candidates, cfg)
    append_task_continuity_tools(authorization_candidates, resolved_app_config)
    configured_tool_ids = {id(tool) for tool in configured_tools}
    authorized_tools, _authz_provider = apply_tool_authorization(
        authorization_candidates,
        context=cfg,
        app_config=resolved_app_config,
    )
    layer_one = layer_one_outcome(authorization_candidates, authorized_tools)
    configured_tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
    late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]
    final_tools, setup = assemble_deferred_tools(configured_tools, enabled=resolved_app_config.tool_search.enabled)
    final_tools.extend(late_tools)
    mcp_routing_middleware = build_mcp_routing_middleware(
        final_tools,
        setup,
        top_k=resolved_app_config.tool_search.auto_promote_top_k,
    )
    mcp_routing_hints_section = get_mcp_routing_hints_prompt_section(authorized_tools, deferred_names=setup.deferred_names)
    middlewares = build_middlewares(
        config,
        model_name=model_name,
        agent_name=agent_name,
        available_skills=available_skills,
        assigned_skills=assigned_skills,
        memory_enabled=memory_enabled,
        app_config=resolved_app_config,
        deferred_setup=setup,
        mcp_routing_middleware=mcp_routing_middleware,
        user_id=resolved_user_id,
        authorization_provider=_authz_provider,
        skill_authorization=skill_authorization,
        subagent_execution_capacity=subagent_execution_capacity,
    )
    middlewares, declared_authorized = narrow_declared_tools(
        middlewares,
        outcome=layer_one,
        context=cfg,
        app_config=resolved_app_config,
        authorization_provider=_authz_provider,
    )
    system_prompt = apply_prompt_template(
        subagent_enabled=subagent_enabled,
        max_concurrent_subagents=max_concurrent_subagents,
        max_total_subagents=max_total_subagents,
        agent_name=agent_name,
        available_skills=available_skills,
        app_config=resolved_app_config,
        deferred_names=setup.deferred_names,
        mcp_routing_hints_section=mcp_routing_hints_section,
        user_id=resolved_user_id,
        skill_names=skill_setup.skill_names or None,
        allowed_subagents=allowed_subagents,
        subagent_execution_capacity=subagent_execution_capacity,
        interaction_policy=interaction_policy,
        memory_enabled=memory_enabled,
        bash_available=has_bash_tool(authorized_tools),
    )
    bound_middlewares = normalize_middleware_state_schemas(middlewares, mode)
    verify_declared_tool_view(bound_middlewares, authorized_names=declared_authorized)
    graph = create_agent(
        model=chat_model,
        tools=final_tools,
        middleware=bound_middlewares,
        system_prompt=system_prompt,
        state_schema=get_thread_state_schema(mode),
        context_schema=dict,
    )
    return _complete_assembly(
        config=config,
        graph=graph,
        namespace="deerflow",
        agent_name=agent_name or "lead-agent",
        requested_model=requested_model_name or agent_model_name,
        effective_model=model_name,
        model_config=model_config,
        model_overrides=agent_model_overrides,
        thinking_enabled=thinking_enabled,
        reasoning_effort=reasoning_effort,
        rendered_base_prompt=system_prompt,
        tools=final_tools,
        middlewares=middlewares,
        deferred_names=setup.deferred_names,
        enabled_skills=enabled_skills,
        effective_policies={
            "bootstrap": False,
            "non_interactive": non_interactive,
            "plan_mode": is_plan_mode,
            "subagents": _subagent_release_policy(
                resolved_app_config,
                enabled=subagent_enabled,
                max_concurrent=max_concurrent_subagents,
                max_total=max_total_subagents,
                allowed_subagents=allowed_subagents,
            ),
            "deferred_tools": {
                "enabled": resolved_app_config.tool_search.enabled,
                "catalog_hash": setup.catalog_hash,
            },
            "deferred_skills": skill_search_enabled,
        },
    )
