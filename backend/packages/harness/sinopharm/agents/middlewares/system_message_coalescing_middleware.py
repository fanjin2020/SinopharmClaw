"""Middleware to coalesce multiple SystemMessages into a single leading one.

Strict OpenAI-compatible backends (vLLM, SGLang, Qwen) and Anthropic reject
non-leading SystemMessages with errors like "System message must be at the
beginning" or "Received multiple non-consecutive system messages". The
official OpenAI API tolerates mid-conversation system messages, so the issue
only surfaces on strict backends.

Sinopharm's lead agent accumulates multiple SystemMessages because
DynamicContextMiddleware uses the ID-swap technique to replace the first or
last HumanMessage with a triplet whose first element is a SystemMessage
reminder (framework-owned date/metadata must not masquerade as user input,
per OWASP LLM01). On midnight crossings a second SystemMessage (date update)
is injected. create_agent holds the static system_prompt in the separate
``request.system_message`` field and only flattens it into the message list
inside the model-call handler (``[request.system_message, *messages]``).

This middleware runs in wrap_model_call — before the handler flattens the two
— and merges ``request.system_message`` plus every SystemMessage found in
``request.messages`` into a single leading SystemMessage emitted via the
``system_message`` field. It only touches the request payload; the persistent
conversation state (checkpoint) is unchanged, so middleware that scans history
by marker (e.g. is_dynamic_context_reminder) keeps working.

Note: Mirrors the per-request coalescing already done for Claude in
claude_provider._coalesce_system_messages but at a provider-agnostic layer so
every backend benefits from a single fix instead of per-provider patches.
"""

from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import SystemMessage
from sinopharm_extension_api import ContentKind, provenance_kwargs

from sinopharm.agents.middlewares.dynamic_context_middleware import is_dynamic_context_reminder


def _flatten_content(content) -> str:
    """Convert message content to a plain string, handling both str and list types.

    langchain messages support list-type content for multimodal (e.g.
    ``[{"type": "text", "text": "..."}]``). SystemMessages in Sinopharm are always
    plain strings, but this helper ensures robustness for any content shape.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(item["text"])
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _coalesce_request(request: ModelRequest) -> ModelRequest | None:
    """Merge ``request.system_message`` and in-``messages`` SystemMessages into one.

    On langchain >= 1.2.15 the static system prompt lives in the separate
    ``request.system_message`` field, not in ``request.messages``. The model-call
    handler flattens them at the very last moment (``[system_message, *messages]``),
    so a middleware that only scans ``messages`` cannot see the prompt and ends up
    a no-op. This helper inspects both sources, merges every SystemMessage into a
    single entry, and emits the result via ``system_message`` so the handler still
    prepends it correctly.

    Returns None when no SystemMessages live inside ``messages`` — in that case
    ``system_message`` (if set) is already the sole leading system block and the
    request can pass through with zero mutation, preserving prefix-cache hits.
    """
    in_msg_systems = [m for m in request.messages if isinstance(m, SystemMessage)]
    if not in_msg_systems:
        return None

    # 合并 system_message (如果有)+所有内涵 SystemMessages.
    parts: list[SystemMessage] = []
    if request.system_message is not None:
        parts.append(request.system_message)
    parts.extend(in_msg_systems)

    # 重复 dynamic_context_reminder
    # SystemMessages:只保留上一个(最近的
    # 日期),删除先前的提醒。午夜过境时，合并的内容将包含
    # 两个相邻的相矛盾的 < current_date >
    # 块，没有时间锚-原先分离它们的中间转弯在接合后消失。
    # 只能看最新日期而不是它必须猜到的呆板日期
    # ignore.
    reminder_indices = [i for i, p in enumerate(parts) if is_dynamic_context_reminder(p)]
    if len(reminder_indices) > 1:
        keep_last = reminder_indices[-1]
        parts = [p for i, p in enumerate(parts) if i not in reminder_indices[:-1] or i == keep_last]

    # 保留第一个 SystemMessage 的id(典型的为静态
    # system_prompt ),因此下游消费者在主系统消息id上按键时不
    # 会受到影响。 合并 additional_kwargs 来自所有部
    # 分的counters hide_from_ui /
    # dynamic_context_reminder 等标记，从提醒中保留到接合块上。
    first = parts[0]
    merged_kwargs: dict = {}
    for p in parts:
        merged_kwargs.update(p.additional_kwargs or {})
    merged_kwargs.update(provenance_kwargs(ContentKind.MIDDLEWARE_INJECTION, "system_coalescing"))
    merged = SystemMessage(
        content="\n\n".join(_flatten_content(p.content) for p in parts),
        id=first.id,
        additional_kwargs=merged_kwargs,
    )

    non_system = [m for m in request.messages if not isinstance(m, SystemMessage)]
    return request.override(system_message=merged, messages=non_system)


class SystemMessageCoalescingMiddleware(AgentMiddleware[AgentState]):
    """Merge all SystemMessages into a single leading SystemMessage.

    Uses wrap_model_call (not before_agent) so the merge runs on the final
    request payload — where ``system_message`` and ``messages`` are still
    separate fields — and never touches the persisted state["messages"]. This
    keeps the checkpoint structure intact for every consumer that scans history
    (memory builder, journal, summarization, dynamic-context detection).
    """

    def release_policy_parameters(self) -> dict[str, object]:
        # 没有构造参数:下面的合并策略和提醒-dedup
        # 规则是中件的全部行为，所以它们就是政策。
        return {
            "strategy": "merge_leading_system_message",
            "dynamic_context_reminder_dedup": "keep_last",
        }

    @staticmethod
    def _maybe_coalesce(request: ModelRequest) -> ModelRequest:
        coalesced = _coalesce_request(request)
        if coalesced is None:
            return request
        return coalesced

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        return handler(self._maybe_coalesce(request))

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        return await handler(self._maybe_coalesce(request))
