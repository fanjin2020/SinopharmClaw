"""Session-authenticated, owner-scoped UI preferences."""

from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.deps import get_current_user_from_request
from sinopharm.config.browser_run_preferences import MAX_CHAT_HISTORY_TURNS, MAX_RUN_TIMEOUT_SECONDS, MAX_SKILL_CONTEXT_KIB, BrowserRunPreferences
from sinopharm.config.channel_connections_config import NotificationLocale
from sinopharm.persistence.engine import get_session_factory
from sinopharm.persistence.user.preferences import UserPreferencesRepository

router = APIRouter(prefix="/api/v1/auth/preferences", tags=["auth"])


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    notification_enabled: bool | None = None
    model_name: Annotated[str, StringConstraints(max_length=200)] | None = None
    mode: Literal["flash", "thinking", "pro", "ultra"] | None = None
    # 提供方词汇不同(问题#5073:接受任何努力符号，
    # 这样可以记住一个像 ``max`` 这样的模式特
    # 定的默认。 UI 对照选定的模式检查记忆中的值。
    # 工厂执行已申报的合同，同时保留遗留的直接要求行为。
    reasoning_effort: Annotated[str, StringConstraints(max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")] | None = None
    # 网络应用的 UI 语言，在登录和每个语言开关上同步。
    # 计划任务 IM 通知和 IM 答复 /connect
    # 和 /goal 都写在其中。没有这些答复，它们就使用
    # ``channel_connections.notification_locale``.
    locale: NotificationLocale | None = None


class RuntimePreferencesResponse(BaseModel):
    settings: BrowserRunPreferences
    limits: dict[str, int]


async def _owner(request: Request, expected_user: str) -> str:
    user = await get_current_user_from_request(request)
    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise HTTPException(403, "Preferences require an authenticated browser session")
    owner = str(user.id)
    if owner != expected_user:
        raise HTTPException(409, "The signed-in account changed; reload this page")
    return owner


def _repository() -> UserPreferencesRepository:
    sessions = get_session_factory()
    if sessions is None:
        raise HTTPException(503, "Preference persistence is unavailable")
    return UserPreferencesRepository(sessions)


@router.get("", response_model=Preferences)
async def get_preferences(request: Request, x_expected_user_id: str = Header(...)) -> Preferences:
    owner = await _owner(request, x_expected_user_id)
    stored = await _repository().get(owner)
    # 无效的可选化妆品设置不得隐藏其他页面。
    valid = {}
    for key, value in stored.items():
        try:
            Preferences.model_validate({key: value})
        except ValidationError:
            continue
        valid[key] = value
    return Preferences(**valid)


@router.patch("", status_code=204, response_class=Response)
async def patch_preferences(body: Preferences, request: Request, x_expected_user_id: str = Header(...)) -> Response:
    owner = await _owner(request, x_expected_user_id)
    await _repository().patch(owner, body.model_dump(exclude_unset=True))
    return Response(status_code=204)


@router.get("/runtime", response_model=RuntimePreferencesResponse)
async def get_runtime_preferences(request: Request, x_expected_user_id: str = Header(...)) -> RuntimePreferencesResponse:
    from app.gateway.services import WORKSPACE_DEFAULT_RECURSION_LIMIT, _resolve_max_recursion_limit

    await _owner(request, x_expected_user_id)
    from app.gateway.organization.runtime_policy import effective_preferences, read_policy

    user = await get_current_user_from_request(request)
    sessions = _repository().sessions
    settings = await effective_preferences(sessions, user)
    policy = await read_policy(sessions) if getattr(user, "system_role", None) == "regional_admin" else {}
    max_steps = min(_resolve_max_recursion_limit(), policy.get("run_max_steps", _resolve_max_recursion_limit()))
    return RuntimePreferencesResponse(
        settings=settings,
        limits={
            "max_steps": max_steps,
            "default_steps": min(WORKSPACE_DEFAULT_RECURSION_LIMIT, max_steps),
            "max_timeout_seconds": policy.get("run_timeout_seconds", MAX_RUN_TIMEOUT_SECONDS),
            "max_skill_context_kib": MAX_SKILL_CONTEXT_KIB,
            "max_history_turns": MAX_CHAT_HISTORY_TURNS,
        },
    )


@router.patch("/runtime", status_code=204, response_class=Response)
async def patch_runtime_preferences(body: BrowserRunPreferences, request: Request, x_expected_user_id: str = Header(...)) -> Response:
    from app.gateway.services import _resolve_max_recursion_limit

    await _owner(request, x_expected_user_id)
    max_steps = _resolve_max_recursion_limit()
    if body.run_max_steps is not None and body.run_max_steps > max_steps:
        raise HTTPException(422, f"最大执行步数须在 1 至 {max_steps} 之间。")
    from app.gateway.organization.runtime_policy import save_preferences

    await save_preferences(_repository().sessions, await get_current_user_from_request(request), body.model_dump(exclude_unset=True))
    return Response(status_code=204)
