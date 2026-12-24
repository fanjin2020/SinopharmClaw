"""消息渠道的流式文本合并和附件提取。只解析消息内容，不维护会话或执行网络请求。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sinopharm.agents.human_input import read_human_input_response


def _extract_text_content(content: Any) -> str:
    """从字符串或分块内容中提取可展示文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
                else:
                    nested = block.get("content")
                    if isinstance(nested, str):
                        parts.append(nested)
        return "".join(parts)
    if isinstance(content, Mapping):
        for key in ("text", "content"):
            value = content.get(key)
            if isinstance(value, str):
                return value
    return ""


def _merge_stream_text(existing: str, chunk: str) -> str:
    """将本次增量或累积内容合并为最新的消息快照。"""
    if not chunk:
        return existing
    if not existing:
        return chunk
    # 内容严格扩展了已有文本时，将其视为累积快照。
    if len(chunk) > len(existing) and chunk.startswith(existing):
        return chunk
    # 其余内容按增量追加。连续出现相同的字或词仍要保留，不能按后缀去重。
    return existing + chunk


def _extract_stream_message_id(payload: Any, metadata: Any) -> str | None:
    """从流事件中提取助手消息标识，无可用标识时返回空值。"""
    candidates = [payload, metadata]
    if isinstance(payload, Mapping):
        candidates.append(payload.get("kwargs"))

    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        for key in ("id", "message_id"):
            value = candidate.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _stream_payload_type(payload: Mapping[str, Any]) -> str:
    """识别消息元组中载荷的类型，兼容对象属性与序列化字典。"""
    raw_type = payload.get("type")
    if isinstance(raw_type, str) and raw_type and raw_type != "constructor":
        return raw_type
    kwargs = payload.get("kwargs")
    if isinstance(kwargs, Mapping):
        nested = kwargs.get("type")
        if isinstance(nested, str) and nested:
            return nested
    lc_path = payload.get("id")
    if isinstance(lc_path, (list, tuple)) and lc_path:
        tail = lc_path[-1]
        if isinstance(tail, str) and tail:
            return tail
    return raw_type if isinstance(raw_type, str) else ""


def _is_assistant_stream_type(payload_type: str) -> bool:
    """只按助手消息的类型前缀判断，避免把名称中偶然包含 ai 的其他事件展示给用户。"""
    normalized = payload_type.strip().lower()
    return normalized.startswith(("ai", "assistant"))


def _accumulate_stream_text(
    buffers: dict[str, str],
    current_message_id: str | None,
    event_data: Any,
) -> tuple[str | None, str | None]:
    """按消息标识分别累积助手回复，过滤用户上下文、系统内容和工具过程，返回当前可展示的最新文本。"""
    payload = event_data
    metadata: Any = None
    if isinstance(event_data, (list, tuple)):
        if event_data:
            payload = event_data[0]
        if len(event_data) > 1:
            metadata = event_data[1]

    if not isinstance(payload, Mapping):
        return None, current_message_id

    if not _is_assistant_stream_type(_stream_payload_type(payload)):
        return None, current_message_id

    text = _extract_text_content(payload.get("content"))
    if not text and isinstance(payload.get("kwargs"), Mapping):
        text = _extract_text_content(payload["kwargs"].get("content"))
    if not text:
        return None, current_message_id

    message_id = _extract_stream_message_id(payload, metadata) or current_message_id or "__default__"
    buffers[message_id] = _merge_stream_text(buffers.get(message_id, ""), text)
    return buffers[message_id], message_id


def _extract_artifacts(result: dict | list) -> list[str]:
    """从本轮助手消息中提取附件，上一轮已展示的文件不会再次发送。"""
    if isinstance(result, list):
        messages = result
    elif isinstance(result, dict):
        messages = result.get("messages", [])
    else:
        return []

    artifacts: list[str] = []
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        # 遇到最近一条真实用户消息时结束本轮回溯。
        if msg.get("type") == "human":
            if _is_hidden_human_control_message(msg):
                continue
            break
        # 从助手调用的文件展示工具中收集本轮附件。
        if msg.get("type") == "ai":
            for tc in msg.get("tool_calls", []):
                if isinstance(tc, dict) and tc.get("name") == "present_files":
                    args = tc.get("args", {})
                    paths = args.get("filepaths", [])
                    if isinstance(paths, list):
                        artifacts.extend(p for p in paths if isinstance(p, str))
    return artifacts


def _is_hidden_human_control_message(msg: Mapping[str, Any]) -> bool:
    """区分隐藏的系统控制消息和用户对澄清请求的真实回答。"""
    if msg.get("type") != "human":
        return False

    additional_kwargs = msg.get("additional_kwargs")
    if not isinstance(additional_kwargs, Mapping):
        return False

    return additional_kwargs.get("hide_from_ui") is True and read_human_input_response(additional_kwargs) is None


def _format_artifact_text(artifacts: list[str]) -> str:
    """按文件数量生成附件提示，仅显示文件名。"""
    import posixpath

    filenames = [posixpath.basename(p) for p in artifacts]
    if len(filenames) == 1:
        return f"Created File: 📎 {filenames[0]}"
    return "Created Files: 📎 " + "、".join(filenames)
