"""渠道消息、澄清交互与回复格式。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from app.channels.commands import KNOWN_CHANNEL_COMMANDS
from app.channels.message_bus import (
    HUMAN_INPUT_REQUEST_METADATA_KEY,
    HUMAN_INPUT_RESPONSE_METADATA_KEY,
    PENDING_CLARIFICATION_METADATA_KEY,
    InboundMessage,
)
from app.channels.response_stream import (
    _is_hidden_human_control_message,
)
from sinopharm.utils.messages import ORIGINAL_USER_CONTENT_KEY

from .channel_context import _slim_metadata


def _extract_response_text(result: dict | list) -> str:
    """Extract the last AI message text from a LangGraph runs.wait result.

    ``runs.wait`` returns the final state dict which contains a ``messages``
    list.  Each message is a dict with at least ``type`` and ``content``.

    Handles special cases:
    - Regular AI text responses
    - Clarification interrupts (``ask_clarification`` tool messages)
    """
    if isinstance(result, list):
        messages = result
    elif isinstance(result, dict):
        messages = result.get("messages", [])
    else:
        return ""

    # 倒行走寻找可用的响应文本，但停留在上
    # 个人类消息上以避免从上个转弯返回文本。
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue

        msg_type = msg.get("type")

        # 停止最后的人类信息——任何在它之前的转折
        if msg_type == "human":
            if _is_hidden_human_control_message(msg):
                continue
            break

        # 检查 ask_clarification 的工具信件( 中断大小写)
        if msg_type == "tool" and msg.get("name") == "ask_clarification":
            content = msg.get("content", "")
            if isinstance(content, str) and content:
                return content

        # 有文本内容的正则消息 AI
        if msg_type == "ai":
            content = msg.get("content", "")
            if isinstance(content, str) and content:
                return content
            # 内容可以是内容块列表
            if isinstance(content, list):
                parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(block.get("text", ""))
                    elif isinstance(block, str):
                        parts.append(block)
                text = "".join(parts)
                if text:
                    return text
    return ""


def _messages_from_result(result: dict | list) -> list[Any]:
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        messages = result.get("messages", [])
        if isinstance(messages, list):
            return messages
    return []


def _current_turn_messages(result: dict | list) -> list[dict[str, Any]]:
    messages = _messages_from_result(result)
    current_turn: list[dict[str, Any]] = []
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("type") == "human":
            break
        current_turn.append(msg)
    current_turn.reverse()
    return current_turn


def _has_current_turn_clarification(result: dict | list) -> bool:
    """Return True only when the current turn's final result is clarification."""
    for msg in reversed(_current_turn_messages(result)):
        msg_type = msg.get("type")
        if msg_type == "tool":
            return msg.get("name") == "ask_clarification"
        if msg_type == "ai":
            content = msg.get("content")
            if isinstance(content, str):
                if content:
                    return False
            elif content:
                return False
            if msg.get("tool_calls"):
                return False
    return False


def _extract_human_input_payload(result: dict | list) -> dict[str, Any] | None:
    """Return the clarification's structured ``human_input`` payload, if present.

    The clarification middleware stashes it under the tool message's
    ``artifact.human_input``. Only the current turn's trailing clarification
    counts — a clarification answered earlier in the run must not leak into a
    later final outbound.
    """
    for msg in reversed(_current_turn_messages(result)):
        if msg.get("type") == "tool" and msg.get("name") == "ask_clarification":
            artifact = msg.get("artifact")
            if isinstance(artifact, dict):
                payload = artifact.get("human_input")
                if isinstance(payload, dict):
                    return payload
            return None
        if msg.get("type") == "ai":
            content = msg.get("content")
            if isinstance(content, str) and content:
                return None
            if msg.get("tool_calls"):
                return None
    return None


def _response_metadata_with_clarification(
    result: dict | list,
    base_metadata: dict[str, Any],
    *,
    pending_clarification: bool,
) -> dict[str, Any]:
    """``_response_metadata`` plus the clarification's structured payload.

    Channels that render richer clarification affordances (e.g. Feishu button
    cards) read the payload from metadata; channels that do not simply ignore it.
    """
    metadata = _response_metadata(base_metadata, pending_clarification=pending_clarification)
    if pending_clarification:
        payload = _extract_human_input_payload(result)
        if payload is not None:
            metadata[HUMAN_INPUT_REQUEST_METADATA_KEY] = payload
    return metadata


def _response_metadata(base_metadata: dict[str, Any], *, pending_clarification: bool = False) -> dict[str, Any]:
    metadata = _slim_metadata(base_metadata)
    if pending_clarification:
        metadata[PENDING_CLARIFICATION_METADATA_KEY] = True
    return metadata


def _thread_channel_metadata(msg: InboundMessage) -> dict[str, Any]:
    channel_source: dict[str, Any] = {
        "type": "im_channel",
        "provider": msg.channel_name,
        "chat_id": msg.chat_id,
    }
    if msg.topic_id:
        channel_source["topic_id"] = msg.topic_id
    if msg.thread_ts:
        channel_source["thread_ts"] = msg.thread_ts
    if msg.connection_id:
        channel_source["connection_id"] = msg.connection_id

    return {"channel_source": channel_source}


def _unknown_command_reply(command: str | None = None) -> str:
    available = " | ".join(sorted(KNOWN_CHANNEL_COMMANDS))
    if command:
        return f"Unknown command: /{command}. Available commands: {available}"
    return f"Unknown command. Available commands: {available}"


def _human_input_message_with_channel_response(
    content: str,
    *,
    metadata: Mapping[str, Any],
    original_content: str | None = None,
    files: list[dict[str, Any]] | None = None,
    message_id: str | None = None,
) -> dict[str, Any]:
    """``_human_input_message`` plus a channel-synthesized human-input answer.

    Card-driven channels (Feishu button clicks) carry the answer in inbound
    metadata; it must land on the human message's additional_kwargs for the
    Gateway's human_input protocol, hidden from transcripts like Web card
    replies.
    """
    message = _human_input_message(content, original_content=original_content, files=files, message_id=message_id)
    response = metadata.get(HUMAN_INPUT_RESPONSE_METADATA_KEY)
    if isinstance(response, Mapping):
        additional_kwargs = message.setdefault("additional_kwargs", {})
        additional_kwargs[HUMAN_INPUT_RESPONSE_METADATA_KEY] = dict(response)
        additional_kwargs["hide_from_ui"] = True
    return message


def _human_input_message(content: str, *, original_content: str | None = None, files: list[dict[str, Any]] | None = None, message_id: str | None = None) -> dict[str, Any]:
    # 所发送的网关记录运行输入，但 add_messages 在
    # 检查点中给一个无id消息提供了新鲜的uuid. 连接到运行的
    # 网络客户端重建了从两个副本中输入的输入，只能用id来匹配。
    # 密钥输入的信息通过其幂等性密钥产生的id.
    message: dict[str, Any] = {"id": message_id or str(uuid.uuid4()), "role": "human", "content": content}
    if original_content is not None and original_content != content or files:
        additional_kwargs: dict[str, Any] = {}
        if original_content is not None and original_content != content:
            additional_kwargs[ORIGINAL_USER_CONTENT_KEY] = original_content
        if files:
            additional_kwargs["files"] = files
        message["additional_kwargs"] = additional_kwargs
    return message
