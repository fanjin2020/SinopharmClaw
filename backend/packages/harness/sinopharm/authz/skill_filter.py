"""Convenience wrapper for Layer 1 skill authorization filtering.

Combines provider resolution, Principal construction, and skill filtering into
a single call so the assembly paths (lead agent, subagent executor) stay
one-liners. Mirrors ``apply_tool_authorization`` from ``tool_filter.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sinopharm.authz.principal import build_principal_from_context
from sinopharm.authz.provider import AuthzDecision, AuthzRequest
from sinopharm.authz.runtime import resolve_authorization_provider
from sinopharm.config.app_config import AppConfig

if TYPE_CHECKING:
    from sinopharm.authz.provider import AuthorizationProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResolvedSkillAuthorization:
    """Provider + principal resolved once per agent assembly.

    Shared by the Layer 1 visibility filter above and the runtime
    ``skill:activate`` action check in ``SkillActivationMiddleware`` so both
    layers see the same provider instance and identity without resolving
    twice. ``fail_closed`` is the provider-error policy from config.
    """

    provider: AuthorizationProvider
    principal: Any
    fail_closed: bool


def skill_activation_allowed(
    authorization: ResolvedSkillAuthorization | None,
    skill_name: str,
) -> bool:
    """Action-scoped ``skill:activate`` decision for one skill name.

    Shared by every runtime activation gate — explicit slash activation
    (``SkillActivationMiddleware``), ``describe_skill``, and the skill-file
    load that records ``skill_context`` — so all paths apply the same decision
    and the same provider-error policy. ``_available_skills``-style visibility
    sets are Layer 1 (action-agnostic ``filter_resources``); an action-aware
    custom provider may expose a skill there while denying its activation, so
    each activation path must additionally consult this check. ``None``
    (authorization disabled) allows — visibility already decided membership.
    Mirrors ``_authorize_model_name``'s second ``authorize("model", "use")``
    check. Provider errors follow the configured fail-closed / fail-open
    policy.
    """
    if authorization is None:
        return True
    try:
        decision = authorization.provider.authorize(AuthzRequest(principal=authorization.principal, resource="skill", action="activate", target=skill_name))
        if not isinstance(decision, AuthzDecision):
            raise TypeError("AuthorizationProvider.authorize must return AuthzDecision")
        return decision.allow
    except Exception:
        logger.warning("Authorization provider failed while checking skill:activate for '%s'", skill_name, exc_info=True)
        return not authorization.fail_closed


async def skill_activation_allowed_async(
    authorization: ResolvedSkillAuthorization | None,
    skill_name: str,
) -> bool:
    """Async counterpart of :func:`skill_activation_allowed`.

    Uses ``provider.aauthorize()`` so loop-affine custom providers (clients
    bound to the running event loop) receive the async API on async execution
    paths, mirroring ``authorize_sandbox_execution_async``. Same decision
    semantics and fail-closed / fail-open policy as the sync version.
    """
    if authorization is None:
        return True
    try:
        decision = await authorization.provider.aauthorize(AuthzRequest(principal=authorization.principal, resource="skill", action="activate", target=skill_name))
        if not isinstance(decision, AuthzDecision):
            raise TypeError("AuthorizationProvider.aauthorize must return AuthzDecision")
        return decision.allow
    except Exception:
        logger.warning("Authorization provider failed while checking skill:activate for '%s'", skill_name, exc_info=True)
        return not authorization.fail_closed


def resolve_skill_authorization(
    context: Mapping[str, Any],
    app_config: AppConfig,
) -> ResolvedSkillAuthorization | None:
    """Resolve the skill authorization context, or ``None`` when disabled.

    ``None`` means "authorization is disabled or no provider is configured" —
    callers treat that as "no extra enforcement" (the pre-authorization
    behavior). Mock-friendly in the same style as the filter below: a config
    object without a real ``AuthorizationConfig`` also yields ``None``.
    """
    authz_config = getattr(app_config, "authorization", None)
    if authz_config is None or getattr(authz_config, "enabled", None) is not True:
        return None

    provider = resolve_authorization_provider(authz_config)
    if provider is None:
        return None

    principal = build_principal_from_context(context, default_role=authz_config.default_role)
    return ResolvedSkillAuthorization(
        provider=provider,
        principal=principal,
        fail_closed=bool(getattr(authz_config, "fail_closed", False)),
    )


def filter_available_skills_by_authorization(
    available_skills: set[str] | None,
    *,
    context: Mapping[str, Any],
    app_config: AppConfig,
    user_id: str | None = None,
    candidate_skill_names: list[str] | None = None,
    authorization: ResolvedSkillAuthorization | None = None,
) -> set[str] | None:
    """Filter a skill-name allowlist by the provider's ``"skill"`` policy.

    This is the Layer 1 entry point for the lead-agent and subagent assembly
    paths. It operates on the ``available_skills`` name set (the agent-config
    allowlist) rather than on loaded ``Skill`` objects, so it runs before any
    disk I/O and constrains both the catalog (``describe_skill``) and the
    slash-activation middleware (which checks the same set).

    - ``available_skills=None`` means "no agent-level allowlist" (all enabled
      skills). When authorization is enabled, this resolves the full enabled
      skill set from config and filters it; the result is a constrained set
      (or ``None`` if authorization is disabled).
    - ``available_skills=set()`` (empty) means "no skills for this agent" and
      is preserved as-is (the agent already allows none).

    *user_id* threads the per-user identity into the candidate resolution so
    per-user custom skills (``UserScopedSkillStorage``) are included in the
    universe the provider filters — matching what the activation path loads.
    When omitted, only the process-global (public) skills are candidates.

    *candidate_skill_names* lets a caller that has already loaded skills from
    disk (e.g. the subagent executor) pass the pre-resolved name list, avoiding
    a redundant ``load_skills`` call inside ``_all_configured_skill_names``.
    Only consulted when ``available_skills is None``.

    When ``authorization.enabled`` is false, returns *available_skills*
    unchanged (no-op).
    """
    # 防摩克/ SimpleNamespace app_config 测试中不携带真相
    # AuthorizationConfig.. getatr 避取
    # AttributeError 和 ``is not True`` 身份检查避免了真相模拟属性。
    if authorization is None:
        authorization = resolve_skill_authorization(context, app_config)
    if authorization is None:
        return available_skills
    fail_closed = authorization.fail_closed

    principal = authorization.principal

    # 如果智能体已经允许没有技能，则没有过滤功能。
    if available_skills is not None and len(available_skills) == 0:
        return available_skills

    # 解决候选人问题: 智能体允许列表( 如果设置), 或所有已知的配
    # 置技巧名称( 因此授权也会限制“ 无允许列表” 大小写)。
    # ``available_skills is None`` 和配置的技能
    # 解析失败(存储 I/O 错误),我们必须 NOT 悄悄返回( 静
    # 静地返回) ``None`` ——将完全绕过授权(每门技能都变成
    # 可操作/ 可装入。 相反， 我们被与下
    # 面的提供方错误一样的 / 打开失败处理。
    if available_skills is not None:
        candidates = sorted(available_skills)
    elif candidate_skill_names is not None:
        # 调用者已经从磁盘上装入技能 e.g. 子智能体执行者—
        # —重新使用名字而不是再次调用 load_skills.
        candidates = candidate_skill_names
    else:
        try:
            candidates = _all_configured_skill_names(app_config, user_id=user_id)
        except Exception:
            logger.warning("Could not resolve configured skill names for authorization filtering", exc_info=True)
            return set() if fail_closed else available_skills

    if not candidates:
        # 真正地，没有配置的技能(或智能体允许列表在过滤后是空的)
        # —— ``None`` 这里是安全的，因为没有授权。
        return available_skills

    try:
        allowed = authorization.provider.filter_resources(principal, "skill", candidates)
        if not isinstance(allowed, list) or any(not isinstance(n, str) for n in allowed):
            raise TypeError("AuthorizationProvider.filter_resources must return list[str]")
    except Exception:
        logger.warning("Authorization provider failed while filtering available skills", exc_info=True)
        return set() if fail_closed else available_skills

    # 与候选人的防御性交接点:提供方合同说结果必须
    # 是候选人的子集，但我们只验证名单[str].
    # 一种buggy自定义提供方可以另外注入技能名称并扩展一个明文智能体的许可列表。
    # Mirrers filter_resources_by_authorization.
    allowed_names = set(allowed)
    return {name for name in candidates if name in allowed_names}


def _all_configured_skill_names(app_config: AppConfig, *, user_id: str | None = None) -> list[str]:
    """Return all configured skill names (public + per-user custom).

    This is only needed when ``available_skills`` is ``None`` (no agent-level
    allowlist) and authorization is enabled — we need the full candidate set
    to filter. Returns an empty list if no skills are configured. Raises on
    storage/I/O errors so the caller can apply fail-closed / fail-open semantics
    (a swallowed error here would silently bypass authorization).

    When *user_id* is provided, uses the per-user ``UserScopedSkillStorage`` so
    custom skills under ``{base}/users/{user_id}/skills/custom/`` are included —
    matching the universe the activation path loads. Without it, falls back to
    the process-global storage (public skills only).
    """
    if user_id is not None:
        from sinopharm.skills.storage import get_or_new_user_skill_storage

        storage = get_or_new_user_skill_storage(user_id, app_config=app_config)
    else:
        from sinopharm.skills.storage import get_or_new_skill_storage

        storage = get_or_new_skill_storage(app_config=app_config)
    skills = storage.load_skills(enabled_only=True)
    return [s.name for s in skills]
