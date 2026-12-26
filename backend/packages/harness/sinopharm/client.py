"""SinopharmClient — Embedded Python client for Sinopharm agent system.

Provides direct programmatic access to Sinopharm's agent capabilities
without requiring LangGraph Server or Gateway API processes.

Usage:
    from sinopharm.client import SinopharmClient

    client = SinopharmClient()
    response = client.chat("Analyze this paper for me", thread_id="my-thread")
    print(response)

    # Streaming
    for event in client.stream("hello"):
        print(event)
"""

import asyncio
import concurrent.futures
import copy
import logging
import mimetypes
import os
import tempfile
import uuid
from collections.abc import Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from sinopharm.agents.lead_agent.agent import _authorize_model_name, build_middlewares
from sinopharm.agents.lead_agent.prompt import apply_prompt_template, get_enabled_skills_for_config, has_bash_tool
from sinopharm.agents.middlewares.tool_declarations import layer_one_outcome, narrow_declared_tools, verify_declared_tool_view
from sinopharm.agents.thread_state import get_thread_state_schema, normalize_middleware_state_schemas
from sinopharm.authz.principal import build_principal_from_context
from sinopharm.config.agents_config import AGENT_NAME_PATTERN, load_agent_config
from sinopharm.config.app_config import get_app_config, reload_app_config
from sinopharm.config.extensions_config import (
    ExtensionsConfig,
    atomic_write_extensions_config,
    extensions_config_file_lock,
    extensions_config_write_lock,
    get_extensions_config,
    read_raw_extensions_config,
    reload_extensions_config,
    set_raw_skill_enabled,
    validate_raw_extensions_config,
)
from sinopharm.config.paths import get_paths
from sinopharm.config.subagent_runtime_config import SubagentRuntimeConfig
from sinopharm.mcp.lifecycle import LIFECYCLE_KEY, plan_mcp_lifecycle
from sinopharm.mcp_scope import THREAD_INCARNATION_CONTEXT_KEY
from sinopharm.models import create_chat_model
from sinopharm.models.reasoning import reasoning_capabilities_payload, resolve_reasoning_contract
from sinopharm.runtime import CheckpointStateAccessor
from sinopharm.runtime.checkpoint_mode import (
    ensure_checkpoint_mode_compatible,
    freeze_checkpoint_channel_mode,
    freeze_checkpoint_snapshot_frequency,
    inject_checkpoint_mode,
)
from sinopharm.runtime.goal import DEFAULT_MAX_GOAL_CONTINUATIONS, build_goal_state, goal_thread_lock, read_thread_goal, write_thread_goal
from sinopharm.runtime.user_context import get_effective_user_id
from sinopharm.skills.describe import build_skill_search_setup
from sinopharm.skills.storage import get_or_new_user_skill_storage
from sinopharm.subagents.capacity import configure_subagent_execution_capacity
from sinopharm.tools.builtins.tool_search import assemble_deferred_tools, build_mcp_routing_middleware, get_mcp_routing_hints_prompt_section
from sinopharm.trace_context import SINOPHARM_TRACE_METADATA_KEY, bind_trace_id, ensure_trace_id, generate_trace_id, get_current_trace_id, reset_trace_id
from sinopharm.tracing import build_tracing_callbacks, inject_langfuse_metadata
from sinopharm.uploads.manager import (
    UnsafeUploadPathError,
    claim_unique_filename,
    copy_upload_file_no_symlink,
    delete_file_safe,
    enrich_file_listing,
    ensure_uploads_dir,
    get_uploads_dir,
    list_files_in_dir,
    normalize_filename,
    publish_upload_copy,
    upload_artifact_url,
    upload_virtual_path,
)
from sinopharm.utils.thread_id import resolve_thread_id, validate_thread_id

logger = logging.getLogger(__name__)

_EMBEDDED_AUTHORIZATION_CONTEXT_KEYS = frozenset(
    {
        "user_id",
        "user_role",
        "oauth_provider",
        "oauth_id",
        "channel_user_id",
        "is_internal",
        "authz_attributes",
    }
)


def _stream_with_sandbox_lease_cleanup(items: Iterator[Any], context: dict[str, Any]) -> Iterator[Any]:
    """Fence an embedded graph iterator with execution-lease cleanup."""
    try:
        yield from items
    finally:
        try:
            from sinopharm.sandbox.lease import release_sandbox_execution_lease

            release_sandbox_execution_lease(context)
        except Exception:
            logger.warning("Failed to release embedded sandbox execution lease", exc_info=True)


def _run_async_from_sync(coro):
    """Run an async helper from this synchronous client API."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


StreamEventType = Literal["values", "messages-tuple", "custom", "end"]


@dataclass
class StreamEvent:
    """A single event from the streaming agent response.

    Event types align with the LangGraph SSE protocol:
        - ``"values"``: State snapshot (title, messages, artifacts, summary_text).
        - ``"messages-tuple"``: Per-message update (AI text, tool calls, tool results).
        - ``"end"``: Stream finished.

    Attributes:
        type: Event type.
        data: Event payload. Contents vary by type.
    """

    type: StreamEventType
    data: dict[str, Any] = field(default_factory=dict)


class _AIMessageAccumulator:
    """Accumulate text for the last content-bearing AI message id.

    Metadata-only updates do not select a new id. Both ``chat()`` and the
    headless CLI use this rule to choose the final answer.
    """

    def __init__(self) -> None:
        # 在结尾加入一次，以避免四相复制长回音。
        self._chunks: dict[str, list[str]] = {}
        self.last_id = ""

    def observe(self, event: StreamEvent) -> None:
        if event.type != "messages-tuple" or event.data.get("type") != "ai":
            return
        if delta := event.data.get("content", ""):
            msg_id = event.data.get("id") or ""
            self._chunks.setdefault(msg_id, []).append(delta)
            self.last_id = msg_id

    def answer(self) -> str:
        return "".join(self._chunks.get(self.last_id, ()))


class SinopharmClient:
    """Embedded Python client for Sinopharm agent system.

    Provides direct programmatic access to Sinopharm's agent capabilities
    without requiring LangGraph Server or Gateway API processes.

    Note:
        Multi-turn conversations require a ``checkpointer``. Without one,
        each ``stream()`` / ``chat()`` call is stateless — ``thread_id``
        is only used for file isolation (uploads / artifacts).

        The system prompt (including date, memory, and skills context) is
        generated when the internal agent is first created and cached until
        the configuration key changes. Call :meth:`reset_agent` to force
        a refresh in long-running processes.

    Example::

        from sinopharm.client import SinopharmClient

        client = SinopharmClient()

        # Simple one-shot
        print(client.chat("hello"))

        # Streaming
        for event in client.stream("hello"):
            print(event.type, event.data)

        # Configuration queries
        print(client.list_models())
        print(client.list_skills())
    """

    def __init__(
        self,
        config_path: str | None = None,
        checkpointer=None,
        *,
        model_name: str | None = None,
        thinking_enabled: bool = True,
        subagent_enabled: bool = False,
        plan_mode: bool = False,
        agent_name: str | None = None,
        available_skills: set[str] | None = None,
        middlewares: Sequence[AgentMiddleware] | None = None,
        environment: str | None = None,
    ):
        """Initialize the client.

        Loads configuration but defers agent creation to first use.

        Args:
            config_path: Path to config.yaml. Uses default resolution if None.
            checkpointer: LangGraph checkpointer instance for state persistence.
                Required for multi-turn conversations on the same thread_id.
                Without a checkpointer, each call is stateless.
            model_name: Override the default model name from config.
            thinking_enabled: Enable model's extended thinking.
            subagent_enabled: Enable subagent delegation.
            plan_mode: Enable TodoList middleware for plan mode.
            agent_name: Name of the agent to use.
            available_skills: Optional set of skill names to make available. If None (default), all scanned skills are available.
            middlewares: Optional list of custom middlewares to inject into the agent.
            environment: Deployment environment label that ends up in
                ``langfuse_tags`` (e.g. ``"production"`` / ``"staging"``).
                When ``None`` the worker/client falls back to the
                ``SINOPHARM_ENV`` or ``ENVIRONMENT`` env vars. Pass an
                explicit value for programmatic callers that do not want
                env-var coupling.
        """
        if config_path is not None:
            reload_app_config(config_path)
        self._app_config = get_app_config()
        runtime_config = getattr(self._app_config, "subagent_runtime", None)
        if not isinstance(runtime_config, SubagentRuntimeConfig):
            # 保留与仅在启动部分存在之前创建
            # 的轻量级嵌入/测试配置相兼容性。
            runtime_config = SubagentRuntimeConfig()
        configure_subagent_execution_capacity(runtime_config)
        self._subagent_execution_capacity = runtime_config.max_running
        self._checkpoint_channel_mode = freeze_checkpoint_channel_mode(self._app_config.database.checkpoint_channel_mode)
        self._checkpoint_snapshot_frequency = freeze_checkpoint_snapshot_frequency(self._app_config.database.checkpoint_delta.snapshot_frequency)

        if agent_name is not None and not AGENT_NAME_PATTERN.fullmatch(agent_name):
            raise ValueError(f"Invalid agent name '{agent_name}'. Must match pattern: {AGENT_NAME_PATTERN.pattern}")

        self._checkpointer = checkpointer
        self._model_name = model_name
        self._thinking_enabled = thinking_enabled
        self._subagent_enabled = subagent_enabled
        self._plan_mode = plan_mode
        self._agent_name = agent_name
        self._available_skills = set(available_skills) if available_skills is not None else None
        self._middlewares = list(middlewares) if middlewares else []
        self._environment = environment
        self._thread_incarnations: dict[str, str] = {}

        # 懒惰智能体——一取而出，被"相"变后再被再生。
        self._agent = None
        self._agent_config_key: tuple | None = None
        self._effective_model_name: str | None = None
        self._loaded_agent_config_key: tuple[str, str] | None = None
        self._loaded_agent_config = None

    def reset_agent(self) -> None:
        """Force the internal agent to be recreated on the next call.

        Use this after external changes (e.g. memory updates, skill
        installations) that should be reflected in the system prompt
        or tool set.
        """
        self._agent = None
        self._agent_config_key = None
        self._effective_model_name = None
        self._loaded_agent_config_key = None
        self._loaded_agent_config = None

    # ------------------------------------------------------------------
    # 内部助手
    # ------------------------------------------------------------------

    @staticmethod
    def _atomic_write_json(path: Path, data: dict) -> None:
        """Write JSON to *path* atomically (temp file + replace)."""
        atomic_write_extensions_config(path, data)

    @classmethod
    def _write_skill_enabled_state(cls, config_path: Path, name: str, enabled: bool) -> None:
        """Persist one skill state and reload; callers hold the extensions config locks.

        Works on the raw file so ``$VAR`` placeholders are never written back as
        resolved secrets.
        """
        config_data = read_raw_extensions_config(config_path)
        set_raw_skill_enabled(config_data, name, enabled)
        validate_raw_extensions_config(config_data)
        cls._atomic_write_json(config_path, config_data)
        reload_extensions_config()

    def _get_runnable_config(self, thread_id: str, **overrides) -> RunnableConfig:
        """Build a RunnableConfig for agent invocation."""
        configurable = {
            "thread_id": thread_id,
            "model_name": overrides.get("model_name", self._model_name),
            "thinking_enabled": overrides.get("thinking_enabled", self._thinking_enabled),
            "is_plan_mode": overrides.get("plan_mode", self._plan_mode),
            "subagent_enabled": overrides.get("subagent_enabled", self._subagent_enabled),
        }
        return RunnableConfig(
            configurable=configurable,
            recursion_limit=overrides.get("recursion_limit", 100),
        )

    def _ensure_agent(self, config: RunnableConfig, *, context: Mapping[str, Any] | None = None):
        """Create (or recreate) the agent when config-dependent params change."""
        cfg = dict(config.get("configurable", {}) or {})
        if context is not None:
            cfg.update(context)

        # 快速和中间软件组装绑定用户扫描 SOUL, 技能和存储， 即使授权执行被禁用。 将存储身份保存在图缓存密钥中， 独立于授权主机， 这样一个信任的嵌入客户端就可以安全服务于一个以上的调用方。
        effective_user_id = cfg.get("user_id") or get_effective_user_id()
        agent_config = None
        if self._agent_name is not None:
            loaded_config_key = (self._agent_name, effective_user_id)
            if getattr(self, "_loaded_agent_config_key", None) == loaded_config_key:
                agent_config = self._loaded_agent_config
            else:
                try:
                    agent_config = load_agent_config(self._agent_name, user_id=effective_user_id)
                except (FileNotFoundError, ValueError):
                    logger.warning(
                        "Unable to load config for named agent %s; using the memory-enabled compatibility default",
                        self._agent_name,
                        exc_info=True,
                    )
                self._loaded_agent_config_key = loaded_config_key
                self._loaded_agent_config = agent_config
        memory_enabled = getattr(agent_config, "memory_enabled", True) is not False
        mcp_plugins = getattr(agent_config, "mcp_plugins", None)
        # 代表团读取了这个运行的元数据，包括当图被缓存时。
        config.setdefault("metadata", {})["mcp_plugins"] = mcp_plugins

        authorization_identity = None
        if self._app_config.authorization.enabled:
            principal = build_principal_from_context(
                cfg,
                default_role=self._app_config.authorization.default_role,
            )
            authorization_identity = (
                principal.user_id,
                principal.role,
                principal.oauth_provider,
                principal.oauth_id,
                principal.channel_user_id,
                principal.is_internal,
                copy.deepcopy(principal.attributes),
            )
        key = (
            cfg.get("model_name"),
            cfg.get("thinking_enabled"),
            cfg.get("is_plan_mode"),
            cfg.get("subagent_enabled"),
            cfg.get("max_concurrent_subagents"),
            cfg.get("max_total_subagents"),
            self._agent_name,
            memory_enabled,
            frozenset(mcp_plugins) if mcp_plugins is not None else None,
            frozenset(self._available_skills) if self._available_skills is not None else None,
            self._checkpoint_channel_mode,
            self._checkpoint_snapshot_frequency,
            effective_user_id,
            authorization_identity,
        )

        if self._agent is not None and self._agent_config_key == key:
            return

        thinking_enabled = cfg.get("thinking_enabled", True)
        model_name = cfg.get("model_name")
        # 阶段3:执行模式:在嵌入式/图书馆路径上也使用授权，在
        # ``_make_lead_agent`` 中镜像网关运行时路径，所以角色范围模
        # 式政策不能被构建智能体至 ``SinopharmClient`` 所绕
        # 过。 解决 ``None`` 默认为一具体名称
        # ``create_chat_model(name=None)``,所以要先选择什么).
        # 政策涵盖隐性默认模式。 ``cfg`` 已经带有下面
        # ``apply_tool_authorization`` 所述的身份。
        if model_name is None and self._app_config.models:
            model_name = self._app_config.models[0].name
        model_name = _authorize_model_name(model_name, context=cfg, app_config=self._app_config)
        # 阶段3:在嵌入道上也执行技能授权(Layer 1),镜像 ``_make_lead_agent`` (agent.py:675),没有这个，一个调用方建造了这所建筑。 智能体途经
        # ``SinopharmClient(available_skills=...)`` 绕过角色的 ``skills`` 政策: ``SkillActivationMiddleware``
        # 并且目录/瞬间会看到未过滤的集。 ``self._available_skills``
        # 未被移动(它输入了第282行的
        # 缓存密钥);过滤结果仅用于组装。
        from sinopharm.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization

        # 整个技能表面的一个有效身份:过滤器的候选
        # 宇宙，候选预装缓存桶，以及中间软件的用户
        # 扫描存储必须全部解决同一用户，或者中间
        # 软件可见的每个用户自定义技能会从被过滤的
        # 集中缺失(反之亦然). 解析出任何前题。
        # 使用下面的用户编号。
        effective_user_id = cfg.get("user_id") or get_effective_user_id()

        skill_authorization = resolve_skill_authorization(cfg, self._app_config)
        # 通过缓存目录加载器(与下面 ``skills_list``
        # 相同的源和用户桶)解决过滤器
        # 的候选名称，而不是让过滤器在每个架构上重新扫描
        # 存储。只有在没有设置代理级许可列表时才相关。
        candidate_skill_names = None
        if self._available_skills is None and skill_authorization is not None:
            try:
                candidate_skill_names = [s.name for s in get_enabled_skills_for_config(self._app_config, user_id=effective_user_id)]
            except Exception:
                logger.warning("Failed to pre-load enabled skills for authorization candidates", exc_info=True)
                # 离开 None:过滤器解决了候选人本身，
                # 并在解析也失败时应用其已失效的语义。

        available_skills = filter_available_skills_by_authorization(
            self._available_skills,
            context=cfg,
            app_config=self._app_config,
            user_id=effective_user_id,
            candidate_skill_names=candidate_skill_names,
            authorization=skill_authorization,
        )
        subagent_enabled = cfg.get("subagent_enabled", False)
        from sinopharm.config.subagents_config import effective_subagent_concurrency, effective_total_subagents_per_run

        # 轻量级集成和更古老的测试可能通过 ``__new__``
        # 和只注入 ``_app_config`` 构建客户端。
        # 生产客户保留由 ``__init__`` 设定的启
        # 动快照。 回退保留了预投式的建筑合同，无需咨询全球状态。
        subagent_execution_capacity = getattr(
            self,
            "_subagent_execution_capacity",
            int(getattr(getattr(self._app_config, "subagent_runtime", None), "max_running", 3)),
        )
        max_concurrent_subagents = effective_subagent_concurrency(
            cfg.get("max_concurrent_subagents"),
            self._app_config,
            execution_capacity=subagent_execution_capacity,
        )
        max_total_subagents = effective_total_subagents_per_run(cfg.get("max_total_subagents"), self._app_config)

        tools = self._get_tools(model_name=model_name, subagent_enabled=subagent_enabled, mcp_plugins=mcp_plugins)

        # 在授权前添加框架提供的工具，因此Layle
        # 1看到了每一个能够被模型所可见的能力。
        # 与上面的过滤/候选人相同有效用户，所以目
        # 录共享每个用户的缓存桶和相同的技能宇宙。
        skills_list = get_enabled_skills_for_config(self._app_config, user_id=effective_user_id)
        if available_skills is not None:
            skills_list = [s for s in skills_list if s.name in available_skills]
        skill_setup = build_skill_search_setup(
            skills_list,
            enabled=self._app_config.skills.deferred_discovery,
            container_base_path=self._app_config.skills.container_path,
            skill_authorization=skill_authorization,
        )
        from sinopharm.agents.task_continuity.tools import append_task_continuity_tools

        late_tools = []
        append_task_continuity_tools(late_tools, self._app_config, existing_names={tool.name for tool in tools})
        if skill_setup.describe_skill_tool:
            late_tools.append(skill_setup.describe_skill_tool)

        # 在延迟组装之前应用授权层 1。
        from sinopharm.authz.tool_filter import apply_tool_authorization

        configured_tool_ids = {id(tool) for tool in tools}
        authorized_tools, _authz_provider = apply_tool_authorization(
            [*tools, *late_tools],
            context=cfg,
            app_config=self._app_config,
        )
        layer_one = layer_one_outcome([*tools, *late_tools], authorized_tools)
        tools = [tool for tool in authorized_tools if id(tool) in configured_tool_ids]
        late_tools = [tool for tool in authorized_tools if id(tool) not in configured_tool_ids]
        final_tools, deferred_setup = assemble_deferred_tools(tools, enabled=self._app_config.tool_search.enabled)
        final_tools.extend(late_tools)
        mcp_routing_middleware = build_mcp_routing_middleware(
            final_tools,
            deferred_setup,
            top_k=self._app_config.tool_search.auto_promote_top_k,
        )
        mcp_routing_hints_section = get_mcp_routing_hints_prompt_section(authorized_tools, deferred_names=deferred_setup.deferred_names)

        middlewares, declared_authorized = narrow_declared_tools(
            build_middlewares(
                config,
                model_name=model_name,
                agent_name=self._agent_name,
                available_skills=available_skills,
                memory_enabled=memory_enabled,
                custom_middlewares=self._middlewares,
                app_config=self._app_config,
                deferred_setup=deferred_setup,
                mcp_routing_middleware=mcp_routing_middleware,
                user_id=effective_user_id,
                authorization_provider=_authz_provider,
                skill_authorization=skill_authorization,
                subagent_execution_capacity=subagent_execution_capacity,
            ),
            outcome=layer_one,
            context=cfg,
            app_config=self._app_config,
            authorization_provider=_authz_provider,
        )
        bound_middlewares = normalize_middleware_state_schemas(
            middlewares,
            self._checkpoint_channel_mode,
            self._checkpoint_snapshot_frequency,
        )
        verify_declared_tool_view(bound_middlewares, authorized_names=declared_authorized)

        kwargs: dict[str, Any] = {
            # attach_tracing = False 因为
            # ``stream()`` 在图引出根上注入了追踪回调，所以一个被嵌入的跑来
            # 产生一个正确 session_id / user_id 的踪迹。
            # 把它们再次附在模型上会产生重复的跨度。
            "model": create_chat_model(name=model_name, thinking_enabled=thinking_enabled, attach_tracing=False),
            "tools": final_tools,
            "middleware": bound_middlewares,
            "system_prompt": apply_prompt_template(
                subagent_enabled=subagent_enabled,
                max_concurrent_subagents=max_concurrent_subagents,
                max_total_subagents=max_total_subagents,
                agent_name=self._agent_name,
                available_skills=available_skills,
                app_config=self._app_config,
                deferred_names=deferred_setup.deferred_names,
                mcp_routing_hints_section=mcp_routing_hints_section,
                user_id=effective_user_id,
                skill_names=skill_setup.skill_names or None,
                subagent_execution_capacity=subagent_execution_capacity,
                memory_enabled=memory_enabled,
                bash_available=has_bash_tool(authorized_tools),
            ),
            "state_schema": get_thread_state_schema(self._checkpoint_channel_mode, self._checkpoint_snapshot_frequency),
        }
        checkpointer = self._checkpointer
        if checkpointer is None:
            from sinopharm.runtime.checkpointer import get_checkpointer

            checkpointer = get_checkpointer()
        if checkpointer is not None:
            kwargs["checkpointer"] = checkpointer

        self._agent = create_agent(**kwargs)
        self._agent_config_key = key
        self._effective_model_name = model_name
        logger.info("Agent created: agent_name=%s, model=%s, thinking=%s", self._agent_name, model_name, thinking_enabled)

    @staticmethod
    def _get_tools(*, model_name: str | None, subagent_enabled: bool, mcp_plugins: list[str] | None = None):
        """Lazy import to avoid circular dependency at module level."""
        from sinopharm.tools import get_available_tools

        return get_available_tools(model_name=model_name, subagent_enabled=subagent_enabled, mcp_plugins=mcp_plugins)

    @staticmethod
    def _serialize_tool_calls(tool_calls) -> list[dict]:
        """Reshape LangChain tool_calls into the wire format used in events."""
        return [{"name": tc["name"], "args": tc["args"], "id": tc.get("id")} for tc in tool_calls]

    @staticmethod
    def _serialize_additional_kwargs(msg) -> dict[str, Any] | None:
        """Copy message additional_kwargs when present."""
        additional_kwargs = getattr(msg, "additional_kwargs", None)
        if isinstance(additional_kwargs, dict) and additional_kwargs:
            return dict(additional_kwargs)
        return None

    @staticmethod
    def _ai_text_event(msg_id: str | None, text: str, usage: dict | None, additional_kwargs: dict[str, Any] | None = None) -> "StreamEvent":
        """Build a ``messages-tuple`` AI text event."""
        data: dict[str, Any] = {"type": "ai", "content": text, "id": msg_id}
        if usage:
            data["usage_metadata"] = usage
        if additional_kwargs:
            data["additional_kwargs"] = additional_kwargs
        return StreamEvent(type="messages-tuple", data=data)

    @staticmethod
    def _ai_tool_calls_event(msg_id: str | None, tool_calls, additional_kwargs: dict[str, Any] | None = None) -> "StreamEvent":
        """Build a ``messages-tuple`` AI tool-calls event."""
        data: dict[str, Any] = {
            "type": "ai",
            "content": "",
            "id": msg_id,
            "tool_calls": SinopharmClient._serialize_tool_calls(tool_calls),
        }
        if additional_kwargs:
            data["additional_kwargs"] = additional_kwargs
        return StreamEvent(type="messages-tuple", data=data)

    @staticmethod
    def _tool_message_event(msg: ToolMessage) -> "StreamEvent":
        """Build a ``messages-tuple`` tool-result event from a ToolMessage."""
        data: dict[str, Any] = {
            "type": "tool",
            "content": SinopharmClient._extract_text(msg.content),
            "name": msg.name,
            "tool_call_id": msg.tool_call_id,
            "id": msg.id,
        }
        if (artifact := getattr(msg, "artifact", None)) is not None:
            data["artifact"] = artifact
        return StreamEvent(type="messages-tuple", data=data)

    @staticmethod
    def _serialize_message(msg) -> dict:
        """Serialize a LangChain message to a plain dict for values events."""
        if isinstance(msg, AIMessage):
            d: dict[str, Any] = {"type": "ai", "content": msg.content, "id": getattr(msg, "id", None)}
            if msg.tool_calls:
                d["tool_calls"] = SinopharmClient._serialize_tool_calls(msg.tool_calls)
            if getattr(msg, "usage_metadata", None):
                d["usage_metadata"] = msg.usage_metadata
            if additional_kwargs := SinopharmClient._serialize_additional_kwargs(msg):
                d["additional_kwargs"] = additional_kwargs
            return d
        if isinstance(msg, ToolMessage):
            d = {
                "type": "tool",
                "content": SinopharmClient._extract_text(msg.content),
                "name": getattr(msg, "name", None),
                "tool_call_id": getattr(msg, "tool_call_id", None),
                "id": getattr(msg, "id", None),
            }
            if additional_kwargs := SinopharmClient._serialize_additional_kwargs(msg):
                d["additional_kwargs"] = additional_kwargs
            if (artifact := getattr(msg, "artifact", None)) is not None:
                d["artifact"] = artifact
            return d
        if isinstance(msg, HumanMessage):
            d = {"type": "human", "content": msg.content, "id": getattr(msg, "id", None)}
            if additional_kwargs := SinopharmClient._serialize_additional_kwargs(msg):
                d["additional_kwargs"] = additional_kwargs
            return d
        if isinstance(msg, SystemMessage):
            d = {"type": "system", "content": msg.content, "id": getattr(msg, "id", None)}
            if additional_kwargs := SinopharmClient._serialize_additional_kwargs(msg):
                d["additional_kwargs"] = additional_kwargs
            return d
        return {"type": "unknown", "content": str(msg), "id": getattr(msg, "id", None)}

    @staticmethod
    def _extract_text(content) -> str:
        """Extract plain text from AIMessage content (str or list of blocks).

        String chunks are concatenated without separators to avoid corrupting
        token/character deltas or chunked JSON payloads. Dict-based text blocks
        are treated as full text blocks and joined with newlines to preserve
        readability.
        """
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            if content and all(isinstance(block, str) for block in content):
                chunk_like = len(content) > 1 and all(isinstance(block, str) and len(block) <= 20 and any(ch in block for ch in '{}[]":,') for block in content)
                return "".join(content) if chunk_like else "\n".join(content)

            pieces: list[str] = []
            pending_str_parts: list[str] = []

            def flush_pending_str_parts() -> None:
                if pending_str_parts:
                    pieces.append("".join(pending_str_parts))
                    pending_str_parts.clear()

            for block in content:
                if isinstance(block, str):
                    pending_str_parts.append(block)
                elif isinstance(block, dict):
                    flush_pending_str_parts()
                    text_val = block.get("text")
                    if isinstance(text_val, str):
                        pieces.append(text_val)

            flush_pending_str_parts()
            return "\n".join(pieces) if pieces else ""
        return str(content)

    # ------------------------------------------------------------------
    # 公共 API - 会话 (中文(简体) ).
    # ------------------------------------------------------------------

    def _get_thread_checkpointer(self):
        checkpointer = self._checkpointer
        if checkpointer is None:
            from sinopharm.runtime.checkpointer.provider import get_checkpointer

            checkpointer = get_checkpointer()
        return checkpointer

    def get_goal(self, thread_id: str) -> dict:
        """Return the active goal for a thread, if any."""
        validate_thread_id(thread_id)
        checkpointer = self._get_thread_checkpointer()
        goal = _run_async_from_sync(read_thread_goal(checkpointer, thread_id))
        return {"goal": goal}

    def set_goal(
        self,
        thread_id: str,
        objective: str,
        *,
        max_continuations: int = DEFAULT_MAX_GOAL_CONTINUATIONS,
    ) -> dict:
        """Set or replace a thread-scoped goal."""
        validate_thread_id(thread_id)
        checkpointer = self._get_thread_checkpointer()
        goal = build_goal_state(objective, max_continuations=max_continuations)

        async def _set_goal() -> None:
            async with goal_thread_lock(thread_id):
                await write_thread_goal(checkpointer, thread_id, goal, create_if_missing=True)

        _run_async_from_sync(_set_goal())
        return {"goal": goal}

    def clear_goal(self, thread_id: str) -> dict:
        """Clear the active goal for a thread."""
        validate_thread_id(thread_id)
        checkpointer = self._get_thread_checkpointer()

        async def _clear_goal() -> None:
            async with goal_thread_lock(thread_id):
                await write_thread_goal(checkpointer, thread_id, None)

        try:
            _run_async_from_sync(_clear_goal())
        except LookupError:
            pass
        return {"goal": None}

    def list_threads(self, limit: int = 10, *, sort_by: Literal["created_at", "updated_at"] = "created_at") -> dict:
        """List the recent N threads.

        ``limit`` counts threads, not checkpoints, and only each returned
        thread's first and latest checkpoints are loaded (see
        :mod:`sinopharm.runtime.checkpointer.thread_spans`).

        Args:
            limit: Maximum number of threads to return. Default is 10.
            sort_by: ``"created_at"`` (default) orders by each thread's first
                checkpoint, ``"updated_at"`` by its latest. Both follow
                checkpoint write order, which the reported ``ts`` values can
                lag: a goal write keeps the previous checkpoint's ``ts``.

        Returns:
            Dict with "thread_list" key containing list of thread info dicts,
            newest first by ``sort_by``.
        """
        from sinopharm.runtime.checkpointer.thread_spans import list_thread_spans

        if sort_by not in ("created_at", "updated_at"):
            raise ValueError(f"sort_by must be 'created_at' or 'updated_at', got {sort_by!r}")
        checkpointer = self._get_thread_checkpointer()
        spans = list_thread_spans(checkpointer, order_by="first" if sort_by == "created_at" else "latest", limit=limit)

        def _checkpoint(thread_id: str, checkpoint_id: str):
            return checkpointer.get_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": checkpoint_id}})

        threads = []
        for span in spans:
            latest = _checkpoint(span.thread_id, span.latest_checkpoint_id)
            if latest is None:
                continue
            first = latest if span.first_checkpoint_id == span.latest_checkpoint_id else _checkpoint(span.thread_id, span.first_checkpoint_id)
            threads.append(
                {
                    "thread_id": span.thread_id,
                    "created_at": first.checkpoint.get("ts") if first is not None else None,
                    "updated_at": latest.checkpoint.get("ts"),
                    "latest_checkpoint_id": span.latest_checkpoint_id,
                    "title": latest.checkpoint.get("channel_values", {}).get("title"),
                }
            )

        return {"thread_list": threads}

    def get_thread(self, thread_id: str) -> dict:
        """Get the complete materialized checkpoint history for a thread."""
        checkpointer = self._get_thread_checkpointer()
        config = self._get_runnable_config(thread_id)
        self._ensure_agent(config)
        if self._agent is None:
            raise RuntimeError("Agent was not initialized")

        accessor = CheckpointStateAccessor.bind(
            self._agent,
            checkpointer,
            mode=self._checkpoint_channel_mode,
        )
        # 一条流出一行的路 pending_writes 百分比检查点
        # id; 每发照片 get_tuple 每人往返一次检查点。
        pending_writes_by_checkpoint: dict[str, list] = {}
        for raw_tuple in checkpointer.list(config):
            raw_checkpoint_id = raw_tuple.config.get("configurable", {}).get("checkpoint_id")
            if raw_checkpoint_id:
                pending_writes_by_checkpoint[raw_checkpoint_id] = list(getattr(raw_tuple, "pending_writes", ()) or ())

        checkpoints = []
        for snapshot in accessor.history(config):
            values = dict(snapshot.values or {})
            if "messages" in values:
                values["messages"] = [self._serialize_message(message) if hasattr(message, "content") else message for message in values["messages"]]

            snapshot_config = snapshot.config or {}
            configurable = snapshot_config.get("configurable", {})
            parent_config = snapshot.parent_config or {}
            parent_configurable = parent_config.get("configurable", {})
            pending_writes = pending_writes_by_checkpoint.get(configurable.get("checkpoint_id"), [])

            checkpoints.append(
                {
                    "checkpoint_id": configurable.get("checkpoint_id"),
                    "parent_checkpoint_id": parent_configurable.get("checkpoint_id"),
                    "ts": snapshot.created_at,
                    "metadata": snapshot.metadata,
                    "values": values,
                    "pending_writes": [{"task_id": write[0], "channel": write[1], "value": write[2]} for write in pending_writes],
                }
            )

        checkpoints.sort(key=lambda checkpoint: checkpoint["ts"] or "")
        return {"thread_id": thread_id, "checkpoints": checkpoints}

    # ------------------------------------------------------------------
    # 公开 API ——谈话。
    # ------------------------------------------------------------------

    def stream(
        self,
        message: str,
        *,
        thread_id: str | None = None,
        **kwargs,
    ) -> Generator[StreamEvent, None, None]:
        """Stream a conversation turn with a Sinopharm request trace context.

        The embedded entry point, and like every other one it binds a trace id
        for the turn so logs, Langfuse metadata, and delegated work correlate.
        A caller that opened its own scope with ``request_trace_context`` keeps
        that id; otherwise the turn gets a fresh one.
        """
        # 解出一回id,而不会改变调用方的背景。
        trace_id = get_current_trace_id() or generate_trace_id()

        # 仅将微量id绕入每个 ``next()`` 步，从未跨越 ``yield``. ``stream()`` 是同步生成器，它与调用方上下文相同——a ``with
        # ensure_trace_context(): yield from...`` 会(1) 将ID泄露入调用方上下文中，在产量和(2)风险之间 ``ValueError: Token was
        # created in a different Context``.
        # 当 GC 在不同的上下文中最终确定一个被废弃的生成器。
        # 由相接的相接器/相接器保留 LangGraph
        # 节点执行及其记录在装订内，同时将控制器
        # 与恢复的 ContextVar 还给呼叫器。
        inner = self._stream_turn(message, thread_id=thread_id, **kwargs)
        _EXHAUSTED = object()
        try:
            while True:
                token = bind_trace_id(trace_id)
                try:
                    try:
                        event = next(inner)
                    except StopIteration:
                        event = _EXHAUSTED
                finally:
                    reset_trace_id(token)
                if event is _EXHAUSTED:
                    break
                yield event
        finally:
            # 关闭() 驱动内置生成器的终极路径 GeneratorExit,
            # 这条路径仍然在被废弃的流上， 它仍
            # 然会记录和点火回调—— 将转弯的ID绑住， 这样清理
            # 就与它所属的转弯相关。 设置和重置在同一帧中， 绝
            # 不跨出一个收益， 因此每步交叉文本的安全性会维持平
            # 当 GC 关闭另一个上下文中的生成器时。
            token = bind_trace_id(trace_id)
            try:
                inner.close()
            finally:
                reset_trace_id(token)

    def _stream_turn(
        self,
        message: str,
        *,
        thread_id: str | None = None,
        **kwargs,
    ) -> Generator[StreamEvent, None, None]:
        """Stream a conversation turn, yielding events incrementally.

        Each call sends one user message and yields events until the agent
        finishes its turn. A ``checkpointer`` must be provided at init time
        for multi-turn context to be preserved across calls.

        Event types align with the LangGraph SSE protocol so that
        consumers can switch between HTTP streaming and embedded mode
        without changing their event-handling logic.

        Token-level streaming
        ~~~~~~~~~~~~~~~~~~~~~
        This method subscribes to LangGraph's ``messages`` stream mode, so
        ``messages-tuple`` events for AI text are emitted as **deltas** as
        the model generates tokens, not as one cumulative dump at node
        completion.  Each delta carries a stable ``id`` — consumers that
        want the full text must accumulate ``content`` per ``id``.
        ``chat()`` already does this for you.

        Tool calls and tool results are still emitted once per logical
        message.  ``values`` events continue to carry full state snapshots
        after each graph node finishes. On resumed threads, historical messages
        remain in those snapshots, but are not emitted again as per-message
        events or counted in this turn's usage. AI text already delivered via
        the ``messages`` stream is **not** re-synthesized from the snapshot to
        avoid duplicate deliveries. When a later node replaces a delivered AI
        message under the same id and appends to its text (a guard's stop
        notice), only the appended text is emitted, as one more delta for that
        id; new ``additional_kwargs`` arrive as a metadata-only follow-up.

        Why not reuse Gateway's ``run_agent``?
        ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
        Gateway (``runtime/runs/worker.py``) has a complete streaming
        pipeline: ``run_agent`` → ``StreamBridge`` → ``sse_consumer``.  It
        looks like this client duplicates that work, but the two paths
        serve different audiences and **cannot** share execution:

        * ``run_agent`` is ``async def`` and uses ``agent.astream()``;
          this method is a sync generator using ``agent.stream()`` so
          callers can write ``for event in client.stream(...)`` without
          touching asyncio.  Bridging the two would require spinning up
          an event loop + thread per call.
        * Gateway events are JSON-serialized by ``serialize()`` for SSE
          wire transmission.  This client yields in-process stream event
          payloads directly as Python data structures (``StreamEvent``
          with ``data`` as a plain ``dict``), without the extra
          JSON/SSE serialization layer used for HTTP delivery.
        * ``StreamBridge`` is an asyncio-queue decoupling producers from
          consumers across an HTTP boundary (``Last-Event-ID`` replay,
          heartbeats, multi-subscriber fan-out).  A single in-process
          caller with a direct iterator needs none of that.

        So ``SinopharmClient.stream()`` is a parallel, sync, in-process
        consumer of the same ``create_agent()`` factory — not a wrapper
        around Gateway.  The two paths **should** stay in sync on which
        LangGraph stream modes they subscribe to; that invariant is
        enforced by ``tests/test_client.py::test_messages_mode_emits_token_deltas``
        rather than by a shared constant, because the three layers
        (Graph, Platform SDK, HTTP) each use their own naming
        (``messages`` vs ``messages-tuple``) and cannot literally share
        a string.

        Args:
            message: User message text.
            thread_id: Thread ID for conversation context. Auto-generated if None.
            **kwargs: Override client defaults (model_name, thinking_enabled,
                plan_mode, subagent_enabled, recursion_limit). Trusted embedded
                callers may also provide user_id, user_role, oauth_provider,
                oauth_id, channel_user_id, is_internal, and authz_attributes.

        Yields:
            StreamEvent with one of:
            - type="values"          data={"title": str|None, "messages": [...], "artifacts": [...], "summary_text": str|None}
            - type="custom"          data={...}
            - type="messages-tuple"  data={"type": "ai", "content": <delta>, "id": str}
            - type="messages-tuple"  data={"type": "ai", "content": <delta>, "id": str, "usage_metadata": {...}}
            - type="messages-tuple"  data={"type": "ai", "content": "", "id": str, "tool_calls": [...]}
            - type="messages-tuple"  data={"type": "ai", "content": "", "id": str, "additional_kwargs": {...}}
            - type="messages-tuple"  data={"type": "tool", "content": str, "name": str, "tool_call_id": str, "id": str}
              Tool results also include ``"artifact"`` when the source ToolMessage has a non-None artifact.
            - type="end"             data={"usage": {"input_tokens": int, "output_tokens": int, "total_tokens": int}}
        """
        thread_id = resolve_thread_id(thread_id)

        config = self._get_runnable_config(thread_id, **kwargs)
        inject_checkpoint_mode(config, self._checkpoint_channel_mode)
        checkpoint_config = {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
            }
        }
        checkpointer = self._checkpointer
        if checkpointer is None:
            from sinopharm.runtime.checkpointer import get_checkpointer

            checkpointer = get_checkpointer()
        if checkpointer is not None:
            ensure_checkpoint_mode_compatible(
                checkpointer,
                checkpoint_config,
                self._checkpoint_channel_mode,
            )

        # 插入回寻和图引用根的Langfuse微量元数据，使嵌入的客户端匹配网关工作进程的行为:一个单 ``stream()`` 产生出一个有所有节点/ LLM /工具调用被嵌入其下，
        # 而微量带有被保留 ``langfuse_session_id`` / ``langfuse_user_id`` 的键。
        # CallbackHandler 升起到根痕上 ``sessionId`` / ``userId``.
        tracing_callbacks = build_tracing_callbacks()
        if tracing_callbacks:
            existing_callbacks = list(config.get("callbacks") or [])
            config["callbacks"] = [*existing_callbacks, *tracing_callbacks]

        run_id = str(uuid.uuid4())
        thread_incarnations = getattr(self, "_thread_incarnations", None)
        if thread_incarnations is None:
            thread_incarnations = self._thread_incarnations = {}
        thread_incarnation = thread_incarnations.setdefault(thread_id, uuid.uuid4().hex)
        context: dict[str, Any] = {
            "thread_id": thread_id,
            "run_id": run_id,
            THREAD_INCARNATION_CONTEXT_KEY: thread_incarnation,
        }
        for key in _EMBEDDED_AUTHORIZATION_CONTEXT_KEYS:
            if key in kwargs:
                context[key] = kwargs[key]

        deerflow_trace_id = ensure_trace_id()
        effective_user_id = context.get("user_id") or get_effective_user_id()
        # 在运行时上下文中，在每个认证模式中将存储所有者进行物质化。
        # ContextVars 通常传播，但这个显式通道也活过后台任务/同位化-放行的边界并符合即时组装和智能体缓存所使用的身份。
        context["user_id"] = effective_user_id
        self._ensure_agent(config, context=context)
        configurable = config.get("configurable") or {}
        effective_model_name = getattr(self, "_effective_model_name", None)
        inject_langfuse_metadata(
            config,
            thread_id=thread_id,
            user_id=effective_user_id,
            assistant_id=self._agent_name or "lead-agent",
            model_name=effective_model_name or configurable.get("model_name") or self._model_name,
            environment=self._environment or os.environ.get("SINOPHARM_ENV") or os.environ.get("ENVIRONMENT"),
            deerflow_trace_id=deerflow_trace_id,
        )

        state: dict[str, Any] = {"messages": [HumanMessage(content=message, additional_kwargs={"run_id": run_id})]}
        context[SINOPHARM_TRACE_METADATA_KEY] = deerflow_trace_id
        if self._agent_name:
            context["agent_name"] = self._agent_name

        # 最后一个消息对象在 ``values`` 中看到 ID。 后端节点，
        # 如 guard's ``after_model``, 可以替换
        # 一个消息在 ID 下， 因此对已知 id 的不同对象会被再次查看。
        seen_messages: dict[str, Any] = {}
        # AI 文本已经按 ID 显示。 附加到其中
        # 的替换( 守护停止通知) 只需要添加的部分。
        sent_text_by_id: dict[str, str] = {}
        # 跨模式交接:ids已经通过 LangGraph ``messages``
        # 模式流出，因此 ``values`` 路径跳过同发消息的再合成。
        streamed_ids: set[str] = set()
        # 恢复的值会话的快照包括前转弯。 它们会留
        # 在全态事件， 但不能成为新的三角洲或使用。
        historical_message_ids: set[str] = set()
        # 消息 AI, 其工具调用以流出片段的形式出现。
        # 参数仅在消息完成后才分析， 因此它们
        # tool_calls 事件从值快照中释放出来。
        pending_tool_call_ids: set[str] = set()
        # 春克携带添加剂使用。完整消息携带总量。
        # 调和了一次， 不再计算流出的部分。
        streamed_usage_by_id: dict[str, dict[str, int]] = {}
        counted_usage_ids: set[str] = set()
        sent_additional_kwargs_by_id: dict[str, dict[str, Any]] = {}
        cumulative_usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

        def _account_usage(msg_id: str | None, usage: Any, *, is_chunk: bool = False) -> dict | None:
            """Accumulate chunk deltas or reconcile a complete message once.

            ``usage`` is a ``langchain_core.messages.UsageMetadata`` TypedDict
            or ``None``; typed as ``Any`` because TypedDicts are not
            structurally assignable to plain ``dict`` under strict type
            checking.  Returns the newly accounted usage (for attaching
            to an event) when we accepted it, otherwise ``None``.
            """
            if not usage:
                return None
            if msg_id and msg_id in counted_usage_ids:
                return None
            delta = {key: usage.get(key, 0) or 0 for key in cumulative_usage}
            if msg_id:
                if is_chunk:
                    streamed = streamed_usage_by_id.setdefault(msg_id, {})
                    for key, value in delta.items():
                        streamed[key] = streamed.get(key, 0) + value
                else:
                    counted_usage_ids.add(msg_id)
                    streamed = streamed_usage_by_id.pop(msg_id, {})
                    # 州重写可能会降低总计。不要撤回流式使用。
                    # 已签名的提供方更正在块路径中仍然有效。
                    delta = {key: max(value - streamed.get(key, 0), 0) for key, value in delta.items()}
            for key, value in delta.items():
                cumulative_usage[key] += value
            return delta

        def _unsent_additional_kwargs(msg_id: str | None, additional_kwargs: dict[str, Any] | None) -> dict[str, Any] | None:
            if not additional_kwargs:
                return None
            if not msg_id:
                return additional_kwargs

            sent = sent_additional_kwargs_by_id.setdefault(msg_id, {})
            delta = {key: value for key, value in additional_kwargs.items() if sent.get(key) != value}
            if not delta:
                return None

            sent.update(delta)
            return delta

        agent_items = self._agent.stream(
            state,
            config=config,
            context=context,
            stream_mode=["values", "messages", "custom"],
        )
        for item in _stream_with_sandbox_lease_cleanup(agent_items, context):
            if isinstance(item, tuple) and len(item) == 2:
                mode, chunk = item
                mode = str(mode)
            else:
                mode, chunk = "values", item

            if mode == "custom":
                yield StreamEvent(type="custom", data=chunk)
                continue

            if mode == "messages":
                # LangGraph ``messages`` 模式发音 ``(message_chunk, metadata)``.
                if isinstance(chunk, tuple) and len(chunk) == 2:
                    msg_chunk, _metadata = chunk
                else:
                    msg_chunk = chunk

                msg_id = getattr(msg_chunk, "id", None)
                if msg_id and msg_id in historical_message_ids:
                    continue

                if isinstance(msg_chunk, AIMessage):
                    text = self._extract_text(msg_chunk.content)
                    additional_kwargs = self._serialize_additional_kwargs(msg_chunk)
                    counted_usage = _account_usage(msg_id, msg_chunk.usage_metadata, is_chunk=isinstance(msg_chunk, AIMessageChunk))
                    sent_additional_kwargs = False

                    if text:
                        if msg_id:
                            streamed_ids.add(msg_id)
                            sent_text_by_id[msg_id] = sent_text_by_id.get(msg_id, "") + text
                        additional_kwargs_delta = _unsent_additional_kwargs(msg_id, additional_kwargs)
                        yield self._ai_text_event(
                            msg_id,
                            text,
                            counted_usage,
                            additional_kwargs_delta,
                        )
                        sent_additional_kwargs = bool(additional_kwargs_delta)

                    # 没有ID的块不能与其值快照相配，
                    # 所以它把每圆块的事件保留在下。
                    if isinstance(msg_chunk, AIMessageChunk) and msg_chunk.tool_call_chunks and msg_id:
                        streamed_ids.add(msg_id)
                        pending_tool_call_ids.add(msg_id)
                    elif msg_chunk.tool_calls:
                        if msg_id:
                            streamed_ids.add(msg_id)
                        additional_kwargs_delta = None if sent_additional_kwargs else _unsent_additional_kwargs(msg_id, additional_kwargs)
                        yield self._ai_tool_calls_event(
                            msg_id,
                            msg_chunk.tool_calls,
                            additional_kwargs_delta,
                        )

                elif isinstance(msg_chunk, ToolMessage):
                    if msg_id:
                        streamed_ids.add(msg_id)
                    yield self._tool_message_event(msg_chunk)
                continue

            # 模式 : 值
            messages = chunk.get("messages", [])

            current_user_index = next(
                (index for index, msg in enumerate(messages) if isinstance(msg, HumanMessage) and (getattr(msg, "additional_kwargs", None) or {}).get("run_id") == run_id),
                None,
            )
            if current_user_index is not None:
                historical_message_ids.update(msg_id for msg in messages[:current_user_index] if (msg_id := getattr(msg, "id", None)))

            for index, msg in enumerate(messages):
                msg_id = getattr(msg, "id", None)
                if (current_user_index is not None and index < current_user_index) or (msg_id and msg_id in historical_message_ids):
                    continue
                if msg_id and msg_id in seen_messages:
                    if seen_messages[msg_id] is msg:
                        continue
                    seen_messages[msg_id] = msg
                    if isinstance(msg, AIMessage):
                        # 发送后替换。 已发送的文本
                        # 后面加任何新的文本元数据。
                        text = self._extract_text(msg.content)
                        sent_text = sent_text_by_id.get(msg_id, "")
                        additional_kwargs_delta = _unsent_additional_kwargs(msg_id, self._serialize_additional_kwargs(msg))
                        if len(text) > len(sent_text) and text.startswith(sent_text):
                            sent_text_by_id[msg_id] = text
                            yield self._ai_text_event(msg_id, text[len(sent_text) :], None, additional_kwargs_delta)
                        elif additional_kwargs_delta:
                            yield self._ai_text_event(msg_id, "", None, additional_kwargs_delta)
                    continue
                if msg_id:
                    seen_messages[msg_id] = msg

                # 已经通过 ``messages`` 模式流出。 仅发出此第一
                # 次快照前添加的文本， 外加未发送的工具调用/ metata。
                if msg_id and msg_id in streamed_ids:
                    if isinstance(msg, AIMessage):
                        _account_usage(msg_id, getattr(msg, "usage_metadata", None))
                        additional_kwargs = self._serialize_additional_kwargs(msg)
                        additional_kwargs_delta = _unsent_additional_kwargs(msg_id, additional_kwargs)
                        text = self._extract_text(msg.content)
                        sent_text = sent_text_by_id.get(msg_id, "")
                        if len(text) > len(sent_text) and text.startswith(sent_text):
                            sent_text_by_id[msg_id] = text
                            yield self._ai_text_event(msg_id, text[len(sent_text) :], None, additional_kwargs_delta)
                            additional_kwargs_delta = None
                        if msg_id in pending_tool_call_ids and msg.tool_calls:
                            pending_tool_call_ids.discard(msg_id)
                            yield self._ai_tool_calls_event(msg_id, msg.tool_calls, additional_kwargs_delta)
                        elif additional_kwargs_delta:
                            # 仅元数据后续: ``messages-tuple``
                            # 没有专门的归属事件，因此
                            # 客户端应该通过消息id来将这个空内容
                            # AI 事件合并，并忽略它来进行文本渲染。
                            yield self._ai_text_event(msg_id, "", None, additional_kwargs_delta)
                    continue

                if isinstance(msg, AIMessage):
                    counted_usage = _account_usage(msg_id, msg.usage_metadata)
                    additional_kwargs = self._serialize_additional_kwargs(msg)
                    sent_additional_kwargs = False

                    if msg.tool_calls:
                        additional_kwargs_delta = _unsent_additional_kwargs(msg_id, additional_kwargs)
                        yield self._ai_tool_calls_event(
                            msg_id,
                            msg.tool_calls,
                            additional_kwargs_delta,
                        )
                        sent_additional_kwargs = bool(additional_kwargs_delta)

                    text = self._extract_text(msg.content)
                    if text:
                        if msg_id:
                            sent_text_by_id[msg_id] = text
                        additional_kwargs_delta = None if sent_additional_kwargs else _unsent_additional_kwargs(msg_id, additional_kwargs)
                        yield self._ai_text_event(
                            msg_id,
                            text,
                            counted_usage,
                            additional_kwargs_delta,
                        )
                    elif msg_id:
                        additional_kwargs_delta = None if sent_additional_kwargs else _unsent_additional_kwargs(msg_id, additional_kwargs)
                        if not additional_kwargs_delta:
                            continue
                        # 见上文仅限元数据的后续公约。
                        yield self._ai_text_event(msg_id, "", None, additional_kwargs_delta)

                elif isinstance(msg, ToolMessage):
                    yield self._tool_message_event(msg)

            # 为每个状态快照发送一个值事件
            yield StreamEvent(
                type="values",
                data={
                    "title": chunk.get("title"),
                    "summary_text": chunk.get("summary_text"),
                    "messages": [self._serialize_message(m) for m in messages],
                    "artifacts": chunk.get("artifacts", []),
                },
            )

        yield StreamEvent(type="end", data={"usage": cumulative_usage})

    def chat(self, message: str, *, thread_id: str | None = None, **kwargs) -> str:
        """Send a message and return the final text response.

        Convenience wrapper around :meth:`stream` that accumulates delta
        ``messages-tuple`` events per ``id`` and returns the text of the
        **last** AI message to complete.  Intermediate AI messages (e.g.
        planner drafts) are discarded — only the final id's accumulated
        text is returned.  Use :meth:`stream` directly if you need every
        delta as it arrives.

        Args:
            message: User message text.
            thread_id: Thread ID for conversation context. Auto-generated if None.
            **kwargs: Override client defaults (same as stream()).

        Returns:
            The accumulated text of the last AI message, or empty string
            if no AI text was produced.
        """
        answer = _AIMessageAccumulator()
        for event in self.stream(message, thread_id=thread_id, **kwargs):
            answer.observe(event)
        return answer.answer()

    # ------------------------------------------------------------------
    # 公用 API — 配置查询
    # ------------------------------------------------------------------

    def list_models(self) -> dict:
        """List available models from configuration.

        Returns:
            Dict with "models" key containing list of model info dicts,
            matching the Gateway API ``ModelsListResponse`` schema.
        """
        token_usage_enabled = getattr(getattr(self._app_config, "token_usage", None), "enabled", False)
        if not isinstance(token_usage_enabled, bool):
            token_usage_enabled = False

        return {
            "models": [
                {
                    "name": model.name,
                    "model": getattr(model, "model", None),
                    "display_name": getattr(model, "display_name", None),
                    "description": getattr(model, "description", None),
                    "supports_thinking": getattr(model, "supports_thinking", False),
                    "supports_reasoning_effort": getattr(model, "supports_reasoning_effort", False),
                    "reasoning": reasoning_capabilities_payload(resolve_reasoning_contract(model)),
                }
                for model in self._app_config.models
            ],
            "token_usage": {"enabled": token_usage_enabled},
        }

    def list_skills(self, enabled_only: bool = False) -> dict:
        """List available skills.

        Args:
            enabled_only: If True, only return enabled skills.

        Returns:
            Dict with "skills" key containing list of skill info dicts,
            matching the Gateway API ``SkillsListResponse`` schema.
        """
        storage = get_or_new_user_skill_storage(get_effective_user_id(), app_config=self._app_config)
        return {
            "skills": [
                {
                    "name": s.name,
                    "description": s.description,
                    "license": s.license,
                    "category": s.category,
                    "enabled": s.enabled,
                }
                for s in storage.load_skills(enabled_only=enabled_only)
            ]
        }

    def get_memory(self) -> dict:
        """Get current memory data.

        Returns:
            Memory data dict (see src/agents/memory/updater.py for structure).
        """
        from sinopharm.agents.memory import get_memory_manager

        return get_memory_manager().get_memory(user_id=get_effective_user_id())

    def export_memory(self) -> dict:
        """Export current memory data for backup or transfer."""
        from sinopharm.agents.memory import get_memory_manager

        return get_memory_manager().get_memory(user_id=get_effective_user_id())

    def import_memory(self, memory_data: dict) -> dict:
        """Import and persist full memory data."""
        from sinopharm.agents.memory import get_memory_manager

        return get_memory_manager().import_memory(memory_data, user_id=get_effective_user_id())

    def get_model(self, name: str) -> dict | None:
        """Get a specific model's configuration by name.

        Args:
            name: Model name.

        Returns:
            Model info dict matching the Gateway API ``ModelResponse``
            schema, or None if not found.
        """
        model = self._app_config.get_model_config(name)
        if model is None:
            return None
        return {
            "name": model.name,
            "model": getattr(model, "model", None),
            "display_name": getattr(model, "display_name", None),
            "description": getattr(model, "description", None),
            "supports_thinking": getattr(model, "supports_thinking", False),
            "supports_reasoning_effort": getattr(model, "supports_reasoning_effort", False),
            "reasoning": reasoning_capabilities_payload(resolve_reasoning_contract(model)),
        }

    # ------------------------------------------------------------------
    # 公共 API - MCP 配置
    # ------------------------------------------------------------------

    def get_mcp_config(self) -> dict:
        """Get MCP server configurations.

        Returns:
            Dict with "mcp_servers" key mapping server name to config,
            matching the Gateway API ``McpConfigResponse`` schema.
        """
        config = get_extensions_config()
        return {"mcp_servers": {name: server.model_dump() for name, server in config.mcp_servers.items()}}

    def update_mcp_config(self, mcp_servers: dict[str, dict]) -> dict:
        """Update MCP server configurations.

        Writes to extensions_config.json and reloads the cache.

        Args:
            mcp_servers: Dict mapping server name to config dict.
                Each value should contain keys like enabled, type, command, args, env, url, etc.

        Returns:
            Dict with "mcp_servers" key, matching the Gateway API
            ``McpConfigResponse`` schema.

        Raises:
            ValueError: If the resulting config would not load; nothing is written.
            OSError: If the config file cannot be written.
            RuntimeError: If the configuration was saved but local MCP reconciliation or
                teardown failed. The configuration may already have changed on disk, so
                callers must not assume the write failed and blindly retry.
        """
        from sinopharm.mcp.cache import (
            fail_mcp_reconciliation,
            finish_mcp_reconciliation,
            prepare_mcp_reconciliation,
        )

        config_path = ExtensionsConfig.resolve_config_path()
        if config_path is None:
            raise FileNotFoundError("Cannot locate extensions_config.json. Set SINOPHARM_EXTENSIONS_CONFIG_PATH or ensure it exists in the project root.")

        pending = None
        committed_failure = None
        reloaded = None
        with extensions_config_write_lock, extensions_config_file_lock(config_path):
            # 单通是进程本地化的，因此在将替换 MCP
            # 地图合并之前，在跨进程锁下重新读取共享文件。
            # 读取生的如此兄弟般的密钥保留他们的 $VAR 占位符。
            previous_raw = read_raw_extensions_config(config_path)
            config_data = copy.deepcopy(previous_raw)
            config_data["mcpServers"] = copy.deepcopy(mcp_servers)
            config_data[LIFECYCLE_KEY] = plan_mcp_lifecycle(previous_raw, config_data)

            candidate = validate_raw_extensions_config(config_data)
            self._atomic_write_json(config_path, config_data)
            try:
                reloaded = reload_extensions_config()
                pending = prepare_mcp_reconciliation(candidate, config_path=config_path)
            except Exception as exc:
                # 文件已经执行， 因此在此缓存条件下解
                # 析本地状态， 并在锁被解开后完成拆卸。
                # 永远不要将写入报告为干净的成功。
                committed_failure = (fail_mcp_reconciliation(exc), exc)

        try:
            if committed_failure is not None:
                failed_pending, _failure = committed_failure
                finish_mcp_reconciliation(failed_pending)
            else:
                finish_mcp_reconciliation(pending)
        finally:
            # 配置文件已经执行，所以从之前的
            # MCP 工具集所建的智能体即使当地和解
            # 或拆解提升，也决不能幸免于此召唤。
            self.reset_agent()

        if committed_failure is not None:
            _failed_pending, failure = committed_failure
            raise RuntimeError("MCP configuration was saved, but local cache reconciliation failed; retry or restart SinopharmClaw before relying on the changed server.") from failure
        return {"mcp_servers": {name: server.model_dump() for name, server in reloaded.mcp_servers.items()}}

    # ------------------------------------------------------------------
    # 公共 API ——技能管理
    # ------------------------------------------------------------------

    def get_skill(self, name: str) -> dict | None:
        """Get a specific skill by name.

        Args:
            name: Skill name.

        Returns:
            Skill info dict, or None if not found.
        """
        storage = get_or_new_user_skill_storage(get_effective_user_id(), app_config=self._app_config)
        skill = next((s for s in storage.load_skills(enabled_only=False) if s.name == name), None)
        if skill is None:
            return None
        return {
            "name": skill.name,
            "description": skill.description,
            "license": skill.license,
            "category": skill.category,
            "enabled": skill.enabled,
        }

    def update_skill(self, name: str, *, enabled: bool) -> dict:
        """Update a skill's enabled status.

        Args:
            name: Skill name.
            enabled: New enabled status.

        Returns:
            Updated skill info dict.

        Raises:
            ValueError: If the skill is not found, or extensions_config.json
                is invalid (nothing is written).
            OSError: If the config file cannot be written.
        """
        storage = get_or_new_user_skill_storage(get_effective_user_id(), app_config=self._app_config)
        skills = storage.load_skills(enabled_only=False)
        skill = next((s for s in skills if s.name == name), None)
        if skill is None:
            raise ValueError(f"Skill '{name}' not found")

        # PUBLIC 技能 ~ 全球 extensions_config.json (共享状态).
        # CUSTOM / LEGACY 技能 ~每个用户_skill_states.json(同化状态).
        from sinopharm.skills.types import SkillCategory

        if skill.category == SkillCategory.PUBLIC:
            config_path = ExtensionsConfig.resolve_config_path()
            if config_path is None:
                raise FileNotFoundError("Cannot locate extensions_config.json. Set SINOPHARM_EXTENSIONS_CONFIG_PATH or ensure it exists in the project root.")

            from sinopharm.skills.mutations.guard import managed_global_state_write
            from sinopharm.skills.projection import skill_projection_mutation

            removal_names = (name,) if not enabled else ()
            with managed_global_state_write(storage, name), skill_projection_mutation(storage, "public", remove_names=removal_names):
                with extensions_config_write_lock, extensions_config_file_lock(config_path):
                    # 投影锁是跨进程，但单通缓存不是。
                    # 从配置锁下磁盘中重新装入生源。
                    self._write_skill_enabled_state(config_path, name, enabled)
        else:
            # CUSTOM / LEGACY:写出每个用户状态
            from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage

            if isinstance(storage, UserScopedSkillStorage):
                storage.set_skill_enabled_state(name, enabled)
            else:
                # 回退，用于非用户范围储存(在实际操作中不太可能)
                from sinopharm.skills.mutations.guard import managed_global_state_write

                config_path = ExtensionsConfig.resolve_config_path()
                if config_path is None:
                    raise FileNotFoundError("Cannot locate extensions_config.json. Set SINOPHARM_EXTENSIONS_CONFIG_PATH or ensure it exists in the project root.")
                with managed_global_state_write(storage, name), extensions_config_write_lock, extensions_config_file_lock(config_path):
                    self._write_skill_enabled_state(config_path, name, enabled)

        # 无效此调用器的快捷缓存( 如果更改的技能是 PUBLIC,
        # 自此 PUBLIC 状态共享。 镜像什么
        # ``routers/skills.py::update_skill`` 操作
        # —— 没有此选项， 缓存启用状态将保持停滞状态， 直到进
        # 程重新启动。 请参见关于此程序的反馈。 PR #3889.
        try:
            from sinopharm.agents.lead_agent.prompt import clear_skills_system_prompt_cache, invalidate_user_skill_cache

            skill_category_value = skill.category.value if hasattr(skill.category, "value") else skill.category
            if skill_category_value == SkillCategory.PUBLIC.value:
                clear_skills_system_prompt_cache()
            else:
                invalidate_user_skill_cache(get_effective_user_id())
        except Exception as exc:
            # 不要让缓存- 验证失败掩盖实际的写入成
            # 功性—— 日志并持续。 stale-
            # cache 窗口以下一次配置重装为界。
            import logging

            logging.getLogger(__name__).warning("Failed to invalidate skills prompt cache after update_skill: %s", exc)

        self.reset_agent()

        updated = next((s for s in storage.load_skills(enabled_only=False) if s.name == name), None)
        if updated is None:
            raise RuntimeError(f"Skill '{name}' disappeared after update")
        return {
            "name": updated.name,
            "description": updated.description,
            "license": updated.license,
            "category": updated.category,
            "enabled": updated.enabled,
        }

    def install_skill(self, skill_path: str | Path) -> dict:
        """Install a skill from a .skill archive (ZIP).

        Args:
            skill_path: Path to the .skill file.

        Returns:
            Dict with success, skill_name, message.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the file is invalid.
        """
        return get_or_new_user_skill_storage(get_effective_user_id(), app_config=self._app_config).install_skill_from_archive(skill_path)

    # ------------------------------------------------------------------
    # 公共 API -记忆管理
    # ------------------------------------------------------------------

    def reload_memory(self) -> dict:
        """Reload memory data from file, forcing cache invalidation.

        Returns:
            The reloaded memory data dict.

        Backends without a reload concept (e.g. noop) fall back to
        ``get_memory``; a backend that exposes neither (a minimal ``add`` +
        ``get_context`` backend) raises ``NotImplementedError`` so the caller
        sees a clean unsupported-op error instead of an uncaught propagation.
        """
        from sinopharm.agents.memory import get_memory_manager

        manager = get_memory_manager()
        user_id = get_effective_user_id()
        try:
            return manager.reload_memory(user_id=user_id)
        except NotImplementedError:
            pass  # 无重装概念。 返回到当前记忆
        try:
            return manager.get_memory(user_id=user_id)
        except NotImplementedError:
            raise NotImplementedError(f"reload_memory not supported by memory backend {type(manager).__name__}: implements neither reload_memory nor get_memory") from None

    def clear_memory(self) -> dict:
        """Clear all persisted memory data."""
        from sinopharm.agents.memory import get_memory_manager

        return get_memory_manager().clear_memory(user_id=get_effective_user_id())

    def create_memory_fact(self, content: str, category: str = "context", confidence: float = 0.5) -> dict:
        """Create a single fact manually."""
        from sinopharm.agents.memory import get_memory_manager

        manager = get_memory_manager()
        memory_data, fact_id = manager.create_fact(content=content, category=category, confidence=confidence, user_id=get_effective_user_id())
        if fact_id is None:
            raise ValueError("Fact was not stored because the configured memory.max_facts capacity policy evicted it")
        return memory_data

    def delete_memory_fact(self, fact_id: str) -> dict:
        """Delete a single fact from memory by fact id."""
        from sinopharm.agents.memory import get_memory_manager

        manager = get_memory_manager()
        return manager.delete_fact(fact_id, user_id=get_effective_user_id())

    def update_memory_fact(
        self,
        fact_id: str,
        content: str | None = None,
        category: str | None = None,
        confidence: float | None = None,
    ) -> dict:
        """Update a single fact manually, preserving omitted fields."""
        from sinopharm.agents.memory import get_memory_manager

        manager = get_memory_manager()
        return manager.update_fact(
            fact_id=fact_id,
            content=content,
            category=category,
            confidence=confidence,
            user_id=get_effective_user_id(),
        )

    def get_memory_config(self) -> dict:
        """Get memory system configuration.

        Returns:
            Memory config dict.
        """
        from sinopharm.config.memory_config import get_memory_config

        config = get_memory_config()
        return {
            "enabled": config.enabled,
            "mode": config.mode,
            "injection_enabled": config.injection_enabled,
            "shutdown_flush_timeout_seconds": config.shutdown_flush_timeout_seconds,
            "manager_class": config.manager_class,
            "backend_config": config.backend_config,
        }

    def get_memory_status(self) -> dict:
        """Get memory status: config + current data.

        Returns:
            Dict with "config" and "data" keys.
        """
        return {
            "config": self.get_memory_config(),
            "data": self.get_memory(),
        }

    # ------------------------------------------------------------------
    # 公用 API — 文件上传
    # ------------------------------------------------------------------

    def upload_files(self, thread_id: str, files: list[str | Path]) -> dict:
        """Upload local files into a thread's uploads directory.

        For PDF, PPT, Excel, and Word files, they are also converted to Markdown.

        The uploads directory is writable from inside the sandbox, so neither
        the upload nor its Markdown companion is ever written through an
        existing symlink. As in the Gateway, a file whose destination name is
        a symlink or other non-regular file is skipped and listed in
        ``skipped_files``; a companion with such a name is left out.

        Args:
            thread_id: Target thread ID.
            files: List of local file paths to upload.

        Returns:
            Dict with success, files, message, skipped_files — matching the
            Gateway API ``UploadResponse`` schema.

        Raises:
            FileNotFoundError: If any file does not exist.
            ValueError: If any supplied path exists but is not a regular file,
                or its filename is unsafe or reserved for upload staging.
        """
        validate_thread_id(thread_id)
        from sinopharm.uploads.companions import invalidate_overwritten_upload, register_companion
        from sinopharm.utils.atomic_write import cleanup_failed_atomic_write
        from sinopharm.utils.file_conversion import CONVERTIBLE_EXTENSIONS, convert_file_to_markdown

        # 验证所有文件的上行， 以避免部分上传。
        resolved_files = []
        seen_names: set[str] = set()
        has_convertible_file = False
        for f in files:
            p = Path(f)
            if not p.exists():
                raise FileNotFoundError(f"File not found: {f}")
            if not p.is_file():
                raise ValueError(f"Path is not a file: {f}")
            claim_seed = normalize_filename(p.name)
            dest_name = claim_unique_filename(claim_seed, seen_names)
            resolved_files.append((p, dest_name, claim_seed))
            if not has_convertible_file and p.suffix.lower() in CONVERTIBLE_EXTENSIONS:
                has_convertible_file = True

        uploads_dir = ensure_uploads_dir(thread_id)
        with os.scandir(uploads_dir) as entries:
            existing_names = {entry.name for entry in entries if entry.is_file(follow_symlinks=False)}
        uploaded_files: list[dict] = []
        skipped_files: list[str] = []

        conversion_pool = None
        if has_convertible_file:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                conversion_pool = None
            else:
                import concurrent.futures

                # 重用一个工作线程当已经存在于事件循环中，以避免每个转换的文件产生新的 ThreadPoolExecutor.
                conversion_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)

        def _convert_in_thread(path: Path, output_path: Path | None = None):
            return asyncio.run(convert_file_to_markdown(path, output_path=output_path))

        conversion_sources = None
        try:
            for src_path, dest_name, claim_seed in resolved_files:
                try:
                    conversion_source = None
                    if src_path.suffix.lower() in CONVERTIBLE_EXTENSIONS:
                        if conversion_sources is None:
                            conversion_sources = tempfile.TemporaryDirectory(prefix="sinopharm-upload-source-", ignore_cleanup_errors=True)
                        conversion_source = Path(conversion_sources.name) / dest_name
                    if dest_name in existing_names:
                        if conversion_source is not None:
                            dest = copy_upload_file_no_symlink(uploads_dir, dest_name, src_path, snapshot_path=conversion_source)
                        else:
                            dest = copy_upload_file_no_symlink(uploads_dir, dest_name, src_path)
                    else:
                        dest = publish_upload_copy(uploads_dir, dest_name, src_path, claim_seed=claim_seed, seen_names=seen_names, snapshot_path=conversion_source)
                        dest_name = dest.name
                except UnsafeUploadPathError:
                    if conversion_source is not None:
                        # 跳过一个不安全文件必须幸存失败的丢弃，
                        # 或者锁定的临时将跳过变成批次失败。
                        cleanup_failed_atomic_write(conversion_source)
                    logger.warning("Skipping upload with unsafe destination: %s", dest_name)
                    skipped_files.append(dest_name)
                    continue
                invalidate_overwritten_upload(dest)
                # 同名碰撞地在下一个自由地 ``_N`` 后缀下;
                # 报告实际降落在下的名称， 绝不是请
                # 求的名称( 问题 #3750 )。
                resolved_name = dest.name

                info: dict[str, Any] = {
                    "filename": resolved_name,
                    "size": dest.stat().st_size,
                    "path": str(dest),
                    "virtual_path": upload_virtual_path(resolved_name),
                    "artifact_url": upload_artifact_url(thread_id, resolved_name),
                }
                if resolved_name != src_path.name:
                    info["original_filename"] = src_path.name

                if src_path.suffix.lower() in CONVERTIBLE_EXTENSIONS:
                    # 预备队的同伴。 md 名称在转换之前是
                    # 这样两个源，崩溃到同一个。 md(或之
                    # 前的。 md上传)无法默默地覆盖对方。
                    provisional_md_name = Path(resolved_name).with_suffix(".md").name
                    unique_md_name = claim_unique_filename(provisional_md_name, seen_names)
                    try:
                        # 转换用于发布原始内容的相同的私有
                        # 抓取。 外部源编辑或替换上传路
                        # 径的沙箱都无法更改这些输入字节。
                        with tempfile.TemporaryDirectory() as md_dir:
                            md_output = Path(md_dir) / unique_md_name
                            if conversion_pool is not None:
                                converted = conversion_pool.submit(_convert_in_thread, conversion_source, md_output).result()
                            else:
                                converted = asyncio.run(convert_file_to_markdown(conversion_source, output_path=md_output))
                            md_path = None
                            if converted is not None:
                                # 复制，不是 write_bytes:
                                # 伴行者保留了转换器的许可，所以
                                # 沙箱作为另一个uid仍然可以读取。
                                # 现有的Markdown可能是用户授权的，
                                # 也可能是先前上传呼叫中的另一个文档拥有的。
                                md_path = publish_upload_copy(uploads_dir, unique_md_name, converted, claim_seed=provisional_md_name, seen_names=seen_names)
                                unique_md_name = md_path.name
                    except UnsafeUploadPathError:
                        logger.warning("Skipping markdown companion with unsafe destination: %s", unique_md_name)
                        md_path = None
                    except Exception:
                        logger.warning(
                            "Failed to convert %s to markdown",
                            src_path.name,
                            exc_info=True,
                        )
                        md_path = None

                    if md_path is not None:
                        register_companion(dest, md_path)
                        info["markdown_file"] = md_path.name
                        info["markdown_path"] = str(uploads_dir / md_path.name)
                        info["markdown_virtual_path"] = upload_virtual_path(md_path.name)
                        info["markdown_artifact_url"] = upload_artifact_url(thread_id, md_path.name)
                    else:
                        # 没有同伴被写出来，所以你应释放他们;
                        # 持有它会将一个后期的同质上传重
                        # 命名为此请求从未填充过的名称。
                        seen_names.discard(unique_md_name)

                if conversion_source is not None:
                    # 上传成功。 我们不能丢弃的抓
                    # 取不能替换结果或丢弃后发文件。
                    cleanup_failed_atomic_write(conversion_source)
                uploaded_files.append(info)
        finally:
            if conversion_pool is not None:
                conversion_pool.shutdown(wait=True)
            if conversion_sources is not None:
                # ignore_cleanup_errors 保
                # 持锁定捕获，避免将确定的批量结果变成清理出错。
                conversion_sources.cleanup()

        message = f"Successfully uploaded {len(uploaded_files)} file(s)"
        if skipped_files:
            message += f"; skipped {len(skipped_files)} unsafe file(s)"

        return {
            "success": not skipped_files,
            "files": uploaded_files,
            "message": message,
            "skipped_files": skipped_files,
        }

    def list_uploads(self, thread_id: str) -> dict:
        """List files in a thread's uploads directory.

        Args:
            thread_id: Thread ID.

        Returns:
            Dict with "files" and "count" keys, matching the Gateway API
            ``list_uploaded_files`` response.
        """
        validate_thread_id(thread_id)
        uploads_dir = get_uploads_dir(thread_id)
        result = list_files_in_dir(uploads_dir)
        return enrich_file_listing(result, thread_id)

    def delete_upload(self, thread_id: str, filename: str) -> dict:
        """Delete a file from a thread's uploads directory.

        Args:
            thread_id: Thread ID.
            filename: Filename to delete.

        Returns:
            Dict with success and message, matching the Gateway API
            ``delete_uploaded_file`` response.

        Raises:
            FileNotFoundError: If the file does not exist.
            PermissionError: If path traversal is detected.
        """
        validate_thread_id(thread_id)

        uploads_dir = get_uploads_dir(thread_id)
        return delete_file_safe(uploads_dir, filename)

    # ------------------------------------------------------------------
    # 公 API ——产物。
    # ------------------------------------------------------------------

    def get_artifact(self, thread_id: str, path: str) -> tuple[bytes, str]:
        """Read an artifact file produced by the agent.

        Args:
            thread_id: Thread ID.
            path: Virtual path (e.g. "mnt/user-data/outputs/file.txt").

        Returns:
            Tuple of (file_bytes, mime_type).

        Raises:
            FileNotFoundError: If the artifact does not exist.
            ValueError: If the path is invalid.
        """
        validate_thread_id(thread_id)
        try:
            actual = get_paths().resolve_virtual_path(thread_id, path, user_id=get_effective_user_id())
        except ValueError as exc:
            if "traversal" in str(exc):
                from sinopharm.uploads.manager import PathTraversalError

                raise PathTraversalError("Path traversal detected") from exc
            raise
        if not actual.exists():
            raise FileNotFoundError(f"Artifact not found: {path}")
        if not actual.is_file():
            raise ValueError(f"Path is not a file: {path}")

        mime_type, _ = mimetypes.guess_type(actual)
        return actual.read_bytes(), mime_type or "application/octet-stream"


# Public compatibility alias for pre-migration callers.
DeerFlowClient = SinopharmClient
