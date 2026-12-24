import copy
import logging
import threading

from langchain.tools import BaseTool
from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel

from sinopharm.config import get_app_config
from sinopharm.config.app_config import AppConfig
from sinopharm.constants import CONVERSATION_TOOL_USE
from sinopharm.mcp.tasks.runtime import is_mcp_task_runtime_available
from sinopharm.reflection import resolve_variable
from sinopharm.sandbox.security import is_host_bash_allowed
from sinopharm.scheduler.runtime import SchedulerRunCapability, is_scheduler_capability, scheduler_tools_enabled
from sinopharm.subagents.batch_runtime import is_subagent_batch_runtime_available
from sinopharm.tools.builtins import (
    ask_clarification_tool,
    build_inspect_run_status_tool,
    cancel_background_task,
    list_background_tasks,
    list_uploaded_files,
    present_file_tool,
    review_skill_package,
    task_tool,
    view_image_tool,
)
from sinopharm.tools.mcp_metadata import get_mcp_source, tag_mcp_tool
from sinopharm.tools.sync import make_sync_tool_wrapper

logger = logging.getLogger(__name__)

BUILTIN_TOOLS = [
    present_file_tool,
    ask_clarification_tool,
    review_skill_package,
]

SUBAGENT_TOOLS = [
    task_tool,
    # task_status_tool 不再接触 LLM (后端处理内部投票)
]


def _is_host_bash_tool(tool: object) -> bool:
    """Return True if the tool config represents a host-bash execution surface."""
    group = getattr(tool, "group", None)
    use = getattr(tool, "use", None)
    if group == "bash":
        return True
    if use == "sinopharm.sandbox.tools:bash_tool":
        return True
    return False


_sync_invocable_tool_lock = threading.Lock()


def _ensure_sync_invocable_tool(tool: BaseTool) -> BaseTool:
    """Attach a sync wrapper to async-only tools used by sync agent callers.

    The wrapped objects are process-wide singletons (BUILTIN_TOOLS /
    SUBAGENT_TOOLS / MCP cache entries) and tool assembly may now run on
    worker threads concurrently; double-checked locking makes the in-place
    ``tool.func`` wrap explicitly single-shot instead of incidental.
    """
    if getattr(tool, "func", None) is not None or getattr(tool, "coroutine", None) is None:
        return tool
    with _sync_invocable_tool_lock:
        if getattr(tool, "func", None) is None:
            tool.func = make_sync_tool_wrapper(tool.coroutine, tool.name)
    return tool


def _extract_max_tokens(model_config: object | None) -> int | None:
    """Safely extract a positive integer max_tokens from a model config object.

    Handles ModelConfig (where max_tokens may be stored as an extra dynamic field),
    dicts, SimpleNamespace, or test stubs. Rejects booleans, mocks, non-numeric
    values, non-finite numbers, negative numbers, zero, and None.
    """
    if model_config is None:
        return None
    raw = model_config.get("max_tokens") if isinstance(model_config, dict) else getattr(model_config, "max_tokens", None)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _clone_tool_with_description(tool: BaseTool, description: str) -> BaseTool:
    """Return a copy of tool with an updated description, leaving the original intact."""
    if isinstance(tool, BaseModel):
        return tool.model_copy(update={"description": description})
    cloned = copy.copy(tool)
    cloned.description = description
    return cloned


def get_available_tools(
    groups: list[str] | None = None,
    include_mcp: bool = True,
    model_name: str | None = None,
    subagent_enabled: bool = False,
    *,
    mcp_plugins: list[str] | None = None,
    include_upload_tool: bool = True,
    include_conversation_reader: bool = False,
    scheduler_capability: SchedulerRunCapability | None = None,
    app_config: AppConfig | None = None,
    extensions=None,
    chat_model: BaseChatModel | None = None,
) -> list[BaseTool]:
    """Get all available tools from config.

    Note: MCP tools should be initialized at application startup using
    `initialize_mcp_tools()` from sinopharm.mcp module.

    Args:
        groups: Optional list of tool groups to filter by.
        include_mcp: Whether to include tools from MCP servers (default: True).
        model_name: Optional model name to determine if vision tools should be included.
        chat_model: Constructed model whose effective output cap supplies write_file
            guidance. When supplied, an absent cap omits the hint; only callers
            without a model fall back to the configured profile.
        subagent_enabled: Whether to include subagent tools (task, task_status).
        include_upload_tool: Whether to include ``list_uploaded_files`` (default: True).
            Ordinary task subagents enable it only after snapshotting the
            parent's current-run upload state. Durable batch and non-standard
            subagent callers without that state keep it disabled.
        include_conversation_reader: Allow the configured conversation reader
            only when the host provides its authorized runtime capability.
            Defaults to false for embedded callers and subagents.
        scheduler_capability: Current-run host grant for conversation schedule
            management or own-schedule stopping. Omitted for embedded,
            bootstrap and subagent assembly.

    Returns:
        List of available tools.
    """
    config = app_config or get_app_config()
    tool_configs = [tool for tool in config.tools if groups is None or tool.group in groups]
    # 这些行动从下面的东道方赠款中集合起来。 在 YAML
    # 中注册一个工具路径无法扩大该赠款或其互动模式。
    tool_configs = [tool for tool in tool_configs if tool.use not in {"sinopharm.tools.scheduled_tasks:schedule_task", "sinopharm.tools.scheduled_tasks:stop_scheduled_task"}]
    if not include_conversation_reader:
        tool_configs = [tool for tool in tool_configs if tool.use != CONVERSATION_TOOL_USE]

    # 知识工具是作为一个组进行选择的。 提供
    # 方连接和检索设置在每一个工具条目上进
    # 行直播。通用能力旗控制该组是否被曝光。
    knowledge_base_config = getattr(config, "knowledge_base", None)
    if not getattr(knowledge_base_config, "enabled", False):
        tool_configs = [tool for tool in tool_configs if tool.group != "knowledge"]

    # 默认情况下不要曝光主机的出击 LocalSandboxProvider。
    if not is_host_bash_allowed(config):
        tool_configs = [tool for tool in tool_configs if not _is_host_bash_tool(tool)]

    loaded_tools_raw = [(cfg, resolve_variable(cfg.use, BaseTool)) for cfg in tool_configs]

    # 当配置 ``name`` 字段和工具对象 ``.name``
    # 属性存在差异时警告——这种不匹配是问题的根源#
    # 1803,其中 LLM 在工具的图中收到一个名称，而运行时
    # 路由器则承认了不同的名称，产生了"不是有效的工具"错误。
    for cfg, loaded in loaded_tools_raw:
        if cfg.name != loaded.name:
            logger.warning(
                "Tool name mismatch: config name %r does not match tool .name %r (use: %s). The tool's own .name will be used for binding.",
                cfg.name,
                loaded.name,
                cfg.use,
            )

    loaded_tools = [_ensure_sync_invocable_tool(t) for _, t in loaded_tools_raw]

    # 基于配置条件的附加工具
    builtin_tools = BUILTIN_TOOLS.copy()
    if scheduler_tools_enabled(config) and is_scheduler_capability(scheduler_capability):
        from sinopharm.tools.scheduled_tasks import schedule_task, stop_scheduled_task

        builtin_tools.append(schedule_task if scheduler_capability.mode == "interactive" else stop_scheduled_task)
    if is_mcp_task_runtime_available():
        builtin_tools.extend((list_background_tasks, cancel_background_task))
    if include_upload_tool:
        builtin_tools.append(list_uploaded_files)
    skill_evolution_config = getattr(config, "skill_evolution", None)
    if getattr(skill_evolution_config, "enabled", False):
        from sinopharm.tools.skill_manage_tool import skill_manage_tool

        builtin_tools.append(skill_manage_tool)

    # 仅在通过运行时参数启用时添加子智能体工具
    if subagent_enabled:
        builtin_tools.extend(SUBAGENT_TOOLS)
        if is_subagent_batch_runtime_available():
            from sinopharm.subagents.batch_runtime import get_subagent_batch_submitter
            from sinopharm.tools.builtins.batch_task_tool import bind_batch_tools

            builtin_tools.extend(bind_batch_tools(submitter_provider=get_subagent_batch_submitter, app_config=config))
        logger.info("Including native subagent tools")

    # 如果未指定 model_name,请使用第一个模型(默认)
    if model_name is None and config.models:
        model_name = config.models[0].name

    # 仅在模型支持视觉时添加 view_image_tool
    model_config = config.get_model_config(model_name) if model_name else None
    builtin_tools.append(build_inspect_run_status_tool(context_window=model_config.context_window if model_config else None))
    if model_config is not None and model_config.supports_vision:
        builtin_tools.append(view_image_tool)
        logger.info(f"Including view_image_tool for model '{model_name}' (supports_vision=True)")

    # 注释 write_file 与已建模型的有
    # 效出产预算相配合，因此模型不假设80 KB
    # 流出上限是单个完成的实际限制，该工具被克隆
    # 以避免模块级单子在位时在组件间发生突变或向未
    # 配置的模型泄露指向 max_tokens.
    max_tokens = _extract_max_tokens(chat_model if chat_model is not None else model_config)
    if max_tokens is not None:
        try:
            safe_chars = int(max_tokens * 3 * 0.7)
        except OverflowError:
            # 即使是有限度的盖子，对于这个可选估计来说也可能太大。
            pass
        else:
            budget_note = (
                f"\n\nPER-RESPONSE BUDGET: your output limit is {max_tokens} tokens "
                f"(≈{safe_chars} chars). Single non-append writes above this will be truncated. "
                "For larger documents, write the first section now, "
                "then use append=True for subsequent sections."
            )
            loaded_tools = [
                _clone_tool_with_description(
                    tool,
                    f"{getattr(tool, 'description', '') or ''}{budget_note}",
                )
                if tool.name == "write_file" and hasattr(tool, "description") and "PER-RESPONSE BUDGET:" not in (getattr(tool, "description", "") or "")
                else tool
                for tool in loaded_tools
            ]

    # 如果启用， 获取缓存工具 MCP
    # NOTE: 我们用 ExtensionsConfig.from_file
    # () 而不是 config.extensions 来读取最
    # 新的配置。这可以确保通过磁盘进行的修改网关 API (在单
    # 独的进程中运行)在加载时立即被反映 MCP 工具。 工具。。
    mcp_tools = []
    if include_mcp:
        try:
            from sinopharm.config.extensions_config import ExtensionsConfig
            from sinopharm.mcp.cache import get_cached_mcp_tools, refresh_mcp_cache_if_active

            try:
                extensions_config = ExtensionsConfig.from_file()
            except Exception as exc:
                # 只有这一调用才有确定性风险:
                # from_file() 决定 $VAR 验证前的值，所以
                # ValidationError 消息可以隐藏秘密。只记录类型。
                logger.error("Failed to load MCP extensions config (%s)", type(exc).__name__)
            else:
                if extensions_config.get_enabled_mcp_servers():
                    mcp_tools = get_cached_mcp_tools()
                    if mcp_tools:
                        logger.info(f"Using {len(mcp_tools)} cached MCP tool(s)")

                        # Tag MCP - 源工具， 在每个智能体建
                        # 筑工地上如此被推迟的工具组装， 都可以识别
                        # 它们。 Lead 智能体组装了完整的配置
                        # MCP 目录。 子智能体可能会通过一个已经过
                        # 滤过的列表， 反映他们自己的工具配置和授权。
                        for t in mcp_tools:
                            tag_mcp_tool(t)
                else:
                    # 禁用上一个服务器 MCP 的更改必须仍
                    # 然保留先前已初始化的缓存及其集合会话。
                    # 这从未初始化工具:一个从未初始化 MCP
                    # 的过程，没有支付配置-显示或发现
                    # 成本，而一个仍然检查了已有缓存的滞胀。
                    refresh_mcp_cache_if_active()
                from sinopharm.mcp.user_tools import get_user_mcp_tools

                try:
                    personal_tools, personal_config = get_user_mcp_tools()
                except Exception as exc:
                    # 无效的个人凭据不得登录，也
                    # 不得绕过平台工具的明确选择。
                    logger.warning("Could not load personal MCP tools (%s)", type(exc).__name__)
                    personal_tools, personal_config = [], ExtensionsConfig()
                colliding_names = extensions_config.mcp_servers.keys() & personal_config.mcp_servers.keys()
                if colliding_names:
                    # 部署名称可以匹配生成的个人运行时名
                    # 称。只保留部署工具及其路由元数据。
                    logger.warning("Skipping personal MCP tools with deployment name collisions: %s", sorted(colliding_names))
                    personal_tools = [tool for tool in personal_tools if (source := get_mcp_source(tool)) and source["server_name"] not in colliding_names]
                    available_servers = {name: server for name, server in personal_config.mcp_servers.items() if name not in colliding_names}
                    personal_config = personal_config.model_copy(update={"mcp_servers": available_servers})
                mcp_tools = [*mcp_tools, *personal_tools]
                extensions_config = extensions_config.model_copy(update={"mcp_servers": {**extensions_config.mcp_servers, **personal_config.mcp_servers}})
                if mcp_plugins is not None:
                    from sinopharm.capabilities.runtime import filter_mcp_plugins

                    mcp_tools = filter_mcp_plugins(mcp_tools, mcp_plugins, extensions_config)
        except ImportError:
            logger.warning("MCP module not available. Install 'langchain-mcp-adapters' package to enable MCP tools.")
        except Exception:
            # 工具缓存，池清理和插件过滤会提出普
            # 通例外，其消息安全，且需要用于调试。
            logger.exception("Failed to get cached MCP tools")

    # 添加 invoke_acp_agent 工具(如果有的话) ACP 智能体
    acp_tools: list[BaseTool] = []
    try:
        from sinopharm.tools.builtins.invoke_acp_agent_tool import build_invoke_acp_agent_tool

        if app_config is None:
            from sinopharm.config.acp_config import get_acp_agents

            acp_agents = get_acp_agents()
        else:
            acp_agents = getattr(config, "acp_agents", {}) or {}
        if acp_agents:
            acp_tools.append(build_invoke_acp_agent_tool(acp_agents))
            logger.info(f"Including invoke_acp_agent tool ({len(acp_agents)} agent(s): {list(acp_agents.keys())})")
    except Exception as e:
        logger.warning(f"Failed to load ACP tool: {e}")

    logger.info(f"Total tools loaded: {len(loaded_tools)}, built-in tools: {len(builtin_tools)}, MCP tools: {len(mcp_tools)}, ACP tools: {len(acp_tools)}")

    # 由工具名来进行复制——配置后装入的工具优先，然后是内
    # 置工具 MCP 和 ACP 工具。 复制后名导致
    # LLM 接收了模糊或被调谐的函数计(问题#1803.
    from sinopharm.extensions import get_agent_build_extensions
    from sinopharm.extensions.plugin_tools import build_plugin_tools

    ordinary_tools = loaded_tools + builtin_tools + mcp_tools + acp_tools
    # 保持插件- vs- 插件验证严格。 主机/ 插件相撞
    # 使用下面的普通- 第一种分解， 而不丢弃不相关的工具。
    plugin_tools = build_plugin_tools(extensions if extensions is not None else get_agent_build_extensions(), groups=groups)
    all_tools = [_ensure_sync_invocable_tool(t) for t in ordinary_tools + plugin_tools]
    seen_names: set[str] = set()
    unique_tools: list[BaseTool] = []
    for t in all_tools:
        if t.name not in seen_names:
            unique_tools.append(t)
            seen_names.add(t.name)
        else:
            logger.warning(
                "Duplicate tool name %r detected and skipped — check your config.yaml and MCP server registrations (issue #1803).",
                t.name,
            )
    return unique_tools
