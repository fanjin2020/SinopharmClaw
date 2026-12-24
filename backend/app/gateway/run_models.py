"""Shared request models for the LangGraph-compatible run boundary."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from sinopharm.runtime.stream_modes import RunStreamMode, UnsupportedStreamModeError, normalize_stream_modes
from sinopharm.utils.thread_id import validate_thread_id

# 每跑一次在明确对话引用上绑定的。 ``/api/features``
# 报告它这样 UI 可以将其选择限制在同名数字。
MAX_CONVERSATION_REFERENCES = 3

# 一种参比方式是: 球场接受。 冲突后卫探测器使用相同的注释， 所
# 以它的接受集正是球场的， 现在和在pydantic升级后(lax
# 模式还强迫tuple, set, generator,...).
ConversationReference = Annotated[str, Field(strict=True, min_length=1, max_length=2048)]
_REFERENCES_ADAPTER = TypeAdapter(list[ConversationReference])
# 输入升降机永远不会实现:列表和拖曳可以被再读取，而
# str,字节和dict被整个字段 ``list_type``
# 拒绝，这是字段必须不断报告自己的判决。
_READ_MANY_TIMES = (list, tuple, str, bytes, bytearray, dict)


class RunCreateRequest(BaseModel):
    """Validated run request used by both HTTP and internal launch paths."""

    model_config = ConfigDict(extra="forbid")

    assistant_id: str | None = Field(default=None, description="Agent / assistant to use")
    input: dict[str, Any] | None = Field(default=None, description="Graph input (e.g. {messages: [...]})")
    command: dict[str, Any] | None = Field(default=None, description="LangGraph Command")
    metadata: dict[str, Any] | None = Field(default=None, description="Run metadata")
    config: dict[str, Any] | None = Field(default=None, description="RunnableConfig overrides")
    context: dict[str, Any] | None = Field(default=None, description="SinopharmClaw context overrides (model_name, thinking_enabled, etc.). May include client capabilities under context.client.")
    conversation_references: list[ConversationReference] = Field(
        default_factory=list,
        max_length=MAX_CONVERSATION_REFERENCES,
        description="Explicit thread IDs or same-origin chat URLs readable only during this run (opt-in read_conversation tool); SDK clients may send the same list as context.conversation_references",
    )
    webhook: None = Field(default=None, description="Compatibility placeholder; completion callbacks are not supported")
    checkpoint_id: str | None = Field(default=None, description="Resume from checkpoint")
    checkpoint: dict[str, Any] | None = Field(default=None, description="Full checkpoint object")
    interrupt_before: list[str] | Literal["*"] | None = Field(default=None, description="Nodes to interrupt before")
    interrupt_after: list[str] | Literal["*"] | None = Field(default=None, description="Nodes to interrupt after")
    stream_mode: list[RunStreamMode] | RunStreamMode | None = Field(default=None, description="Supported stream mode(s)")
    stream_subgraphs: bool = Field(default=False, description="Include subgraph events")
    stream_resumable: Literal[False] | None = Field(default=None, description="Compatibility placeholder; only the SDK's non-resumable default (null/false) is accepted")
    on_disconnect: Literal["cancel", "continue"] = Field(default="cancel", description="Behaviour on SSE disconnect")
    on_completion: None = Field(default=None, description="Compatibility placeholder; completion behavior is not supported")
    multitask_strategy: Literal["reject", "rollback", "interrupt"] = Field(default="reject", description="Concurrency strategy")
    after_seconds: None = Field(default=None, description="Compatibility placeholder; delayed execution is not supported")
    if_not_exists: Literal["create"] = Field(default="create", description="Compatibility default; missing threads are created")
    feedback_keys: None = Field(default=None, description="Compatibility placeholder; feedback key collection is not supported")

    @model_validator(mode="before")
    @classmethod
    def lift_context_conversation_references(cls, data: Any) -> Any:
        """Accept ``context.conversation_references`` as the same explicit grant.

        LangGraph SDK clients build a fixed run body and drop unknown top-level
        fields, so the web UI can only reach ``conversation_references`` through
        ``context``. The key is moved to the top level before field validation,
        so it keeps the same bounds and error locations, and it is removed from
        ``context`` so run-context merging never sees it. Sending both is an
        error rather than a silent merge.
        """
        if not isinstance(data, dict):
            return data
        context = data.get("context")
        if not isinstance(context, dict) or "conversation_references" not in context:
            return data
        references = context["conversation_references"]
        top_level = data.get("conversation_references")
        if isinstance(top_level, Iterable) and not isinstance(top_level, _READ_MANY_TIMES):
            # 场所胁迫的任何其他东西只能行走一次(一个发电机，或者
            # 一个 ``__iter__`` 将一个物体伸出来).
            # 将它实际化，这样下面的探测器和场验证相同的项
            # 目，而不是看到一个已耗尽的输入作为[]的场。
            top_level = list(top_level)
            data = {**data, "conversation_references": top_level}
        lifted = {**data, "context": {key: value for key, value in context.items() if key != "conversation_references"}}
        if references is None:
            return lifted
        if top_level is not None:
            try:
                top_level = _REFERENCES_ADAPTER.validate_python(top_level)
            except ValidationError:
                # 让实地报告自己的错误，而不是误导性冲突。
                return data
        if top_level:
            raise PydanticCustomError("conversation_references_conflict", "Pass conversation_references at the top level or in context, not both")
        lifted["conversation_references"] = references
        return lifted

    @field_validator("config")
    @classmethod
    def reject_non_object_config_sections(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """``config.configurable`` and ``config.context`` are objects or null.

        Run admission and the stateless thread selector read both as mappings,
        so any other JSON value must be a validation error, not a Gateway fault.
        """
        if value is None:
            return value
        for section in ("configurable", "context"):
            if value.get(section) is not None and not isinstance(value[section], dict):
                raise PydanticCustomError(
                    "invalid_run_config_section",
                    "config.{section} must be an object or null",
                    {"section": section},
                )
        return value

    @model_validator(mode="after")
    def validate_configurable_thread_id(self) -> RunCreateRequest:
        """Validate the stateless-run thread selector inside RunnableConfig."""
        if not isinstance(self.config, dict):
            return self
        configurable = self.config.get("configurable")
        if not isinstance(configurable, dict) or "thread_id" not in configurable:
            return self
        thread_id = configurable["thread_id"]
        if thread_id is not None:
            validate_thread_id(thread_id)
        return self

    @field_validator(
        "webhook",
        "on_completion",
        "multitask_strategy",
        "after_seconds",
        "if_not_exists",
        "feedback_keys",
        mode="before",
    )
    @classmethod
    def reject_unsupported_run_options(cls, value: Any, info: ValidationInfo) -> Any:
        if info.field_name in {"multitask_strategy", "if_not_exists"} and not isinstance(value, str):
            return value

        supported_defaults = {
            "webhook": None,
            "on_completion": None,
            "multitask_strategy": {"reject", "rollback", "interrupt"},
            "after_seconds": None,
            "if_not_exists": "create",
            "feedback_keys": None,
        }
        supported = supported_defaults[info.field_name]
        if isinstance(supported, set):
            is_supported = isinstance(value, str) and value in supported
        else:
            is_supported = value == supported
        if not is_supported:
            raise PydanticCustomError(
                "unsupported_run_option",
                "Run option '{option}' is not supported by Sinopharm",
                {"option": info.field_name},
            )
        return value

    @field_validator("stream_resumable", mode="before")
    @classmethod
    def reject_resumable_streams(cls, value: Any) -> Any:
        # LangGraph SDK 客户端总是发送此字段(默认为 ``False``,是请
        # 求数据's ``None`` 过滤器保存). ``False`` 要求非可还原的流
        # Sinopharm 已经服务，所以只有一个明文 ``True`` 请求不支持的特性。
        if value is None or value is False:
            return value
        raise PydanticCustomError(
            "unsupported_run_option",
            "Run option '{option}' is not supported by Sinopharm",
            {"option": "stream_resumable"},
        )

    @field_validator("stream_mode", mode="before")
    @classmethod
    def reject_unsupported_stream_modes(cls, value: Any) -> Any:
        if value is None:
            return value
        if not isinstance(value, str) and (not isinstance(value, list) or not all(isinstance(mode, str) for mode in value)):
            return value
        try:
            normalize_stream_modes(value)
        except UnsupportedStreamModeError as exc:
            modes = ", ".join(exc.modes)
            raise PydanticCustomError(
                "unsupported_stream_mode",
                "Unsupported stream mode(s): {modes}",
                {"modes": modes},
            ) from exc
        return value
