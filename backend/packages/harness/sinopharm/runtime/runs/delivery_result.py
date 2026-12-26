"""只根据快照和展示记录计算交付结果，不发起运行或写入检查点。"""

from __future__ import annotations

from typing import Any

from sinopharm.workspace_changes.types import WorkspaceSnapshot

_DELIVERY_INCOMPLETE_ERROR = "Artifact delivery incomplete: no produced output artifact was presented"
_RECURSION_CAPPED_LISTED_OUTPUTS = 5


def _recursion_capped_message(recursion_limit: object, delivery_content: dict[str, Any] | None, *, locale: str | None = None) -> str:
    """步数耗尽时指出已生成但尚未展示的文件，保留原有中英文提示。"""
    has_limit = isinstance(recursion_limit, int) and not isinstance(recursion_limit, bool)
    content = delivery_content or {}
    presented = set(content.get("matched_paths") or [])
    unpresented = [path for path in content.get("produced_paths") or [] if path not in presented]
    if locale == "zh-CN":
        limit = f"（{recursion_limit} 步）" if has_limit else ""
        message = f"已达到最大执行步数{limit}，本轮提前结束。"
        if unpresented:
            listed = "、".join(unpresented[:_RECURSION_CAPPED_LISTED_OUTPUTS])
            message += f"已生成但尚未展示的文件：{listed}。"
        return f"{message}可在「设置 → 运行限制」调整后继续。"
    limit = f" (recursion_limit={recursion_limit})" if has_limit else ""
    message = f"The run stopped at its step limit{limit} before finishing."
    if unpresented:
        listed = ", ".join(unpresented[:_RECURSION_CAPPED_LISTED_OUTPUTS])
        more = len(unpresented) - _RECURSION_CAPPED_LISTED_OUTPUTS
        message += f" Created but not presented: {listed}{f' and {more} more' if more > 0 else ''}."
    return f"{message} Send a message to continue."


def _empty_delivery_content() -> dict[str, Any]:
    return {"presented": 0, "paths": [], "by_tool": {}}


def _presented_path_covers_output(presented_path: str, produced_path: str) -> bool:
    presented_path = presented_path.rstrip("/")
    return bool(presented_path) and (produced_path == presented_path or produced_path.startswith(f"{presented_path}/"))


def _delivery_content_with_outputs(
    content: dict[str, Any],
    produced_paths: list[str],
    *,
    pre_run_snapshot: WorkspaceSnapshot | None = None,
) -> dict[str, Any]:
    """核对产物和已展示路径。初始快照被截断时单独说明核对受限。"""
    if not produced_paths:
        if pre_run_snapshot is not None and pre_run_snapshot.truncated:
            return {**content, "verification_skipped": "truncated_pre_run_snapshot"}
        return content

    presented_paths = content.get("by_tool", {}).get("present_files", [])
    matched_paths = [produced_path for produced_path in produced_paths if any(_presented_path_covers_output(presented_path, produced_path) for presented_path in presented_paths)]
    satisfied = bool(matched_paths)
    return {
        **content,
        "verification": {
            "source": "outputs_changed",
            "requirement": "present_files_matches_produced_output",
        },
        "produced_paths": produced_paths,
        "presented_paths": presented_paths,
        "matched_paths": matched_paths,
        "stage": "presented" if satisfied else ("mismatched" if presented_paths else "not_started"),
        "satisfied": satisfied,
    }


def _delivery_error(content: dict[str, Any]) -> str | None:
    """有新增输出但没有展示相应文件时，标记交付未完成。"""
    if not content.get("produced_paths") or content.get("satisfied") is True:
        return None
    return _DELIVERY_INCOMPLETE_ERROR
