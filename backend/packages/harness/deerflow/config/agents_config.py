"""Configuration and loaders for custom agents.

Custom agents are stored per-user under ``{base_dir}/users/{user_id}/agents/{name}/``.
A legacy shared layout at ``{base_dir}/agents/{name}/`` is still readable so that
installations that pre-date user isolation continue to work until they run the
``scripts/migrate_user_isolation.py`` migration. New writes always target the
per-user layout.
"""

import logging
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PrivateAttr, StringConstraints, field_validator, model_validator

from deerflow.config.database_capabilities import DatabaseCapabilities
from deerflow.config.paths import get_paths
from deerflow.knowledge_scope import KnowledgeScope
from deerflow.runtime.user_context import get_effective_user_id

logger = logging.getLogger(__name__)

SOUL_FILENAME = "SOUL.md"
AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
ASSIGNED_AGENT_PREFIX = "assigned-agent-"
_ASSIGNED_AGENT_PATTERN = re.compile(r"assigned-agent-([0-9a-f]{32})")
MAX_AGENT_OUTPUT_TOKENS = 200_000


class AssignedAgentUnavailable(FileNotFoundError):
    """账号无法使用该分配标识对应的智能体。"""


def agent_memory_allowed(config: object | None) -> bool:
    """普通运行和手动压缩共用同一记忆策略，数据库智能体禁止写入长期记忆。"""
    return not getattr(config, "database_source_ids", None) and getattr(config, "memory_enabled", True) is not False


def assigned_agent_id(name: str | None) -> str | None:
    match = _ASSIGNED_AGENT_PATTERN.fullmatch(name.lower()) if isinstance(name, str) else None
    return match[1] if match else None


def _validate_display_name(value: object) -> object:
    # 在调整前检查一下， 这样引导/ 拖动控制无法消失。
    # 保持平平 RTL 文本， ZWNJ 以波斯语/印地语文本和 ZWJ 以emoji语。
    if isinstance(value, str):
        if re.search(r"[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b\u200e-\u200f\u2028-\u202e\u2060-\u2069\ufeff]", value):
            raise ValueError("Display name must not contain control characters or invisible formatting controls")
        if value.strip() and all(unicodedata.category(char)[0] in {"C", "M", "Z"} for char in value):
            raise ValueError("Display name must contain visible text")
    return value


AgentDisplayName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100), BeforeValidator(_validate_display_name)]


def _blank_to_none(value: str | None) -> str | None:
    """Normalize a whitespace-only string to ``None``; leave real values untouched.

    A whitespace-only string (e.g. ``"   "``) is truthy in Python, so an
    unstripped ``value or fallback`` expression never falls through to the
    fallback. The ``require_mention`` precedence chain (``trigger.mention_login``
    -> ``github.bot_login`` -> ``channels.github.default_mention_login`` ->
    ``agent.name``, see AGENTS.md) relies on exactly that fallthrough, so both
    of the config-sourced links are normalized here, once, at the model layer
    — every reader downstream (today's and any future one) sees an honest
    "unset" instead of a literal whitespace string that can never match a
    real ``@mention``.
    """
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class GitHubTriggerConfig(BaseModel):
    """Per-event trigger filter inside a :class:`GitHubBinding`."""

    # 如果设定， 只有这些 GitHub 动作值点火智
    # 能体。 None 表示“允许的任何动作”。
    # pull_request 限制智能体只回应全新的公关。
    actions: list[str] | None = None
    # 如果 True,则评论事件仅在评论正文中当被bot登录为
    # "@-mentioned"时才起火。 忽略了非评论事件。
    require_mention: bool = False
    # GitHub 登录其事件绕行 require_mention.
    # Lets a 仓库所有人与机器人交谈，不每次都打出手柄。
    allow_authors: list[str] = Field(default_factory=list)
    # 覆盖全局默认的 bot 仅提及此触发的登录。
    # 当一个智能体回答为@bot-a,另一个(bot-b)时有用。一
    # 个只使用白空间的值被归正为 None (见
    # ``_blank_to_none`` ),所以它被作为未被设定并被传递到
    # ``github.bot_login``,而不是被与字面上进行比较。
    mention_login: str | None = None

    @field_validator("mention_login")
    @classmethod
    def _normalize_mention_login(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class GitHubBinding(BaseModel):
    """One (agent, repo) binding with per-event trigger overrides."""

    # GitHub "所有者/名"字符串。
    repo: str
    # 事件名称 ~ 触发器超常。 缺少
    # 的密钥会回到发送器的默认触发器上。
    triggers: dict[str, GitHubTriggerConfig] = Field(default_factory=dict)


class GitHubAgentConfig(BaseModel):
    """Top-level ``github:`` block on a custom agent's ``config.yaml``."""

    # GitHub 用于每repo访问符的薄荷相接器。 ``ChannelManager``
    # 薄荷从此注入1h的安装符 ``run_context["github_token"]``,
    # 该 ``bash`` 工具暴露于智能体's
    # 沙箱作为 ``GH_TOKEN`` / ``GITHUB_TOKEN``。
    # 该词智能体然后使用 ``gh`` 改为仓库州，推分行，并贴出评论本身。
    # None 表示没有刻出任何符号: 智能体仍然运
    # 行，但不能按下或张贴(有效) 只读通过未经认证
    # ``gh`` 以便公开地收回，或秘密地收回,
    installation_id: int | None = None
    # GitHub App登录此智能体帖为 e.g. ``llm-gateway-ai`` 为
    # ``llm-gateway-ai[bot]`` App身份，没有 ``[bot]`` 后缀。
    # 调度员自发出事的门使用这个来识别由这个智能体自己活动所触
    # 发的 Webhook 交付，无论智能体用于触发匹配的
    # ``mention_login`` 是什么 None,意思是
    # "倒回 mention_login /智能体",这些匹配
    # 了机器人身份的门牌就很好，但当它们有分歧时应该明确设定。
    # 白空一单值被正常化为 None (参见 ``_blank_to_none``
    # ),因此它被作为未定值处理并掉入链中的其他部分。
    bot_login: str | None = None
    # 取代默认的github-channel ``recursion_limit``
    # (250) GitHub 运行是自主的，按性质来说是长期运行的——
    # 克隆，探索，编辑，测试，推，评论——但正确的上限因工作量而有很大的不同:
    # 仅审查智能体可能在50分时快乐，多文件重构智能体可能需要500
    # +. Setting None 表示"使用频道默认(250)".
    # 任何正整数都按逐字记录——包括频道默认值以下和全球
    # 100步下限以下的数值——来表示，因此，一个明确的
    # 安全环境，如 ``recursion_limit: 50``
    # 停止运行智能体。值为%\0 被忽略(作
    # 为 None——负/零限制将停止智能体第一步之前,
    recursion_limit: int | None = None
    # 重置此选项智能体。空列表 = 绑定为无 = 键智能体永远不要从
    # 一个火 Webhook即使它有一个 ``github:`` 块。
    bindings: list[GitHubBinding] = Field(default_factory=list)

    @field_validator("bot_login")
    @classmethod
    def _normalize_bot_login(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _unique_binding_repos(self) -> "GitHubAgentConfig":
        """Reject duplicate ``repo`` values across ``bindings``.

        At most one binding per repo is allowed. The per-event ``triggers``
        map on a single binding already expresses "this agent listens to N
        events on this repo", so multiple bindings for the same repo would
        either duplicate events (silent first-wins / double-registration —
        see PR feedback R3) or fragment them across rows for no benefit.
        Since this is the initial implementation and no existing operator
        config relies on duplicate-repo bindings, we fail loudly at config
        load instead of papering over the ambiguity at dispatch time.
        """
        seen: set[str] = set()
        dupes: set[str] = set()
        for binding in self.bindings:
            if binding.repo in seen:
                dupes.add(binding.repo)
            seen.add(binding.repo)
        if dupes:
            raise ValueError(f"Agent github.bindings has duplicate repos {sorted(dupes)}. Each repo must appear at most once — merge their `triggers:` maps into a single binding.")
        return self


def validate_agent_name(name: str | None) -> str | None:
    """Validate a custom agent name before using it in filesystem paths."""
    if name is None:
        return None
    if not isinstance(name, str):
        raise ValueError("Invalid agent name. Expected a string or None.")
    if not AGENT_NAME_PATTERN.fullmatch(name):
        raise ValueError(f"Invalid agent name '{name}'. Must match pattern: {AGENT_NAME_PATTERN.pattern}")
    return name


class AgentModelSettings(BaseModel):
    """Per-agent LLM sampling overrides layered on top of the model profile.

    These are provider sampling knobs (not DeerFlow runtime switches like
    ``thinking_enabled``). They let two agents that reference the *same*
    ``models:`` profile still run with different temperature / output length —
    the core ask of issue #4336, where "different agents have different
    capabilities, so a shared temperature is a poor fit".

    ``extra="forbid"``: the sampling surface is an explicit allowlist so a
    stray key never reaches the provider request body and fails at request
    time with an opaque error. Widen it by adding a declared field (e.g.
    ``top_p``) rather than relaxing the model config. Every field is optional;
    ``None`` means "do not override the profile value".
    """

    model_config = ConfigDict(extra="forbid")

    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Sampling temperature override (0.0-2.0). None = inherit the model profile's value.",
    )
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        le=MAX_AGENT_OUTPUT_TOKENS,
        description=f"Max output tokens override (1-{MAX_AGENT_OUTPUT_TOKENS}). None = inherit the model profile's value.",
    )


class AgentConfig(BaseModel):
    """Configuration for a custom agent."""

    # 由分配授权查询填入，用于定位智能体创建者选定的技能，不参与配置序列化。
    _assigned_owner_id: str | None = PrivateAttr(default=None)
    _application_id: str | None = PrivateAttr(default=None)

    name: str
    display_name: AgentDisplayName | None = None
    description: str = ""
    model: str | None = None
    tool_groups: list[str] | None = None
    # 连接绑定由管理员在部署环境内设置，随已授权的智能体配置执行。
    database_source_ids: list[str] = Field(default_factory=list)
    database_follow_up_context: bool = True
    database_capabilities: DatabaseCapabilities = Field(default_factory=DatabaseCapabilities)
    # 技能控制，这些技能是可以发现的，并且可以被智能
    # 体激活。 允许的工具是兼容性的元数据，从不限制
    # tools:
    # - None (或省略):装入所有已启用的技能(默认回退行为)
    # - [](显式空列表):禁用所有技能
    # - ["skill1","skill2"]:只装入指定技能
    skills: list[str] | None = None
    # 平稳 MCP 安装ID. None 继承全部。 [] 选择无。
    # 这是工具选择，而不是替换主机授权。
    mcp_plugins: list[str] | None = None
    # 默认新网关转弯。明确消息范围会超过它。
    # 将控制在管理下的字段之外，从而利用自我更新来保存约束。
    knowledge_scope: KnowledgeScope | None = None
    # 部署级别子智能体的管制，这一惯例智能体可以:
    # None = 所有目前启用的定义， [] = 无， 列表 = 允许列表。
    # 默认的铅智能体有"无" AgentConfig,
    # 因此保持了对完整目录的访问。
    allowed_subagents: list[str] | None = None
    # 被引用模型剖面图上层的活性剂 LLM 采样超常(温度/
    # max_tokens ) None =无超常(问题#4336).
    model_settings: AgentModelSettings | None = None
    # per-agent-though-mode默认。
    # None =不比运行时默认(请求提供的思想旗仍然胜过此).
    thinking_enabled: bool | None = None
    # 支持它的模型的代理推理-努力默认值 None =不压倒(
    # 请求-提供 reasoning_effort 仍然胜出).
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    # 禁用面向无国籍执行的每个路径记忆智能体，
    # 同时保留全局记忆配置所有其它路径智能体。
    memory_enabled: bool = True
    # 可选约束性 GitHub 仓库是这样智能体能够响应 Webhook
    # 事件引起的影响网关调度员 None 意思是"不，我...
    # " ."我...". GitHub 综合”,每个现有智能体。
    github: GitHubAgentConfig | None = None


# 由代理更新的表面明确管理。在: class: `AgentConfig`
# 上申报的任何东西—— 目前 ``github`` 和任何未来的字段—— 都
# 用: func克: `preserve_non_managed_fields`
# 字段来逐字保存， 因此更新的表面不会默地放下手写的配置。 有些表面只
# 暴露这些管理字段的子集(例如: 绳子 ``update_agent`` )
# 工具不接受模式行为参数，因此它们在重写
# config.yaml 时必须明确将非支持的管理字段向前移动。
# ``name`` 被包含在内，因为更新者总是
# 从目录名中重新发送(它决不能来自请求正文).
MANAGED_AGENT_CONFIG_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "description",
        "model",
        "tool_groups",
        "skills",
        "allowed_subagents",
        "model_settings",
        "thinking_enabled",
        "reasoning_effort",
    }
)


def preserve_non_managed_fields(existing_cfg: AgentConfig, *, new_tool_groups: list[str] | None = None) -> dict[str, object]:
    """Return every top-level field on ``existing_cfg`` not in :data:`MANAGED_AGENT_CONFIG_FIELDS`.

    Used by the two surfaces that rewrite a custom agent's ``config.yaml``
    (the ``update_agent`` harness tool and the HTTP ``PUT /api/agents/{name}``
    route) to carry forward any hand-authored field — currently ``github``,
    and any field added to :class:`AgentConfig` in the future — that the
    update API does not expose as an argument. Without this, operators who
    hand-author a ``github:`` block on a custom agent would silently lose
    it the next time the agent or a UI editor touched ``description`` /
    ``model`` / ``tool_groups`` / ``skills``.

    ``exclude_unset=True`` is recursive in Pydantic v2, so a sub-field the
    user did not write (and that defaulted to a Pydantic default) is not
    materialized into the dict — the file round-trips visually intact.

    When ``new_tool_groups`` changes access to exclude knowledge, clear the
    inherited knowledge default. Explicit update fields still take precedence
    when callers merge this result with ``setdefault``. Omitted/None groups
    never remove access, and unchanged groups do not migrate legacy configs.
    """
    preserved = existing_cfg.model_dump(exclude_unset=True, exclude=MANAGED_AGENT_CONFIG_FIELDS)
    if new_tool_groups is not None and new_tool_groups != existing_cfg.tool_groups and "knowledge" not in new_tool_groups and existing_cfg.knowledge_scope is not None:
        preserved["knowledge_scope"] = None
    return preserved


def resolve_agent_dir(name: str, *, user_id: str | None = None) -> Path:
    """Return the on-disk directory for an agent, preferring the per-user layout.

    Resolution order:
    1. ``{base_dir}/users/{user_id}/agents/{name}/`` (per-user, current layout).
    2. ``{base_dir}/agents/{name}/`` (legacy shared layout — read-only fallback).

    If neither exists, the per-user path is returned so callers that intend to
    create the agent write into the new layout.

    Args:
        name: Validated agent name.
        user_id: Owner of the agent. Defaults to the effective user from the
            request context (or ``"default"`` in no-auth mode).
    """
    paths = get_paths()
    effective_user = user_id or get_effective_user_id()
    user_path = paths.user_agent_dir(effective_user, name)
    # 要求 config.yaml 确认这是真智能体
    # 目录，而不是内存/存储所留下的(见#3390.
    if user_path.exists() and (user_path / "config.yaml").exists():
        return user_path

    legacy_path = paths.agent_dir(name)
    if legacy_path.exists() and (legacy_path / "config.yaml").exists():
        return legacy_path

    return user_path


def load_agent_config(name: str | None, *, user_id: str | None = None) -> AgentConfig | None:
    """Load the custom or default agent's config.

    Dispatches to the configured agent store (``agent_storage.backend``): the
    ``file`` backend reads the per-user layout first and falls back to the legacy
    shared layout; the ``db`` backend reads the shared ``agents`` table. Behaviour
    and error semantics are unchanged from the historical file-only loader.

    Args:
        name: The agent name.
        user_id: Owner of the agent. Defaults to the effective user from the
            current request context.

    Returns:
        AgentConfig instance, or ``None`` if ``name`` is ``None``.

    Raises:
        FileNotFoundError: If the agent does not exist.
        ValueError: If the stored config cannot be parsed.
    """
    if name is None:
        return None
    # 懒惰导入:商店包从本模块导入回。
    from deerflow.persistence.agents import get_agent_store

    return get_agent_store().get(name, user_id=user_id)


def load_agent_soul(agent_name: str | None, *, user_id: str | None = None) -> str | None:
    """Read the SOUL.md content for an agent, if any.

    SOUL.md defines the agent's personality, values, and behavioral guardrails.
    It is injected into the lead agent's system prompt as additional context.
    The default agent (``agent_name`` falsy) always reads ``{base_dir}/SOUL.md``
    directly — it is not a custom-agent record — regardless of backend. A named
    agent dispatches to the configured store.

    Args:
        agent_name: The name of the agent or None for the default agent.
        user_id: Owner of the agent. Defaults to the effective user from the
            current request context.

    Returns:
        The SOUL.md content as a string, or None if not set.
    """
    if not agent_name:
        soul_path = get_paths().base_dir / SOUL_FILENAME
        if not soul_path.exists():
            return None
        # ``utf-8-sig`` 将 BOM Windows编辑器(
        # Notepad, PowerShell 5.1) 预置器
        # ``str.strip()`` 的去除U+ FEFF,因此读这个为平平平
        # ``utf-8``,将使标记成为注入到铅智能体的文本的第一个字符的提示。
        content = soul_path.read_text(encoding="utf-8-sig").strip()
        return content or None
    from deerflow.persistence.agents import get_agent_store

    return get_agent_store().get_soul(agent_name, user_id=user_id)


def _load_assigned_definition(agent_id: str, user_id: str | None) -> tuple[AgentConfig, str | None]:
    from deerflow.persistence.agents import get_agent_grant_store

    store = get_agent_grant_store()
    definition = store.definition(agent_id, user_id or get_effective_user_id()) if store else None
    if definition is None:
        raise AssignedAgentUnavailable("找不到可使用的智能体")
    return definition


def load_runnable_agent_config(name: str | None, *, user_id: str | None = None) -> AgentConfig | None:
    """运行时按当前账号核对分配授权。"""
    agent_id = assigned_agent_id(name)
    if agent_id:
        config, _ = _load_assigned_definition(agent_id, user_id)
        return config
    config = load_agent_config(name, user_id=user_id)
    if config and name:
        from deerflow.persistence.agents import get_agent_grant_store

        store = get_agent_grant_store()
        if store:
            bindings = store.owner_apps(user_id or get_effective_user_id())
            if name in bindings:
                if not bindings[name]:
                    raise AssignedAgentUnavailable("当前账号没有该系统应用的使用权限")
                return store.for_app(config, bindings[name])
    return config


def load_runnable_agent_soul(name: str | None, *, user_id: str | None = None) -> str | None:
    """读取当前账号可以运行的智能体指令。"""
    agent_id = assigned_agent_id(name)
    if agent_id:
        _, soul = _load_assigned_definition(agent_id, user_id)
        return soul
    return load_agent_soul(name, user_id=user_id)


def list_custom_agents(*, user_id: str | None = None) -> list[AgentConfig]:
    """Return all valid custom agents for ``user_id``.

    Dispatches to the configured agent store. The ``file`` backend returns the
    union of the per-user layout and the legacy shared layout (per-user entries
    shadow legacy entries with the same name); the ``db`` backend returns the
    user's rows. Sorted by name.

    Args:
        user_id: Owner whose agents to list. Defaults to the effective user
            from the current request context.

    Returns:
        List of AgentConfig for each valid agent found.
    """
    from deerflow.persistence.agents import get_agent_store

    return get_agent_store().list(user_id=user_id)
