"""update_agent tool — let a custom agent persist updates to its own SOUL.md / config.

Bound to the lead agent only when ``runtime.context['agent_name']`` is set
(i.e. inside an existing custom agent's chat). The default agent does not see
this tool, and the bootstrap flow continues to use ``setup_agent`` for the
initial creation handshake.

The tool writes back through the configured agent store (file: per-user
``config.yaml``/``SOUL.md``; db: the shared ``agents`` table) so an agent created
by one user is never visible to (or mutable by) another.

Cross-field write atomicity depends on the backend: the ``db`` store commits
config and soul in a single transaction, so a partial failure never leaves one
updated and the other stale. The ``file`` store stages both to temp files and
commits them with two sequential ``os.replace`` calls (see
``FileAgentStore._write``): each file is all-or-nothing, but a crash *between*
the two replaces can leave a freshly-written config.yaml beside a stale SOUL.md
(single-node, sub-millisecond window). The pre-store tool reported that partial
window explicitly ("Partial update for agent 'X': ..."); routing through the
store drops the *reporting* (a mid-replace crash now surfaces as the generic
"Failed to update agent"). That is an intentional tradeoff — the stage-then-
replace *safety* is preserved (no corruption, no leftover temp files), only the
diagnostic is gone. If cross-file atomicity ever matters on ``file``, restore
that reporting in ``FileAgentStore._write``.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command
from pydantic import BaseModel, BeforeValidator

from deerflow.config.agents_config import load_agent_config, preserve_non_managed_fields, validate_agent_name
from deerflow.config.app_config import get_app_config
from deerflow.config.paths import get_paths
from deerflow.persistence.agents import get_agent_store
from deerflow.persistence.agents.file import FileAgentStore
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.tools.types import Runtime

logger = logging.getLogger(__name__)

_NULLISH_STRINGS = frozenset({"null", "none", "undefined"})

# 通道，其输入信息来自不可靠的外部评论家(任何人在 a GitHub 仓
# 库等) ). 铅剂厂已经为这些频道的运行而放弃了这个工具(见
# ``_WEBHOOK_CHANNELS`` in
# ``deerflow.agents.lead_agent.agent`` ); 此集是工具内镜像，所
# 以一个自定义工厂不能默默地重新连接 ``update_agent``。
# 揭露自拍超过一 Webhook.
_UNTRUSTED_CHANNELS: frozenset[str] = frozenset({"github"})

_UI_OWNED_CONFIG_FIELDS: tuple[str, ...] = (
    "model_settings",
    "thinking_enabled",
    "reasoning_effort",
    "allowed_subagents",
)


def _is_nullish_string(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() in _NULLISH_STRINGS


def _normalize_nullish_string(value: object) -> object:
    return None if _is_nullish_string(value) else value


OptionalText = Annotated[str | None, BeforeValidator(_normalize_nullish_string)]
OptionalStringList = Annotated[list[str] | None, BeforeValidator(_normalize_nullish_string)]


@tool(parse_docstring=True)
def update_agent(
    runtime: Runtime,
    soul: OptionalText = None,
    description: OptionalText = None,
    skills: OptionalStringList = None,
    tool_groups: OptionalStringList = None,
    model: OptionalText = None,
) -> Command:
    """Persist updates to the current custom agent's SOUL.md and config.yaml.

    Use this when the user asks to refine the agent's identity, description,
    skill whitelist, tool-group whitelist, or default model. Only the fields
    you explicitly pass are updated; omitted fields keep their existing values.

    Pass ``soul`` as the FULL replacement SOUL.md content — there is no patch
    semantics, so always start from the current SOUL and apply your edits.

    Pass ``skills=[]`` to disable all skills for this agent. Omit ``skills``
    entirely to keep the existing whitelist. Do not pass literal strings like
    ``"null"`` / ``"none"`` / ``"undefined"`` for unchanged fields; omit those
    fields instead.

    Changing ``tool_groups`` to a list without ``knowledge`` also clears the
    saved default knowledge selection, so subsequent turns remain usable.

    Args:
        soul: Optional full replacement SOUL.md content.
        description: Optional new one-line description.
        skills: Optional skill whitelist. ``[]`` = no skills, omit = unchanged.
        tool_groups: Optional tool-group whitelist. ``[]`` = empty, omit = unchanged.
        model: Optional model override (must match a configured model name).

    Returns:
        Command with a ToolMessage describing the result. Changes take effect
        on the next user turn (when the lead agent is rebuilt with the fresh
        SOUL.md and config.yaml).
    """
    tool_call_id = runtime.tool_call_id
    agent_name_raw: str | None = runtime.context.get("agent_name") if runtime.context else None
    channel_name: str | None = runtime.context.get("channel_name") if runtime.context else None

    def _err(message: str) -> Command:
        return Command(update={"messages": [ToolMessage(content=f"Error: {message}", tool_call_id=tool_call_id, status="error")]})

    # 防御深度——铅剂厂已经从网络上关闭了这个工具(见
    # ``_WEBHOOK_CHANNELS`` 内
    # ``deerflow.agents.lead_agent.agent``。同一
    # 频道集在此镜像，所以未来的代码路径可以重新连接工具而无需通
    # 过 ``_make_lead_agent`` (海关工厂,
    # ) 默默地接受从 a Webhook
    # 中路由的不可信自定义请求。
    if channel_name in _UNTRUSTED_CHANNELS:
        return _err(f"update_agent is disabled on the {channel_name!r} channel. Self-mutation requests must come from an operator-trusted surface (chat UI or the HTTP API), not a webhook fan-out.")

    if soul is None and description is None and skills is None and tool_groups is None and model is None:
        return _err('No fields provided. Pass at least one of: soul, description, skills, tool_groups, model. Omit unchanged fields instead of passing null-like strings such as "null", "none", or "undefined".')

    # 在触摸文件系统之前拒绝空/ 仅白空的灵魂。
    # setup_agent 已经拒绝过这个#3553/#3549);
    # update_agent 也必须拒绝。否则，习惯智能体可以报告成功，
    # 同时擦去一个工作 SOUL.md,而留下下个转弯时则会空出个个性。
    if soul is not None and not soul.strip():
        return _err("soul content is empty; refusing to update agent with an empty SOUL.md. Omit the soul field if you do not want to change it.")

    try:
        agent_name = validate_agent_name(agent_name_raw)
    except ValueError as e:
        return _err(str(e))

    if not agent_name:
        return _err("update_agent is only available inside a custom agent's chat. There is no agent_name in the current runtime context, so there is nothing to update. If you are inside the bootstrap flow, use setup_agent instead.")

    # 解析活动用户， 以便更新仅影响该用户的智能体。
    # ``resolve_runtime_user_id`` 更喜欢
    # ``runtime.context["user_id"]`` (由网关从认证请求
    # 中设定),然后倒回上下文var DEFAULT_USER_ID. 这个
    # 匹配 setup_agent,因此一个用户创建了智能体，后来再作精炼，总
    # 是会触碰同一份文件，即使上下文var在Aync/thread边界上丢失。
    # (问题#2782/#2862类虫。
    user_id = resolve_runtime_user_id(runtime)

    # 拒绝未知的 ``model`` * 之前， 而不是 * 触及文件系统。
    # 否则 ``_resolve_model_name``, 默认值会悄
    # 悄地回到运行时， 而用户会在以后的每一个回合看到令人困惑的重复警告。
    if model is not None and get_app_config().get_model_config(model) is None:
        return _err(f"Unknown model '{model}'. Pass a model name that exists in config.yaml's models section.")

    # SQL 定义已经由所有者范围确定。进口商保
    # 留其备有文件的资料来源，以便回滚#6743。
    if isinstance(get_agent_store(), FileAgentStore):
        paths = get_paths()
        agent_dir = paths.user_agent_dir(user_id, agent_name)
        legacy_dir = paths.agent_dir(agent_name)
        # 仅存用户目录不得阴影共享定义或允许
        # 默默的每个用户叉(见 #3390.
        if not (agent_dir / "config.yaml").exists() and (legacy_dir / "config.yaml").exists():
            return _err(f"Agent '{agent_name}' only exists in the legacy shared layout and is not scoped to a user. Run scripts/migrate_user_isolation.py to move legacy agents into the per-user layout before updating.")

    try:
        existing_cfg = load_agent_config(agent_name, user_id=user_id)
    except FileNotFoundError:
        return _err(f"Agent '{agent_name}' does not exist for the current user. Use setup_agent to create a new agent first.")
    except ValueError as e:
        return _err(f"Agent '{agent_name}' has an unreadable config: {e}")

    if existing_cfg is None:
        return _err(f"Agent '{agent_name}' could not be loaded.")

    updated_fields: list[str] = []

    # 强制使用上盘 ``name`` 来匹配我们所写的目录，即使
    # ``existing_cfg.name`` 已经从手动的yaml编辑中漂移了 e.g.
    config_data: dict[str, Any] = {"name": agent_name}
    new_description = description if description is not None else existing_cfg.description
    config_data["description"] = new_description
    if description is not None and description != existing_cfg.description:
        updated_fields.append("description")

    new_model = model if model is not None else existing_cfg.model
    if new_model is not None:
        config_data["model"] = new_model
    if model is not None and model != existing_cfg.model:
        updated_fields.append("model")

    new_tool_groups = tool_groups if tool_groups is not None else existing_cfg.tool_groups
    if new_tool_groups is not None:
        config_data["tool_groups"] = new_tool_groups
    if tool_groups is not None and tool_groups != existing_cfg.tool_groups:
        updated_fields.append("tool_groups")

    new_skills = skills if skills is not None else existing_cfg.skills
    if new_skills is not None:
        config_data["skills"] = new_skills
    if skills is not None and skills != existing_cfg.skills:
        updated_fields.append("skills")

    # 这一工具有意不将这些 UI / API -拥有的字
    # 段作为 LLM -可调用的参数，但当其支持的字段
    # 发生任何变化时，它仍然会改写 config.yaml,
    # 并明确向前移动智能体，以改进其描述/模型/技
    # 能，无法消除模型默认或服务器强制实施子智能体政策。
    for key in _UI_OWNED_CONFIG_FIELDS:
        value = getattr(existing_cfg, key, None)
        if value is None:
            continue
        if isinstance(value, BaseModel):
            dumped = value.model_dump(exclude_none=True)
            if dumped:
                config_data[key] = dumped
        else:
            config_data[key] = value

    # 保存每个顶级 AgentConfig 字段，该工具不作为参数显示(目
    # 前为 ``github:``,加上未来添加到:类中的任何字段:
    # `AgentConfig`。同一帮助工具被使用。 HTTP
    # ``PUT /api/agents/{name}`` 这条路，所以两个表面保持锁上。
    # 如果没有这个，手写一个 ``github:`` 块的操
    # 作员在习惯智能体上，下次智能体自我更新时就会默地失去它。
    # ``update_agent``.
    preserved = preserve_non_managed_fields(existing_cfg, new_tool_groups=new_tool_groups)
    for key, value in preserved.items():
        config_data.setdefault(key, value)

    if existing_cfg.knowledge_scope is not None and preserved.get("knowledge_scope") is None:
        updated_fields.append("knowledge_scope")

    config_changed = bool({"description", "model", "tool_groups", "skills"} & set(updated_fields))
    if soul is not None:
        updated_fields.append("soul")

    # 持久配置( 当管理字段改变时) 和/或灵魂通过商店。
    # db 后端既会在一个事务中执行。 文件后端会
    # 从原子上但顺序地执行( 参见本模块的多克字符串)。
    # 如果所提供的值都符合现有的配置， 并且没
    # 有灵魂被提供， 那么就没有任何东西可以写。
    if config_changed or soul is not None:
        try:
            get_agent_store().update(agent_name, config_data if config_changed else None, soul, user_id=user_id)
        except Exception as e:
            logger.error("[update_agent] Failed to update agent '%s' (user=%s): %s", agent_name, user_id, e, exc_info=True)
            return _err(f"Failed to update agent '{agent_name}': {e}")

    if not updated_fields:
        return Command(update={"messages": [ToolMessage(content=f"No changes applied to agent '{agent_name}'. The provided values matched the existing config.", tool_call_id=tool_call_id)]})

    logger.info("[update_agent] Updated agent '%s' (user=%s) fields: %s", agent_name, user_id, updated_fields)
    return Command(
        update={
            "messages": [
                ToolMessage(
                    content=(f"Agent '{agent_name}' updated successfully. Changed: {', '.join(updated_fields)}. The new configuration takes effect on the next user turn."),
                    tool_call_id=tool_call_id,
                )
            ]
        }
    )
