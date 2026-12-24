"""网关输入边界。清理客户端提交的服务端标记，再规范化消息、目标和持久化请求。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sinopharm_extension_api import PROVENANCE_KEYS
from fastapi import HTTPException
from langchain_core.messages import BaseMessage, ChatMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import convert_to_messages

from sinopharm.agents.human_input import read_human_input_response
from sinopharm.agents.middlewares.dynamic_context_middleware import _DYNAMIC_CONTEXT_REMINDER_KEY, _REMINDER_DATE_KEY
from sinopharm.agents.middlewares.message_utils import _SUMMARY_MESSAGE_NAME
from sinopharm.agents.middlewares.skill_usage import SKILL_USAGE_KEY, SKILL_USAGES_KEY
from sinopharm.agents.middlewares.tool_output_budget_middleware import TOOL_OUTPUT_BLOB_KEY
from sinopharm.agents.middlewares.tool_receipt import TOOL_RECEIPT_KEY, TOOL_RECEIPT_LEDGER_KEY
from sinopharm.agents.middlewares.tool_transform_meta import TOOL_TRANSFORMS_KEY
from sinopharm.agents.middlewares.view_image_middleware import _IMAGE_CONTEXT_MESSAGE_MARKER_KEY
from sinopharm.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY
from sinopharm.projects.context import PROJECT_CONTEXT_MESSAGE_MARKER
from sinopharm.runtime.events.message_identity import MESSAGE_SEQ_KEY
from sinopharm.subagents.status_contract import SUBAGENT_ACCEPTANCE_VERDICT_KEY, SUBAGENT_RECEIPT_VERDICT_KEY, SUBAGENT_TOOL_RECEIPTS_KEY
from sinopharm.utils.goal_objective import normalize_goal_objective
from sinopharm.utils.messages import ORIGINAL_USER_CONTENT_KEY, UNTRUSTED_INPUT_KEY

# 定时任务来源的键名需和前端展示协议及 scheduled_goal_notes_contract.json 保持一致。
SCHEDULED_ORIGIN_KEY = "deerflow_scheduled_origin"

_SERVER_OWNED_MESSAGE_METADATA_KEYS = (
    frozenset(
        {
            # 仅由内部调度器写入定时任务来源。
            SCHEDULED_ORIGIN_KEY,
            _DYNAMIC_CONTEXT_REMINDER_KEY,
            _REMINDER_DATE_KEY,
            _IMAGE_CONTEXT_MESSAGE_MARKER_KEY,
            KNOWLEDGE_SCOPE_RUNTIME_KEY,
            TOOL_RECEIPT_KEY,
            TOOL_RECEIPT_LEDGER_KEY,
            TOOL_OUTPUT_BLOB_KEY,
            TOOL_TRANSFORMS_KEY,
            SKILL_USAGE_KEY,
            SKILL_USAGES_KEY,
            # 消息序列号只用于展示顺序，禁止客户端把它写回检查点。
            MESSAGE_SEQ_KEY,
            # 项目上下文由运行时按权限注入，忽略客户端自带的标记。
            PROJECT_CONTEXT_MESSAGE_MARKER,
            SUBAGENT_TOOL_RECEIPTS_KEY,
            SUBAGENT_RECEIPT_VERDICT_KEY,
            SUBAGENT_ACCEPTANCE_VERDICT_KEY,
            UNTRUSTED_INPUT_KEY,
        }
    )
    | PROVENANCE_KEYS
)

# 先核实角色和来源，再将外部消息交给输入过滤器。


def _skips_input_guardrail(additional_kwargs: dict[str, Any], name: Any) -> bool:
    """判断消息标记是否会让输入过滤器跳过该消息。判定方式与运行时的真实用户消息检查一致。"""
    if name == _SUMMARY_MESSAGE_NAME:
        return True
    return bool(additional_kwargs.get("hide_from_ui")) and read_human_input_response(additional_kwargs) is None


def _mark_untrusted_framework_markers(additional_kwargs: dict[str, Any], name: Any) -> dict[str, Any]:
    """保留界面隐藏和摘要名称等显示信息，给外部提交的此类消息补上不可信标记，确保执行输入过滤。"""
    if not _skips_input_guardrail(additional_kwargs, name):
        return additional_kwargs
    return {**additional_kwargs, UNTRUSTED_INPUT_KEY: True}


def _is_human_message_like(message: Any) -> bool:
    """识别用户角色，兼容原始字典和已经转换的消息对象。"""
    if isinstance(message, BaseMessage):
        return isinstance(message, HumanMessage)
    if isinstance(message, dict):
        return (message.get("type") or message.get("role")) in {"human", "user"}
    return False


def _strip_external_message_metadata(message: Any) -> Any:
    """清除外部消息中的来源、回执、知识范围及工具输出等服务端字段，并清理嵌套的来源附件。"""
    if not isinstance(message, BaseMessage):
        return message
    additional_kwargs = dict(message.additional_kwargs)
    additional_kwargs.pop(ORIGINAL_USER_CONTENT_KEY, None)
    for key in _SERVER_OWNED_MESSAGE_METADATA_KEYS:
        additional_kwargs.pop(key, None)
    from sinopharm.knowledge.sources import strip_source_artifact

    artifact = getattr(message, "artifact", None)
    clean_artifact = strip_source_artifact(artifact)
    if _is_human_message_like(message):
        additional_kwargs = _mark_untrusted_framework_markers(additional_kwargs, message.name)
    if additional_kwargs == message.additional_kwargs and clean_artifact is artifact:
        return message
    update = {"additional_kwargs": additional_kwargs}
    if clean_artifact is not artifact:
        update["artifact"] = clean_artifact
    return message.model_copy(update=update)


def _strip_external_metadata_from_message_like(item: Any) -> Any:
    """清理状态中其他位置的消息对象和字典，避免绕过 messages 列表的清理过程。"""
    if isinstance(item, BaseMessage):
        return _strip_external_message_metadata(item)
    if not isinstance(item, dict):
        return item
    from sinopharm.knowledge.sources import strip_source_artifact

    artifact = item.get("artifact")
    clean_artifact = strip_source_artifact(artifact)
    if clean_artifact is not artifact:
        item = {**item, "artifact": clean_artifact}
    # 缺失或格式不对的附加字段按空字典检查。转换为消息对象时仍需识别假冒的内部摘要。
    source_kwargs = item.get("additional_kwargs")
    source_kwargs = source_kwargs if isinstance(source_kwargs, dict) else {}
    additional_kwargs = {key: value for key, value in source_kwargs.items() if key not in _SERVER_OWNED_MESSAGE_METADATA_KEYS and key != ORIGINAL_USER_CONTENT_KEY}
    if _is_human_message_like(item):
        additional_kwargs = _mark_untrusted_framework_markers(additional_kwargs, item.get("name"))
    if additional_kwargs == source_kwargs:
        # 无需清理时保留原始结构，避免给普通字典新增空字段。
        return item
    return {**item, "additional_kwargs": additional_kwargs}


# 委派结果只信任服务端写入的执行证据。客户端提交的同名字段不能作为任务已完成的依据。
_SERVER_OWNED_DELEGATION_VERDICT_KEYS = frozenset({"receipt_verdict", "acceptance_verdict"})


def _strip_external_delegation_verdict(entry: Any) -> Any:
    """仅删除委派记录中由运行时产生的判定结果，保留调用方可提交的业务字段。"""
    if isinstance(entry, dict) and _SERVER_OWNED_DELEGATION_VERDICT_KEYS & entry.keys():
        return {key: value for key, value in entry.items() if key not in _SERVER_OWNED_DELEGATION_VERDICT_KEYS}
    return entry


def _normalize_input_messages(
    value: Any,
    *,
    location: str,
    trusted_internal: bool = False,
) -> list[BaseMessage]:
    """逐条转换并校验真实的消息角色。报错只包含位置，避免把原文写入错误响应。"""
    messages = value if isinstance(value, list) else [value]
    converted: list[BaseMessage] = []
    for index, item in enumerate(messages):
        try:
            message = convert_to_messages([item])[0]
        except (ValueError, TypeError, NotImplementedError, KeyError, AttributeError) as exc:
            # LangChain 的异常可能包含整条原始消息。验证失败时只返回固定提示，避免把用户输入写入错误详情。
            raise HTTPException(
                status_code=400,
                detail=f"Invalid message at {location}[{index}]",
            ) from exc
        if not trusted_internal:
            if isinstance(message, SystemMessage) or (isinstance(message, ChatMessage) and message.role.strip().lower() in {"system", "developer"}):
                raise HTTPException(
                    status_code=400,
                    detail=(f"External system/developer messages are not allowed at {location}[{index}]"),
                )
            message = _strip_external_message_metadata(message)
        converted.append(message)
    return converted


# 以下状态只能由服务端写入。例如 goal_outcome 表示目标已经完成，客户端不能据此自行结束任务。
SERVER_OWNED_STATE_CHANNELS = frozenset({"sandbox", "thread_data", "viewed_images", "goal_outcome"})


def _normalize_external_goal(value: Any, *, location: str) -> dict[str, Any] | None:
    """验证外部目标包含有效文本，保留其余允许的目标状态。"""
    if value is None:
        return None
    if not isinstance(value, Mapping) or not isinstance(value.get("objective"), str):
        raise HTTPException(status_code=400, detail=f"{location} must be an object with a string objective")
    if "__overwrite__" in value or value.get("type") == "__overwrite__":
        raise HTTPException(status_code=400, detail=f"{location} cannot contain an Overwrite marker")
    try:
        objective = normalize_goal_objective(value["objective"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{location}: {exc}") from None
    for field in ("continuation_count", "max_continuations", "no_progress_count", "max_no_progress_continuations"):
        if field in value and (type(value[field]) is not int or value[field] < 0):
            raise HTTPException(status_code=400, detail=f"{location}.{field} must be a non-negative integer")
    return {**value, "objective": objective}


def strip_server_owned_state_metadata(values: Mapping[str, Any]) -> dict[str, Any]:
    """在写入检查点前检查状态。拒绝仅限服务端更新的字段，清理消息、委派记录与外部目标。"""
    rejected = SERVER_OWNED_STATE_CHANNELS.intersection(values)
    if rejected:
        raise HTTPException(
            status_code=400,
            detail=f"External {sorted(rejected)[0]} state is not allowed",
        )

    stripped: dict[str, Any] = {}
    for channel, value in values.items():
        if channel == "goal":
            stripped[channel] = _strip_external_metadata_from_message_like(_normalize_external_goal(value, location="values.goal"))
        elif channel == "messages" and value is not None:
            stripped[channel] = _normalize_input_messages(value, location="values.messages")
        elif channel == "delegations" and isinstance(value, list):
            stripped[channel] = [_strip_external_delegation_verdict(item) for item in value]
        elif isinstance(value, list):
            stripped[channel] = [_strip_external_metadata_from_message_like(item) for item in value]
        else:
            stripped[channel] = _strip_external_metadata_from_message_like(value)
    return stripped


def normalize_input(raw_input: dict[str, Any] | None, *, trusted_internal: bool = False) -> dict[str, Any]:
    """将网关请求转换为图运行需要的状态，保留附件和合法消息角色。

    外部账号即使具有管理权限，也不能写入系统消息、工具回执、知识范围、沙箱状态和目标完成标记。
    界面隐藏标志仍用于展示，但不能据此跳过输入检查。内部渠道只有在身份验证通过后才能保留运行标记。
    单条消息结构错误时返回 HTTP 400 和对应下标，不向调用方回显消息内容。
    """
    if raw_input is None:
        return {}
    if not trusted_internal:
        rejected = SERVER_OWNED_STATE_CHANNELS.intersection(raw_input)
        if rejected:
            raise HTTPException(
                status_code=400,
                detail=f"External {sorted(rejected)[0]} state is not allowed",
            )
    result = raw_input
    messages = raw_input.get("messages")
    if messages is not None:
        converted = _normalize_input_messages(messages, location="input.messages", trusted_internal=trusted_internal)
        result = {**raw_input, "messages": converted}
    if not trusted_internal:
        delegations = result.get("delegations")
        if isinstance(delegations, list):
            cleaned = [_strip_external_delegation_verdict(entry) for entry in delegations]
            if cleaned != delegations:
                result = {**result, "delegations": cleaned}
        # 目标合并器忽略空值。只有实际提供了目标时才校验其内容。
        if result.get("goal") is not None:
            result = {**result, "goal": _normalize_external_goal(result["goal"], location="input.goal"), "goal_outcome": None}
    return result


def _assign_missing_run_input_message_ids(graph_input: dict[str, Any], *, thread_id: str, idempotency_key: str | None) -> dict[str, Any]:
    """在记录和执行前一次性补齐消息 ID，让运行记录与运行时引用同一条消息。"""
    messages = graph_input.get("messages")
    if not isinstance(messages, list):
        return graph_input

    used_ids = {message.id for message in messages if isinstance(message, BaseMessage) and message.id}
    assigned = []
    changed = False
    for index, message in enumerate(messages):
        if not isinstance(message, BaseMessage) or message.id:
            assigned.append(message)
            continue
        attempt = 0
        while True:
            if idempotency_key is None:
                message_id = str(uuid.uuid4())
            else:
                name = f"deerflow:run-input:{thread_id}:{idempotency_key}:{index}:{attempt}"
                message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, name))
            if message_id not in used_ids:
                break
            attempt += 1
        used_ids.add(message_id)
        assigned.append(message.model_copy(update={"id": message_id}))
        changed = True
    return {**graph_input, "messages": assigned} if changed else graph_input


def _canonical_run_record_input(
    raw_input: dict[str, Any] | None,
    graph_input: object,
) -> dict[str, Any] | None:
    """将已通过准入检查的消息转换为可持久化结构，保证历史重放与本轮实际输入一致。"""
    if not isinstance(graph_input, dict):
        return raw_input
    canonical = dict(raw_input or {})
    messages = graph_input.get("messages")
    if isinstance(messages, list):
        canonical["messages"] = [message.model_dump(mode="json") if isinstance(message, BaseMessage) else message for message in messages]
    return canonical
