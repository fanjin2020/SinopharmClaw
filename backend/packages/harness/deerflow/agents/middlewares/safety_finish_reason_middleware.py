"""Repair AIMessages the provider safety-terminated so they are neither
executed nor persisted empty.

Background — see issues bytedance/deer-flow#3028 (truncated tool calls) and
#4393 (empty response poisons the thread).

Some providers (OpenAI ``finish_reason='content_filter'``, Anthropic
``stop_reason='refusal'``, Gemini ``finish_reason='SAFETY'`` ...) can stop
generation mid-stream while still returning partially-formed ``tool_calls``.
LangChain's tool router treats any AIMessage with a non-empty ``tool_calls``
field as "go execute these", so half-truncated arguments — e.g. a markdown
``write_file`` that stops in the middle of a sentence — get dispatched as if
they were complete. The agent then sees the truncated file, tries to fix it,
gets filtered again, and loops.

This middleware sits at ``after_model`` and gates that behaviour: when a
configured ``SafetyTerminationDetector`` fires it either

* strips the AIMessage's tool calls (both structured and raw provider
  payloads) when it carries any — the truncated-tool-call case (#3028), or
* backfills a user-facing explanation when the message is otherwise blank
  (no tool calls, no visible content) — the empty-response case (#4393),
  where the empty assistant message would otherwise be persisted and then
  rejected by strict OpenAI-compatible providers on every following request
  ("message ... with role 'assistant' must not be empty"), stranding the
  whole thread until a new chat is started.

A safety-terminated message that carries visible text but no tool calls is
left untouched so its partial answer still reaches the user. Either way we
append the explanation and stash observability fields in
``additional_kwargs.safety_termination`` so logs, traces, and SSE consumers
can see what happened.

Hook choice: ``after_model`` (not ``wrap_model_call``) because the response
is a *normal* return — not an exception — and we want to participate in the
same after-model chain as ``LoopDetectionMiddleware``, with which we share
the same tool-call-suppression mechanic but a different trigger.

Placement: register *after* ``LoopDetectionMiddleware`` in the middleware
list. LangChain factory wires ``after_model`` edges in reverse list order
(``langchain/agents/factory.py:add_edge("model", middleware_w_after_model[-1])``,
then walks ``range(len-1, 0, -1)``), so the *last* registered middleware is
the *first* to observe the model output. Registering Safety after Loop
means Safety sees the raw response first, clears tool calls if it fires,
and Loop then accounts against the cleaned message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage
from langgraph.errors import GraphBubbleUp
from langgraph.runtime import Runtime

from deerflow.agents.middlewares.safety_termination_detectors import (
    SafetyTermination,
    SafetyTerminationDetector,
    default_detectors,
)
from deerflow.agents.middlewares.tool_call_metadata import clone_ai_message_with_tool_calls
from deerflow.runtime.events.catalog import MIDDLEWARE_SAFETY_TERMINATION_TAG
from deerflow.utils.custom_events import aemit_custom_event, emit_custom_event
from deerflow.utils.messages import message_content_to_text

if TYPE_CHECKING:
    from deerflow.config.safety_finish_reason_config import SafetyFinishReasonConfig

logger = logging.getLogger(__name__)


_USER_FACING_MESSAGE = (
    "The model provider stopped this response with a safety-related signal "
    "({reason_field}={reason_value!r}, detector={detector!r}). Any tool "
    "calls produced in this turn were suppressed because their arguments "
    "may be truncated and unsafe to execute. Please rephrase the request "
    "or ask for a narrower output."
)

# 当安全终止时使用，编号工具调用 *和* 无内容:
# 信息被改写，以免它被空地坚持(见#4393)
# ,因此它决不能声称任何工具调用被压制。
_USER_FACING_EMPTY_MESSAGE = "The model provider stopped this response with a safety-related signal ({reason_field}={reason_value!r}, detector={detector!r}) and returned no content. Please rephrase your request or start a new conversation."


@dataclass(frozen=True)
class _SafetyIntervention:
    update: dict
    termination: SafetyTermination
    suppressed_names: list[str]
    message: AIMessage
    tool_calls: list[dict]


class SafetyFinishReasonMiddleware(AgentMiddleware[AgentState]):
    """Repair AIMessages flagged by a SafetyTerminationDetector: strip tool
    calls, or backfill an explanation when the message is otherwise empty."""

    def __init__(self, detectors: list[SafetyTerminationDetector] | None = None) -> None:
        super().__init__()
        # 复制了这些调用器的突变之后建筑不会泄露给我们。
        self._detectors: list[SafetyTerminationDetector] = list(detectors) if detectors else default_detectors()

    def release_policy_parameters(self) -> dict[str, object]:
        detectors: list[dict[str, object]] = []
        for detector in self._detectors:
            detector_type = type(detector)
            parameters: dict[str, object] = {}
            for field_name in ("_finish_reasons", "_stop_reasons"):
                value = getattr(detector, field_name, None)
                if value is not None:
                    # 已冻结的集不是 JSON - 可序列化。 工程为排序列表。
                    parameters[field_name.removeprefix("_")] = sorted(value)
            descriptor: dict[str, object] = {
                "class": f"{detector_type.__module__}.{detector_type.__qualname__}",
                "name": str(getattr(detector, "name", detector_type.__name__)),
            }
            if parameters:
                descriptor["parameters"] = parameters
            detectors.append(descriptor)
        return {
            "action": "suppress_tool_calls",
            "detectors": detectors,
        }

    @classmethod
    def from_config(cls, config: SafetyFinishReasonConfig) -> SafetyFinishReasonMiddleware:
        """Construct from validated Pydantic config, honouring the
        reflection-loaded detector list when provided.

        An explicit empty list is intentionally rejected — it would silently
        disable detection while leaving the middleware in the chain, which
        is the worst of both worlds. Use ``enabled: false`` instead.
        """
        if config.detectors is None:
            return cls()

        if not config.detectors:
            raise ValueError("safety_finish_reason.detectors must be omitted (use built-ins) or contain at least one entry; use enabled=false to disable the middleware entirely.")

        from deerflow.reflection import resolve_variable

        detectors: list[SafetyTerminationDetector] = []
        for entry in config.detectors:
            detector_cls = resolve_variable(entry.use)
            kwargs = dict(entry.config) if entry.config else {}
            detector = detector_cls(**kwargs)
            if not isinstance(detector, SafetyTerminationDetector):
                raise TypeError(f"{entry.use} did not produce a SafetyTerminationDetector (got {type(detector).__name__}); ensure it has a `name` attribute and a `detect(message)` method")
            detectors.append(detector)
        return cls(detectors=detectors)

    # ----- 检测 -----

    def _detect(self, message: AIMessage) -> SafetyTermination | None:
        for detector in self._detectors:
            try:
                hit = detector.detect(message)
            except Exception:  # noqa: BLE001 - never let a buggy detector break the agent run
                logger.exception("SafetyTerminationDetector %r raised; treating as no-match", getattr(detector, "name", type(detector).__name__))
                continue
            if hit is not None:
                return hit
        return None

    # -- -- -- 信息重写 -- -- -- —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— —— ——

    @staticmethod
    def _append_user_message(content: object, text: str) -> str | list:
        """Append a plain-text explanation to AIMessage content.

        Mirrors ``LoopDetectionMiddleware._append_text`` so list-content
        responses (Anthropic thinking blocks, vLLM reasoning splits) keep
        their structure instead of being string-coerced into a TypeError.
        """
        if content is None or content == "":
            return text
        if isinstance(content, list):
            return [*content, {"type": "text", "text": f"\n\n{text}"}]
        if isinstance(content, str):
            return content + f"\n\n{text}"
        return str(content) + f"\n\n{text}"

    def _build_suppressed_message(
        self,
        message: AIMessage,
        termination: SafetyTermination,
    ) -> AIMessage:
        tool_calls = [*(message.tool_calls or []), *(message.invalid_tool_calls or [])]
        suppressed_names = [tc.get("name") or "unknown" for tc in tool_calls]
        template = _USER_FACING_MESSAGE if tool_calls else _USER_FACING_EMPTY_MESSAGE
        explanation = template.format(
            reason_field=termination.reason_field,
            reason_value=termination.reason_value,
            detector=termination.detector,
        )
        new_content = self._append_user_message(message.content, explanation)

        # clone_ai_message_with_tool_calls 手柄结构
        # tool_calls,生 additional_kwargs.
        # tool_calls, function_call,和提供方工具调用内容块在一镜头。
        # 只能重写 finish_reason 旧值为 "tool_calls",
        # 这与我们的情况不同 -- content_filter /拒绝/
        # SAFETY 别动下游 SSE / 转换器不断看到真实提供方理由说得没错
        # 无效的呼叫也必须被压制:否则共享帮
        # 助者保留其本地内容块来进行调用恢复。
        source = message.model_copy(update={"invalid_tool_calls": []})
        cleared = clone_ai_message_with_tool_calls(source, [], content=new_content)

        # 重加负载 additional_kwargs 所以我们不
        # 会不小心变异的诏书返回
        # clone_ai_message_with_tool_calls (已经做了一个浅的复制，
        # 但是) 下游 model_copy 故你应当记取教诲。
        kwargs = dict(getattr(cleared, "additional_kwargs", None) or {})
        kwargs["safety_termination"] = {
            "detector": termination.detector,
            "reason_field": termination.reason_field,
            "reason_value": termination.reason_value,
            "suppressed_tool_call_count": len(suppressed_names),
            "suppressed_tool_call_names": suppressed_names,
            "extras": dict(termination.extras) if termination.extras else {},
        }
        return cleared.model_copy(update={"additional_kwargs": kwargs})

    # ----- 可观测性 -----

    @staticmethod
    def _build_event_payload(
        termination: SafetyTermination,
        suppressed_names: list[str],
        runtime: Runtime,
    ) -> dict:
        thread_id = None
        if runtime is not None and getattr(runtime, "context", None):
            thread_id = runtime.context.get("thread_id") if isinstance(runtime.context, dict) else None
        return {
            "type": "safety_termination",
            "detector": termination.detector,
            "reason_field": termination.reason_field,
            "reason_value": termination.reason_value,
            "suppressed_tool_call_count": len(suppressed_names),
            "suppressed_tool_call_names": suppressed_names,
            "thread_id": thread_id,
        }

    def _emit_event(
        self,
        termination: SafetyTermination,
        suppressed_names: list[str],
        runtime: Runtime,
    ) -> None:
        """Notify SSE consumers (e.g. the web UI) that a tool turn was
        suppressed so they can reconcile any "tool starting..." placeholders
        already streamed to the user. Failures are logged at debug and
        ignored — this is a best-effort signal."""
        try:
            from langgraph.config import get_stream_writer

            writer = get_stream_writer()
        except GraphBubbleUp:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("get_stream_writer unavailable; skipping safety_termination event", exc_info=True)
            return

        try:
            emit_custom_event(self._build_event_payload(termination, suppressed_names, runtime), writer=writer)
        except GraphBubbleUp:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("Failed to emit safety_termination stream event", exc_info=True)

    async def _aemit_event(
        self,
        termination: SafetyTermination,
        suppressed_names: list[str],
        runtime: Runtime,
    ) -> None:
        try:
            from langgraph.config import get_stream_writer

            writer = get_stream_writer()
        except GraphBubbleUp:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("get_stream_writer unavailable; skipping async safety_termination event", exc_info=True)
            return

        try:
            await aemit_custom_event(self._build_event_payload(termination, suppressed_names, runtime), writer=writer)
        except GraphBubbleUp:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("Failed to emit async safety_termination stream event", exc_info=True)

    def _record_audit_event(
        self,
        termination: SafetyTermination,
        message,
        tool_calls: list[dict],
        runtime: Runtime,
    ) -> None:
        """Write a ``middleware:safety_termination`` record to RunEventStore
        for post-run auditability.

        The custom stream event in ``_emit_event`` is consumed by live SSE
        clients and disappears after the run; this event is persisted so an
        operator can answer "which runs were safety-suppressed today?" from
        a single SQL query without joining the message body. Worker exposes
        the run-scoped ``RunJournal`` via ``runtime.context["__run_journal"]``;
        absent in unit-test / subagent / no-event-store paths, in which case
        we silently skip.

        Tool **arguments** are deliberately **not** recorded — those are the
        very content the provider filtered; persisting them would defeat the
        purpose of the safety filter. Names / count / ids are sufficient for
        audit and debugging (issue #3028 review).
        """
        journal = None
        if runtime is not None and getattr(runtime, "context", None):
            context = runtime.context
            if isinstance(context, dict):
                journal = context.get("__run_journal")
        if journal is None:
            return

        suppressed_names = [tc.get("name") or "unknown" for tc in tool_calls]
        suppressed_ids = [tc.get("id") for tc in tool_calls if tc.get("id")]

        changes = {
            "detector": termination.detector,
            "reason_field": termination.reason_field,
            "reason_value": termination.reason_value,
            "suppressed_tool_call_count": len(tool_calls),
            "suppressed_tool_call_names": suppressed_names,
            "suppressed_tool_call_ids": suppressed_ids,
            "message_id": getattr(message, "id", None),
            "extras": dict(termination.extras) if termination.extras else {},
        }

        try:
            journal.record_middleware(
                tag=MIDDLEWARE_SAFETY_TERMINATION_TAG,
                name=type(self).__name__,
                hook="after_model",
                action="suppress_tool_calls",
                changes=changes,
            )
        except Exception:  # noqa: BLE001
            # 审计活动的持续执行绝不能中断智能体起)。
            logger.warning("Failed to record middleware:safety_termination event", exc_info=True)

    # ----- 主应用流程 -----

    def _prepare_intervention(self, state: AgentState, runtime: Runtime) -> _SafetyIntervention | None:
        messages = state.get("messages", [])
        if not messages:
            return None

        last = messages[-1]
        if not isinstance(last, AIMessage):
            return None

        # 两种供应商-安全故障模式值得重写。生成
        # 了可见文本而无工具调用的安全终止则未
        # 受影响，因此部分答案仍然自然到达用户。
        #   1. 现时 tool_calls:它们可能
        #      被截断/不安全#3028,所以压制。
        #   2. 内容为空且无 tool_calls
        #      时，严格兼容 OpenAI 的提
        #      供方会在下次请求拒绝该 assistant
        #      消息（#4393）。补上说
        #      明，避免已有会话持续被空消息阻断。
        #      坚持的讯息是非空的。
        tool_calls = [*(last.tool_calls or []), *(last.invalid_tool_calls or [])]
        # 保持局部虚假内容正常化作为防御性后卫。共享
        # 帮助者也从验证-刷新重写中处理 None.
        # 后缀条( ) 也使仅白空空空出。
        content_is_blank = not message_content_to_text(last.content or "").strip()
        if not tool_calls and not content_is_blank:
            return None

        termination = self._detect(last)
        if termination is None:
            return None

        backfilled_empty = content_is_blank and not tool_calls

        # 印花 stop_reason,使工人可以将这个被封顶的完成与
        # loop_capped / token_capped #4176并立。
        ctx = getattr(runtime, "context", None)
        if isinstance(ctx, dict):
            ctx["stop_reason"] = "safety_capped"
        patched = self._build_suppressed_message(last, termination)

        thread_id = None
        if runtime is not None and getattr(runtime, "context", None):
            thread_id = runtime.context.get("thread_id") if isinstance(runtime.context, dict) else None

        logger.warning(
            "Provider safety termination detected — suppressed %d tool call(s), backfilled_empty_content=%s",
            len(tool_calls),
            backfilled_empty,
            extra={
                "thread_id": thread_id,
                "detector": termination.detector,
                "reason_field": termination.reason_field,
                "reason_value": termination.reason_value,
                "suppressed_tool_call_names": [tc.get("name") for tc in tool_calls],
                "backfilled_empty_content": backfilled_empty,
            },
        )

        tool_calls = list(tool_calls)
        return _SafetyIntervention(
            update={"messages": [patched]},
            termination=termination,
            suppressed_names=[tc.get("name") or "unknown" for tc in tool_calls],
            message=last,
            tool_calls=tool_calls,
        )

    def _apply(self, state: AgentState, runtime: Runtime) -> dict | None:
        intervention = self._prepare_intervention(state, runtime)
        if intervention is None:
            return None

        self._emit_event(intervention.termination, intervention.suppressed_names, runtime)
        self._record_audit_event(intervention.termination, intervention.message, intervention.tool_calls, runtime)
        return intervention.update

    # ----- 钩子 -----

    @override
    def after_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        return self._apply(state, runtime)

    @override
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        intervention = self._prepare_intervention(state, runtime)
        if intervention is None:
            return None

        await self._aemit_event(intervention.termination, intervention.suppressed_names, runtime)
        self._record_audit_event(intervention.termination, intervention.message, intervention.tool_calls, runtime)
        return intervention.update
