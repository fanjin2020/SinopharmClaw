from .diff import compare_snapshots, get_changed_output_paths, get_changed_paths
from .recorder import capture_workspace_snapshot, record_workspace_changes
from .scanner import scan_workspace_roots
from .types import (
    WORKSPACE_CHANGES_EVENT_TYPE,
    WORKSPACE_CHANGES_METADATA_KEY,
    FileSnapshot,
    WorkspaceChangeLimits,
    WorkspaceChangeResult,
    WorkspaceChangeSummary,
    WorkspaceFileChange,
    WorkspaceRoot,
    WorkspaceSnapshot,
)

__all__ = [
    "WORKSPACE_CHANGES_EVENT_TYPE",
    "WORKSPACE_CHANGES_METADATA_KEY",
    "FileSnapshot",
    "WorkspaceChangeLimits",
    "WorkspaceChangeResult",
    "WorkspaceChangeSummary",
    "WorkspaceFileChange",
    "WorkspaceRoot",
    "WorkspaceSnapshot",
    "capture_workspace_snapshot",
    "compare_snapshots",
    "get_changed_output_paths",
    "get_changed_paths",
    "get_workspace_changes_response",
    "record_workspace_changes",
    "scan_workspace_roots",
]


def __getattr__(name: str):
    # `.api` 读取 `sinopharm.runtime.user_context`
    # 财务报告和审定财务报表以及 AUTO 发送器，导入该软件包运行
    # `sinopharm.runtime`输入的 `.runs` ->
    # `worker` - > 此软件包。 解析后， 它将这个软件包作为进程的第一个导
    # 入而可以导入， 而不是失败。 ImportError 却连自己的名字都没有
    if name == "get_workspace_changes_response":
        from .api import get_workspace_changes_response

        globals()[name] = get_workspace_changes_response
        return get_workspace_changes_response
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
