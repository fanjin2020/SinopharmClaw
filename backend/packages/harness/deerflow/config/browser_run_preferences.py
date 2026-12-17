"""网页账号的单轮运行与上下文偏好。"""

from collections.abc import Mapping
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

BROWSER_RUN_PREFERENCES_KEY = "__browser_run_preferences"
MAX_RUN_TIMEOUT_SECONDS = 4 * 60 * 60
MAX_SKILL_CONTEXT_KIB = 2 * 1024
MAX_CHAT_HISTORY_TURNS = 500


class BrowserRunPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    run_max_steps: int | None = Field(default=None, ge=1)
    run_timeout_seconds: int | None = Field(default=None, ge=1, le=MAX_RUN_TIMEOUT_SECONDS)
    skill_context_kib: int | None = Field(default=None, ge=1, le=MAX_SKILL_CONTEXT_KIB)
    chat_history_turns: int | None = Field(default=None, ge=0, le=MAX_CHAT_HISTORY_TURNS)

    @property
    def skill_context_bytes(self) -> int | None:
        return self.skill_context_kib * 1024 if self.skill_context_kib is not None else None

    @classmethod
    def from_stored(cls, values: Mapping[str, object]) -> Self:
        valid = {}
        for key in cls.model_fields.keys() & values.keys():
            try:
                cls.model_validate({key: values[key]})
            except ValidationError:
                continue
            valid[key] = values[key]
        return cls.model_validate(valid)


class DispatchPreferences(BrowserRunPreferences):
    """只在服务端本轮调度完成后创建，用户偏好表和请求参数均不能设置此字段。"""

    clarify: Literal["ambiguous", "multi_task", "skill_ambiguous", "cancelled", "clarify"]


def browser_run_preferences(context: object) -> BrowserRunPreferences | None:
    preferences = context.get(BROWSER_RUN_PREFERENCES_KEY) if isinstance(context, Mapping) else None
    return preferences if isinstance(preferences, BrowserRunPreferences) else None
