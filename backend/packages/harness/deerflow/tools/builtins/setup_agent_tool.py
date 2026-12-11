import logging
import os
import stat
import tempfile
from pathlib import Path

from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command

from deerflow.config.agents_config import SOUL_FILENAME, validate_agent_name
from deerflow.config.paths import get_paths
from deerflow.knowledge_scope import canonicalize_knowledge_scope
from deerflow.persistence.agents import get_agent_store
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.tools.types import Runtime
from deerflow.utils.atomic_write import cleanup_failed_atomic_write

logger = logging.getLogger(__name__)


def _publish_text(target: Path, text: str) -> None:
    """Publish *text* at *target* so no reader ever observes a half-written file.

    A truncating write destroys the previous file before the new content
    lands, so an interrupted write leaves a truncated SOUL.md — the persona
    file the prompt builder reads on every run — instead of the old one. The
    custom-agent store already publishes the same file through a staged
    temporary plus ``os.replace``; the default agent's copy must not be the
    one that can tear.

    The temporary carries the target's mode (0644 for a first publish) before
    the replace, so a re-publish keeps the mode an operator set on the file,
    and one try/finally spans staging and publishing so a failure in either
    phase cannot orphan the temporary in ``base_dir``.
    """
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except OSError:
        mode = 0o644
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=target.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.chmod(temporary, mode)
            os.fsync(handle.fileno())
        temporary.replace(target)
    finally:
        if temporary is not None:
            # 公布结果已经决定。我们不能放弃
            # 的暂时性决不能被清理错误所取代。
            cleanup_failed_atomic_write(temporary)


@tool(parse_docstring=True)
def setup_agent(
    soul: str,
    description: str,
    runtime: Runtime,
    skills: list[str] | None = None,
) -> Command:
    """Setup the custom DeerFlow agent.

    Args:
        soul: Full SOUL.md content defining the agent's personality and behavior.
        description: One-line description of what the agent does.
        skills: Optional list of skill names this agent should use. None means use all enabled skills, empty list means no skills.
    """

    # 在触摸文件系统之前拒绝空/ 仅白空的灵魂。
    # 如果没有这个守卫，这个工具将快乐地坚持一个空 SOUL.md,
    # 并且仍然报告成功，这导致前端进入了"智能体所创建
    # 的"状态，以表示无法使用智能体 (issue #3549
    # ). 失败让模型重试而不是默地生产出被破坏的产物，并
    # 连同上游 agent_name 一起解决了全球默认问题。
    # SOUL.md 由被以空内容覆盖而来。
    if not soul or not soul.strip():
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content="Error: soul content is empty; refusing to create agent with an empty SOUL.md",
                        tool_call_id=runtime.tool_call_id,
                    )
                ]
            }
        )

    agent_name: str | None = runtime.context.get("agent_name") if runtime.context else None

    try:
        agent_name = validate_agent_name(agent_name)
        if agent_name:
            # 自定义智能体在目前用户的桶下(通过配
            # 置的商店——文件或db)被坚持，因此
            # 用户不同，不同的节点，解析相同的智能
            # 体。 设置是幂等，所以这是一个上调。
            user_id = resolve_runtime_user_id(runtime)
            config_data: dict = {"name": agent_name}
            store = get_agent_store()
            try:
                existing = store.get(agent_name, user_id=user_id)
            except FileNotFoundError:
                pass  # 第一个靴子没有用户授权的标签可以保存。
            else:
                if existing.knowledge_scope is not None:
                    config_data["knowledge_scope"] = canonicalize_knowledge_scope(existing.knowledge_scope)
                if existing.display_name is not None:
                    config_data["display_name"] = existing.display_name
            if description:
                config_data["description"] = description
            if skills is not None:
                config_data["skills"] = skills
            store.update(agent_name, config_data, soul, user_id=user_id)
        else:
            # 默认智能体(号 agent_name ):
            # SOUL.md 住在全球底目录上，它不是一个自定义代理记
            # 录，所以无论代理存储后端如何，它都保持基于文件的。
            paths = get_paths()
            paths.base_dir.mkdir(parents=True, exist_ok=True)
            _publish_text(paths.base_dir / SOUL_FILENAME, soul)

        logger.info(f"[agent_creator] Created agent '{agent_name}'")
        return Command(
            update={
                "created_agent_name": agent_name,
                "messages": [ToolMessage(content=f"Agent '{agent_name}' created successfully!", tool_call_id=runtime.tool_call_id)],
            }
        )

    except Exception as e:
        logger.error(f"[agent_creator] Failed to create agent '{agent_name}': {e}", exc_info=True)
        return Command(update={"messages": [ToolMessage(content=f"Error: {e}", tool_call_id=runtime.tool_call_id)]})
