"""Private runtime context keys shared across Sinopharm runtime components."""

from collections.abc import Mapping
from typing import Final

CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: Final[str] = "__sinopharm_pre_run_message_ids"

# 服务器授权检查点元数据将实现状态与生成它的智能体政策相联，哨兵故意不是有效的定制智能体名称，因此缺失/无效的后遗症值不能与默认智能体相混淆，并意外授权记忆写作。
CHECKPOINT_AGENT_NAME_METADATA_KEY: Final[str] = "deerflow_agent_name"
DEFAULT_AGENT_NAME_METADATA_VALUE: Final[str] = "__default__"

# 服务器自控被封存的项目快照，在输入时解决一次(spec §7.1),持有
# ``{project_id, name, instructions, shelf, shelf_hash}``.
# 客户端永远不能提供它:它从两个运行配置的分节网关被跳出，被运行任务的工作进程的运行时间-文本合并拒绝。
PROJECT_CONTEXT_KEY: Final[str] = "__sinopharm_project_context"


def checkpoint_agent_binding_metadata(metadata: object) -> dict[str, str]:
    """Copy a checkpoint's server-authored agent binding for a state rewrite.

    Callers must pass persisted checkpoint metadata, never request metadata.
    Missing or malformed values remain unbound so memory writes fail closed.
    """
    if not isinstance(metadata, Mapping):
        return {}
    value = metadata.get(CHECKPOINT_AGENT_NAME_METADATA_KEY)
    if not isinstance(value, str) or not value:
        return {}
    return {CHECKPOINT_AGENT_NAME_METADATA_KEY: value}
