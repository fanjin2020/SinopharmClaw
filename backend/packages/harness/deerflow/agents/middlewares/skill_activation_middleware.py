"""Middleware for skill activation: explicit slash + in-context secret binding."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import posixpath
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, override

from deerflow_extension_api import ContentKind, provenance_kwargs
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage

from deerflow.agents.middlewares.skill_usage import SKILL_USAGE_KEY, SKILL_USAGES_KEY, build_skill_usage, record_skill_usage
from deerflow.authz.activation_decisions import ActivationDecisions
from deerflow.config.browser_run_preferences import browser_run_preferences
from deerflow.runtime.events.catalog import (
    MIDDLEWARE_SKILL_ACTIVATION_TAG,
    MIDDLEWARE_SKILL_SECRETS_TAG,
)
from deerflow.runtime.secret_context import (
    _SECRETS_BINDING_AUDIT_KEY,
    _SLASH_SKILL_ACTIVATION_RUN_KEY,
    ACTIVE_SECRETS_CONTEXT_KEY,
    extract_request_secrets,
    read_slash_skill_source_paths,
    write_slash_skill_source_paths,
)
from deerflow.skills.slash import parse_slash_skill_reference, resolve_slash_skill
from deerflow.skills.storage import get_or_new_skill_storage, get_or_new_user_skill_storage
from deerflow.skills.storage.skill_storage import SkillStorage
from deerflow.skills.types import SKILL_MD_FILE, SecretRequirement, Skill, SkillCategory
from deerflow.utils.messages import get_original_user_content_text, is_real_user_message

if TYPE_CHECKING:
    from deerflow.authz.skill_filter import ResolvedSkillAuthorization
    from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

_SLASH_SKILL_ACTIVATION_KEY = "slash_skill_activation"
_SLASH_SKILL_ACTIVATION_TARGET_ID_KEY = "slash_skill_activation_target_id"

# Async- prepass 注册负载已经尝试并
# 失败。 已交出， 以不默地用新负载恢复密钥解析 :
# 从回收的登记册中解出的条目名称将随着批量漏取
# 而出，这些漏取是根据一个 WARNING,从不
# 默默同步回退的已装入的闭塞/失效政策解决的。
# 条目没有为这一呼吁附加任何条件失败时拒绝访问，而是通过建筑加以约束。
# 与下文保密决议使用
# 的登记载重标记相同。
_REGISTRY_LOAD_FAILED = object()

# _SECRETS_BINDING_AUDIT_KEY:最后的被审计约束
# (只有技能与秘密名称，从不值),所以不变的约束不会被每次调用重新记录。
# 共享斜线源上下文合同拥有最新的斜线活化， ONLY
# 激活技能的克恩克容器路径(从未公开过秘密——这些秘
# 密从每次呼叫的现场登记簿上读取， #3938)注射
# 集每一次模式调用都重算出，但一刀活出的技能必须被束缚
# 到跑道的其余部分——模式的工具循环发行了许多模式。
# 单次激活呼叫#3861后呼叫(语义).
# _SLASH_SKILL_ACTIVATION_RUN_KEY:此运行中
# 已经激活并被激活的斜拉消息_RecordedActivation,因此技
# 能磁盘读作+"激活"审计事件+每个用户斜拉指令一次使用记录起火，而不是
# 在每个模式调用上。 提醒通过 request.override (消息=.
# ) 添加到单个模式调用的中去，并且从未坚持图态，因此第2.N模式调取。
# 转动重建 request.messages 从状态中不包含
# 它——运行上下文是工具循环中唯一幸存的信号。激活调用(还没
# 有回答斜线消息)的重试会重放所记录的提醒而不是丢弃它。所有
# 三个都生活在其中 secret_context 故他们得受
# REDACTED_CONTEXT_KEYS 在一个地方。


@dataclass(frozen=True, slots=True)
class _Activation:
    skill_name: str
    category: str
    container_file_path: str
    skill_content: str
    content_hash: str
    remaining_text: str
    editable: bool
    required_secrets: tuple[SecretRequirement, ...] = ()
    additional_activations: tuple[_Activation, ...] = ()


@dataclass(frozen=True, slots=True)
class _ActivationResolution:
    activation: _Activation | None = None
    failure_message: str | None = None
    # 已激活的调用重试:重新输入提醒， 但一次激
    # 活的副作用( 审计， 使用记录) 已经发生。
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class _RecordedActivation:
    run_key: str
    activation: _Activation


def is_slash_skill_activation_reminder(message: object) -> bool:
    """Return whether a message is hidden slash-skill activation context."""
    return isinstance(message, HumanMessage) and bool(message.additional_kwargs.get(_SLASH_SKILL_ACTIVATION_KEY))


def _is_user_activation_target(message: object) -> bool:
    return is_real_user_message(message)


class SkillActivationMiddleware(AgentMiddleware):
    """Inject full SKILL.md content when the user explicitly types /skill-name."""

    def __init__(
        self,
        *,
        available_skills: set[str] | None = None,
        assigned_skills: dict[str, str] | None = None,
        app_config: AppConfig | None = None,
        user_id: str | None = None,
        slash_source_owner_token: str,
        skill_authorization: ResolvedSkillAuthorization | None = None,
    ) -> None:
        super().__init__()
        if not isinstance(slash_source_owner_token, str) or not slash_source_owner_token:
            raise ValueError("slash_source_owner_token must be a non-empty string")
        self._available_skills = set(available_skills) if available_skills is not None else None
        self._app_config = app_config
        self._assigned_skills = dict(assigned_skills or {})
        self._user_id = user_id
        self._slash_source_owner_token = slash_source_owner_token
        self._skill_authorization = skill_authorization

    def _activation_allowed(self, skill_name: str, *, activation_decisions: ActivationDecisions | None = None) -> bool:
        """Action-scoped ``skill:activate`` check for explicit slash activation.

        ``_available_skills`` is the Layer 1 *visibility* set (filter_resources,
        action-agnostic); an action-aware custom provider may expose a skill
        there while denying its activation. Mirrors ``_authorize_model_name``'s
        second ``authorize("model", "use")`` check. Provider errors follow the
        configured fail-closed / fail-open policy. ``None`` (authorization
        disabled) allows — membership in the visibility set already decided.
        Delegates to the shared ``skill_activation_allowed`` so the slash path,
        ``describe_skill``, and the skill-file-load path cannot drift.

        *activation_decisions* carries the per-step
        :class:`~deerflow.authz.activation_decisions.ActivationDecisions`
        batch precomputed on the event loop via ``aauthorize()``: a covered
        name returns the batched decision; a miss inside the batch resolves
        per the carried provider-error policy with a loud WARNING and never
        touches a provider (wrong API from a worker thread for loop-affine
        providers). ``None`` (the sync ``wrap_model_call`` chain, or
        authorization disabled) is the only case that takes the synchronous
        check below — the correct API there.
        """
        if activation_decisions is not None:
            # 建筑-强制:一个Aync批次内的一个漏
            # 子用响亮的日志解决了提供者-错误政策
            # ——它永远不会回到工人的同步授权线程。
            return activation_decisions.decision_for(skill_name)
        from deerflow.authz.skill_filter import skill_activation_allowed

        return skill_activation_allowed(self._skill_authorization, skill_name)

    async def _collect_activation_decisions(self, names) -> ActivationDecisions | None:
        """Precompute ``skill:activate`` decisions on the event loop.

        Async middleware paths offload the blocking handler (skill-tree reads)
        to a worker thread, but the provider decision belongs on the loop with
        ``aauthorize()``. Collects every candidate name the handler may need —
        the slash target and the persisted ``skill_context`` entries — so one
        batch of awaits covers both the activation and secret-binding gates.
        ``None`` means authorization is disabled (nothing to precompute).
        """
        if self._skill_authorization is None:
            return None
        candidates = {name for name in names if isinstance(name, str) and name}
        if not candidates:
            # 空批仍然是一批:尽管没有候选人
            # (分歧),但解决名字的消费者必须
            # 失败，而不是默默地走同步道路。
            return ActivationDecisions({}, fail_closed=self._skill_authorization.fail_closed)
        from deerflow.authz.skill_filter import skill_activation_allowed_async

        decisions: dict[str, bool] = {}
        for name in sorted(candidates):
            decisions[name] = await skill_activation_allowed_async(self._skill_authorization, name)
        return ActivationDecisions(decisions, fail_closed=self._skill_authorization.fail_closed)

    def _candidate_activation_targets(self, request: ModelRequest) -> tuple[list[str], list[str]]:
        """Split the activation candidates into (names, entry_paths).

        Loop-safe (no storage I/O): the slash reference is parsed straight
        from the latest real user message — its name is already canonical,
        because ``_resolve_activation`` matches it against the registry's
        ``Skill.name`` set. The persisted ``skill_context`` entries contribute
        their *paths*: the stamped ``entry["name"]`` is path-derived (the
        directory name) and can differ from the declared ``Skill.name``, so
        the consumer (``_in_context_secret_sources``) resolves the path
        through the live registry — the decision map must be keyed by the
        same canonical names, resolved off-loop by the caller.
        """
        names: list[str] = []
        entry_paths: list[str] = []
        messages = list(request.messages)
        for index in range(len(messages) - 1, -1, -1):
            if _is_user_activation_target(messages[index]):
                content = get_original_user_content_text(messages[index].content, messages[index].additional_kwargs)
                explicit_names = messages[index].additional_kwargs.get("skill_references")
                if explicit_names is not None and explicit_names != []:
                    if isinstance(explicit_names, list) and 1 <= len(explicit_names) <= 16:
                        for name in explicit_names:
                            reference = parse_slash_skill_reference(f"/{name}") if isinstance(name, str) else None
                            if reference is not None and reference.name == name:
                                names.append(name)
                else:
                    reference = parse_slash_skill_reference(content)
                    if reference is not None:
                        names.append(reference.name)
                break
        state = getattr(request, "state", None) or {}
        try:
            entries = state.get("skill_context") or []
        except AttributeError:
            entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if isinstance(path, str) and path:
                entry_paths.append(path)
        return names, entry_paths

    def _canonical_names_for_paths(self, paths: list[str]) -> tuple[list[str], dict[str, Skill] | object]:
        """Canonical ``Skill.name`` for the entry paths plus the registry they
        came from (thread-only; disk I/O).

        Returns ``(names, registry)`` where *registry* is the snapshot the
        names were resolved from — the async caller hands it to the secret
        binding resolution so entries are resolved against the SAME snapshot
        the decision map was keyed by (a map miss is then impossible by
        construction, closing the sync-API fallback divergence). On storage
        failure returns ``([], _REGISTRY_LOAD_FAILED)``: entries must bind
        nothing rather than be re-resolved from a silently recovered fresh
        load. Returns immediately for an empty list: this helper runs on
        every authorization-enabled async model step, and an ordinary request
        (no slash reference, no persisted entries, no supplied secrets) must
        not pay a full skill-tree scan per LLM call.
        """
        if not paths:
            return [], None
        try:
            from deerflow.skills.container_registry import build_container_path_registry, canonical_skill_name

            registry = build_container_path_registry(self._storage())
        except Exception:
            logger.exception("Failed to load skills while collecting activation candidates")
            return [], _REGISTRY_LOAD_FAILED
        return [name for name in (canonical_skill_name(registry, path) for path in paths) if name is not None], registry

    def release_policy_parameters(self) -> dict[str, object]:
        return {
            # None 指"任何被启用，被运行时间分配的技能都可以被激活"; 1.
            # 一份具体清单将它缩小为固定的一组。
            "available_skills": sorted(self._available_skills) if self._available_skills is not None else None,
            **({"assigned_skills": {name: hashlib.sha256(body.encode()).hexdigest() for name, body in self._assigned_skills.items()}} if self._assigned_skills else {}),
            "max_explicit_skill_references": 16,
        }

    def _storage(self) -> SkillStorage:
        if self._user_id is not None:
            return get_or_new_user_skill_storage(self._user_id, app_config=self._app_config)
        if self._app_config is not None:
            return get_or_new_skill_storage(app_config=self._app_config)
        return get_or_new_skill_storage()

    @staticmethod
    def _read_skill_content(skill_file: Path, skills_root: Path, *, storage: SkillStorage | None = None) -> str:
        from deerflow.skills.mutations.guard import managed_read

        with managed_read(storage):
            return SkillActivationMiddleware._read_skill_content_unlocked(skill_file, skills_root, storage=storage)

    @staticmethod
    def _read_skill_content_unlocked(skill_file: Path, skills_root: Path, *, storage: SkillStorage | None = None) -> str:
        if skill_file.name != SKILL_MD_FILE:
            raise ValueError(f"Expected {SKILL_MD_FILE}, got {skill_file.name}")
        # 如果有的话，使用存储路径验证—— UserScopedSkillStorage
        # 将自定义技能存储在并非全球技能根子路径的每
        # 个用户目录中，因此简单的 relative_to 检查会拒绝。
        # 退回 relative_to 检查:当存储为模拟 e.g.测试)
        # ,不执行 validate_skill_file_path.
        if storage is not None and hasattr(storage, "validate_skill_file_path"):
            resolved_file = storage.validate_skill_file_path(skill_file)
        else:
            resolved_file = skill_file.resolve()
            resolved_root = skills_root.resolve()
            try:
                resolved_file.relative_to(resolved_root)
            except ValueError as exc:
                raise ValueError("Resolved skill file must stay within the configured skills root.") from exc
        if not resolved_file.is_file():
            raise FileNotFoundError(resolved_file)
        # ``utf-8-sig`` 降出一首 UTF - 8 BOM (Windows
        # Notepad / PowerShell 5.1) 前题路径已经容忍了
        # 一首，但不能通过读取 ``utf-8-sig``: ``_FRONTMATTER_RE``
        # 在开栅前匹配一首可选 ``\ufeff``, 并消耗它，
        # 这样宽容只覆盖了前题。 这读回了整个文件， 所以很平坦 ``utf-8``。
        # 将一个从U+ FEFF 开始的遗体和指纹 BOM 放在
        # ``content_hash``.
        return resolved_file.read_text(encoding="utf-8-sig")

    def _resolve_activation(self, text: str, *, activation_decisions: ActivationDecisions | None = None) -> _ActivationResolution | None:
        reference = parse_slash_skill_reference(text)
        if reference is None:
            return None

        # 共享正文优先于本地同名文件，虚拟标识不能映射到沙箱文件或请求密钥。
        if reference.name in self._assigned_skills:
            if not self._activation_allowed(reference.name, activation_decisions=activation_decisions):
                return _ActivationResolution(failure_message="当前账号无法使用该技能。")
            body = self._assigned_skills[reference.name]
            return _ActivationResolution(
                activation=_Activation(
                    skill_name=reference.name,
                    category="assigned",
                    container_file_path=f"assigned://{reference.name}",
                    skill_content=body,
                    content_hash=hashlib.sha256(body.encode()).hexdigest(),
                    remaining_text=reference.remaining_text,
                    editable=False,
                )
            )

        storage = self._storage()
        skills = storage.load_skills(enabled_only=False)
        skill = next((candidate for candidate in skills if candidate.name == reference.name), None)
        if skill is None:
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` is not installed.")
        if not skill.enabled:
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` is installed but disabled. Enable it before using slash activation.")
        if self._available_skills is not None and reference.name not in self._available_skills:
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` is not available for this agent.")
        if not self._activation_allowed(reference.name, activation_decisions=activation_decisions):
            # 在"地层一"中可见但被动作范围技能所否
            # 定:激活政策——与会员拒绝相同用户
            # -facecing信息，所以原因不被泄露。
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` is not available for this agent.")

        resolved = resolve_slash_skill(
            text,
            skills,
            available_skills=self._available_skills,
            container_base_path=storage.get_container_root(),
        )
        if resolved is None:
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` could not be resolved.")

        try:
            skill_content = self._read_skill_content(resolved.skill.skill_file, storage.get_skills_root_path(), storage=storage)
        except (OSError, ValueError):
            logger.exception("Failed to read slash-activated skill %s", resolved.skill.name)
            return _ActivationResolution(failure_message=f"Skill `/{reference.name}` could not be loaded safely. Please check the skill installation.")

        content_hash = hashlib.sha256(skill_content.encode("utf-8")).hexdigest()
        # CUSTOM 技能可编辑。 PUBLIC 财务报告和已审计财务报表 LEGACY 已经只读
        editable = resolved.skill.category == SkillCategory.CUSTOM
        return _ActivationResolution(
            activation=_Activation(
                skill_name=resolved.skill.name,
                category=str(resolved.skill.category),
                container_file_path=resolved.container_file_path,
                skill_content=skill_content,
                content_hash=content_hash,
                remaining_text=resolved.remaining_text,
                editable=editable,
                required_secrets=tuple(resolved.skill.required_secrets or ()),
            )
        )

    @staticmethod
    def _build_activation_reminder(activation: _Activation, *, include_user_request: bool = True) -> str:
        user_request = activation.remaining_text or ("No additional task text was provided after the slash skill command. Ask the user what they want to do with this skill if the next step is unclear.")
        escaped_user_request = html.escape(user_request, quote=False)
        request_block = f"Treat the task text as:\n<user_request>\n{escaped_user_request}\n</user_request>\n" if include_user_request else ""
        escaped_skill_content = html.escape(activation.skill_content, quote=False)
        escaped_skill_name = html.escape(activation.skill_name, quote=True)
        escaped_category = html.escape(activation.category, quote=True)
        escaped_path = html.escape(activation.container_file_path, quote=True)
        escaped_content_hash = html.escape(activation.content_hash, quote=True)
        editable_str = "true" if activation.editable else "false"
        resources = "该技能仅提供只读正文，不访问创建者目录。" if activation.category == "assigned" else "Load supporting resources from the same skill directory only when needed."
        return f"""<slash_skill_activation>
The user explicitly activated the `{escaped_skill_name}` skill for this turn.
{request_block}
Follow this skill before choosing a general workflow. {resources}

<skill name="{escaped_skill_name}" category="{escaped_category}" path="{escaped_path}" sha256="{escaped_content_hash}" editable="{editable_str}">
<skill_content encoding="xml-escaped">
{escaped_skill_content}
</skill_content>
</skill>
</slash_skill_activation>"""

    @staticmethod
    def _has_existing_activation_for_target(messages: list, target_index: int, target: HumanMessage) -> bool:
        if target_index <= 0:
            return False

        if target.id:
            for previous in messages[:target_index]:
                if not is_slash_skill_activation_reminder(previous):
                    continue
                target_id = previous.additional_kwargs.get(_SLASH_SKILL_ACTIVATION_TARGET_ID_KEY)
                if target_id == target.id or previous.id == f"{target.id}__slash_activation":
                    return True

        previous = messages[target_index - 1]
        return is_slash_skill_activation_reminder(previous)

    @staticmethod
    def _activation_run_key(target: HumanMessage) -> str:
        """Stable identity for a user slash message, used to activate once per run.

        Prefers the message id (LangGraph assigns and preserves a stable id once a
        message is in graph state); falls back to a digest of the genuine user text
        so an id-less message still dedupes within a run. A new user slash message
        (new id / new text) yields a new key, so it is not suppressed.
        """
        if target.id:
            return target.id
        content = get_original_user_content_text(target.content, target.additional_kwargs)
        references = target.additional_kwargs.get("skill_references")
        if references is not None:
            content += "\n" + json.dumps(references, sort_keys=True, default=str)
        return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _run_context(request: ModelRequest) -> dict | None:
        runtime = getattr(request, "runtime", None)
        context = getattr(runtime, "context", None)
        return context if isinstance(context, dict) else None

    @staticmethod
    def _recorded_activation(run_context: dict | None, run_key: str) -> _Activation | None:
        """The activation ``run_key`` already produced earlier in this run, if any.

        Sibling to ``_has_existing_activation_for_target``: that helper catches an
        activation reminder still present in the scanned ``messages`` window; this
        one catches a prior activation recorded on ``run_context`` whose reminder
        already fell out of that window (the tool-loop case — see
        ``_SLASH_SKILL_ACTIVATION_RUN_KEY``). ``run_key`` is computed once by the
        caller (``_find_activation_target``) and reused as-is at the write site in
        ``_prepare_model_request``, so the same key is always used to check and to
        record — this helper only ever looks the key up, never computes it.
        """
        recorded = run_context.get(_SLASH_SKILL_ACTIVATION_RUN_KEY) if isinstance(run_context, dict) else None
        if isinstance(recorded, _RecordedActivation) and recorded.run_key == run_key:
            return recorded.activation
        return None

    @staticmethod
    def _target_answered(messages: list, target_index: int) -> bool:
        """Whether a model response to the target already reached graph state.

        Tells the tool loop's follow-up calls apart from a retry of the activation
        call. LLMErrorHandlingMiddleware sits outside this middleware and retries a
        failed or empty call by running this wrap again on the same request, so the
        retry sees no AI message after the target; a follow-up call sees the
        response the activation call produced.
        """
        return any(isinstance(message, AIMessage) for message in messages[target_index + 1 :])

    def _find_activation_target(self, messages: list, *, run_context: dict | None = None, activation_decisions: ActivationDecisions | None = None) -> tuple[int, HumanMessage, _ActivationResolution, str] | None:
        if not messages:
            return None

        target_index = next((idx for idx in range(len(messages) - 1, -1, -1) if _is_user_activation_target(messages[idx])), None)
        if target_index is None:
            return None

        target = messages[target_index]
        if target is None:
            return None
        if self._has_existing_activation_for_target(messages, target_index, target):
            return None
        # 这个精确的斜线消息可能已经在运行的更早时激活了。
        # 上面的信息扫描无法捕捉到它，因为提醒只存在于每一次呼叫请求的覆盖中，从未
        # 处于状态——运行上下文是持久信号(见 _recorded_activation/
        # _SLASH_SKILL_ACTIVATION_RUN_KEY.
        # 一旦激活呼叫被响应， 跳过这里会避免重复的技能磁盘读
        # 取， 提醒重新注入， 重复“ 激活” 审计。 在此之
        # 前， 此呼叫是对激活呼叫的重试， 必须携带相同的提醒，
        # 从记录中重放， 而不是重读， 这样它与所审计内容匹
        # 配。 run_key 已经计算过一次， 并被线程化。
        # _prepare_model_request中通到写作站点。
        run_key = self._activation_run_key(target)
        recorded = self._recorded_activation(run_context, run_key)
        if recorded is not None:
            if self._target_answered(messages, target_index):
                return None
            return target_index, target, _ActivationResolution(activation=recorded, replayed=True), run_key

        content = get_original_user_content_text(target.content, target.additional_kwargs)
        names = target.additional_kwargs.get("skill_references")
        if names is not None and names != []:
            if not isinstance(names, list) or not 1 <= len(names) <= 16:
                resolution = _ActivationResolution(failure_message="Select between 1 and 16 skills.")
            else:
                activations: list[_Activation] = []
                resolution = None
                for name in names:
                    reference = parse_slash_skill_reference(f"/{name}") if isinstance(name, str) else None
                    if reference is None or reference.name != name:
                        resolution = _ActivationResolution(failure_message="Invalid skill reference.")
                        break
                    if any(item.skill_name == name for item in activations):
                        continue
                    resolved = self._resolve_activation(f"/{name} {content}", activation_decisions=activation_decisions)
                    if resolved is None or resolved.failure_message or resolved.activation is None:
                        resolution = resolved or _ActivationResolution(failure_message="Invalid skill reference.")
                        break
                    activations.append(resolved.activation)
                if resolution is None and activations:
                    resolution = _ActivationResolution(activation=replace(activations[0], additional_activations=tuple(activations[1:])))
        else:
            resolution = self._resolve_activation(content, activation_decisions=activation_decisions)
        if resolution is None:
            return None
        preferences = browser_run_preferences(run_context)
        if preferences is not None and preferences.skill_context_bytes is not None and resolution.activation is not None:
            files = (resolution.activation, *resolution.activation.additional_activations)
            if sum(len(item.skill_content.encode("utf-8")) for item in files) > preferences.skill_context_bytes:
                failure = f"The selected Skill content exceeds the {preferences.skill_context_kib} KiB limit. Increase the limit under Capability Center → Skills."
                if (run_context or {}).get("locale") == "zh-CN":
                    failure = f"所选 Skill 正文合计超过 {preferences.skill_context_kib} KiB。可在「能力中心 → 技能」调高上下文上限。"
                resolution = _ActivationResolution(failure_message=failure)
        return target_index, target, resolution, run_key

    @staticmethod
    def _record_activation(request: ModelRequest, activation: _Activation, *, hook: str) -> None:
        runtime = getattr(request, "runtime", None)
        context = getattr(runtime, "context", None)
        journal = context.get("__run_journal") if isinstance(context, dict) else None
        if journal is None:
            return
        try:
            journal.record_middleware(
                MIDDLEWARE_SKILL_ACTIVATION_TAG,
                name="SkillActivationMiddleware",
                hook=hook,
                action="activate",
                changes={
                    "skill_name": activation.skill_name,
                    "category": activation.category,
                    "path": activation.container_file_path,
                    "content_hash": activation.content_hash,
                },
            )
        except Exception:
            logger.warning("Failed to record slash skill activation audit event", exc_info=True)

    def _assigned_view(self, request: ModelRequest, decisions: ActivationDecisions | None) -> ModelRequest | None:
        """仅在自然提问时附带创建者提供的只读资料，不修改历史或系统提示。"""
        if not self._assigned_skills:
            return None
        messages = list(request.messages)
        target = next((i for i in reversed(range(len(messages))) if _is_user_activation_target(messages[i])), None)
        if target is None:
            return None
        question = messages[target]
        text = get_original_user_content_text(question.content, question.additional_kwargs)
        if question.additional_kwargs.get("skill_references") or parse_slash_skill_reference(text) or self._has_existing_activation_for_target(messages, target, question):
            return None
        sections = [f"### {name}\n{body}" for name, body in self._assigned_skills.items() if self._activation_allowed(name, activation_decisions=decisions)]
        if not sections:
            return None
        messages.insert(target, self._make_activation_message(question, "智能体共享技能，仅在问题相关时参考。\n" + "\n\n".join(sections)))
        return request.override(messages=messages)

    def _prepare_model_request(self, request: ModelRequest, *, hook: str, activation_decisions: ActivationDecisions | None = None) -> tuple[ModelRequest | AIMessage | None, _Activation | None]:
        run_context = self._run_context(request)
        target_and_resolution = self._find_activation_target(list(request.messages), run_context=run_context, activation_decisions=activation_decisions)
        if target_and_resolution is None:
            return self._assigned_view(request, activation_decisions), None

        target_index, target, resolution, run_key = target_and_resolution
        if resolution.failure_message:
            return AIMessage(content=resolution.failure_message), None

        activation = resolution.activation
        if activation is None:
            return None, None

        if not resolution.replayed:
            logger.info(
                "SkillActivationMiddleware: activating slash skill %s category=%s path=%s hash=%s",
                activation.skill_name,
                activation.category,
                activation.container_file_path,
                activation.content_hash,
            )
            for item in (activation, *activation.additional_activations):
                self._record_activation(request, item, hook=hook)
                record_skill_usage(getattr(request, "runtime", None), self._usage_snapshot(item))
            # 将这个斜线消息标为激活运行时的标记， 因此工具循环的后期
            # 模型调用跳过冗余再激活( #3861: 一个激活呼叫，
            # 许多后续模式调用)。 一个新的用户斜线消息键不同， 仍
            # 然激活。 覆盖 `=`, 不是附加/ 累积， 是故意的:
            # _find_activation_target 仅将最新
            # 的真实用户信息视为激活目标，所以在运行中没有更早的值得
            # 记住的，一旦一个新的激活替换它——不要"固定"这个被一个
            # set. run_key is the same value already checked in _find_activation_target
            # (一经计算，从这里接通)而不是再计算。
            if run_context is not None:
                run_context[_SLASH_SKILL_ACTIVATION_RUN_KEY] = _RecordedActivation(run_key=run_key, activation=activation)
        activation_msg = self._make_activation_message(target, "\n\n".join(self._build_activation_reminder(item, include_user_request=index == 0) for index, item in enumerate((activation, *activation.additional_activations))))
        messages = list(request.messages)
        messages.insert(target_index, activation_msg)
        return request.override(messages=messages), activation

    def _handle_model_request(
        self,
        request: ModelRequest,
        *,
        hook: str,
        activation_decisions: ActivationDecisions | None = None,
        entry_registry: dict[str, Skill] | object | None = None,
    ) -> tuple[ModelRequest | AIMessage, _Activation | None]:
        prepared, activation = self._prepare_model_request(request, hook=hook, activation_decisions=activation_decisions)
        if isinstance(prepared, AIMessage):
            return prepared, None
        effective = prepared if prepared is not None else request
        self._resolve_secret_bindings(effective, activation, hook=hook, activation_decisions=activation_decisions, entry_registry=entry_registry)
        return effective, activation

    @staticmethod
    def _usage_snapshot(activation: _Activation) -> dict | None:
        return build_skill_usage(
            activation.container_file_path,
            activation.skill_content,
            skills_root=posixpath.dirname(activation.container_file_path),
            activation="slash",
            name=activation.skill_name,
            category=activation.category,
        )

    @staticmethod
    def _stamp_usage(response: ModelResponse | AIMessage, activation: _Activation | None) -> ModelResponse | AIMessage:
        if activation is None:
            return response
        # 嵌入式/检查点客户端也保留第一次答复的证据。
        # 该日记独立地附加了串行前的运行集合。
        usage = SkillActivationMiddleware._usage_snapshot(activation)
        if usage is not None:
            messages = [response] if isinstance(response, AIMessage) else getattr(response, "result", [])
            for message in messages:
                if isinstance(message, AIMessage):
                    if activation.additional_activations:
                        usages = [snapshot for item in (activation, *activation.additional_activations) if (snapshot := SkillActivationMiddleware._usage_snapshot(item)) is not None]
                        message.additional_kwargs = {**message.additional_kwargs, SKILL_USAGES_KEY: usages}
                    else:
                        message.additional_kwargs = {**message.additional_kwargs, SKILL_USAGE_KEY: usage}
                    break
        return response

    def _resolve_secret_bindings(
        self,
        request: ModelRequest,
        activation: _Activation | None,
        *,
        hook: str,
        activation_decisions: ActivationDecisions | None = None,
        entry_registry: dict[str, Skill] | object | None = None,
    ) -> None:
        """Recompute the per-run secret injection set (binding point A+, #3861/#3914).

        Sources, unioned on every model call:

        - the most recent slash activation of this run (persisted as a source on
          the run context so the whole tool loop after the activation call keeps
          the binding — a new slash activation replaces it). The slash source is
          validated once, at activation (enabled + allowlist checks in
          ``_resolve_activation``), and deliberately NOT re-validated per call:
          slash is a run-scoped commitment made by the user, and it dies with
          the run anyway;
        - skills the model loaded earlier in the thread (``ThreadState.skill_context``),
          re-validated against the live registry on each call: enabled,
          runtime-allowed for this agent, and not opted out via
          ``secrets-autonomous: false``. Slash activation is exempt from the
          opt-out — it is the explicit-ceremony path.

        The set is recomputed and REPLACED each call, so a skill evicted from
        skill_context, or a caller that stops supplying a value, loses its
        injection on the next call automatically. Injected values always come
        from the caller's request (``context.secrets``) — never the host
        environment, which ``env_policy.build_sandbox_env`` scrubs before
        injection — so a skill can never harvest a host platform credential.
        Secret *values* are never logged; the audit journal records names only.
        """
        runtime = getattr(request, "runtime", None)
        context = getattr(runtime, "context", None)
        if not isinstance(context, dict):
            return

        # 斜线源记录了犬形容器路径外加一个中相-链
        # -本地所有者标志 — — 从未宣布过秘
        # 密。 两位消费者都通过路径认证源并解决活
        # 登记技能，因此可调用上下文无法构建活化。
        if activation is not None:
            write_slash_skill_source_paths(
                context,
                tuple(item.container_file_path for item in (activation, *activation.additional_activations)),
                owner_token=self._slash_source_owner_token,
            )

        request_secrets = extract_request_secrets(context)
        sources: list[tuple[str, tuple[SecretRequirement, ...]]] = []
        if request_secrets:
            # 两个秘密来源，两个故意
            # DIFFERENT 登记册参考点:
            #
            # 斜线源——总是一个新的激活后登记册，其
            # 约束必须与刚读取的激活技术内容相匹配;
            # 将预取的快照取出 BEFORE
            # 授权的等待，因此当技能被宣布
            # 的秘密在窗口中改变时，解决其斜
            # 线源将激活 NEW_KEY 内
            # 容，同时约束 OLD_KEY。
            # 查阅决定地图，所以快照一致性不会买任何东西
            # here.
            slash_registry = self._load_skill_registry_by_path()
            # 条目出处——决定地图的快照被键入(一个
            # 地图误差无法被构建),或者一个在预通失败
            # 后被空的注册(用一个新负载来无声地恢复，
            # 其名字会错失地图并倒回同步提供方 API
            # )). ``None`` (同步)
            # 链 / 预通不运行) 回到了斜线源使用的
            # 同一份新注册—— 在同步链上，同步授权()
            # 是正确 API,所以那里不存在分差。
            if entry_registry is _REGISTRY_LOAD_FAILED:
                entry_registry_effective: dict[str, Skill] = {}
            elif entry_registry is not None:
                entry_registry_effective = entry_registry
            else:
                entry_registry_effective = slash_registry if slash_registry is not None else {}
            # 这两个来源独立解决——新的斜拉式检
            # 查的短暂失败不能使输入来源零(它们
            # 有自己的快照，从来不查阅登记册)。
            slash_paths = read_slash_skill_source_paths(context, owner_token=self._slash_source_owner_token)
            if slash_registry is not None:
                # 斜线源:豁免 ``secrets-autonomous``
                # 选择退出(明确仪式),但仍启用 + 允许列表检查。
                for slash_path in slash_paths:
                    slash_skill = self._resolve_registry_skill(slash_registry, slash_path, require_autonomous=False)
                    if slash_skill is not None:
                        sources.append((slash_skill.name, tuple(slash_skill.required_secrets)))
            # 输入源独立解决。相同技能的排除基于
            # AUTHENTICATED 斜线活化身份—
            # —而不是约束成功，而不只是宣布名称:当前
            # 版本宣布无秘密的斜线活化技能本身不会约
            # 束任何东西，但仍必须抑制其被扭曲的输入。
            # 视图，而中运行的重命名(同路径，新宣布的名
            # 称)则会省略一个名称-未知的排除。 PATH
            # 是激活时共享的稳定身份，并且每一个较早
            # 读取，所以身份路径总是排除。解析后的名字(
            # 新注册，然后输入快照)会额外覆盖交叉路径。
            # 同名"影子"案由你负责
            slash_bound = {name for name, _ in sources}
            identity_paths = frozenset(posixpath.normpath(path) for path in slash_paths)
            for normalized_identity in identity_paths:
                for registry in (slash_registry, entry_registry_effective):
                    identity = registry.get(normalized_identity) if isinstance(registry, dict) else None
                    if identity is not None:
                        slash_bound.add(identity.name)
                        break
            sources.extend(self._in_context_secret_sources(request, entry_registry_effective, activation_decisions=activation_decisions, exclude_names=frozenset(slash_bound), exclude_paths=identity_paths))

        injected: dict[str, str] = {}
        bound_skills: set[str] = set()
        missing: dict[str, list[str]] = {}
        for skill_name, requirements in sources:
            for req in requirements:
                if req.name in request_secrets:
                    injected[req.name] = request_secrets[req.name]
                    bound_skills.add(skill_name)
                elif not req.optional:
                    missing.setdefault(skill_name, []).append(req.name)

        if injected:
            context[ACTIVE_SECRETS_CONTEXT_KEY] = injected
        else:
            context.pop(ACTIVE_SECRETS_CONTEXT_KEY, None)

        audit_state = {
            "skills": sorted(bound_skills),
            "secrets": sorted(injected),
            "missing": {name: sorted(values) for name, values in sorted(missing.items())},
        }
        previous = context.get(_SECRETS_BINDING_AUDIT_KEY)
        if previous == audit_state:
            return
        if previous is None and not injected and not missing:
            return
        context[_SECRETS_BINDING_AUDIT_KEY] = audit_state
        for skill_name, names in sorted(missing.items()):
            logger.warning(
                "Skill %s is active but required secrets are missing from the request context: %s",
                skill_name,
                ", ".join(names),
            )
        self._record_secret_binding(context, audit_state, hook=hook)

    def _load_skill_registry_by_path(self) -> dict[str, Skill] | None:
        """Load the live skill registry keyed by normalized container file path.

        Reloaded every call on purpose (not cached): load_skills re-reads the
        enabled state from extensions_config so an operator disabling a skill
        revokes its secret binding on the very next model call. A cache keyed on
        file mtimes would miss enable/disable toggles (which do not touch
        SKILL.md) and keep injecting after a disable — trading the
        immediate-revocation security property for speed. The cost is gated: the
        only caller runs this only when the caller supplied secrets.

        Paths are normalized so a non-canonical ``container_path`` config (e.g. a
        trailing slash) still matches the canonical path captured in
        ``skill_context`` (#3938). Returns ``None`` if the registry can't load —
        both the slash and in-context sources then bind nothing for that call
        (fail closed). This is a deliberate availability-for-security trade-off:
        a transient registry read failure mid-run drops the injection for that
        call rather than trusting stale caller-supplied data.
        """
        try:
            from deerflow.skills.container_registry import build_container_path_registry

            return build_container_path_registry(self._storage())
        except Exception:
            logger.exception("Failed to load skills while resolving secret bindings")
            return None

    def _resolve_registry_skill(self, registry: dict[str, Skill], path: object, *, require_autonomous: bool) -> Skill | None:
        """Resolve a container path to a live registry skill eligible for secret
        binding, or ``None``.

        Match strictly by normalized container file path — never by name. A
        by-name fallback would be a confused deputy: DeerFlow lets a custom skill
        shadow a same-named public/legacy one (load_skills de-dupes by name,
        custom wins), so a reference to public/foo could bind the custom foo's
        secrets. A path that does not resolve simply binds nothing (the safe
        direction), which also fails closed on a caller-forged path (#3938).

        Gates: the skill must be enabled, declare secrets, and be allowlisted for
        this agent. ``require_autonomous`` additionally enforces the
        ``secrets-autonomous`` opt-out for the in-context path; the slash path
        passes ``False`` because explicit activation is the ceremony that opt-out
        is meant to preserve.
        """
        if not isinstance(path, str) or not path:
            return None
        skill = registry.get(posixpath.normpath(path))
        if skill is None or not skill.enabled or not skill.required_secrets:
            return None
        if require_autonomous and not skill.secrets_autonomous:
            return None
        if self._available_skills is not None and skill.name not in self._available_skills:
            return None
        return skill

    def _in_context_secret_sources(
        self,
        request: ModelRequest,
        registry: dict[str, Skill],
        *,
        activation_decisions: ActivationDecisions | None = None,
        exclude_names: frozenset[str] = frozenset(),
        exclude_paths: frozenset[str] = frozenset(),
    ) -> list[tuple[str, tuple[SecretRequirement, ...]]]:
        """Map ``ThreadState.skill_context`` entries to declared-secret sources.

        Entries are references to skills the model actually loaded in this
        thread. Each is re-validated against the live registry so a skill that
        was disabled, uninstalled, opted out, or removed from the agent's
        allowlist after being read stops binding immediately. The
        ``skill:activate`` decision is re-checked here as well: ``skill_context``
        persists across runs, and an entry stamped under an earlier policy must
        not keep binding secrets after the provider starts denying activation.

        *exclude_names* carries the slash-activated skill names: explicit slash
        activation dominates for the rest of the run, and the slash source is resolved
        from a fresher registry than the entry snapshot — letting the same skill
        contribute both sources would bind two eras of its declarations when
        they change across the prepass→activation window. *exclude_paths*
        carries the authenticated slash identity's container path — the stable
        identity across mid-run renames, where the same path's old and new
        versions carry different declared names and a name-anchored exclusion
        alone would slip.
        """
        state = getattr(request, "state", None) or {}
        try:
            entries = state.get("skill_context") or []
        except AttributeError:
            return []

        sources: list[tuple[str, tuple[SecretRequirement, ...]]] = []
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_path = entry.get("path")
            normalized_entry_path = posixpath.normpath(entry_path) if isinstance(entry_path, str) and entry_path else None
            if normalized_entry_path is not None and normalized_entry_path in exclude_paths:
                # 斜线活化身份拥有这条路径。其入行视图
                # 不得以任何已宣布的名称来拓宽或扭曲。
                continue
            skill = self._resolve_registry_skill(registry, entry_path, require_autonomous=True)
            if skill is None or skill.name in seen:
                continue
            if skill.name in exclude_names:
                # 斜线源已经将这种技能的激活时代宣言捆
                # 绑起来。其入门视图决不能拓宽或扭曲。
                continue
            if not self._activation_allowed(skill.name, activation_decisions=activation_decisions):
                continue
            seen.add(skill.name)
            sources.append((skill.name, tuple(skill.required_secrets)))
        return sources

    @staticmethod
    def _record_secret_binding(context: dict, audit_state: dict, *, hook: str) -> None:
        journal = context.get("__run_journal")
        if journal is None:
            return
        try:
            journal.record_middleware(
                MIDDLEWARE_SKILL_SECRETS_TAG,
                name="SkillActivationMiddleware",
                hook=hook,
                action="bind_secrets",
                changes=audit_state,
            )
        except Exception:
            logger.warning("Failed to record skill secret binding audit event", exc_info=True)

    @staticmethod
    def _make_activation_message(target: HumanMessage, activation_content: str) -> HumanMessage:
        stable_id = target.id or str(uuid.uuid4())
        additional_kwargs = {
            "hide_from_ui": True,
            _SLASH_SKILL_ACTIVATION_KEY: True,
            **provenance_kwargs(ContentKind.SKILL_BODY, "skill_activation"),
        }
        if target.id:
            additional_kwargs[_SLASH_SKILL_ACTIVATION_TARGET_ID_KEY] = target.id
        return HumanMessage(
            content=activation_content,
            id=f"{stable_id}__slash_activation",
            additional_kwargs=additional_kwargs,
        )

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse | AIMessage:
        # 同步链双子同步出版物: 当授权启用且存在持
        # 续条目时， 解决一个注册快照加上同步授权(
        # ) 决定并发布持久渲染器的路径键地图。
        # 被动步骤( 无条目) 发布无结果且支付不
        # I/ O, 镜像 Aync 空路径守护。
        if self._skill_authorization is not None:
            _, entry_paths = self._candidate_activation_targets(request)
            if entry_paths:
                names, registry = self._canonical_names_for_paths(entry_paths)
                decisions = self._collect_sync_activation_decisions(names)
                self._publish_entry_decisions(request, entry_paths, registry, decisions)
        prepared, activation = self._handle_model_request(request, hook="wrap_model_call")
        if isinstance(prepared, AIMessage):
            return prepared
        return self._stamp_usage(handler(prepared), activation)

    def _publish_entry_decisions(
        self,
        request: ModelRequest,
        entry_paths: list[str],
        entry_registry: dict[str, Skill] | object | None,
        activation_decisions: ActivationDecisions | None,
    ) -> None:
        """Publish per-step ``skill:activate`` decisions keyed by entry path.

        The durable-context renderer consumes this map so the model-visible
        "Active skills" reminder stops advertising skills the provider now
        denies. Keyed by normalized container path (the renderer's entry
        identity); a prepass registry failure, an unresolvable path, or a
        missing decision all publish ``False`` — hide rather than advertise.
        """
        run_context = self._run_context(request)
        if run_context is None:
            return
        from deerflow.runtime.secret_context import write_skill_entry_decisions

        decisions: dict[str, bool] = {}
        registry = entry_registry if isinstance(entry_registry, dict) else {}
        collected = activation_decisions.get_or_none if activation_decisions is not None else (lambda _name: None)
        for path in entry_paths:
            normalized = posixpath.normpath(path)
            skill = registry.get(normalized)
            decision = collected(skill.name) if skill is not None else None
            decisions[normalized] = bool(decision) if decision is not None else False
        write_skill_entry_decisions(run_context, decisions, owner_token=self._slash_source_owner_token)

    def _collect_sync_activation_decisions(self, names: list[str]) -> ActivationDecisions | None:
        """Synchronous authorize() decisions for *names* (sync chain only)."""
        if self._skill_authorization is None or not names:
            return None
        from deerflow.authz.skill_filter import skill_activation_allowed

        return ActivationDecisions(
            {name: skill_activation_allowed(self._skill_authorization, name) for name in names},
            fail_closed=self._skill_authorization.fail_closed,
        )

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | AIMessage:
        # 解决技能: 激活关于事件循环的决定提供方自动同步
        # API然后把它们交给工人， 线程: 屏蔽处理
        # 器( 技能- 树木读取) 保留其 to_thread
        # 循环时卸载提供方仍然收到授权( ) ——
        # 来自同步授权( ) 线程错误 API 输入路径
        # 由工人线程通过登记处进行分类，所以决定地图按
        # 键是已申报的 Skill.name (线接
        # 者登记查询产生的相同名称),而不是目录名称。
        # 短片这些名字来自随行决定:密制决议将
        # 其再用于入门源，因此无法通过构建来
        # 显示地图误入(而失败的负载意味着条目
        # 绑定无一——没有默默地恢复新入道).
        entry_registry: dict[str, Skill] | object | None = None
        if self._skill_authorization is not None:
            slash_names, entry_paths = self._candidate_activation_targets(request)
            canonical_names, entry_registry = await asyncio.to_thread(self._canonical_names_for_paths, entry_paths)
            activation_decisions = await self._collect_activation_decisions([*slash_names, *canonical_names, *self._assigned_skills])
            self._publish_entry_decisions(request, entry_paths, entry_registry, activation_decisions)
        else:
            activation_decisions = None
        prepared, activation = await asyncio.to_thread(
            self._handle_model_request,
            request,
            hook="awrap_model_call",
            activation_decisions=activation_decisions,
            entry_registry=entry_registry,
        )
        if isinstance(prepared, AIMessage):
            return prepared
        return self._stamp_usage(await handler(prepared), activation)
