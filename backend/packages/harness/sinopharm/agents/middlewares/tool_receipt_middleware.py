"""Stamp deterministic tool receipts and render the receipt ledger to the model.

Ordering contract (enforced by the build-time constraints in
``sinopharm.extensions.ordering.core_ordering_constraints``): this is the
outermost ``wrap_tool_call`` layer — Guardrail, SandboxAudit, ReadBeforeWrite,
and ToolProgress can short-circuit or rebuild results, and an inner receipt
layer would silently gap the ledger on those. Normal results still carry a
normalized ``deerflow_tool_meta`` status when stamped (ToolErrorHandling runs
on the inner return path); short-circuit messages either self-stamp the meta
or fall back to ``message.status`` in ``make_tool_receipt``.

The ledger injection mirrors DurableContextMiddleware: derived from the
in-flight messages on every model call, appended as a hidden HumanMessage,
never written back to state.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from sinopharm.agents.middlewares.message_utils import insert_after_leading_system_messages, is_genuine_user_message
from sinopharm.agents.middlewares.tool_receipt import (
    TOOL_RECEIPT_KEY,
    TOOL_RECEIPT_LEDGER_KEY,
    ToolReceipt,
    extract_tool_receipts,
    make_tool_receipt,
    render_tool_receipts_with_snapshot,
)

logger = logging.getLogger(__name__)

_RECEIPT_CONTEXT_KEY = "deerflow_tool_receipt_context"


class ToolReceiptMiddleware(AgentMiddleware[AgentState]):
    """Receipt layer: zero-LLM provenance for every tool call.

    render_mode: 'always' renders the ledger on every model call (subagent
    chains — citations are produced there; without the ledger the subagent
    cannot cite and Layer 1 goes inert). 'delegation_only' renders only when
    the message stream contains a completed subagent result (lead chain —
    the one place the lead needs citation context), avoiding the always-on
    token tax in ordinary conversation turns.
    """

    state_schema = AgentState

    def __init__(self, *, render_mode: str = "always") -> None:
        super().__init__()
        if render_mode not in {"always", "delegation_only"}:
            raise ValueError(f"Unknown render_mode: {render_mode}")
        self._render_mode = render_mode

    def _stamp_message(self, message: ToolMessage, request: ToolCallRequest) -> None:
        try:
            kwargs = dict(message.additional_kwargs or {})
            # 收件密钥是运行时拥有的:总是覆盖，永远不保留
            # 一个已存在的价值——一个工具否则可以伪造出自己
            # 的"证据",并把它作为运行时被标记出处提供。
            kwargs[TOOL_RECEIPT_KEY] = make_tool_receipt(request.tool_call, message)
            message.additional_kwargs = kwargs
        except Exception:
            # 绝不要阻碍工具的执行——但系统地打出戳出故障
            # 必须看得见，否则分类账会无声地被删除并被引用。
            logger.warning("Failed to stamp tool receipt", exc_info=True)

    def _stamp(self, result: ToolMessage | Command, request: ToolCallRequest) -> ToolMessage | Command:
        if isinstance(result, ToolMessage):
            self._stamp_message(result, request)
            return result

        update = result.update
        if not isinstance(update, dict):
            return result
        messages = update.get("messages", [])
        if isinstance(messages, ToolMessage):
            messages = [messages]
        if not isinstance(messages, (list, tuple)):
            return result

        tool_call_id = str(request.tool_call.get("id") or "")
        for message in messages:
            if isinstance(message, ToolMessage) and str(message.tool_call_id) == tool_call_id:
                self._stamp_message(message, request)
        return result

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        return self._stamp(handler(request), request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        return self._stamp(await handler(request), request)

    def _should_render(self, request: ModelRequest) -> bool:
        if self._render_mode == "always":
            return True
        # delegation_only: 仅在 a 时渲染子智能体正在处理结
        # 果(一项任务) ToolMessage 携带 subagent_status
        # 编号 additional_kwargs ——参见子剂
        # /.status_contract.py) 范围为当前轮值:只有最新
        # 的真实用户信息数之后才能发送信息，否则一个已完成的代表团将保留分类账
        # 复制到以后的普通转弯上并击败了象征的保存。
        # 没有真正的用户信息，就没有转弯边界 e.g.
        # 因此整个流都属于范围。
        messages = list(request.messages)
        latest_user_index = -1
        for index, message in enumerate(messages):
            if is_genuine_user_message(message):
                latest_user_index = index
        turn_messages = messages[latest_user_index + 1 :] if latest_user_index >= 0 else messages
        for message in turn_messages:
            if isinstance(message, ToolMessage) and (message.additional_kwargs or {}).get("subagent_status"):
                return True
        return False

    def _inject(self, request: ModelRequest, ledger: str) -> ModelRequest:
        if not ledger:
            return request
        ledger_message = HumanMessage(
            content=ledger,
            additional_kwargs={"hide_from_ui": True, _RECEIPT_CONTEXT_KEY: True},
        )
        messages = insert_after_leading_system_messages(list(request.messages), [ledger_message])
        return request.override(messages=messages)

    def _prepare_model_call(self, request: ModelRequest) -> tuple[ModelRequest, list[ToolReceipt] | None]:
        if not self._should_render(request):
            return request, None
        receipts = extract_tool_receipts(list(request.messages))
        ledger, rendered_receipts = render_tool_receipts_with_snapshot(receipts)
        return self._inject(request, ledger), rendered_receipts

    @staticmethod
    def _stamp_citing_ledger(result: ModelCallResult, receipts: list[ToolReceipt] | None) -> ModelCallResult:
        if receipts is None:
            return result
        if isinstance(result, AIMessage):
            messages = [result]
        else:
            response = getattr(result, "model_response", result)
            messages = getattr(response, "result", [])
        for message in messages:
            if not isinstance(message, AIMessage):
                continue
            kwargs = dict(message.additional_kwargs or {})
            # 运行时间属所有，而且总是被覆盖提供方，因
            # 此产出无法伪造分类账，从而无法核对其引用。
            kwargs[TOOL_RECEIPT_LEDGER_KEY] = [dict(receipt) for receipt in receipts]
            message.additional_kwargs = kwargs
        return result

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        prepared, receipts = self._prepare_model_call(request)
        return self._stamp_citing_ledger(handler(prepared), receipts)

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        prepared, receipts = self._prepare_model_call(request)
        return self._stamp_citing_ledger(await handler(prepared), receipts)
