"""CRUD API for custom agents."""

import asyncio
import logging
import re
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import _is_internal_caller, _route_authz_context, require_permission
from app.gateway.deps import get_config, is_admin_user, require_admin_user
from app.gateway.persistent_writes import run_drained_write
from app.gateway.routers.auth import require_session_source
from sinopharm.agents.memory.manager import get_memory_manager
from sinopharm.authz.skill_filter import filter_available_skills_by_authorization, resolve_skill_authorization, skill_activation_allowed
from sinopharm.config.agents_api_config import get_agents_api_config
from sinopharm.config.agents_config import (
    AgentConfig,
    AgentDisplayName,
    AgentModelSettings,
    assigned_agent_id,
    list_custom_agents,
    load_agent_config,
    load_agent_soul,
    load_runnable_agent_config,
    preserve_non_managed_fields,
)
from sinopharm.config.app_config import AppConfig, get_app_config
from sinopharm.config.database_capabilities import DatabaseCapabilities
from sinopharm.config.paths import get_paths
from sinopharm.knowledge_scope import KnowledgeScope, canonicalize_knowledge_scope
from sinopharm.persistence.agents import AgentDeleteOutcome, AgentExistsError, get_agent_grant_store, get_agent_store
from sinopharm.persistence.agents.audience import AudiencePatch
from sinopharm.persistence.agents.file import FileAgentStore
from sinopharm.persistence.agents.grants import AgentGrantStore, InvalidGrantAccounts
from sinopharm.runtime.user_context import get_effective_user_id
from sinopharm.skills.storage import get_or_new_user_skill_storage
from sinopharm.skills.types import Skill

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["agents"])


AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")

ReasoningEffort = Literal["low", "medium", "high"]

# 以下字段控制单个智能体使用的模型和推理参数。
_MODEL_BEHAVIOR_FIELDS = ("model", "model_settings", "thinking_enabled", "reasoning_effort")


class AssignedSkill(BaseModel):
    """接收者只获得当前智能体可用的技能摘要。"""

    name: str
    description: str
    category: str
    enabled: Literal[True] = True
    editable: Literal[False] = False
    license: str = ""


class AgentResponse(BaseModel):
    """Response model for a custom agent."""

    name: str = Field(..., description="Agent name (hyphen-case)")
    application_name: str | None = Field(default=None, exclude_if=lambda value: value is None)
    display_name: AgentDisplayName | None = Field(default=None, description="Optional Unicode display name; name remains the stable identifier")
    description: str = Field(default="", description="Agent description")
    model: str | None = Field(default=None, description="Optional model override")
    tool_groups: list[str] | None = Field(default=None, description="Optional tool group whitelist")
    mcp_plugins: list[str] | None = Field(default=None, description="MCP installation selection (None=all, []=none)")
    knowledge_scope: KnowledgeScope | None = Field(default=None, description="Default RAGFlow scope for new turns; null inherits operator scope")
    skills: list[str] | None = Field(default=None, description="Optional skill whitelist (None=all, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Subagent allowlist (None=all enabled, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Per-agent sampling overrides (temperature / max_tokens)")
    thinking_enabled: bool | None = Field(default=None, description="Per-agent thinking-mode default (None = runtime default)")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Per-agent reasoning-effort default (None = runtime default)")
    soul: str | None = Field(default=None, description="SOUL.md content")
    is_assigned: bool = False
    assigned_skills: list[AssignedSkill] | None = Field(default=None, exclude_if=lambda value: value is None)
    can_assign: bool = False
    database_source_ids: list[str] = Field(default_factory=list)
    database_capabilities: DatabaseCapabilities | None = Field(default=None, exclude_if=lambda value: value is None)
    database_follow_up_context: bool | None = Field(default=None, exclude_if=lambda value: value is None)


class AgentsListResponse(BaseModel):
    """Response model for listing all custom agents."""

    agents: list[AgentResponse]


class ToolGroupsResponse(BaseModel):
    """Configured tool groups safe to present in Agent settings."""

    tool_groups: list[str]


class AgentAccountSelection(BaseModel):
    """智能体使用授权名单。"""

    model_config = ConfigDict(extra="forbid")

    user_ids: list[UUID]
    company_ids: list[UUID] | None = None
    all_members: bool | None = None


class AgentAccountPatch(AudiencePatch):
    all_members: bool | None = None


class AgentCreateRequest(BaseModel):
    """Request body for creating a custom agent."""

    name: str = Field(..., description="Agent name (must match ^[A-Za-z0-9-]+$, stored as lowercase)")
    display_name: AgentDisplayName | None = None
    description: str = Field(default="", description="Agent description")
    model: str | None = Field(default=None, description="Optional model override")
    tool_groups: list[str] | None = Field(default=None, description="Optional tool group whitelist")
    mcp_plugins: list[str] | None = Field(default=None, description="MCP installation selection (None=all, []=none)")
    knowledge_scope: KnowledgeScope | None = Field(default=None, description="Default RAGFlow scope for new turns; null inherits operator scope")
    skills: list[str] | None = Field(default=None, description="Optional skill whitelist (None=all enabled, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Subagent allowlist (None=all enabled, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Per-agent sampling overrides (temperature / max_tokens)")
    thinking_enabled: bool | None = Field(default=None, description="Per-agent thinking-mode default (None = runtime default)")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Per-agent reasoning-effort default (None = runtime default)")
    soul: str = Field(default="", description="SOUL.md content — agent personality and behavioral guardrails")


class AgentUpdateRequest(BaseModel):
    """Request body for updating a custom agent."""

    display_name: AgentDisplayName | None = Field(default=None, description="Updated display name; null clears it")
    description: str | None = Field(default=None, description="Updated description")
    model: str | None = Field(default=None, description="Updated model override")
    tool_groups: list[str] | None = Field(default=None, description="Updated tool group whitelist")
    database_source_ids: list[str] | None = Field(default=None, description="替换智能体绑定的数据库数据源")
    database_capabilities: DatabaseCapabilities = Field(default_factory=DatabaseCapabilities)
    database_follow_up_context: bool = Field(default=True, description="明确追问时参考上一条用户提问")
    mcp_plugins: list[str] | None = Field(default=None, description="MCP installation selection (None=all, []=none)")
    knowledge_scope: KnowledgeScope | None = Field(default=None, description="Default RAGFlow scope for new turns; null inherits operator scope")
    skills: list[str] | None = Field(default=None, description="Updated skill whitelist (None=all, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Updated subagent allowlist (None=all, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Updated per-agent sampling overrides")
    thinking_enabled: bool | None = Field(default=None, description="Updated per-agent thinking-mode default")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Updated per-agent reasoning-effort default")
    soul: str | None = Field(default=None, description="Updated SOUL.md content")


class AgentPackageAgent(AgentCreateRequest):
    """Portable, user-authored portion of a custom agent definition.

    Deliberately excludes ``github`` because its installation binding belongs
    to the target deployment. Runtime memory, conversations, credentials, and
    other user state are not part of ``AgentConfig`` and are never read while
    building this document.
    """

    model_config = ConfigDict(extra="forbid")

    memory_enabled: bool = Field(default=True, description="Whether the imported agent may use memory")


class AgentPackage(BaseModel):
    """Versioned interchange document for one custom agent."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["deerflow.custom-agent"]
    version: Literal[1]
    agent: AgentPackageAgent


def _validate_agent_name(name: str) -> None:
    """Validate agent name against allowed pattern.

    Args:
        name: The agent name to validate.

    Raises:
        HTTPException: 422 if the name is invalid.
    """
    if not AGENT_NAME_PATTERN.fullmatch(name):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid agent name '{name}'. Must match ^[A-Za-z0-9-]+$ (letters, digits, and hyphens only).",
        )


def _normalize_agent_name(name: str) -> str:
    """Normalize agent name to lowercase for filesystem storage."""
    return name.lower()


def _require_owned_agent_name(name: str) -> None:
    _validate_agent_name(name)
    if assigned_agent_id(name):
        raise HTTPException(status_code=403, detail="已分配的智能体由创建者维护")


def _require_agents_api_enabled() -> None:
    """Reject access unless the custom-agent management API is explicitly enabled."""
    if not get_agents_api_config().enabled:
        raise HTTPException(
            status_code=403,
            detail=("Custom-agent management API is disabled. Set agents_api.enabled=true to expose agent and user-profile routes over HTTP."),
        )


def _validate_model_exists(model: str | None) -> None:
    """Reject an agent ``model`` that is not a configured profile.

    Mirrors the ``update_agent`` harness tool: without this, an unknown model
    silently falls back to the default at runtime and the user sees confusing
    repeated warnings on every later turn instead of an actionable error here.
    ``None``/empty means "use the global default" and is always allowed.

    Best-effort: if the app config cannot be loaded (e.g. no ``config.yaml`` on
    disk in a bare/test deployment), skip the check rather than failing the
    write — the runtime still falls back to the default for an unknown model.
    """
    if not model:
        return
    try:
        app_config = get_app_config()
    except Exception:
        logger.warning("Could not load app config to validate agent model %r; skipping model existence check.", model)
        return
    if app_config.get_model_config(model) is None:
        raise HTTPException(status_code=422, detail=f"Unknown model '{model}'. Use a model name defined under `models:` in config.yaml.")


def _merge_model_settings_update(value: AgentModelSettings, existing: AgentModelSettings | None) -> dict:
    """Merge an explicit ``model_settings`` update with existing sub-fields.

    The top-level ``model_settings`` key is optional in update requests:
    omitted means "preserve the current block", while explicit ``null`` means
    "clear the block". Inside the block, omitted sub-fields should behave the
    same way. This lets API callers update only ``temperature`` without
    accidentally clearing an existing ``max_tokens``.
    """
    merged = existing.model_dump(exclude_none=True) if existing is not None else {}
    for field in value.model_fields_set:
        field_value = getattr(value, field)
        if field_value is None:
            merged.pop(field, None)
        else:
            merged[field] = field_value
    return merged


def _apply_model_behavior(config_data: dict, source: BaseModel, existing: AgentConfig | None = None) -> None:
    """Write the model-behavior fields (issue #4336) onto ``config_data``.

    Only fields explicitly set on ``source`` (``model_fields_set``) are taken
    from it; the rest fall back to ``existing`` (on update) so an omitted field
    is preserved rather than cleared. A resulting ``None`` is dropped so the
    persisted YAML stays minimal and "unset" round-trips cleanly.
    """
    for field in _MODEL_BEHAVIOR_FIELDS:
        if field in source.model_fields_set:
            value = getattr(source, field)
        else:
            value = getattr(existing, field, None) if existing is not None else None
        if value is None:
            continue
        if field == "model_settings" and isinstance(value, AgentModelSettings):
            dumped_settings = _merge_model_settings_update(value, existing.model_settings if existing is not None else None)
            if dumped_settings:
                config_data[field] = dumped_settings
            continue
        config_data[field] = value.model_dump(exclude_none=True) if isinstance(value, BaseModel) else value


def _agent_config_to_response(agent_cfg: AgentConfig, include_soul: bool = False, *, user_id: str | None = None, is_assigned: bool = False, can_assign: bool = False) -> AgentResponse:
    """Convert AgentConfig to AgentResponse."""
    soul: str | None = None
    if include_soul:
        soul = load_agent_soul(agent_cfg.name, user_id=user_id) or ""

    return AgentResponse(
        name=agent_cfg.name,
        display_name=agent_cfg.display_name,
        description=agent_cfg.description,
        model=agent_cfg.model,
        tool_groups=agent_cfg.tool_groups,
        skills=agent_cfg.skills,
        mcp_plugins=agent_cfg.mcp_plugins,
        knowledge_scope=agent_cfg.knowledge_scope,
        allowed_subagents=agent_cfg.allowed_subagents,
        model_settings=agent_cfg.model_settings,
        thinking_enabled=agent_cfg.thinking_enabled,
        reasoning_effort=agent_cfg.reasoning_effort,
        soul=soul,
        is_assigned=is_assigned,
        can_assign=can_assign,
        database_source_ids=[] if is_assigned else agent_cfg.database_source_ids,
        database_capabilities=agent_cfg.database_capabilities if agent_cfg.database_source_ids else None,
        database_follow_up_context=agent_cfg.database_follow_up_context if agent_cfg.database_source_ids and not is_assigned else None,
    )


def _assigned_response(agent: AgentConfig, request: Request, catalogs: dict[str, dict[str, Skill]]) -> AgentResponse:
    """在工作线程中读取已授权配置。目录缓存只在同一个列表请求内复用。"""
    result = _agent_config_to_response(agent, is_assigned=True)
    if agent.skills is None and not agent.database_source_ids:
        # 普通智能体的默认模式沿用使用者的个人技能，不共享创建者的整个技能库。
        return result

    result.skills = []
    result.assigned_skills = []
    owner = agent._assigned_owner_id
    user = getattr(request.state, "user", None)
    options = agent.database_capabilities
    if not owner or not user or not agent.skills or (agent.database_source_ids and not (options.skill_guidance and options.data_query)):
        return result

    config = get_app_config()
    context = _route_authz_context(user, is_internal=_is_internal_caller(request, user))
    authorization = resolve_skill_authorization(context, config)
    allowed = filter_available_skills_by_authorization(set(agent.skills), context=context, app_config=config, authorization=authorization)
    if not allowed:
        return result
    if owner not in catalogs:
        storage = get_or_new_user_skill_storage(owner, app_config=config)
        catalogs[owner] = {skill.name: skill for skill in storage.load_skills(enabled_only=True)}
    for name in dict.fromkeys(agent.skills):
        skill = catalogs[owner].get(name)
        if skill and name in allowed and skill_activation_allowed(authorization, name):
            result.skills.append(name)
            result.assigned_skills.append(AssignedSkill(name=name, description=skill.description, category=skill.category))
    return result


def _build_agent_config(body: AgentCreateRequest, normalized_name: str, *, memory_enabled: bool = True) -> dict:
    """Build the persisted config shared by ordinary creation and import."""
    config_data: dict = {"name": normalized_name}
    if body.display_name:
        config_data["display_name"] = body.display_name
    if body.description:
        config_data["description"] = body.description
    if body.tool_groups is not None:
        config_data["tool_groups"] = body.tool_groups
    if body.knowledge_scope is not None:
        config_data["knowledge_scope"] = canonicalize_knowledge_scope(body.knowledge_scope)
    if body.mcp_plugins is not None:
        config_data["mcp_plugins"] = body.mcp_plugins
    if body.skills is not None:
        config_data["skills"] = body.skills
    if body.allowed_subagents is not None:
        config_data["allowed_subagents"] = body.allowed_subagents
    if not memory_enabled:
        config_data["memory_enabled"] = False
    _apply_model_behavior(config_data, body)
    return config_data


def _configured_tool_group_names(config: AppConfig) -> list[str]:
    """Project configured group names without exposing tool definitions."""
    return list(dict.fromkeys(group.name for group in config.tool_groups))


async def _is_assignment_admin(request: Request) -> bool:
    return getattr(request.state, "auth_source", None) == AUTH_SOURCE_SESSION and await is_admin_user(request)


async def _persist_new_agent(body: AgentCreateRequest, normalized_name: str, user_id: str, *, memory_enabled: bool = True, can_manage: bool = False) -> AgentResponse:
    """保存当前账号的智能体并重新读出已保存的配置。"""
    config_data = _build_agent_config(body, normalized_name, memory_enabled=memory_enabled)

    def _create_agent() -> AgentResponse:
        store = get_agent_store()
        can_assign = can_manage and get_agent_grant_store() is not None
        store.create(normalized_name, config_data, body.soul, user_id=user_id)
        logger.info("Created agent '%s'", normalized_name)
        agent_cfg = load_agent_config(normalized_name, user_id=user_id)
        return _agent_config_to_response(agent_cfg, include_soul=True, user_id=user_id, can_assign=can_assign)

    return await run_drained_write("Create agent", _create_agent, (AgentExistsError,))


@router.get(
    "/agents",
    response_model=AgentsListResponse,
    summary="List Custom Agents",
    description="列出当前账号创建和获分配的智能体。",
)
@require_permission("agents", "read")
async def list_agents(request: Request) -> AgentsListResponse:
    """列出本账号创建的智能体和已获授权的智能体。"""
    _require_agents_api_enabled()

    user_id = get_effective_user_id()
    can_manage = await _is_assignment_admin(request)

    def _list() -> AgentsListResponse:
        # 文件和数据库读取放到工作线程，避免阻塞网关。
        agents = list_custom_agents(user_id=user_id)
        grants = get_agent_grant_store()
        bindings = grants.owner_apps(user_id) if grants else {}
        responses = [
            _agent_config_to_response(grants.for_app(agent, bindings.get(agent.name)) if grants else agent, include_soul=True, user_id=user_id, can_assign=can_manage and grants is not None)
            for agent in agents
            if agent.name not in bindings or bindings[agent.name]
        ]
        if grants is not None:
            catalogs: dict[str, dict[str, Skill]] = {}
            assigned = grants.list_assigned(user_id)
            responses.extend(_assigned_response(agent, request, catalogs) for agent in assigned)
            # 列表及详情均从服务端绑定读取应用，忽略客户端可填写的来源名。
            bindings.update({agent.name: agent._application_id for agent in assigned})
            app_ids = {key for key in bindings.values() if key}
            if app_ids:
                labels = grants.application_names(user_id, app_ids)
                for result in responses:
                    app = bindings.get(result.name)
                    if app:
                        result.application_name = labels.get(app)
        return AgentsListResponse(agents=responses)

    try:
        return await asyncio.to_thread(_list)
    except Exception as e:
        logger.error(f"Failed to list agents: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list agents")


@router.get(
    "/agent-tool-groups",
    response_model=ToolGroupsResponse,
    summary="List Agent Tool Groups",
    description="List configured tool-group names available for custom-agent allowlists.",
)
@require_permission("agents", "read")
async def list_agent_tool_groups(
    request: Request,
    config: AppConfig = Depends(get_config),
) -> ToolGroupsResponse:
    """Return names only; tool implementations and configuration stay private."""
    _require_agents_api_enabled()
    return ToolGroupsResponse(tool_groups=_configured_tool_group_names(config))


@router.get(
    "/agents/check",
    summary="Check Agent Name",
    description="Validate an agent name and check if it is available (case-insensitive).",
)
@require_permission("agents", "read")
async def check_agent_name(name: str, request: Request) -> dict:
    """Check whether an agent name is valid and not yet taken.

    Args:
        name: The agent name to check.

    Returns:
        ``{"available": true/false, "name": "<normalized>"}``

    Raises:
        HTTPException: 422 if the name is invalid.
    """
    _require_agents_api_enabled()
    _validate_agent_name(name)
    normalized = _normalize_agent_name(name)
    user_id = get_effective_user_id()
    if assigned_agent_id(normalized):
        return {"available": False, "name": normalized}

    # 以当前启用的存储后端判断智能体是否存在，确保创建和查询规则一致。
    def _exists() -> bool:
        return get_agent_store().exists(normalized, user_id=user_id)

    exists = await asyncio.to_thread(_exists)
    return {"available": not exists, "name": normalized}


async def _require_grant_manager(request: Request, name: str) -> None:
    _require_agents_api_enabled()
    await require_admin_user(request, detail="只有系统管理员可以分配智能体")
    require_session_source(request)
    _require_owned_agent_name(name)


def _grant_store() -> AgentGrantStore:
    store = get_agent_grant_store()
    if store is None:
        raise HTTPException(status_code=409, detail="分配账号需要使用数据库存储智能体")
    return store


@router.get("/agents/{name}/assignments", response_model=AgentAccountSelection, response_model_exclude_none=True, summary="查看智能体分配名单")
@require_permission("agents", "read")
async def get_agent_assignments(name: str, request: Request) -> AgentAccountSelection:
    await _require_grant_manager(request, name)
    owner_id = get_effective_user_id()

    def _read():
        return _grant_store().selection(owner_id, name)

    try:
        accounts = await asyncio.to_thread(_read)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return AgentAccountSelection(**accounts)


@router.put("/agents/{name}/assignments", response_model=AgentAccountSelection, response_model_exclude_none=True, summary="保存智能体分配名单")
@require_permission("agents", "write")
async def set_agent_assignments(name: str, body: AgentAccountSelection | AgentAccountPatch, request: Request) -> AgentAccountSelection:
    await _require_grant_manager(request, name)
    owner_id = get_effective_user_id()

    def _save():
        store = _grant_store()
        if isinstance(body, AgentAccountPatch):
            store.replace_recipients(owner_id, name, [], all_members=body.all_members, delta=body.delta)
        else:
            companies = {str(cid) for cid in body.company_ids} if body.company_ids is not None else None
            store.replace_recipients(owner_id, name, {str(uid) for uid in body.user_ids}, companies, body.all_members)
        return store.selection(owner_id, name)

    try:
        accounts = await run_drained_write("保存智能体分配名单", _save, (FileNotFoundError, InvalidGrantAccounts, HTTPException))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except InvalidGrantAccounts as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return AgentAccountSelection(**accounts)


@router.post(
    "/agents/import",
    response_model=AgentResponse,
    status_code=201,
    summary="Import Custom Agent",
    description="Create a user-scoped custom agent from a versioned SinopharmClaw agent package without importing runtime state.",
)
@require_permission("agents", "write")
async def import_agent_package(body: AgentPackage, request: Request, name: str | None = None) -> AgentResponse:
    """Import a portable definition, optionally under a different name."""
    _require_agents_api_enabled()
    target_name = name or body.agent.name
    _require_owned_agent_name(target_name)
    _validate_model_exists(body.agent.model)
    normalized_name = _normalize_agent_name(target_name)
    user_id = get_effective_user_id()

    try:
        return await _persist_new_agent(
            body.agent,
            normalized_name,
            user_id,
            memory_enabled=body.agent.memory_enabled,
            can_manage=await _is_assignment_admin(request),
        )
    except AgentExistsError:
        raise HTTPException(status_code=409, detail=f"Agent '{normalized_name}' already exists")
    except Exception as e:
        logger.error("Failed to import agent '%s' (%s)", normalized_name, type(e).__name__, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to import agent")


@router.get(
    "/agents/{name}/export",
    response_model=AgentPackage,
    response_model_exclude_none=True,
    summary="Export Custom Agent",
    description="Export a versioned custom-agent definition and SOUL without memory, conversations, credentials, or deployment bindings.",
)
@require_permission("agents", "read")
async def export_agent_package(name: str, request: Request, response: Response) -> AgentPackage:
    """Export the portable portion of a caller-owned custom agent."""
    _require_agents_api_enabled()
    _require_owned_agent_name(name)
    normalized_name = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    def _export() -> AgentPackage:
        agent_cfg = load_agent_config(normalized_name, user_id=user_id)
        soul = load_agent_soul(normalized_name, user_id=user_id) or ""
        return AgentPackage(
            format="deerflow.custom-agent",
            version=1,
            agent=AgentPackageAgent(
                name=agent_cfg.name,
                display_name=agent_cfg.display_name,
                description=agent_cfg.description,
                model=agent_cfg.model,
                tool_groups=agent_cfg.tool_groups,
                mcp_plugins=agent_cfg.mcp_plugins,
                knowledge_scope=agent_cfg.knowledge_scope,
                skills=agent_cfg.skills,
                allowed_subagents=agent_cfg.allowed_subagents,
                model_settings=agent_cfg.model_settings,
                thinking_enabled=agent_cfg.thinking_enabled,
                reasoning_effort=agent_cfg.reasoning_effort,
                memory_enabled=agent_cfg.memory_enabled,
                soul=soul,
            ),
        )

    try:
        package = await asyncio.to_thread(_export)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent '{normalized_name}' not found")
    except Exception as e:
        logger.error("Failed to export agent '%s' (%s)", normalized_name, type(e).__name__, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to export agent")

    response.headers["Content-Disposition"] = f'attachment; filename="{normalized_name}.sinopharm-agent.json"'
    return package


@router.get(
    "/agents/{name}",
    response_model=AgentResponse,
    summary="Get Custom Agent",
    description="Retrieve details and SOUL.md content for a specific custom agent.",
)
@require_permission("agents", "read")
async def get_agent(name: str, request: Request) -> AgentResponse:
    """Get a specific custom agent by name.

    Args:
        name: The agent name.

    Returns:
        Agent details including SOUL.md content.

    Raises:
        HTTPException: 404 if agent not found.
    """
    _require_agents_api_enabled()
    _validate_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()
    can_manage = await _is_assignment_admin(request)

    def _get() -> AgentResponse:
        # 在工作线程读取配置和 SOUL.md，避免磁盘访问阻塞异步请求。
        agent_cfg = load_runnable_agent_config(name, user_id=user_id)
        app = agent_cfg._application_id
        grants = get_agent_grant_store() if app or can_manage else None
        if assigned_agent_id(name):
            result = _assigned_response(agent_cfg, request, {})
        else:
            result = _agent_config_to_response(agent_cfg, include_soul=True, user_id=user_id, can_assign=can_manage and grants is not None)
        if grants is not None and app:
            result.application_name = grants.application_names(user_id, [app]).get(app)
            if not result.application_name:
                raise FileNotFoundError(name)
        return result

    try:
        return await asyncio.to_thread(_get)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
    except Exception as e:
        logger.error(f"Failed to get agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get agent")


@router.post(
    "/agents",
    response_model=AgentResponse,
    status_code=201,
    summary="Create Custom Agent",
    description="Create a new custom agent with its config and SOUL.md.",
)
@require_permission("agents", "write")
async def create_agent_endpoint(body: AgentCreateRequest, request: Request) -> AgentResponse:
    """Create a new custom agent.

    Args:
        body: The agent creation request.
        request: The FastAPI request (used by the permission decorator).

    Returns:
        The created agent details.

    Raises:
        HTTPException: 409 if agent already exists, 422 if name is invalid.
    """
    _require_agents_api_enabled()
    _require_owned_agent_name(body.name)
    _validate_model_exists(body.model)
    normalized_name = _normalize_agent_name(body.name)
    user_id = get_effective_user_id()

    try:
        return await _persist_new_agent(body, normalized_name, user_id, can_manage=await _is_assignment_admin(request))
    except AgentExistsError:
        raise HTTPException(status_code=409, detail=f"Agent '{normalized_name}' already exists")
    except Exception as e:
        logger.error(f"Failed to create agent '{body.name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create agent")


@router.put(
    "/agents/{name}",
    response_model=AgentResponse,
    summary="Update Custom Agent",
    description="Update an existing custom agent's config and/or SOUL.md.",
)
@require_permission("agents", "write")
async def update_agent(name: str, body: AgentUpdateRequest, request: Request) -> AgentResponse:
    """Update an existing custom agent.

    Args:
        name: The agent name.
        body: The update request (all fields optional).
        request: The FastAPI request (used by the permission decorator).

    Returns:
        The updated agent details.

    Raises:
        HTTPException: 404 if agent not found.
    """
    _require_agents_api_enabled()
    _require_owned_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()
    if "database_source_ids" in body.model_fields_set:
        raise HTTPException(status_code=422, detail="数据源已由系统应用管理统一维护，请在管理后台关联应用。")

    try:
        agent_cfg = await asyncio.to_thread(load_agent_config, name, user_id=user_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
    except Exception as e:
        logger.error(f"Failed to update agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update agent")

    def _is_legacy_only_layout() -> bool:
        # 迁移至数据库后保留的旧文件用于回滚，不能据此判断当前智能体仍然存在。
        if not isinstance(get_agent_store(), FileAgentStore):
            return False
        # 检查具体配置文件，避免把仅存放个人记忆的目录误认为智能体。
        # 创建时允许复用只有记忆文件的目录。
        paths = get_paths()
        agent_dir = paths.user_agent_dir(user_id, name)
        legacy_dir = paths.agent_dir(name)
        return not (agent_dir / "config.yaml").exists() and (legacy_dir / "config.yaml").exists()

    if await asyncio.to_thread(_is_legacy_only_layout):
        raise HTTPException(
            status_code=409,
            detail=(f"Agent '{name}' only exists in the legacy shared layout and is not scoped to a user. Run scripts/migrate_user_isolation.py to move legacy agents into the per-user layout before updating."),
        )

    if "model" in body.model_fields_set:
        _validate_model_exists(body.model)

    try:
        # 仅更新请求中明确提供的字段，区分未提交与主动清空。
        # 技能字段显式设为 None 表示继承全部已启用且授权的技能。
        fields_set = body.model_fields_set
        config_changed = bool(
            fields_set
            & ({"display_name", "description", "tool_groups", "skills", "mcp_plugins", "knowledge_scope", "allowed_subagents", "database_source_ids", "database_follow_up_context", "database_capabilities"} | set(_MODEL_BEHAVIOR_FIELDS))
        )

        updated: dict | None = None
        if config_changed:
            updated = {
                "name": agent_cfg.name,
                "description": body.description if "description" in fields_set else agent_cfg.description,
            }
            if "display_name" in fields_set:
                updated["display_name"] = body.display_name or None

            new_tool_groups = body.tool_groups if "tool_groups" in fields_set else agent_cfg.tool_groups
            if new_tool_groups is not None:
                updated["tool_groups"] = new_tool_groups

            if "knowledge_scope" in fields_set:
                updated["knowledge_scope"] = canonicalize_knowledge_scope(body.knowledge_scope) if body.knowledge_scope is not None else None

            if "mcp_plugins" in fields_set:
                updated["mcp_plugins"] = body.mcp_plugins
            if "database_capabilities" in fields_set:
                updated["database_capabilities"] = body.database_capabilities.model_dump()
            if "database_follow_up_context" in fields_set:
                updated["database_follow_up_context"] = body.database_follow_up_context

            # 传入空列表会禁用全部技能。非空列表只允许其中列出的技能。
            if "skills" in fields_set:
                new_skills = body.skills
            else:
                new_skills = agent_cfg.skills
            if new_skills is not None:
                updated["skills"] = new_skills

            # 子智能体清单同样区分默认继承、全部禁用与按名称授权。
            new_allowed_subagents = body.allowed_subagents if "allowed_subagents" in fields_set else agent_cfg.allowed_subagents
            if new_allowed_subagents is not None:
                updated["allowed_subagents"] = new_allowed_subagents

            # 模型、采样参数、思考模式和推理强度按字段单独合并。
            # 请求未提供的选项继续使用原值。
            _apply_model_behavior(updated, body, existing=agent_cfg)

            # 保留本接口没有编辑的其他配置，防止局部保存意外清除已有绑定。
            # 例如丢失代码仓库绑定会导致后续事件无法定位目标智能体。
            for key, value in preserve_non_managed_fields(agent_cfg, new_tool_groups=new_tool_groups).items():
                updated.setdefault(key, value)

        # 在工作线程写入发生变化的配置和用户提交的 SOUL.md。
        if updated is not None or body.soul is not None:

            def _update_agent() -> None:
                get_agent_store().update(name, updated, body.soul, user_id=user_id)

            await run_drained_write("Update agent", _update_agent)

        logger.info("已更新智能体 %s", name)
        can_manage = await _is_assignment_admin(request)

        def _refresh() -> AgentResponse:
            # 与创建和详情接口保持一致，避免保存后丢失分配入口。
            refreshed_cfg = load_agent_config(name, user_id=user_id)
            return _agent_config_to_response(refreshed_cfg, include_soul=True, user_id=user_id, can_assign=can_manage and get_agent_grant_store() is not None)

        return await asyncio.to_thread(_refresh)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update agent")


class UserProfileResponse(BaseModel):
    """Response model for the user-scoped profile (USER.md)."""

    content: str | None = Field(default=None, description="USER.md content, or null if not yet created")


class UserProfileUpdateRequest(BaseModel):
    """Request body for setting the user-scoped profile."""

    content: str = Field(default="", description="USER.md content — describes the user's background and preferences")


@router.get(
    "/user-profile",
    response_model=UserProfileResponse,
    summary="Get User Profile",
    description="Read the caller's per-user USER.md file.",
)
@require_permission("agents", "read")
async def get_user_profile(request: Request) -> UserProfileResponse:
    """Return the current user's USER.md content.

    The file is scoped to the caller's user bucket
    (``{base_dir}/users/{user_id}/USER.md``), so one user can never read or
    write the prompt context of another.

    Returns:
        UserProfileResponse with content=None if USER.md does not exist yet.
    """
    _require_agents_api_enabled()
    user_id = get_effective_user_id()

    # 解析绝对路径和检查文件状态都会访问磁盘，应在工作线程完成。
    def _read_profile() -> str | None:
        user_md_path = get_paths().user_md_file(user_id)
        if not user_md_path.exists():
            return None
        return user_md_path.read_text(encoding="utf-8").strip()

    try:
        raw = await asyncio.to_thread(_read_profile)
        return UserProfileResponse(content=raw or None)
    except Exception as e:
        logger.error(f"Failed to read user profile: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to read user profile")


@router.put(
    "/user-profile",
    response_model=UserProfileResponse,
    summary="Update User Profile",
    description="Write the caller's per-user USER.md file.",
)
@require_permission("agents", "write")
async def update_user_profile(body: UserProfileUpdateRequest, request: Request) -> UserProfileResponse:
    """Create or overwrite the current user's USER.md.

    The write targets the caller's own user bucket, so one user can never
    write the profile of another. (Storage and retrieval only — nothing at
    this head consumes USER.md for prompt injection; this route and the GET
    above are its only readers/writers.)

    Args:
        body: The update request with the new USER.md content.
        request: The FastAPI request (used by the permission decorator).

    Returns:
        UserProfileResponse with the saved content.
    """
    _require_agents_api_enabled()
    user_id = get_effective_user_id()

    def _write_profile() -> Path:
        user_md_path = get_paths().user_md_file(user_id)
        user_md_path.parent.mkdir(parents=True, exist_ok=True)
        # 按提交时的原始换行写入，防止 Windows 自动转换换行符后影响版本比较。
        user_md_path.write_text(body.content, encoding="utf-8", newline="")
        return user_md_path

    try:
        user_md_path = await run_drained_write("Update user profile", _write_profile)
        logger.info(f"Updated USER.md at {user_md_path}")
        return UserProfileResponse(content=body.content or None)
    except Exception as e:
        logger.error(f"Failed to update user profile: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update user profile")


@router.delete(
    "/agents/{name}",
    status_code=204,
    summary="Delete Custom Agent",
    description="Delete a custom agent and all its files (config, SOUL.md, memory).",
)
@require_permission("agents", "write")
async def delete_agent(name: str, request: Request) -> None:
    """Delete a custom agent.

    Args:
        name: The agent name.

    Raises:
        HTTPException: 404 if no per-user copy exists; 409 if only a legacy
            shared copy exists (suggesting the migration script).
    """
    _require_agents_api_enabled()
    _require_owned_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    try:
        # 删除前取消现有任务，成功后再次清理并发启动的任务，避免任务继续使用已删除的智能体。
        outcome = await run_drained_write("Delete agent", _delete_agent_with_memory_cancel, (), name, user_id)
    except Exception as e:
        logger.error(f"Failed to delete agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete agent")

    if outcome == "legacy":
        raise HTTPException(
            status_code=409,
            detail=(f"Agent '{name}' only exists in the legacy shared layout and is not scoped to a user. Run scripts/migrate_user_isolation.py to move legacy agents into the per-user layout before deleting."),
        )
    if outcome == "missing":
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
    if outcome == "not-custom-agent":
        raise HTTPException(
            status_code=409,
            detail=(f"Directory for '{name}' contains memory data but is not a custom agent because config.yaml is missing; it was preserved."),
        )

    logger.info(f"Deleted agent '{name}'")


def _delete_agent_with_memory_cancel(name: str, user_id: str | None, expected_id: str | None = None, expected_time=None) -> AgentDeleteOutcome:
    """Cancel buffered memory, delete the agent, then cancel again on success.

    Runs entirely in a worker thread so blocking store/memory/config I/O stays
    off the event loop. Pre-delete cancel closes the debounce-timer race during
    rmtree; post-success cancel covers work enqueued mid-delete. A rejected
    delete may still drop buffered work; that update is re-fed on the next turn.
    """
    store = get_agent_store()
    _cancel_pending_memory_for_agent(name, user_id)
    if expected_id:
        from sinopharm.persistence.agents.sql import SqlAgentStore

        if not isinstance(store, SqlAgentStore):
            return "missing"
        outcome = store.delete(name, user_id=user_id, expected_id=expected_id, expected_time=expected_time)
    else:
        outcome = store.delete(name, user_id=user_id)
    if outcome == "deleted":
        _cancel_pending_memory_for_agent(name, user_id)
    return outcome


def _cancel_pending_memory_for_agent(name: str, user_id: str | None) -> None:
    """Best-effort cancel of buffered memory extraction for one agent scope.

    Always attempts cancellation even if memory is currently disabled: settings
    are hot-reloadable and disabling does not destroy an already-live queue.
    Failure must never fail agent deletion: a dropped update is re-fed on the
    next conversation turn per the queue contract.

    Callers must run this off the event loop (blocking config/manager I/O).
    """
    try:
        cancelled = get_memory_manager().cancel_by_agent(name, user_id=user_id)
        if cancelled:
            logger.info(
                "Cancelled %d pending memory update(s) for agent '%s'",
                cancelled,
                name,
            )
    except Exception:
        logger.warning(
            "Failed to cancel pending memory updates for agent '%s' (non-fatal)",
            name,
            exc_info=True,
        )
