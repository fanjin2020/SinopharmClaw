"""Tool error handling middleware and shared runtime middleware builders."""

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from deerflow.agents.middlewares.skill_context import (
    SKILL_CONTEXT_DENIED_KEY,
    SKILL_CONTEXT_ENTRY_KEY,
    _skill_name_from_path,
    _tool_call_id,
    _tool_call_path,
    build_skill_entry_metadata_from_read,
)
from deerflow.agents.middlewares.skill_usage import SKILL_USAGE_KEY, build_skill_usage
from deerflow.agents.middlewares.tool_result_meta import (
    TOOL_META_KEY,
    normalize_tool_result,
    stamp_exception_meta,
)
from deerflow.config.app_config import AppConfig
from deerflow.config.summarization_config import DEFAULT_SKILL_FILE_READ_TOOL_NAMES
from deerflow.constants import DEFAULT_SKILLS_CONTAINER_PATH
from deerflow.subagents.status_contract import (
    format_subagent_result_message,
    make_subagent_additional_kwargs,
)

if TYPE_CHECKING:
    from deerflow.tools.builtins.tool_search import DeferredToolSetup

logger = logging.getLogger(__name__)

_MISSING_TOOL_CALL_ID = "missing_tool_call_id"
_TASK_TOOL_NAME = "task"
_RECOVERY_HINT = "Continue with available context, or choose an alternative tool."


def _stamp_task_exception_status(message: ToolMessage, *, tool_name: str, error: str) -> ToolMessage:
    """Stamp failed metadata on task exception wrappers produced here."""
    if tool_name != _TASK_TOOL_NAME:
        return message
    content, metadata_error = format_subagent_result_message("failed", error=error)
    if not content.endswith((".", "!", "?")):
        content += "."
    message.content = f"{content} {_RECOVERY_HINT}"
    existing = dict(message.additional_kwargs or {})
    existing.update(make_subagent_additional_kwargs("failed", error=metadata_error))
    message.additional_kwargs = existing
    return message


class ToolErrorHandlingMiddleware(AgentMiddleware[AgentState]):
    """Convert tool exceptions into error ToolMessages so the run can continue."""

    def __init__(self, *, app_config: AppConfig | None = None, skill_authorization=None, user_id: str | None = None) -> None:
        super().__init__()
        self._app_config = app_config
        self._skill_authorization = skill_authorization
        self._user_id = user_id
        if app_config is None:
            self._skill_read_tool_names = frozenset(DEFAULT_SKILL_FILE_READ_TOOL_NAMES)
            self._skills_root = DEFAULT_SKILLS_CONTAINER_PATH
        else:
            self._skill_read_tool_names = frozenset(app_config.summarization.skill_file_read_tool_names)
            self._skills_root = app_config.skills.container_path

    def _storage(self):
        # 与 SkillActivationMiddleware
        # 相同的解析顺序: 犬道出自同一个用户范围注册。
        # 登记册必须是用户范围，如果存在用户背景，或每个用
        # 户自定义技能永远不会解决 Skill.name。
        from deerflow.skills.storage import get_or_new_skill_storage, get_or_new_user_skill_storage

        if self._user_id is not None:
            return get_or_new_user_skill_storage(self._user_id, app_config=self._app_config)
        if self._app_config is not None:
            return get_or_new_skill_storage(app_config=self._app_config)
        return get_or_new_skill_storage()

    def _canonical_skill_name(self, skill_md_path: str) -> str:
        """Skill name the authorization layers speak for this SKILL.md path.

        Resolves the container path against the live (user-scoped) registry so
        the ``skill:activate`` target is the declared ``Skill.name`` — the
        directory name and the declared name differ for bundled skills (e.g.
        ``skills/public/vercel-deploy-claimable`` declares ``vercel-deploy``),
        and Layer 1 / slash / describe all authorize the declared name.
        Blocking (skill-tree read): sync handlers and worker threads only.
        Falls back to the path-derived name when the registry can't resolve
        the path (uninstalled skill) — downstream consumers skip those paths
        against the same registry anyway.
        """
        from deerflow.skills.container_registry import build_container_path_registry, canonical_skill_name

        try:
            registry = build_container_path_registry(self._storage())
        except Exception:
            logger.warning("Failed to load the skill registry while resolving a skill read", exc_info=True)
            return _skill_name_from_path(skill_md_path)
        return canonical_skill_name(registry, skill_md_path) or _skill_name_from_path(skill_md_path)

    def _build_error_message(self, request: ToolCallRequest, exc: Exception) -> ToolMessage:
        tool_name = str(request.tool_call.get("name") or "unknown_tool")
        tool_call_id = str(request.tool_call.get("id") or _MISSING_TOOL_CALL_ID)
        detail = str(exc).strip() or exc.__class__.__name__
        if len(detail) > 500:
            detail = detail[:497] + "..."

        content = f"Error: Tool '{tool_name}' failed with {exc.__class__.__name__}: {detail}. {_RECOVERY_HINT}"
        message = ToolMessage(
            content=content,
            tool_call_id=tool_call_id,
            name=tool_name,
            status="error",
        )
        # 这个中相器是例外包装器的出厂者，所以在
        # task_tool 之前提出的任务故障可以自
        # 行建造"司令"仍然携带着同样的结构元数据。
        structured_error = f"{exc.__class__.__name__}: {detail}"
        message = _stamp_task_exception_status(message, tool_name=tool_name, error=structured_error)
        return stamp_exception_meta(message, structured_error)

    def _stamp_skill_read_metadata(
        self,
        message: ToolMessage,
        request: ToolCallRequest,
        *,
        tool_name: str,
        activation_allowed: bool | None = None,
        skill_name: str | None = None,
    ) -> ToolMessage:
        """Stamp the skill-read metadata for one completed read tool result.

        *activation_allowed* carries a ``skill:activate`` decision already
        resolved by the caller — the async path awaits ``aauthorize()`` on the
        event loop before calling this. ``None`` (the sync-path default)
        resolves the decision here with the synchronous ``authorize()``.
        *skill_name* is the already-canonicalized authorization target (the
        async caller resolves it in a worker thread); when omitted, the sync
        path resolves it here.
        """
        if tool_name not in self._skill_read_tool_names:
            return message
        if getattr(message, "status", "success") == "error":
            return message
        tool_meta = message.additional_kwargs.get(TOOL_META_KEY)
        if isinstance(tool_meta, dict) and tool_meta.get("status") == "error":
            return message
        content = message.content if isinstance(message.content, str) else None
        if content is None:
            return message
        path = _tool_call_path(request.tool_call)
        if path is None:
            return message
        entry = build_skill_entry_metadata_from_read(path, content, skills_root=self._skills_root)
        if entry is None:
            return message
        # 阶段3:完成 SKILL.md 在动作范围
        # ``skill:activate`` 决定允许时只读作 *活
        # 化 * 技能(可活化 skill_context
        # 入会，自主密会约束). 分类/可视性层(Layer
        # 1)可能暴露文件本身——动作决定是自动活化路径的大门
        # 模型驱动通过 describe_skill + read_file.
        # 被否定的读取者获得拒绝标记而不是输入元数据，因此
        # extract_skills 跳过它而没有"被忽略技能读取元数据"的警告。
        if self._skill_authorization is not None:
            if skill_name is None:
                skill_name = self._canonical_skill_name(entry["path"])
            if activation_allowed is None:
                from deerflow.authz.skill_filter import skill_activation_allowed

                activation_allowed = skill_activation_allowed(self._skill_authorization, skill_name)
        elif activation_allowed is None:
            # 授权已禁用——能见度(Layer 1)
            # 已经决定成员，所以读取会无条件激活。
            activation_allowed = True
        if not activation_allowed:
            logger.info(
                "Skill file read for '%s' did not activate it: skill:activate denied",
                skill_name or _skill_name_from_path(entry["path"]),
            )
            existing = dict(message.additional_kwargs or {})
            existing[SKILL_CONTEXT_DENIED_KEY] = True
            message.additional_kwargs = existing
            return message
        existing = dict(message.additional_kwargs or {})
        existing[SKILL_CONTEXT_ENTRY_KEY] = dict(entry)
        args = request.tool_call.get("args") or {}
        usage = build_skill_usage(
            path,
            content,
            skills_root=self._skills_root,
            partial=args.get("start_line") is not None or args.get("end_line") is not None,
        )
        if usage is not None:
            existing[SKILL_USAGE_KEY] = usage
        message.additional_kwargs = existing
        return message

    async def _amaybe_stamp(self, result: ToolMessage | Command, request: ToolCallRequest) -> ToolMessage | Command:
        """Async twin of ``_maybe_stamp`` for ``awrap_tool_call``.

        Mirrors the sync structure (plain ToolMessage or Command-carried
        results, tool_call_id matching, untrusted tool-returned kwargs
        scrubbed before stamping) while resolving the canonical authorization
        target and the ``skill:activate`` decision off the event loop in the
        right order: the registry lookup (skill-tree read) goes to a worker
        thread, the provider call is awaited on the loop with
        ``aauthorize()`` — a synchronous ``authorize()`` here would hand
        loop-affine providers the wrong API.
        """
        tool_name = str(request.tool_call.get("name") or "")
        tool_call_id = _tool_call_id(request.tool_call)

        async def stamp(message: ToolMessage) -> None:
            # 工具返回的 kwarg 是不可信的。 只有此中间
            # 软件在检查配置的生产者和路径后可以添加技能证据。
            existing = dict(message.additional_kwargs or {})
            existing.pop(SKILL_CONTEXT_ENTRY_KEY, None)
            existing.pop(SKILL_USAGE_KEY, None)
            message.additional_kwargs = existing
            if tool_call_id is None or str(message.tool_call_id) == tool_call_id:
                allowed: bool | None = None
                skill_name: str | None = None
                probe = self._resolve_skill_read_entry(message, request, tool_name=tool_name)
                if probe is not None and self._skill_authorization is not None:
                    from deerflow.authz.skill_filter import skill_activation_allowed_async

                    skill_name = await asyncio.to_thread(self._canonical_skill_name, probe["path"])
                    allowed = await skill_activation_allowed_async(self._skill_authorization, skill_name)
                self._stamp_skill_read_metadata(message, request, tool_name=tool_name, activation_allowed=allowed, skill_name=skill_name)

        if isinstance(result, ToolMessage):
            await stamp(result)
            return result
        update = getattr(result, "update", None)
        if not isinstance(update, dict):
            return result
        messages = update.get("messages")
        if isinstance(messages, ToolMessage):
            await stamp(messages)
        elif isinstance(messages, (list, tuple)):
            for message in messages:
                if isinstance(message, ToolMessage):
                    await stamp(message)
        return result

    def _resolve_skill_read_entry(
        self,
        message: ToolMessage,
        request: ToolCallRequest,
        *,
        tool_name: str,
    ) -> dict | None:
        """Resolve the skill_context entry a completed read would stamp, if any."""
        if tool_name not in self._skill_read_tool_names:
            return None
        if getattr(message, "status", "success") == "error":
            return None
        content = message.content if isinstance(message.content, str) else None
        if content is None:
            return None
        path = _tool_call_path(request.tool_call)
        if path is None:
            return None
        return build_skill_entry_metadata_from_read(path, content, skills_root=self._skills_root)

    def _maybe_stamp(self, result: ToolMessage | Command, request: ToolCallRequest) -> ToolMessage | Command:
        """Apply producer-bound metadata for tool results that need it."""
        tool_name = str(request.tool_call.get("name") or "")
        tool_call_id = _tool_call_id(request.tool_call)

        def stamp(message: ToolMessage) -> None:
            # 工具返回的 kwarg 是不可信的。 只有此中间
            # 软件在检查配置的生产者和路径后可以添加技能证据。
            existing = dict(message.additional_kwargs or {})
            existing.pop(SKILL_CONTEXT_ENTRY_KEY, None)
            existing.pop(SKILL_USAGE_KEY, None)
            message.additional_kwargs = existing
            if tool_call_id is None or str(message.tool_call_id) == tool_call_id:
                self._stamp_skill_read_metadata(message, request, tool_name=tool_name)

        if isinstance(result, ToolMessage):
            stamp(result)
            return result
        update = getattr(result, "update", None)
        if not isinstance(update, dict):
            return result
        messages = update.get("messages")
        if isinstance(messages, ToolMessage):
            stamp(messages)
        elif isinstance(messages, (list, tuple)):
            for message in messages:
                if isinstance(message, ToolMessage):
                    stamp(message)
        return result

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        try:
            result = handler(request)
        except GraphBubbleUp:
            # 保存 LangGraph 控制-流信号(中断/暂停/再接).
            raise
        except Exception as exc:
            logger.exception("Tool execution failed (sync): name=%s id=%s", request.tool_call.get("name"), request.tool_call.get("id"))
            return self._build_error_message(request, exc)
        return self._maybe_stamp(
            normalize_tool_result(result, tool_call_id=str(request.tool_call.get("id") or "")),
            request,
        )

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        try:
            result = await handler(request)
        except GraphBubbleUp:
            # 保存 LangGraph 控制-流信号(中断/暂停/再接).
            raise
        except Exception as exc:
            logger.exception("Tool execution failed (async): name=%s id=%s", request.tool_call.get("name"), request.tool_call.get("id"))
            return self._build_error_message(request, exc)
        return await self._amaybe_stamp(
            normalize_tool_result(result, tool_call_id=str(request.tool_call.get("id") or "")),
            request,
        )


def _execution_guards(app_config: AppConfig, authorization_provider, authorization_infrastructure_tools: Iterable[object] = ()) -> list[AgentMiddleware]:
    """先执行工具授权，再应用独立的策略检查。两者与普通运行共用相同配置。"""
    guards: list[AgentMiddleware] = []
    authorization_config = app_config.authorization
    if authorization_config.enabled is True:
        if authorization_provider is None:
            from deerflow.authz.runtime import resolve_authorization_provider

            authorization_provider = resolve_authorization_provider(authorization_config)
        if authorization_provider is not None:
            from deerflow.authz.adapter import GuardrailAuthorizationAdapter
            from deerflow.guardrails.middleware import GuardrailMiddleware

            guards.append(
                GuardrailMiddleware(
                    GuardrailAuthorizationAdapter(
                        authorization_provider,
                        default_role=authorization_config.default_role,
                        infrastructure_tools=authorization_infrastructure_tools,
                    ),
                    fail_closed=authorization_config.fail_closed,
                )
            )

    # 部署方配置的独立策略与账号授权均需生效。
    guardrails_config = app_config.guardrails
    if guardrails_config.enabled and guardrails_config.provider:
        import inspect

        from deerflow.guardrails.middleware import GuardrailMiddleware
        from deerflow.reflection import resolve_variable

        provider_cls = resolve_variable(guardrails_config.provider.use)
        provider_kwargs = dict(guardrails_config.provider.config) if guardrails_config.provider.config else {}
        # 仅向支持 framework 参数的提供方传递框架标识，保留已有的配置发现协议。
        if "framework" not in provider_kwargs:
            try:
                sig = inspect.signature(provider_cls.__init__)
                if "framework" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                    provider_kwargs["framework"] = "deerflow"
            except (ValueError, TypeError):
                pass
        provider = provider_cls(**provider_kwargs)
        guards.append(GuardrailMiddleware(provider, fail_closed=guardrails_config.fail_closed, passport=guardrails_config.passport))

    return guards


def build_restricted_runtime_middlewares(*, app_config: AppConfig, authorization_provider=None, has_tools: bool) -> list[AgentMiddleware]:
    """沿用输入保护与执行审计，不向草稿和数据库智能体添加文件、沙箱或其他工具。"""
    from deerflow.agents.middlewares.input_sanitization_middleware import InputSanitizationMiddleware

    middlewares: list[AgentMiddleware] = [InputSanitizationMiddleware()]
    if app_config.pii_redaction.enabled:
        from deerflow.agents.middlewares.pii_redaction_middleware import PiiRedactionMiddleware

        middlewares.append(PiiRedactionMiddleware(app_config.pii_redaction))
    if has_tools:
        from deerflow.agents.middlewares.sandbox_audit_middleware import SandboxAuditMiddleware

        if app_config.verification.receipts_enabled:
            from deerflow.agents.middlewares.tool_receipt_middleware import ToolReceiptMiddleware

            middlewares.append(ToolReceiptMiddleware(render_mode=app_config.verification.receipts_render_mode))
        middlewares.extend(_execution_guards(app_config, authorization_provider))
        middlewares.append(SandboxAuditMiddleware())
        middlewares.append(ToolErrorHandlingMiddleware(app_config=app_config))
    return middlewares


def _build_runtime_middlewares(
    *,
    app_config: AppConfig,
    include_uploads: bool,
    include_dangling_tool_call_patch: bool,
    lazy_init: bool = True,
    receipts_render_mode: str = "delegation_only",
    authorization_provider=None,
    authorization_infrastructure_tools: Iterable[object] = (),
    available_skills: set[str] | None = None,
    owns_agent_skill_projection: bool = True,
    skill_authorization=None,
    user_id: str | None = None,
) -> list[AgentMiddleware]:
    """Build shared base middlewares for agent execution."""
    from deerflow.agents.middlewares.input_sanitization_middleware import InputSanitizationMiddleware
    from deerflow.agents.middlewares.knowledge_scope_middleware import KnowledgeScopeMiddleware
    from deerflow.agents.middlewares.llm_error_handling_middleware import LLMErrorHandlingMiddleware
    from deerflow.agents.middlewares.thread_data_middleware import ThreadDataMiddleware
    from deerflow.agents.middlewares.tool_output_budget_middleware import ToolOutputBudgetMiddleware
    from deerflow.agents.middlewares.tool_result_sanitization_middleware import ToolResultSanitizationMiddleware
    from deerflow.sandbox.middleware import SandboxMiddleware

    # 第1层——最外层 wrap_model_call 的包装(列出外层-内层).
    # InputSanitizationMiddleware 是第一个，
    # 所以它成为最外层的包裹——被消毒的信息是每个内层中件所看到的。
    # ToolResultSanitizationMiddleware 镜像
    # 了另一个不可信内容的入门点的守护符: 远程工具结果 web_fetch
    # / web_search 获得相同的框架/注入- 标杆中和。 它坐落
    # 在 ToolOutputBudgetMiddleware 的内部( 后
    # 面列出), 所以它首先中和原始工具输出。 预算包装器然后切除已经存在的
    # 中和文本。
    outer_wrappers: list[AgentMiddleware] = [
        InputSanitizationMiddleware(),
        KnowledgeScopeMiddleware(),
        ToolOutputBudgetMiddleware.from_app_config(app_config),
        ToolResultSanitizationMiddleware(),
    ]
    if app_config.pii_redaction.enabled:
        from deerflow.agents.middlewares.pii_redaction_middleware import PiiRedactionMiddleware

        # 上一个列表， 因此它是最内层-1 包: 工具结果为 PII- 之
        # 前被涂过 ToolResultSanitizationMiddleware
        # 中和标签和 ToolOutputBudgetMiddleware
        # 将超大复制件外接到磁盘( 因此这些复制件持有已编辑的文
        # 本), 用户信件在其它请求重写后到达( 问题)。 #3190).
        outer_wrappers.append(PiiRedactionMiddleware(app_config.pii_redaction))

    # 第2层—— before_agent 的钩子可以读取/注释线程范围数据。
    thread_hooks: list[AgentMiddleware] = [
        ThreadDataMiddleware(lazy_init=lazy_init),
    ]
    if include_uploads:
        from deerflow.agents.middlewares.uploads_middleware import UploadsMiddleware

        thread_hooks.append(UploadsMiddleware())
    thread_hooks.append(
        SandboxMiddleware(
            lazy_init=lazy_init,
            available_skills=available_skills,
            owns_agent_skill_projection=owns_agent_skill_projection,
        )
    )

    # 第3层——后处理附件仅限中件。
    tail: list[AgentMiddleware] = []
    if include_dangling_tool_call_patch:
        from deerflow.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware

        tail.append(DanglingToolCallMiddleware())
    tail.append(LLMErrorHandlingMiddleware(app_config=app_config))

    # ToolReceiptMiddleware 是最外层的 wrap_tool_call
    # 层: 护卫， SandboxAudit, ReadBeforeWrite,
    # 以及 ToolProgress 能够用自己的电话来电短路 ToolMessage,
    # 以及 SandboxAudit 重新建立中度风险结果——内部接收层将错过
    # 这些结果，并默默地将分类账相隔开。 deerflow_tool_meta 打开
    # 正常结果 ToolErrorHandling 在内部回路
    # 和自封短路消息上盖上。其余回倒到 message.status
    # (见 make_tool_receipt )。
    verification_config = app_config.verification
    if verification_config.receipts_enabled:
        from deerflow.agents.middlewares.tool_receipt_middleware import ToolReceiptMiddleware

        tail.append(ToolReceiptMiddleware(render_mode=receipts_render_mode))

    # 在任何政策检查论证之前先解决。 接收件也包含这
    # 一层， 因此未知的处理错误仍然是分类账的一部分。
    if app_config.tool_artifacts.enabled and app_config.tool_artifacts.resolve_handles_in_args:
        from deerflow.agents.middlewares.artifact_resolution_middleware import ArtifactResolutionMiddleware

        tail.append(ArtifactResolutionMiddleware(config=app_config.tool_artifacts))

    tail.extend(_execution_guards(app_config, authorization_provider, authorization_infrastructure_tools))

    from deerflow.agents.middlewares.sandbox_audit_middleware import SandboxAuditMiddleware

    tail.append(SandboxAuditMiddleware())

    # ReadBeforeWriteMiddleware 是最外层的写出门: 它会块写到
    # 当前版本中模型没有读取的文件。 它必须坐到外面 ToolProgress 财务报告
    # 和已审计财务报表 ToolErrorHandling 以便被封杀的写作立即返回，而
    # 不消耗 ToolProgress 插槽。中间软件邮票 deerflow_tool_meta
    # 关闭的 ToolMessage 自己是这样下游呼叫者得到一个很好的结果,
    # wrap_model_call elides 死者请求数据被封杀的
    # 来自模式约束请求(配置-gated,状态未受影响)的被封杀的呼叫。
    if app_config.read_before_write.enabled:
        from deerflow.agents.middlewares.read_before_write_middleware import ReadBeforeWriteMiddleware

        tail.append(ReadBeforeWriteMiddleware(config=app_config.read_before_write))

    # ToolProgressMiddleware 必须是外(下指数),所以它的 wrap_tool_call 处理器链包括
    # ToolErrorHandlingMiddleware (内),在 ToolProgressMiddleware 之前的
    # 每个结果上所刻的邮票 deerflow_tool_meta 在_update_state_from_result上读取。
    # 框架规则:列表中第一为最外层 types.py:" Compose,列表中第一为最外层".
    tool_progress_config = app_config.tool_progress
    if tool_progress_config.enabled:
        from deerflow.agents.middlewares.tool_progress_middleware import ToolProgressMiddleware

        tail.append(ToolProgressMiddleware.from_config(tool_progress_config))

    tail.append(ToolErrorHandlingMiddleware(app_config=app_config, skill_authorization=skill_authorization, user_id=user_id))
    # 人工捕获是一个读取状态信息的 `before_model`
    # 钩子，因此它在工具执行包链中的位置在功能上无关:
    # 它总是看到正常结果存储在状态中，错误结果(status = "
    # error")在提取时被跳过。它仅为可读性而附加在
    # ToolErrorHandlingMiddleware 之后。它只捕捉轻量级元数据，
    # 所以 ToolOutputBudgetMiddleware 截
    # 取内容不影响它。配置的上限 max_entries 是强制执行的。
    # 中间软件在它发出更新时在其中。没有组装时间副作用。
    if app_config.tool_artifacts.enabled:
        from deerflow.agents.middlewares.artifact_capture_middleware import ArtifactCaptureMiddleware

        tail.append(ArtifactCaptureMiddleware(config=app_config.tool_artifacts))

    middlewares = [*outer_wrappers, *thread_hooks, *tail]

    # 定购不变量在 deerflow.extensions.ordering
    # 中申报，并在编组者结
    # 束时验证一次，然后将扩展贡献合并——否则，一笔捐
    # 款可以悄悄地扭转这个建材者已经检查过的不变量。
    return middlewares


def build_lead_runtime_middlewares(
    *,
    app_config: AppConfig,
    lazy_init: bool = True,
    authorization_provider=None,
    deferred_setup: "DeferredToolSetup | None" = None,
    available_skills: set[str] | None = None,
    owns_agent_skill_projection: bool = True,
    skill_authorization=None,
    user_id: str | None = None,
) -> list[AgentMiddleware]:
    """Middlewares shared by lead agent runtime before lead-only middlewares."""
    return _build_runtime_middlewares(
        app_config=app_config,
        include_uploads=True,
        include_dangling_tool_call_patch=True,
        lazy_init=lazy_init,
        # 牵头人只在处理结果子智能体时才制作收据分类账(默认 "
        # delegation_only );盖章时始终保持。
        receipts_render_mode=app_config.verification.receipts_render_mode,
        authorization_provider=authorization_provider,
        available_skills=available_skills,
        owns_agent_skill_projection=owns_agent_skill_projection,
        authorization_infrastructure_tools=((deferred_setup.tool_search_tool,) if authorization_provider is not None and deferred_setup is not None and deferred_setup.tool_search_tool is not None else ()),
        skill_authorization=skill_authorization,
        user_id=user_id,
    )


def build_subagent_runtime_middlewares(
    *,
    app_config: AppConfig | None = None,
    model_name: str | None = None,
    lazy_init: bool = True,
    deferred_setup: "DeferredToolSetup | None" = None,
    mcp_routing_middleware: AgentMiddleware | None = None,
    agent_name: str | None = None,
    available_skills: set[str] | None = None,
    user_id: str | None = None,
    authorization_provider=None,
    skill_authorization=None,
    extensions=None,
) -> list[AgentMiddleware]:
    """Middlewares shared by subagent runtime before subagent-only middlewares."""
    if app_config is None:
        from deerflow.config import get_app_config

        app_config = get_app_config()

    from deerflow.extensions import get_agent_build_extensions

    resolved_extensions = extensions if extensions is not None else get_agent_build_extensions()

    middlewares = _build_runtime_middlewares(
        app_config=app_config,
        include_uploads=False,
        include_dangling_tool_call_patch=True,
        lazy_init=lazy_init,
        # 子智能体链条总是使分类账变得不简单:引用是在子智能体上
        # 下文中产生的——没有分类账，没有引用，第1层是惰性的。
        receipts_render_mode="always",
        authorization_provider=authorization_provider,
        authorization_infrastructure_tools=((deferred_setup.tool_search_tool,) if authorization_provider is not None and deferred_setup is not None and deferred_setup.tool_search_tool is not None else ()),
        owns_agent_skill_projection=False,
        skill_authorization=skill_authorization,
        user_id=user_id,
    )

    # 启用/配置的技能可以发现元数据，而不是对工具集
    # 的权威。斜线激活或完成 SKILL.md 读
    # 取了技能体(并绑定其所需的机密)而不缩小工具;
    # 智能体装配/执行授权拥有许可上限。
    from deerflow.agents.middlewares.skill_activation_middleware import SkillActivationMiddleware

    slash_source_owner_token = secrets.token_urlsafe(24)
    middlewares.append(
        SkillActivationMiddleware(
            available_skills=available_skills,
            app_config=app_config,
            user_id=user_id,
            slash_source_owner_token=slash_source_owner_token,
            skill_authorization=skill_authorization,
        )
    )
    if deferred_setup is not None and deferred_setup.deferred_names:
        from deerflow.agents.middlewares.tool_promotion_audit_middleware import DeferredToolPromotionAuditMiddleware

        middlewares.append(DeferredToolPromotionAuditMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))

    if model_name is None and app_config.models:
        model_name = app_config.models[0].name

    model_config = app_config.get_model_config(model_name) if model_name else None
    if model_config is not None and model_config.supports_vision:
        from deerflow.agents.middlewares.view_image_middleware import ViewImageMiddleware

        middlewares.append(ViewImageMiddleware())

    if mcp_routing_middleware is not None:
        middlewares.append(mcp_routing_middleware)

    # 隐藏被推迟 MCP 的工具计划从子智能体的模型绑定到
    # tool_search 推广。这是与领先智能体相同的线条。
    # 被推迟的集 + 目录散列来自构建时间设置(从子智能体的
    # 被授权工具列表中组装); 升级从图表状态读取。 空/无设
    # 置( 已失效或无 MCP 工具幸存) 是纯粹的禁用程序。
    if deferred_setup is not None and deferred_setup.deferred_names:
        from deerflow.agents.middlewares.deferred_tool_filter_middleware import DeferredToolFilterMiddleware

        middlewares.append(DeferredToolFilterMiddleware(deferred_setup.deferred_names, deferred_setup.catalog_hash))
        from deerflow.agents.middlewares.mcp_routing_middleware import assert_mcp_routing_before_deferred_filter

        assert_mcp_routing_before_deferred_filter(middlewares)

    # LoopDetectionMiddleware -子智能体继承了今天
    # 所有铅出行的卫士(参见#3875):没有循环检测，一个已退化子智能体
    # 的工具回路运行不受限制，直到 ``max_turns``,每次转弯(所
    # 报道的4.4M-托肯活化)重新延长上下文。 镜像前链，从而检测出并打
    # 破了回路。 子智能体不允许 ``task``,所以只有工具回路运行。
    # 高压可以在这里开火——没有递归-放逐路径可以让假阳性上。
    # 登记在 SafetyFinishReasonMiddleware 以前(名单中更早)。
    # LangChain 发送 after_model 钩入 REVERSE 登记令，所以
    # SafetyFinishReasonMiddleware (下文说明)先行执行，并
    # 剥去安全终止 tool_calls; LoopDetectionMiddleware
    # 然后记录被清理的消息。这是位置 SafetyFinishReasonMiddleware
    # 文档字符串需要 (“ 之后的注册符” LoopDetection") 并镜像主角
    # 链 ``lead_agent/agent.py``. 第一阶段 #
    # 3875; 具有可引导可见的停止理由的决定性转会/托起预算是第二阶段。
    loop_detection_config = app_config.loop_detection
    if loop_detection_config.enabled:
        from deerflow.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware

        middlewares.append(LoopDetectionMiddleware.from_config(loop_detection_config))

    # TokenBudgetMiddleware — 子智能体继承了今天
    # 领先者的任何成本支持( )#3875 第二阶段:堕落子智能体可以在
    # 4M 运行前先烧掉病态符号体积( 已报告的 4M 运行)
    # max_turns显示领先环节，让每个预算都硬性地投入
    # ``subagents.token_budget`` 默认启用。 代理服务器通过
    # ``subagents.agents.<name>.token_budget``.
    # 硬站不升起- 它剥出 tool_calls,所以跑步完成后有最后的答案——执行
    # 者读作 ``consume_stop_reason`` 来标记完成的结果
    # ``token_capped``,国家按键是 run_id,每个任务运行都会建立一个新鲜
    # 的中件实例(见 ``executor._create_agent`` ),所以。
    # 平行子智能体不能交叉污染，即使它们与上下文中的母体
    # thread_id / run_id 有共同关系。
    #
    # 默认-上限耦合#3875 第3阶段审查:默认 ``max_tokens``
    # 被重新与 ``summarization.enabled``
    # 相并并并合——当收缩时为1M,当关闭时为2M。这
    # ONLY 适用于默认。一个用户设置的预算(全球或每名代理人)总是
    # 胜出，所以一个被固定值的部署从不会通过翻转总和切换而默地改变。
    summarization_enabled = app_config.summarization.enabled
    if agent_name is not None:
        token_budget_config = app_config.subagents.get_token_budget_for(agent_name, summarization_enabled=summarization_enabled)
    else:
        token_budget_config = app_config.subagents.token_budget
    if token_budget_config.enabled:
        from deerflow.agents.middlewares.token_budget_middleware import TokenBudgetMiddleware

        middlewares.append(TokenBudgetMiddleware.from_config(token_budget_config))

    from deerflow.agents.middlewares.configured_extensions import load_configured_extension_middlewares

    middlewares.extend(load_configured_extension_middlewares(app_config))

    # 同样的提供方输出长的守护铅智能体使用。 A子智能体解答在
    # 模型输出限下被切断的答案会以干净 ``completed``
    # 的方式到达铅，而在该边界被截断的工具调用仍然会被
    # 执行。 中件会掉出这样的工具调用并被曝光
    # ``consume_stop_reason``,因此执行者会标出结果。
    # ``model_length_capped``. 安全前注册，
    # 如在铅链上，所以逆序 after_model 调度先运行安全。
    from deerflow.agents.middlewares.model_length_finish_reason_middleware import ModelLengthFinishReasonMiddleware

    middlewares.append(ModelLengthFinishReasonMiddleware())

    # 同样提供方安全终结后守卫了铅智能体——子智能体同样被
    # 被截取 tool_calls 以 finish_reason
    # = content_filter 回还(和
    # 朋友),坏的呼声会再通过任务工具结果向铅智能体回传。
    safety_config = app_config.safety_finish_reason
    if safety_config.enabled:
        from deerflow.agents.middlewares.safety_finish_reason_middleware import SafetyFinishReasonMiddleware

        middlewares.append(SafetyFinishReasonMiddleware.from_config(safety_config))

    # DurableContextMiddleware #4039
    # ——汇总存储了 ``summary_text`` 国道中收紧的
    # 历史，而不是将摘要信息回写到 ``messages``. 镜
    # 像引领链这样子智能体将摘要项目入后期的模型请求。否则，信息计数
    # 保存政策可以留下一个助理工具调用+工具结果尾巴，没有主要用户。
    # 上下文，严格提供方拒绝。同样的中间软件在原始
    # 读取结果被压缩时，也保持了技能参考的持久性。
    from deerflow.agents.middlewares.durable_context_middleware import DurableContextMiddleware

    middlewares.append(
        DurableContextMiddleware(
            skills_container_path=app_config.skills.container_path,
            skill_file_read_tool_names=app_config.summarization.skill_file_read_tool_names,
            inject_tool_artifacts=app_config.tool_artifacts.enabled and app_config.tool_artifacts.inject_model_context,
            pii_redaction_config=getattr(app_config, "pii_redaction", None),
            # 已渲染的"主动技能"提醒隐藏了
            # 否认的提供方条目。决定由共享
            # 链符下激活的中间软件每步发布。
            skill_authorization=skill_authorization,
            entry_decisions_owner_token=slash_source_owner_token,
        )
    )

    # DeerFlowSummarizationMiddleware -
    # 子智能体继承了今天铅上下文收缩#3875 第3阶段:深层研究子智能
    # 体 ``max_turns`` 至150可以累积>一M 累计输入
    # max_turns /出出/ token_budget 进行接触，
    # 尽管第二阶段的预算现在封顶了病态尾巴。 Gate on SAME.
    # ``app_config.summarization.enabled``
    # 切换铅读取(每个维护者在#3875中的指导),所以一个单一的配置覆盖了两个链
    # 条——没有单独的 ``subagents.summarization``
    # 字段。 共享工厂在总和被禁用时返回 ``None``,因此在开关关闭时，这是
    # 纯粹的不开放。 Trigger/keep/model/prompt 都来自
    # 同样的 ``summarization``,
    # 配置铅读取， 所以两个链子不能漂移。
    #
    # 位置与铅链不同:铅附件为总和 BEFORE,警卫为三分管(
    # loop/token/security),此处为后附 AFTER。
    # 这是良性的——收缩在 ``before_model`` 中
    # 而不论相对位置，而警卫中相器则在 ``after_model``
    # 中记账，但注意到是因为相对顺序不是一准确的镜像。
    #
    # ``skip_memory_flush=True``:工厂别附
    # ``memory_flush_hook`` (当
    # ``memory.enabled`` ),将预合信息冲入由 ``thread_id``
    # 键入的耐用记忆队列。 子智能体分享上下文的母体
    # ``thread_id``,所以不跳过钩子 a子智能体的内部转折会被写入。
    # 进入 PARENT 会话耐用记忆(#3875 第3阶段审查).
    #
    # 中间软件通过 ``RemoveMessage(id=REMOVE_ALL_MESSAGES)``
    # 改写历史，缩小了消息频道中跑;
    # ``capture_new_step_messages`` 必须能
    # 容忍收缩(参见 ``step_events.py`` ),或者会放
    # 下收缩点后所捕获的步子。 它不会执行 ``consume_stop_reason``,
    # 因此不会干扰第二阶段的护卫-盖-截站-理由通道。
    from deerflow.agents.middlewares.summarization_middleware import create_summarization_middleware

    summarization_middleware = create_summarization_middleware(
        app_config=app_config,
        skip_memory_flush=True,
        archive_task_history=False,
        # 子智能体's solved model 是虚模相通
        # 的真理来源: 子智能体上下文/可配置不携带孩子模型
        # (它继承了父母的),所以直接传承它就是使一个有区别的
        # 模型子智能体用自己的模型来总结，而不是父母的模型。
        run_model_name=model_name,
        extensions=resolved_extensions,
    )
    if summarization_middleware is not None:
        middlewares.append(summarization_middleware)

    # ModelContentCompatibilityMiddleware
    # ——子智能体链重放主角所玩的同名检查
    # ToolMessages,包括转换层固定 MCP
    # ResourceLink 前的任何书面记录，结果坚持到 URL
    # -出源文件块，查特补全器在以后的每一个模型调用中都拒绝。
    # ; 将“ 领导链”; 放在 DurableContext
    # / 简略化之后， 这样它就能看到压缩的、
    # 重投的电文列表。 请求视图中只写到子智能体检查点。
    from deerflow.agents.middlewares.model_content_compatibility_middleware import ModelContentCompatibilityMiddleware

    middlewares.append(ModelContentCompatibilityMiddleware())

    # SubagentDateContextMiddleware #4781
    # ——在第一次模式调用前输入框架自有的时间上下文，而不登记领先智
    # 能体 DynamicContextMiddleware. 后者还读取
    # 了用户记忆，进行持续 ID 的互换，并处理午夜更新。没有哪个属于一
    # 发子智能体的行中。 ) 这个只日期提醒故意没有 AppConfig.
    # 或记忆依赖性。
    from deerflow.agents.middlewares.dynamic_context_middleware import SubagentDateContextMiddleware

    middlewares.append(SubagentDateContextMiddleware())

    # SystemMessageCoalescingMiddleware (#4040, #4781) — DurableContextMiddleware
    # 以上可插入 ``SystemMessage(authority_contract)``,
    # 而只添加日期的中间软件会添加另一个隐藏 SystemMessage 领先
    # 之后子智能体即时。多条或非主线系统消息正是严格的后端(vLLM/SGLang/
    # Quen/ Anthropic)拒绝。将最内层的相接器加起来， 每一个
    # SystemMessage 成为领先者 ``system_message`` 自动调试
    # 发出请求。 它只重写了每请求请求数据( 编号 ``after_model``
    # / ``consume_stop_reason`` ), 因此
    # 它没有进入第二阶段的护卫- 封口通道， 并且遵守持久的权威和日期背景。
    from deerflow.agents.middlewares.system_message_coalescing_middleware import SystemMessageCoalescingMiddleware

    middlewares.append(SystemMessageCoalescingMiddleware())

    from deerflow_extension_api import AgentScope

    from deerflow.extensions.stack import compose_with_extensions

    if not resolved_extensions.has_middleware_contributors:
        return compose_with_extensions(middlewares, AgentScope.SUBAGENT, None, resolved_extensions)

    from deerflow_extension_api import AgentBuildContext

    from deerflow.extensions.policy import project_host_policy

    return compose_with_extensions(
        middlewares,
        AgentScope.SUBAGENT,
        AgentBuildContext(
            scope=AgentScope.SUBAGENT,
            agent_name=agent_name,
            model_name=model_name,
            policy=project_host_policy(
                app_config,
                token_budget_config=token_budget_config,
                max_subagents_per_run=None,
            ),
        ),
        resolved_extensions,
    )
