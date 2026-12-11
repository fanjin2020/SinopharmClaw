"""Middleware for intercepting clarification requests and presenting them to the user."""

import json
import logging
import re
from collections.abc import Callable
from hashlib import sha256
from typing import Any, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import END
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime
from langgraph.types import Command

from deerflow.agents.interaction_policy import resolve_run_interaction_policy
from deerflow.agents.middlewares.tool_call_metadata import clone_ai_message_with_tool_calls

logger = logging.getLogger(__name__)

ASK_CLARIFICATION_TOOL_NAME = "ask_clarification"

# 白上市的表字段类型。其他任何的都降解为"文本",因
# 此一个糟糕的模型提供类型永远不能产生出不可折叠的卡。
FORM_FIELD_TYPES = frozenset({"text", "textarea", "number", "select", "multi_select", "checkbox", "date"})
_OPTION_FIELD_TYPES = frozenset({"select", "multi_select"})

# 与 JavaScript Object.prototype
# 属性相撞的字段名称，前端存储在由字段名称键入的平面对象
# 中形成值，因此这些字段会读取继承的原型成员而不是用户输入。
_RESERVED_FIELD_NAMES = frozenset(
    {
        "__proto__",
        "constructor",
        "prototype",
        "toString",
        "toLocaleString",
        "valueOf",
        "hasOwnProperty",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "__defineGetter__",
        "__defineSetter__",
        "__lookupGetter__",
        "__lookupSetter__",
    }
)

# 硬盖，所以跑出模型无法发布无约束的形式。 Excered
# a cap is a structure 错误:
# 整个形式会降解为遗留模式，而不是默默地切换商业领域。
MAX_FORM_FIELDS = 16
MAX_FIELD_OPTIONS = 24
MAX_FIELD_TEXT_CHARS = 200
# 序列化正常化字段的总预算，以 UTF -8字节计。 单
# 是每个字节，就仍然收录了其通文 IM 回退超过频道发送限
# 制(每封信40克字符。 Feishu guides ~
# 30KB) 的表格，这将静悄悄地放下后行字段—— 也就是
# 原子验证存在的防止问题。 16KB 保留了回退的文本。
# 任何接受的表格，在最严格的支持频道
# 内，同时离开前厅，以便提问/整理。
MAX_FORM_SERIALIZED_BYTES = 16_384

_XML_TAG_RE = re.compile(r"</?[A-Za-z_][\w:.-]*(?:\s[^<>]*?)?\s*/?>")


class ClarificationMiddlewareState(AgentState):
    """Compatible with the `ThreadState` schema."""

    pass


class ClarificationMiddleware(AgentMiddleware[ClarificationMiddlewareState]):
    """Intercepts clarification tool calls and interrupts execution to present questions to the user.

    When the model calls the `ask_clarification` tool, this middleware:
    1. Drops any sibling tool calls from the same AIMessage (``after_model``)
       so they cannot execute before the user answers. langchain's
       ``return_direct`` router inspects all client-side tool calls of the
       last AIMessage and routes to END only when every one is
       ``return_direct``. A mixed ``[ask_clarification, bash]`` batch would
       both run the siblings *and* loop back to the model. Malformed
       ``ask_clarification`` arguments land in ``invalid_tool_calls`` while a
       valid sibling stays in ``tool_calls``; that still counts as a stop
       signal and the siblings are dropped.
    2. Intercepts the remaining ``ask_clarification`` call before execution
    3. Extracts the clarification question and metadata
    4. Formats a user-friendly message
    5. Returns a Command that interrupts execution and presents the question
    6. Waits for user response before continuing

    This replaces the tool-based approach where clarification continued the conversation flow.
    """

    state_schema = ClarificationMiddlewareState

    def _stable_message_id(self, tool_call_id: str, formatted_message: str) -> str:
        """Build a deterministic message ID so retried clarification calls replace, not append."""
        if tool_call_id:
            return f"clarification:{tool_call_id}"
        digest = sha256(formatted_message.encode("utf-8")).hexdigest()[:16]
        return f"clarification:{digest}"

    def _normalize_options(self, raw_options: Any) -> list[str]:
        """Normalize tool-provided options into displayable string values."""
        options = raw_options

        # 一些模型 e.g. Qune3-Max) 将数组参数序列化为 JSON
        # 字符串而不是本地数组。 Deerialize and
        # commonization so `options` 总是下面的渲染逻辑的列表。
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except (json.JSONDecodeError, TypeError):
                options = [options]

        if options is None:
            return []
        if isinstance(options, dict):
            options = self._flatten_dict_option_values(options)
        elif not isinstance(options, list):
            options = [options]

        # 缩放、 空放和去除( 顺序保存):
        # 前端解析器拒绝空白选项标签上的整件
        # 请求数据， 因此它们绝不能被放出。
        normalized: list[str] = []
        seen: set[str] = set()
        for option in options:
            text = _XML_TAG_RE.sub("", str(option)).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            normalized.append(text)
        return normalized

    @staticmethod
    def _flatten_dict_option_values(value: dict[str, Any]) -> list[str | int | float]:
        """Flatten scalar leaves from XML-to-dict option payloads in source order."""
        flattened: list[str | int | float] = []

        def collect(nested: Any) -> None:
            if isinstance(nested, dict):
                for item in nested.values():
                    collect(item)
            elif isinstance(nested, list):
                for item in nested:
                    collect(item)
            elif isinstance(nested, str | int | float):
                flattened.append(nested)

        collect(value)
        return flattened

    @staticmethod
    def _normalize_bool(raw: Any) -> bool:
        """Coerce a model-provided boolean; some models serialize booleans as strings or 1/0."""
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int | float):
            return bool(raw)
        if isinstance(raw, str):
            return raw.strip().lower() == "true"
        return False

    def _normalize_fields(self, raw_fields: Any) -> list[dict[str, Any]]:
        """Normalize tool-provided form fields into the validated v2 field schema.

        Validation is atomic: any structurally broken entry (non-dict, bad or
        reserved or duplicate name, over-cap counts/lengths) invalidates the
        whole form so the card can never render "complete" while silently
        missing a required business field. Benign issues keep their local
        degradation: unknown types and option-less selects become ``text``.
        """
        fields = raw_fields
        if isinstance(fields, str):
            try:
                fields = json.loads(fields)
            except (json.JSONDecodeError, TypeError):
                return []
        if not isinstance(fields, list):
            return []
        if len(fields) > MAX_FORM_FIELDS:
            return []

        normalized: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for entry in fields:
            if not isinstance(entry, dict):
                return []
            raw_name = entry.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                return []
            name = raw_name.strip()
            if name in _RESERVED_FIELD_NAMES or name in seen_names or len(name) > MAX_FIELD_TEXT_CHARS:
                return []
            seen_names.add(name)

            raw_label = entry.get("label")
            label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else name
            if len(label) > MAX_FIELD_TEXT_CHARS:
                return []

            field_type = entry.get("type")
            # 主动守护者先: `type: []` /
            # `type: {}` 合法 JSON 和不可动摇的会员
            # 调查将会提高 TypeError 而不是贬低人格
            if not isinstance(field_type, str) or field_type not in FORM_FIELD_TYPES:
                field_type = "text"

            options = self._normalize_options(entry.get("options")) if field_type in _OPTION_FIELD_TYPES else []
            if len(options) > MAX_FIELD_OPTIONS or any(len(option) > MAX_FIELD_TEXT_CHARS for option in options):
                return []
            if field_type in _OPTION_FIELD_TYPES and not options:
                field_type = "text"

            field: dict[str, Any] = {
                "name": name,
                "label": label,
                "type": field_type,
                "required": self._normalize_bool(entry.get("required")),
            }
            if field_type in _OPTION_FIELD_TYPES:
                field["options"] = [
                    {
                        "id": f"{name}-option-{index}",
                        "label": option,
                        "value": option,
                    }
                    for index, option in enumerate(options, 1)
                ]
            placeholder = entry.get("placeholder")
            if isinstance(placeholder, str) and placeholder.strip():
                if len(placeholder.strip()) > MAX_FIELD_TEXT_CHARS:
                    return []
                field["placeholder"] = placeholder.strip()
            normalized.append(field)

        if len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) > MAX_FORM_SERIALIZED_BYTES:
            return []

        return normalized

    def _build_human_input_payload(self, args: dict[str, Any], *, tool_call_id: str, request_id: str, fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Build the structured UI payload while keeping ToolMessage.content as fallback.

        Protocol versioning: legacy modes (``free_text`` / ``choice_with_other``)
        keep ``version: 1`` so their wire format is unchanged; the v2 ``form``
        mode carries ``version: 2`` so older frontends reject the payload and
        degrade to the plain-text ToolMessage content. Replies stay on the v1
        response protocol (``text`` / ``option``) — the form card submits a
        readable ``value`` summary, so no new response kind is introduced.

        ``fields`` accepts an already-normalized list so callers rendering both
        the payload and the text fallback normalize only once.
        """
        if fields is None:
            fields = self._normalize_fields(args.get("fields"))
        options = self._normalize_options(args.get("options", []))
        clarification_type = str(args.get("clarification_type", "missing_info"))

        if fields:
            version, input_mode = 2, "form"
        elif options:
            version, input_mode = 1, "choice_with_other"
        else:
            version, input_mode = 1, "free_text"

        payload: dict[str, Any] = {
            "version": version,
            "kind": "human_input_request",
            "source": "ask_clarification",
            "request_id": request_id,
            "clarification_type": clarification_type,
            "question": str(args.get("question") or ""),
            "input_mode": input_mode,
        }

        if tool_call_id:
            payload["tool_call_id"] = tool_call_id

        if "context" in args:
            context = args.get("context")
            payload["context"] = None if context is None else str(context)

        if input_mode == "form":
            payload["fields"] = fields
        elif options:
            payload["options"] = [
                {
                    "id": f"option-{index}",
                    "label": option,
                    "value": option,
                }
                for index, option in enumerate(options, 1)
            ]

        return payload

    def _is_chinese(self, text: str) -> bool:
        """Check if text contains Chinese characters.

        Args:
            text: Text to check

        Returns:
            True if text contains Chinese characters
        """
        return any("\u4e00" <= char <= "\u9fff" for char in text)

    def _format_clarification_message(self, args: dict, fields: list[dict[str, Any]] | None = None) -> str:
        """Format the clarification arguments into a user-friendly message.

        Args:
            args: The tool call arguments containing clarification details
            fields: Already-normalized form fields, so callers rendering both
                the payload and this fallback normalize only once

        Returns:
            Formatted message string
        """
        question = args.get("question", "")
        # str () 强制使图标的搜索可以散开 —— ` clarification_type:
        # []`从一个模型中是合法的 JSON,并将提出 TypeError 作为法定钥匙。
        clarification_type = str(args.get("clarification_type", "missing_info"))
        context = args.get("context")
        if fields is None:
            fields = self._normalize_fields(args.get("fields"))
        options = self._normalize_options(args.get("options", []))

        # 类型特定图标
        type_icons = {
            "missing_info": "❓",
            "ambiguous_requirement": "🤔",
            "approach_choice": "🔀",
            "risk_confirmation": "⚠️",
            "suggestion": "💡",
        }

        icon = type_icons.get(clarification_type, "❓")

        # 自动构建信件
        message_parts = []

        # 添加图标并一起提问， 以获取更自然的流量
        if context:
            # 如果有背景，请先作为背景
            message_parts.append(f"{icon} {context}")
            message_parts.append(f"\n{question}")
        else:
            # 仅显示问题与图标
            message_parts.append(f"{icon} {question}")

        # 形式字段优先于选项，它反映了请求数据逻辑。
        if fields:
            message_parts.append("")  # 空行间距
            for i, field in enumerate(fields, 1):
                line = f"  {i}. {field['label']}"
                if field["required"]:
                    line += " (required)"
                field_options = field.get("options")
                if field_options:
                    line += " — options: " + " / ".join(option["label"] for option in field_options)
                    if field["type"] == "multi_select":
                        line += " (multiple allowed)"
                message_parts.append(line)
            message_parts.append("")
            message_parts.append("Please reply with a value for each field.")
        elif options and len(options) > 0:
            message_parts.append("")  # 空行间距
            for i, option in enumerate(options, 1):
                message_parts.append(f"  {i}. {option}")

        return "\n".join(message_parts)

    def _clarification_disabled(self, runtime: Any) -> bool:
        """Whether clarifications are suppressed for this run.

        Non-interactive channels (e.g. GitHub webhooks) set
        ``disable_clarification`` in the run context because a clarification
        would dead-end the run — the human only "replies" via a later
        webhook delivery, by which point the agent's turn is long over.
        """
        context = getattr(runtime, "context", None)
        if not context:
            return False
        return not resolve_run_interaction_policy({"context": context}).allows_clarification

    def _is_disabled(self, request: ToolCallRequest) -> bool:
        """Whether clarifications are suppressed for this tool-call request."""
        return self._clarification_disabled(getattr(request, "runtime", None))

    def _drop_parallel_non_clarification_tools(self, state: AgentState, runtime: Runtime) -> dict | None:
        """Keep only ``ask_clarification`` when it was emitted alongside other tools.

        Providers routinely batch tool calls. If ``ask_clarification`` shares a
        turn with ``bash`` / ``write_file`` / ..., those siblings execute before
        the user answers, and langchain's ``return_direct`` check (every
        client-side tool call of the last AIMessage must be ``return_direct``)
        routes back to the model. Rewrite the AIMessage so the tools node
        never sees the siblings.

        LangChain parses each provider call independently, so a malformed
        ``ask_clarification`` is stored on ``invalid_tool_calls`` while a
        valid sibling remains executable on ``tool_calls``. Treat that
        malformed call as the same stop signal: drop the siblings so the
        tools node cannot run them. With no remaining ``tool_calls``,
        ``create_agent`` routes to END.

        ``disable_clarification`` skips this rewrite: those runs must keep the
        sibling actions, because the clarification itself is turned into a
        "proceed" ToolMessage instead of an interrupt.
        """
        if self._clarification_disabled(runtime):
            return None

        messages = state.get("messages", [])
        if not messages:
            return None
        last = messages[-1]
        if not isinstance(last, AIMessage):
            return None

        tool_calls = list(last.tool_calls or [])
        invalid_tool_calls = [tc for tc in (getattr(last, "invalid_tool_calls", None) or []) if isinstance(tc, dict)]
        clarification_calls = [tc for tc in tool_calls if tc.get("name") == ASK_CLARIFICATION_TOOL_NAME]
        invalid_clarification_calls = [tc for tc in invalid_tool_calls if tc.get("name") == ASK_CLARIFICATION_TOOL_NAME]
        if not clarification_calls and not invalid_clarification_calls:
            return None

        sibling_calls = [tc for tc in tool_calls if tc.get("name") != ASK_CLARIFICATION_TOOL_NAME]
        if not sibling_calls:
            return None

        dropped_names = [str(tc.get("name") or "unknown") for tc in sibling_calls]
        logger.warning(
            "ask_clarification was emitted with %d sibling tool call(s); dropping %s so the turn can interrupt",
            len(dropped_names),
            dropped_names,
        )

        # 克隆人还放下了兄弟姐妹的"提供方内容块",保留了保留在 tool_calls
        # 或 invalid_tool_calls 上所留下的来电的块。
        patched = clone_ai_message_with_tool_calls(last, clarification_calls)
        return {"messages": [patched]}

    def _handle_disabled_clarification(self, request: ToolCallRequest) -> ToolMessage:
        """Suppress clarification without granting permission to act.

        Returns a plain ToolMessage (not a ``Command(goto=END)``) so the
        agent loop continues instead of ending — the agent receives this
        as the tool result and either continues low-risk, reversible work
        or reports a blocked result rather than re-asking.
        """
        tool_call_id = request.tool_call.get("id", "")
        logger.info("ask_clarification suppressed by run interaction policy; applying unattended risk guidance")
        return ToolMessage(
            id=self._stable_message_id(tool_call_id, "proceed-without-clarification"),
            content=(
                "Clarification is disabled in this context — the human is not present "
                "to answer synchronously. Do not ask for confirmation or wait for a human response. "
                "For low-risk and reversible work, proceed with the smallest reasonable assumption "
                "supported by the available context, and state all material assumptions in your final response. "
                "For high-risk or irreversible work without sufficient authorization, do not guess or act: "
                "stop with a concise structured BLOCKED result naming the missing decision. "
                "Prefer inspection and read-only checks before changing state."
            ),
            tool_call_id=tool_call_id,
            name=ASK_CLARIFICATION_TOOL_NAME,
        )

    def _handle_clarification(self, request: ToolCallRequest) -> Command:
        """Handle clarification request and return command to interrupt execution.

        Args:
            request: Tool call request

        Returns:
            Command that interrupts execution with the formatted clarification message
        """
        # 摘录澄清论据
        args = request.tool_call.get("args", {})
        question = args.get("question", "")

        logger.info("Intercepted clarification request")
        logger.debug("Clarification question: %s", question)

        # 一次将表态字段正常化。文本回退
        # 和请求数据都消耗了同样的结果。
        fields = self._normalize_fields(args.get("fields"))

        # 格式化澄清信件
        formatted_message = self._format_clarification_message(args, fields=fields)

        # 获取工具调用 ID
        tool_call_id = request.tool_call.get("id", "")

        request_id = self._stable_message_id(tool_call_id, formatted_message)
        human_input_payload = self._build_human_input_payload(args, tool_call_id=tool_call_id, request_id=request_id, fields=fields)

        # 创建一个 ToolMessage, 并
        # 使用格式化的问题。 这将添加到信件历史中
        tool_message = ToolMessage(
            id=request_id,
            content=formatted_message,
            tool_call_id=tool_call_id,
            name=ASK_CLARIFICATION_TOOL_NAME,
            artifact={"human_input": human_input_payload},
        )

        # 返回命令，该命令:
        # 1. 添加格式化工具消息
        # 2. 中断执行， 将至 end_
        # 注: 我们在此不添加额外的 AIMessage - 前端将
        # 直接检测和显示 ask_clarification 工具消息
        return Command(
            update={"messages": [tool_message]},
            goto=END,
        )

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        """Intercept ask_clarification tool calls and interrupt execution (sync version).

        Args:
            request: Tool call request
            handler: Original tool execution handler

        Returns:
            Command that interrupts execution with the formatted clarification message
        """
        # 检查这是不是 ask_clarification 工具调用
        if request.tool_call.get("name") != ASK_CLARIFICATION_TOOL_NAME:
            # 不是澄清要求， 而是正常执行
            return handler(request)

        if self._is_disabled(request):
            return self._handle_disabled_clarification(request)

        return self._handle_clarification(request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        """Intercept ask_clarification tool calls and interrupt execution (async version).

        Args:
            request: Tool call request
            handler: Original tool execution handler (async)

        Returns:
            Command that interrupts execution with the formatted clarification message
        """
        # 检查这是不是 ask_clarification 工具调用
        if request.tool_call.get("name") != ASK_CLARIFICATION_TOOL_NAME:
            # 不是澄清要求， 而是正常执行
            return await handler(request)

        if self._is_disabled(request):
            return self._handle_disabled_clarification(request)

        return self._handle_clarification(request)

    @override
    def after_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        return self._drop_parallel_non_clarification_tools(state, runtime)

    @override
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        return self._drop_parallel_non_clarification_tools(state, runtime)
