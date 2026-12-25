import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from typing import Any

from sinopharm_extension_api import (
    EXTENSION_PLUGIN_AUTHZ_RESOLVER_ASYNC_KEY,
    EXTENSION_PLUGIN_AUTHZ_RESOLVER_KEY,
    EXTENSION_PRINCIPAL_RESOLVER_KEY,
    RUN_EVIDENCE_READER_RESOLVER_KEY,
    ExtensionPrincipal,
)
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.gateway.auth_disabled import AUTH_SOURCE_INTERNAL, AUTH_SOURCE_PAT, warn_if_auth_disabled_enabled
from app.gateway.auth_middleware import AuthMiddleware
from app.gateway.browser_capability import ensure_browser_runtime_available
from app.gateway.config import get_gateway_config
from app.gateway.csrf_middleware import CORS_EXPOSED_HEADERS, CSRFMiddleware, get_configured_cors_origins
from app.gateway.deps import langgraph_runtime, multi_process_deployment
from app.gateway.health import READINESS_CHECKPOINTER_CONFIG_ATTR, READINESS_PROVISIONER_URL_ATTR, readiness_payload
from app.gateway.routers import (
    agents,
    artifacts,
    assistants_compat,
    auth,
    browser,
    capabilities,
    channel_connections,
    channels,
    console,
    database_sources,
    features,
    feedback,
    github_webhooks,
    im_notification_preferences,
    input_polish,
    integrations,
    knowledge,
    mcp,
    mcp_tasks,
    memory,
    models,
    personal_mcp,
    plugins,
    project_documents,
    project_thread_files,
    projects,
    runs,
    scheduled_tasks,
    skill_mutations,
    skill_studio,
    skills,
    subagent_batches,
    subagents,
    suggestions,
    thread_activity,
    thread_runs,
    threads,
    trash,
    uploads,
    user_preferences,
)
from app.gateway.trace_middleware import TraceMiddleware
from sinopharm.config import app_config as sinopharm_app_config
from sinopharm.logging_config import DEFAULT_LOG_DATE_FORMAT, DEFAULT_LOG_FORMAT, configure_logging
from sinopharm.sandbox.sandbox_provider import hold_sandbox_shutdown_ownership
from sinopharm.tracing.monocle import setup_monocle_tracing_if_enabled
from sinopharm.uploads.manager import cleanup_stale_upload_staging_files
from sinopharm.utils.file_io import await_drained

AppConfig = sinopharm_app_config.AppConfig
get_app_config = sinopharm_app_config.get_app_config

# 默认日志配置，启动阶段（lifespan）会按 config.yaml 的 log_level 覆盖。
logging.basicConfig(
    level=logging.INFO,
    format=DEFAULT_LOG_FORMAT,
    datefmt=DEFAULT_LOG_DATE_FORMAT,
)

logger = logging.getLogger(__name__)

# 优雅关闭（lifespan shutdown）钩子的超时预算（秒）。
# 已启动且不可取消的工作可能需要额外的收尾时间。
_SHUTDOWN_HOOK_TIMEOUT_SECONDS = 5.0

# 检索索引是衍生状态， 因此关闭仅等待它的启动重建。 光子记忆刷新会保留它的全部配置预算。
_RETRIEVAL_WARM_SHUTDOWN_TIMEOUT_SECONDS = 1.0


def _installed_plugin_namespace(request: Request, namespace: str) -> bool:
    """True when *namespace* is a plugin installed for this app instance."""
    state = getattr(getattr(request, "app", None), "state", None)
    loaded = getattr(state, "extensions", None)
    for _, plugin in getattr(loaded, "plugins", ()):
        if plugin.namespace == namespace:
            return True
    return False


def _resolve_extension_plugin_management(request: Request, namespace: str, scope: str = "read") -> bool | None:
    """Answer a contributed route's ``plugin_management`` question (sync callers).

    ``None`` means the host cannot answer — an unknown plugin or an anonymous
    caller — and the public helper turns that into a denial. ``True``/``False``
    are decisions: ``True`` when authorization is disabled, so a deployment that
    turns authorization off does not start 403-ing enterprise routes, and
    ``False`` for a policy denial or a configuration that cannot be read (that
    resolution layer is fail-closed).

    Runs in the caller's thread: a FastAPI ``def`` endpoint is executed in the
    thread pool, which is where a synchronous caller legitimately lives. An
    async endpoint must use :func:`_resolve_extension_plugin_management_async`.
    """
    from app.gateway.authz import _PluginAuthorizationUnavailable, resolve_plugin_authorization
    from sinopharm.authz.plugin_authz import PluginAuthorizationError, enforce_plugin_management

    if not _installed_plugin_namespace(request, namespace):
        return None
    try:
        provider, principal, app_config = resolve_plugin_authorization(request)
    except _PluginAuthorizationUnavailable as unavailable:
        return not unavailable.fail_closed
    if provider is None:
        return True
    if principal is None:
        return None
    try:
        enforce_plugin_management(
            principal=principal,
            app_config=app_config,
            namespace=namespace,
            write=scope == "write",
            provider=provider,
        )
    except PluginAuthorizationError:
        return False
    return True


async def _resolve_extension_plugin_management_async(request: Request, namespace: str, scope: str = "read") -> bool | None:
    """Async counterpart of :func:`_resolve_extension_plugin_management`."""
    from app.gateway.authz import _PluginAuthorizationUnavailable, aresolve_plugin_authorization
    from sinopharm.authz.plugin_authz import PluginAuthorizationError, aenforce_plugin_management

    if not _installed_plugin_namespace(request, namespace):
        return None
    try:
        provider, principal, app_config = await aresolve_plugin_authorization(request)
    except _PluginAuthorizationUnavailable as unavailable:
        return not unavailable.fail_closed
    if provider is None:
        return True
    if principal is None:
        return None
    try:
        await aenforce_plugin_management(
            principal=principal,
            app_config=app_config,
            namespace=namespace,
            write=scope == "write",
            provider=provider,
        )
    except PluginAuthorizationError:
        return False
    return True


async def _ensure_admin_user(app: FastAPI) -> None:
    """Startup hook: handle first boot and migrate orphan threads otherwise.

    After admin creation, migrate orphan threads from the LangGraph
    store (metadata.user_id unset) to the admin account. This is the
    "no-auth → with-auth" upgrade path: users who ran SinopharmClaw without
    authentication have existing LangGraph thread data that needs an
    owner assigned.
        First boot (no admin exists):
            - Does NOT create any user accounts automatically.
            - The operator must visit ``/setup`` to create the first admin.

    Subsequent boots (admin already exists):
      - Runs the one-time "no-auth → with-auth" orphan thread migration for
        existing LangGraph thread metadata that has no user_id.

    No SQL persistence migration is needed: the four user_id columns
    (threads_meta, runs, run_events, feedback) only come into existence
    alongside the auth module via create_all, so freshly created tables
    never contain NULL-owner rows.
    """
    from sqlalchemy import select

    from app.gateway.deps import get_local_provider
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.user.model import UserRow

    try:
        provider = get_local_provider()
    except RuntimeError:
        # 在一些测试/启动路径中，无法初始化认证持久性。
        # 跳过管理员迁移工作而不是失败网关启动。
        logger.warning("Auth persistence not ready; skipping admin bootstrap check")
        return

    sf = get_session_factory()
    if sf is None:
        return

    admin_count = await provider.count_admin_users()

    if admin_count == 0:
        logger.info("=" * 60)
        logger.info("  First boot detected — no admin account exists.")
        logger.info("  Visit /setup to complete admin account creation.")
        logger.info("=" * 60)
        return

    # 行政已经存在——运行的孤儿会话迁移任何 LangGraph
    # 会话(元数据),这些迁移在认证模块之前就已经存在了。
    async with sf() as session:
        stmt = select(UserRow).where(UserRow.system_role == "admin").limit(1)
        row = (await session.execute(stmt)).scalar_one_or_none()

    if row is None:
        return  # 不应发生(以上 admin_count > 0),但应安全。

    admin_id = str(row.id)

    # LangGraph 储存孤儿迁移——非致命。
    # 这涵盖了现有用户的"No-auth → 有-auth"升级路径。
    # LangGraph 会话元数据没有 user_id 设定。
    store = getattr(app.state, "store", None)
    if store is not None:
        try:
            migrated = await _migrate_orphaned_threads(store, admin_id)
            if migrated:
                logger.info("Migrated %d orphan LangGraph thread(s) to admin", migrated)
        except Exception:
            logger.exception("LangGraph thread migration failed (non-fatal)")


async def _iter_store_items(store, namespace, *, page_size: int = 500):
    """Paginated async iterator over a LangGraph store namespace.

    Replaces the old hardcoded ``limit=1000`` call with a cursor-style
    loop so that environments with more than one page of orphans do
    not silently lose data. Terminates when a page is empty OR when a
    short page arrives (indicating the last page).
    """
    offset = 0
    while True:
        batch = await store.asearch(namespace, limit=page_size, offset=offset)
        if not batch:
            return
        for item in batch:
            yield item
        if len(batch) < page_size:
            return
        offset += page_size


async def _migrate_orphaned_threads(store, admin_user_id: str) -> int:
    """Migrate LangGraph store threads with no user_id to the given admin.

    Uses cursor pagination so all orphans are migrated regardless of
    count. Returns the number of rows migrated.
    """
    migrated = 0
    async for item in _iter_store_items(store, ("threads",)):
        metadata = item.value.get("metadata", {})
        if not metadata.get("user_id"):
            metadata["user_id"] = admin_user_id
            item.value["metadata"] = metadata
            await store.aput(("threads",), item.key, item.value)
            migrated += 1
    return migrated


async def _warm_memory_retrieval(manager) -> None:
    """Rebuild the derived retrieval index without delaying Gateway readiness."""
    try:
        rebuilt = await asyncio.to_thread(manager.warm_retrieval)
        if rebuilt:
            logger.info("Memory retrieval index rebuilt successfully")
        else:
            logger.warning("Memory retrieval index rebuild failed; scoped searches will retry lazily")
    except Exception:
        logger.warning("Memory retrieval index rebuild skipped", exc_info=True)


async def _shutdown_memory_backend(*, retrieval_warm_finished: bool) -> None:
    """Resolve, drain, and close memory within the caller's cancellation shield.

    Backend ``close()`` overrides must be quick or internally bounded: unlike
    ``shutdown_flush``, close has no host timeout and is drained even on cancellation.
    """
    manager = None
    try:
        app_cfg: AppConfig = await asyncio.to_thread(get_app_config)
        if app_cfg.memory.enabled:
            from sinopharm.agents.memory import get_memory_manager

            manager = await asyncio.to_thread(get_memory_manager)
            flush_timeout = app_cfg.memory.shutdown_flush_timeout_seconds
            completed = await asyncio.to_thread(manager.shutdown_flush, flush_timeout)
            if completed:
                logger.info("Memory queue flush completed within %.1fs", flush_timeout)
            else:
                logger.warning(
                    "Memory queue flush did not finish within %.1fs; remaining updates may be lost",
                    flush_timeout,
                )
    except Exception:
        logger.exception("Failed to flush memory queue on shutdown")
    finally:
        close = getattr(manager, "close", None)
        if callable(close) and retrieval_warm_finished:
            try:
                await asyncio.to_thread(close)
            except Exception:
                logger.exception("Failed to close memory backend on shutdown")


async def _run_startup_trash_sweep(app: FastAPI, startup_config) -> None:
    """One trash retention sweep at gateway startup (Phase-2 spec §8.3).

    Runs beside the lazy trigger on the trash listing — no daemon, no
    scheduler (§15.9). Sweeps every user (``user_id=None``) with the
    configured retention window, including the full reconciliation. A sweep
    failure is logged and never blocks gateway readiness; on shutdown the
    lifespan gives it a bounded graceful-completion budget, then cancels an
    overrun while draining any already-started file reconciliation before
    teardown continues.
    """
    try:
        from sinopharm.config.paths import get_paths
        from sinopharm.config.projects_config import ProjectsConfig
        from sinopharm.projects.trash import run_trash_retention_sweep

        project_document_repo = getattr(app.state, "project_document_repo", None)
        if project_document_repo is None:
            return
        projects_config = getattr(startup_config, "projects", None)
        retention_days = projects_config.trash_retention_days if projects_config is not None else ProjectsConfig().trash_retention_days
        sweep_report = await run_trash_retention_sweep(project_document_repo, get_paths(), retention_days=retention_days, user_id=None)
        if sweep_report.purged or sweep_report.orphans_removed or sweep_report.staging_removed or sweep_report.content_missing:
            logger.info(
                "Trash retention sweep: purged=%d failures=%d orphans=%d staging=%d content_missing=%d",
                sweep_report.purged,
                sweep_report.purge_failures,
                sweep_report.orphans_removed,
                sweep_report.staging_removed,
                len(sweep_report.content_missing),
            )
    except Exception:
        logger.warning("Trash retention sweep skipped", exc_info=True)


async def _shutdown_startup_trash_sweep(app: FastAPI) -> None:
    """Grace-budgeted shutdown for the background startup sweep (§8.3).

    Waits ``_SHUTDOWN_HOOK_TIMEOUT_SECONDS`` for graceful completion, then
    cancels an overrun. That budget is not a hard upper bound for this hook:
    reconciliation runs in executor threads that cannot be safely killed, so
    cancellation drains any already-started filesystem worker before returning.
    This keeps the sweep's file ownership intact until the teardown below can
    safely dispose the document repo and DB engine.
    """
    task = getattr(app.state, "startup_trash_sweep_task", None)
    if task is None or task.done():
        return
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS)
    except TimeoutError:
        # 取消会阻止以后的扫荡阶段开始，但执行器支持的调节在 ``CancelledError`` 完成这项工作之前就已经开始了。 因此，最后的等待可能超过优雅的完成预算。
        # 解开该后台任务将重新出现拆解/ 文件拆解重叠。 A ``cancel()``,即
        # 返回 False,是指在最后期限射击和这个呼
        # 叫之间完成的窗口内扫描——报告作为晚结束它。
        cancelled = task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        if cancelled:
            logger.warning(
                "Startup trash sweep exceeded %.1fs during shutdown; cancelled and drained before proceeding with worker exit.",
                _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
            )
        else:
            logger.info(
                "Startup trash sweep finished just after the %.1fs shutdown budget; proceeding with worker exit.",
                _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
            )
    except Exception:
        logger.exception("Startup trash sweep failed during shutdown")


async def _shutdown_scheduled_task_service(app: FastAPI) -> None:
    """Bound scheduler stop so a stuck poll cannot block Gateway exit.

    ``asyncio.wait_for`` cancels the ``stop()`` coroutine at the deadline.
    If the scheduler is already stuck inside an iteration, its owned poll task
    may remain pending until event-loop teardown; this helper bounds Gateway
    shutdown latency rather than promising completion of stuck scheduler work.
    """
    service = getattr(app.state, "scheduled_task_service", None)
    if service is None:
        return
    try:
        await asyncio.wait_for(service.stop(), timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning(
            "Scheduled task service shutdown exceeded %.1fs; proceeding with worker exit.",
            _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.exception("Failed to stop scheduled task service")


async def _shutdown_subagent_batch_service(app: FastAPI) -> None:
    """Bound durable subagent batch stop so Gateway exit cannot hang forever."""
    service = getattr(app.state, "subagent_batch_service", None)
    if service is None:
        return
    app.state.subagent_batches_available = False
    try:
        await asyncio.wait_for(service.stop(), timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning(
            "Subagent batch service shutdown exceeded %.1fs; proceeding with worker exit.",
            _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.exception("Failed to stop subagent batch service")
    finally:
        from sinopharm.subagents.batch_runtime import set_subagent_batch_submitter

        set_subagent_batch_submitter(None)


async def _load_credentials_cipher(startup_config: AppConfig):
    """Load the at-rest credentials cipher when an enabled feature stores credentials, else ``None``.

    Without ``DEER_FLOW_CREDENTIALS_KEY`` the first load creates
    ``{base_dir}/.credentials_key``, so it runs in a worker thread. The startup
    gate has already refused a malformed environment key; a key file that
    cannot be read or created leaves stored credentials unavailable (the
    behaviour before the key existed) instead of failing the Gateway.
    """
    from app.gateway.deps import credentials_key_consumers

    if not credentials_key_consumers(startup_config):
        return None
    from sinopharm.config import credentials_key

    try:
        return await asyncio.to_thread(credentials_key.get_credentials_cipher)
    except Exception:
        logger.exception("Failed to load the credentials encryption key; stored channel connection credentials stay unavailable")
        return None


def _scheduled_task_notification_repos(startup_config: AppConfig, credentials_cipher=None):
    """Return ``(connection_repo, notification_repo)`` for the scheduled-run outbox (issue #4254).

    Both are None unless channel connections are enabled, because the completion
    hook resolves the task owner's bound IM identities through them.
    """
    connection_config = getattr(startup_config, "channel_connections", None)
    if connection_config is None or not getattr(connection_config, "enabled", False):
        return None, None

    from sinopharm.persistence.channel_connections import ChannelConnectionRepository
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.notification_deliveries import NotificationDeliveryRepository

    session_factory = get_session_factory()
    if session_factory is None:
        return None, None
    return ChannelConnectionRepository(session_factory, cipher=credentials_cipher), NotificationDeliveryRepository(session_factory)


async def _start_scheduled_task_notification_delivery(app: FastAPI, startup_config: AppConfig, notification_repo, connection_repo) -> None:
    """Start the delivery side of the scheduled-run outbox, or switch its enqueue side off.

    The scheduler only enqueues; this worker polls due rows and pushes them through
    the owning channel's proactive send path. Enqueue and delivery stay active
    together: writing outbox rows with no worker or channel service would leave a
    silent backlog, so the enqueue side is detached when delivery cannot start.
    """
    scheduled_task_service = getattr(app.state, "scheduled_task_service", None)
    if scheduled_task_service is None or notification_repo is None:
        return

    from app.channels.service import get_channel_service

    channel_service = get_channel_service()
    if channel_service is None:
        logger.warning("channel_connections.enabled but no channel service is running; disabling scheduled-task IM notification enqueue to avoid a write-only outbox")
        scheduled_task_service.detach_notification_outbox()
        return

    try:
        from app.scheduler.notification_delivery import NotificationDeliveryWorker
        from sinopharm.persistence.engine import get_session_factory
        from sinopharm.persistence.run import RunRepository
        from sinopharm.persistence.user.im_notifications import ImNotificationPreferencesRepository

        run_repo = RunRepository(get_session_factory())

        async def resolve_run_summary(run_id: str, user_id: str | None) -> str | None:
            # 限定仅归属当前通道所有者，防止跨用户越权访问。
            # 通知投递时按所有者标识查询运行摘要。
            row = await run_repo.get(run_id, user_id=user_id)
            return row.get("last_ai_message") if row else None

        async def resolve_human_input_pending(delivery: dict[str, Any]) -> bool | None:
            payload = delivery.get("payload") or {}
            thread_id = payload.get("thread_id")
            request_id = payload.get("request_id")
            owner_user_id = delivery.get("owner_user_id")
            if not isinstance(thread_id, str) or not thread_id:
                return False
            thread_store = getattr(app.state, "thread_store", None)
            if thread_store is not None and owner_user_id:
                thread_meta = await thread_store.get(thread_id, user_id=owner_user_id)
                if thread_meta is None:
                    return False
            checkpointer = getattr(app.state, "checkpointer", None)
            if checkpointer is None:
                return True
            from types import SimpleNamespace

            from app.gateway.context_usage import _load_checkpoint_messages
            from app.gateway.services import build_thread_checkpoint_state_accessor
            from sinopharm.agents.human_input import extract_unanswered_human_input_request
            from sinopharm.runtime.user_context import reset_current_user, set_current_user

            owner_token = set_current_user(SimpleNamespace(id=owner_user_id)) if isinstance(owner_user_id, str) and owner_user_id else None
            try:
                accessor, checkpoint_config = await build_thread_checkpoint_state_accessor(
                    SimpleNamespace(app=app, headers={}, state=SimpleNamespace(), cookies={}),
                    thread_id=thread_id,
                )
                messages = await _load_checkpoint_messages(accessor, checkpoint_config)
            finally:
                if owner_token is not None:
                    reset_current_user(owner_token)
            current_request = extract_unanswered_human_input_request(messages)
            if current_request is None:
                return False
            if isinstance(request_id, str) and request_id and current_request.get("request_id") != request_id:
                return False
            return True

        prefs_repo = ImNotificationPreferencesRepository(get_session_factory())
        worker = NotificationDeliveryWorker(
            delivery_repo=notification_repo,
            resolve_channel=channel_service.get_channel,
            resolve_run_summary=resolve_run_summary,
            # 交付可跑到排队后一日。后台任务重新检查目标仍然是主人的关联身份之一。
            # 两个寄存器都来自同会话工厂，所
            # 以无论何时发箱都存在连接寄存器。
            resolve_connections=connection_repo.list_connections,
            # 在 channels.leader_lease
            # 下，一行提供方的运输另一实例留给该实例处理。
            excluded_providers=getattr(channel_service, "notification_excluded_providers", None),
            resolve_notification_preferences=prefs_repo.get,
            resolve_notification_event_preferences=prefs_repo.get_event_preferences,
            resolve_human_input_pending=resolve_human_input_pending,
            poll_interval_seconds=startup_config.scheduler.poll_interval_seconds,
            # 其所有人没有 UI 语言偏好的通知语言。
            default_locale=startup_config.channel_connections.notification_locale,
        )
        await worker.start()
    except Exception:
        scheduled_task_service.detach_notification_outbox()
        raise
    app.state.notification_delivery_worker = worker


@asynccontextmanager
async def _runtime_with_mcp_pool_shutdown(app: FastAPI, startup_config: AppConfig) -> AsyncGenerator[None, None]:
    """Close MCP transports and initialized sandboxes after runtime shutdown."""
    try:
        async with langgraph_runtime(app, startup_config):
            yield
    finally:
        try:
            # RunManager 排出活动图形任务时 langgraph_runtime 出口门
            # 这些任务在较早的关机钩期间仍可获得新的会话
            # MCP,因此关闭了运行时内接通的池子，使得新出的
            # 所有者任务和运送在唯一接近通过后仍然能活下来。
            try:
                from sinopharm.mcp.session_pool import get_session_pool

                await asyncio.wait_for(
                    get_session_pool().close_all(),
                    timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "MCP session pool shutdown exceeded %.1fs; proceeding with worker exit.",
                    _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.exception("Failed to close MCP sessions")
        finally:
            # 懒惰工具初始化可能会从主干线程中运行出，其中
            # a提供方无法安装信号处理器。 仅关闭后运行时和
            # MCP 拆解后将现有的提供方关闭，而无需分配。
            try:
                from sinopharm.sandbox.sandbox_provider import shutdown_sandbox_provider

                await await_drained(asyncio.to_thread(shutdown_sandbox_provider))
            except Exception:
                logger.exception("Failed to shut down sandbox provider")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan handler."""
    # 索赔沙箱启动步骤之前关闭提供方: a 提供方建立在事件启动
    # 上会话否则将安装 SIGTERM/ SIGINT 破坏所有沙
    # 箱乌维克龙开始排水之前 `_runtime_with_mcp_pool_shutdown`
    # 关闭提供方之后，我就会去。
    from app.gateway.applications.closing_cache import close_redis

    try:
        with hold_sandbox_shutdown_ownership():
            async with _gateway_lifespan(app):
                yield
    finally:
        await close_redis()


@asynccontextmanager
async def _gateway_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # 启动时装入配置并检查必要的环境变量。
    # `startup_config` 是一个本地快照，只用于一发的初始化夹工作( 博客级别， langgraph_runtime 引擎、通道。请求时配置解析总是通过路径
    # `get_app_config()` 内 `app/gateway/deps.py::get_config()` 这么说 `config.yaml` 编辑变得可见而不重新启动进程。
    # 我们故意这样做 NOT 缓存此
    # 简况 `app.state`,以保持合同可执行性。
    try:
        startup_config = get_app_config()
        from sinopharm.config.subagent_batches_config import SubagentBatchesConfig
        from sinopharm.config.subagent_runtime_config import SubagentRuntimeConfig
        from sinopharm.subagents.capacity import configure_subagent_execution_capacity

        subagent_runtime_config = getattr(startup_config, "subagent_runtime", None)
        if not isinstance(subagent_runtime_config, SubagentRuntimeConfig):
            subagent_runtime_config = SubagentRuntimeConfig()
        subagent_batches_config = getattr(startup_config, "subagent_batches", None)
        if not isinstance(subagent_batches_config, SubagentBatchesConfig):
            subagent_batches_config = SubagentBatchesConfig()
        configure_subagent_execution_capacity(subagent_runtime_config)
        configure_logging(startup_config)
        ensure_browser_runtime_available(startup_config)
        logger.info("Configuration loaded successfully")
        warn_if_auth_disabled_enabled()
    except Exception as e:
        error_msg = f"Failed to load configuration during gateway startup: {e}"
        logger.exception(error_msg)
        raise RuntimeError(error_msg) from e
    config = get_gateway_config()
    logger.info("网关正在启动，监听 %s:%s", config.host, config.port)

    from sinopharm.skills.projection import ensure_public_skill_projection

    public_projection_ready = await asyncio.to_thread(ensure_public_skill_projection, app_config=startup_config)
    if public_projection_ready:
        logger.info("Ensured the public skill projection; user projections repair lazily on sandbox acquire")

    # 智能体可观察性(Monocle). off in default; 启用为
    # MONOCLE_TRACING. 启动时在此初始化——不是导入时——所以平地
    # `import sinopharm.agents` 从不安装进程-全局跟踪器。
    # 与 LangSmith /Langfuse的验证失败中止了智能体跑
    # 道不同，一个糟糕的Monocle配置只记录: 网关一直服务而不追踪。
    try:
        setup_monocle_tracing_if_enabled()
    except Exception:  # 观察力永远不能中断启动
        logger.exception("Monocle tracing setup failed; continuing without it")

    # 重建背景中的衍生记忆检索索引。 范围搜索在
    # 运行时仍然正确， 因为 DeerMem 在
    # 尚未完成全热时懒散地重建了请求的搜索范围。
    retrieval_warm_task: asyncio.Task[None] | None = None
    try:
        from sinopharm.agents.memory import get_memory_manager

        if startup_config.memory.enabled:
            manager = await asyncio.to_thread(get_memory_manager)
            warm_retrieval = getattr(manager, "warm_retrieval", None)
            if callable(warm_retrieval):
                retrieval_warm_task = asyncio.create_task(
                    _warm_memory_retrieval(manager),
                    name="memory-retrieval-warm-up",
                )
        else:
            logger.info("Memory is disabled; skipping retrieval index rebuild")
    except Exception:
        logger.warning("Memory retrieval index rebuild skipped", exc_info=True)

    # 发热前tiktoken编码缓存，所以第一个内存注入请求从不屏
    # 蔽 BPE 数据下载(它点击了OpenAI/Azure
    # URL,在受限制的网络中可能无法访问——参见问题#3402).
    # 温取从管理器的 `warm()` 级至接钩。 DeerMem. 温取回
    # token_counting "查"并提前返回，因此Char-mode后
    # 端从不触碰tiktoken(甚至避免网络限制部署中的5s探测器——见问题
    # #3429). 一个无任何可取暖 e.g. noop从基数默认返回
    # None -log " skipping"而不是误导性的"warping".
    # 成功",所以日志反映了实际发生的情况。
    try:
        from sinopharm.agents.memory import get_memory_manager

        manager = await asyncio.to_thread(get_memory_manager)
        warmed = await asyncio.wait_for(
            asyncio.to_thread(manager.warm),
            timeout=5,
        )
        if warmed is None:
            logger.info("Memory backend %s has nothing to warm; skipping tiktoken warm-up", type(manager).__name__)
        elif warmed:
            logger.info("tiktoken encoding cache warmed successfully")
        else:
            logger.warning("tiktoken encoding cache warm-up failed; token counting will use character-based fallback until tiktoken loads successfully")
    except TimeoutError:
        logger.warning("tiktoken encoding cache warm-up timed out; token counting will use character-based fallback until tiktoken loads successfully")
    except Exception:
        logger.warning("tiktoken warm-up skipped", exc_info=True)

    try:
        removed_upload_staging_files = await asyncio.to_thread(cleanup_stale_upload_staging_files)
        if removed_upload_staging_files:
            logger.info("Removed %d stale upload staging file(s)", removed_upload_staging_files)
    except Exception:
        logger.warning("Upload staging file cleanup skipped", exc_info=True)

    # 初始化 LangGraph 运行时组件 StreamBridge, RunManager, 检查点存储器， 存储)
    from app.gateway.mcp_oauth_tokens import mcp_oauth_token_persistence
    from app.gateway.personal_mcp_access import personal_mcp_authority

    async with personal_mcp_authority(), mcp_oauth_token_persistence(startup_config), _runtime_with_mcp_pool_shutdown(app, startup_config):
        logger.info("LangGraph runtime initialised")

        # 检查管理员的初始化状态， 并在管理员存在后迁移孤儿会话。
        # 一定要运行 AFTER langgraph_runtime 所以，我们... app.state.store 可供会话迁移
        await _ensure_admin_user(app)

        # Phase-2垃圾等级(§8.3):启动时一次保留扫描，
        # 在垃圾列表上懒惰的触发器之外——没有守护进程，没有调度器。
        # 运行在 langgraph_runtime 之后，所以
        # app.state.project_document_repo
        # 是可用的。每个用户的对齐会逐行进行，因此被安排为背
        # 景任务:网关准备状态永远不会等待，任务本身记录了失败，关
        # 闭后，飞行中扫描就会得到一笔有限度的优雅预算，然后取消;
        # 已经启动的文件后台任务排水，在运行时被拆掉之前。
        app.state.startup_trash_sweep_task = asyncio.create_task(_run_startup_trash_sweep(app, startup_config))

        # 最佳效果每文档摘要生成。
        # 工作进程只在 projects.summaries_enabled 是 true 时才开始。写道的队列是非常规的。需要会话工厂和路径，两者都准备在 langgraph_runtime 之后。
        try:
            from sinopharm.config.paths import get_paths
            from sinopharm.persistence.engine import get_session_factory
            from sinopharm.projects.summaries import init_summary_generator

            _summary_sf = get_session_factory()
            if _summary_sf is not None:
                summary_generator = init_summary_generator(session_factory=_summary_sf, paths=get_paths(), app_config=startup_config)
                await summary_generator.start()
                app.state.summary_generator = summary_generator
        except Exception:
            logger.exception("Failed to start summary generation workers")

        # 通道凭据加密器是进程内共享实例。未启用凭据存储功能时为 None。
        credentials_cipher = await _load_credentials_cipher(startup_config)
        app.state.credentials_cipher = credentials_cipher

        # 排行通知出柜的正则侧(出#4254.
        # 仅需要耐用桌，所以用调度器接通;
        # 送货员在通道服务结束后开始，再往下走。
        notification_connection_repo = scheduled_notification_repo = None
        try:
            notification_connection_repo, scheduled_notification_repo = _scheduled_task_notification_repos(startup_config, credentials_cipher)
        except Exception:
            logger.exception("Failed to prepare the scheduled-task notification outbox")

        try:
            from app.gateway.services import launch_scheduled_thread_run
            from app.scheduler import ScheduledTaskService

            if getattr(app.state, "scheduled_task_repo", None) is not None and getattr(app.state, "scheduled_task_run_repo", None) is not None:
                scheduled_task_service = ScheduledTaskService(
                    task_repo=app.state.scheduled_task_repo,
                    task_run_repo=app.state.scheduled_task_run_repo,
                    launch_run=lambda **kwargs: launch_scheduled_thread_run(app=app, **kwargs),
                    poll_interval_seconds=startup_config.scheduler.poll_interval_seconds,
                    lease_seconds=startup_config.scheduler.lease_seconds,
                    max_concurrent_runs=startup_config.scheduler.max_concurrent_runs,
                    max_concurrent_runs_per_user=startup_config.scheduler.max_concurrent_runs_per_user,
                    queue_timeout_seconds=startup_config.scheduler.queue_timeout_seconds,
                    multi_instance=startup_config.scheduler.multi_instance,
                    run_lease_grace_seconds=startup_config.run_ownership.grace_seconds,
                    connection_repo=notification_connection_repo,
                    notification_repo=scheduled_notification_repo,
                )
                app.state.scheduled_task_service = scheduled_task_service
                if startup_config.scheduler.enabled:
                    await scheduled_task_service.start()
        except Exception:
            logger.exception("Failed to initialize scheduled task service")
            # 已启用调度器时，启动失败就终止 lifespan，避免对外暴露半就绪服务。
            if startup_config.scheduler.enabled:
                raise

        # 仅在调度器恢复完成后再启动 IM 通道服务，避免调度器启动失败导致通道任务被搁置。
        try:
            from app.channels.service import start_channel_service

            # 通道通过回调取得应用启动时创建的 StreamBridge。
            # 定时任务和其他运行消费者共用这个实例。
            channel_service = await start_channel_service(
                startup_config,
                get_stream_bridge=lambda: getattr(app.state, "stream_bridge", None),
                credentials_cipher=credentials_cipher,
                # channels.leader_lease:汽车遵循相同的多流程信号，使用的起动门。租赁所有人是这个实例运行的后台任务id,所以租赁和运行日志排行。
                multi_process=multi_process_deployment(startup_config),
                lease_owner_id=getattr(getattr(app.state, "run_manager", None), "worker_id", None),
            )
            logger.info("Channel service started: %s", channel_service.get_status())
        except Exception:
            logger.exception("No IM channels configured or channel service failed to start")

        # 预定运行的通知箱的交付方(问题#4254).
        # 其开始于这里，而不是旁边的调度器:调度器在通道服务开始之前，交付需要运行该服务。
        try:
            await _start_scheduled_task_notification_delivery(app, startup_config, scheduled_notification_repo, notification_connection_repo)
        except Exception:
            logger.exception("Failed to start scheduled-task IM notification delivery")

        from app.gateway.services import launch_mcp_task_notification_run
        from app.mcp_tasks import McpTaskService
        from sinopharm.config.extensions_config import ExtensionsConfig
        from sinopharm.config.mcp_tasks_config import McpTasksConfig
        from sinopharm.mcp.task_tool_caller import McpTaskToolCaller
        from sinopharm.mcp.tasks import (
            ORDINARY_MCP_TASK_DRIVER,
            McpTaskDriverRegistry,
            OrdinaryMcpTaskDriver,
        )
        from sinopharm.mcp.tasks.runtime import (
            set_mcp_task_config_snapshot,
            set_mcp_task_submitter,
            validate_mcp_task_runtime_configuration,
        )

        task_extensions_config = ExtensionsConfig.from_file()
        mcp_tasks_config = getattr(startup_config, "mcp_tasks", McpTasksConfig())
        mcp_task_repo = getattr(app.state, "mcp_task_repo", None)
        app.state.mcp_tasks_available = False
        set_mcp_task_submitter(None)
        set_mcp_task_config_snapshot(task_extensions_config)
        validate_mcp_task_runtime_configuration(
            mcp_tasks_config=mcp_tasks_config,
            extensions_config=task_extensions_config,
            repository_available=mcp_task_repo is not None,
        )
        if mcp_task_repo is not None:
            mcp_task_drivers = McpTaskDriverRegistry()
            mcp_task_drivers.register(
                ORDINARY_MCP_TASK_DRIVER,
                OrdinaryMcpTaskDriver(McpTaskToolCaller(task_extensions_config)),
            )
            mcp_task_service = McpTaskService(
                repository=mcp_task_repo,
                drivers=mcp_task_drivers,
                poll_interval_seconds=mcp_tasks_config.poll_interval_seconds,
                lease_seconds=mcp_tasks_config.lease_seconds,
                max_concurrent_polls=mcp_tasks_config.max_concurrent_polls,
                max_poll_backoff_seconds=mcp_tasks_config.max_poll_backoff_seconds,
                input_required_poll_interval_seconds=mcp_tasks_config.input_required_poll_interval_seconds,
                tracking_degraded_after_errors=mcp_tasks_config.tracking_degraded_after_errors,
                max_result_bytes=mcp_tasks_config.max_result_bytes,
                result_preview_max_chars=mcp_tasks_config.result_preview_max_chars,
                launch_notification=lambda **kwargs: launch_mcp_task_notification_run(app=app, **kwargs),
                get_run=lambda run_id, **kwargs: app.state.run_manager.get(
                    run_id,
                    raise_on_store_error=True,
                    **kwargs,
                ),
            )
            app.state.mcp_task_drivers = mcp_task_drivers
            app.state.mcp_task_service = mcp_task_service
            if mcp_tasks_config.enabled:
                await mcp_task_service.start()
                set_mcp_task_submitter(mcp_task_service)
                app.state.mcp_tasks_available = True

        from app.subagent_batches import SubagentBatchService
        from sinopharm.subagents.batch_runtime import set_subagent_batch_submitter

        batch_repo = getattr(app.state, "subagent_batch_repo", None)
        app.state.subagent_batches_available = False
        set_subagent_batch_submitter(None)
        if subagent_batches_config.enabled and batch_repo is None:
            raise RuntimeError("subagent_batches.enabled requires database.backend sqlite or postgres")
        if batch_repo is not None:
            batch_service = SubagentBatchService(
                repository=batch_repo,
                config=subagent_batches_config,
                runtime_config=subagent_runtime_config,
                extensions=getattr(app.state, "extensions", None),
            )
            app.state.subagent_batch_service = batch_service
            if subagent_batches_config.enabled:
                await batch_service.start()
                set_subagent_batch_submitter(batch_service)
                app.state.subagent_batches_available = True

        from app.gateway.applications import ops_delivery, ops_jobs, structure_remap
        from app.gateway.applications.closing import watch_probes
        from app.gateway.applications.service import watch_catalogs
        from app.gateway.dispatching.manager import watch as watch_dispatch
        from app.gateway.routers.admin_ops import notify_drift

        ops_worker = asyncio.create_task(ops_jobs.worker(structure_remap.scan_all_sources_drift), name="ops-jobs")
        delivery_worker = asyncio.create_task(ops_delivery.worker(notify_drift), name="ops-delivery")
        trainer = asyncio.create_task(watch_dispatch(), name="dispatch-training")
        monitor = asyncio.create_task(watch_catalogs(), name="application-catalogs")
        closing_monitor = asyncio.create_task(watch_probes(), name="application-closing")
        try:
            yield
        finally:
            monitor.cancel()
            trainer.cancel()
            closing_monitor.cancel()
            ops_worker.cancel()
            delivery_worker.cancel()
            await asyncio.gather(monitor, trainer, closing_monitor, ops_worker, delivery_worker, return_exceptions=True)

            # 启动上下文异常退出时也需释放已创建的服务和后台任务。
            await _shutdown_startup_trash_sweep(app)
            try:
                from sinopharm.projects.summaries import get_summary_generator, reset_summary_generator

                _generator = get_summary_generator()
                if _generator is not None:
                    await _generator.stop()
                reset_summary_generator()
            except Exception:
                logger.exception("Failed to stop summary generation workers")

            try:
                await auth.close_oidc_service()
            except Exception:
                logger.exception("Failed to close OIDC service")

            # 通知依赖通道投递，先停止投递任务，再关闭通道。
            if getattr(app.state, "notification_delivery_worker", None) is not None:
                try:
                    await asyncio.wait_for(
                        app.state.notification_delivery_worker.stop(),
                        timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    logger.warning(
                        "Notification delivery worker shutdown exceeded %.1fs; proceeding with worker exit.",
                        _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                    )
                except Exception:
                    logger.exception("Failed to stop notification delivery worker")

            # 限时关闭消息通道，防止后台任务延迟进程退出。
            try:
                from app.channels.service import stop_channel_service

                await asyncio.wait_for(
                    stop_channel_service(),
                    timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "Channel service shutdown exceeded %.1fs; proceeding with worker exit.",
                    _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.exception("Failed to stop channel service")

            await _shutdown_scheduled_task_service(app)

            if getattr(app.state, "mcp_task_service", None) is not None:
                app.state.mcp_tasks_available = False
                try:
                    await app.state.mcp_task_service.stop()
                except Exception:
                    logger.exception("Failed to stop MCP task service")
                finally:
                    from sinopharm.mcp.tasks.runtime import set_mcp_task_submitter

                    set_mcp_task_submitter(None)
            from sinopharm.mcp.tasks.runtime import set_mcp_task_config_snapshot

            set_mcp_task_config_snapshot(None)

            await _shutdown_subagent_batch_service(app)

            # 在运行任务停止调用工具后，限时释放浏览器会话。
            try:
                from sinopharm.community.browser_automation import get_browser_session_manager

                closed = await asyncio.wait_for(
                    get_browser_session_manager().close_all_sessions(),
                    timeout=_SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
                if closed:
                    logger.info("Closed %d browser session(s)", closed)
            except TimeoutError:
                logger.warning(
                    "Browser session shutdown exceeded %.1fs; proceeding with worker exit.",
                    _SHUTDOWN_HOOK_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.exception("Failed to close browser sessions")

            # 先等待检索索引预热结束，再写回待保存的记忆。索引可以重建，不占用写回的超时预算。
            # 由记忆后端判断缓冲区与正在写入的任务是否已清空。部署的终止宽限期要覆盖整个清理过程。
            retrieval_warm_finished = True
            if retrieval_warm_task is not None and not retrieval_warm_task.done():
                try:
                    await asyncio.wait_for(
                        asyncio.shield(retrieval_warm_task),
                        timeout=min(
                            _RETRIEVAL_WARM_SHUTDOWN_TIMEOUT_SECONDS,
                            startup_config.memory.shutdown_flush_timeout_seconds,
                        ),
                    )
                except TimeoutError:
                    retrieval_warm_finished = False
                    logger.warning("Memory retrieval index rebuild is still running; leaving its connection open during shutdown")

            try:
                # 停用新的扩展回调，避免写回记忆时又触发模型调用。
                from sinopharm.extensions.notify import suspend_extension_system_observations

                suspend_extension_system_observations()
            except Exception:
                logger.debug("Failed to suspend extension system observations (non-fatal)", exc_info=True)

            # 取消异步等待不会停止工作线程。等待记忆写回和后端关闭全部结束，避免提前释放资源。
            await await_drained(
                _shutdown_memory_backend(
                    retrieval_warm_finished=retrieval_warm_finished,
                )
            )

    logger.info("Shutting down API Gateway")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application.

    Returns:
        Configured FastAPI application instance.
    """
    config = get_gateway_config()
    docs_url = "/docs" if config.enable_docs else None
    redoc_url = "/redoc" if config.enable_docs else None
    openapi_url = "/openapi.json" if config.enable_docs else None

    app = FastAPI(
        title="SinopharmClaw API Gateway",
        description="""
## SinopharmClaw API Gateway

API Gateway for SinopharmClaw - A LangGraph-based AI agent backend with sandbox execution capabilities.

### Features

- **Models Management**: Query and retrieve available AI models
- **MCP Configuration**: Manage Model Context Protocol (MCP) server configurations
- **Memory Management**: Access and manage global memory data for personalized conversations
- **Skills Management**: Query and manage skills and their enabled status
- **Artifacts**: Access thread artifacts and generated files
- **Health Monitoring**: System health check endpoints

### Architecture

LangGraph-compatible requests are routed through nginx to this gateway.
This gateway provides runtime endpoints for agent runs plus custom endpoints for models, MCP configuration, skills, and artifacts.
        """,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        openapi_tags=[
            {
                "name": "models",
                "description": "Operations for querying available AI models and their configurations",
            },
            {
                "name": "mcp",
                "description": "Manage Model Context Protocol (MCP) server configurations",
            },
            {
                "name": "memory",
                "description": "Access and manage global memory data for personalized conversations",
            },
            {
                "name": "skills",
                "description": "Manage skills and their configurations",
            },
            {
                "name": "artifacts",
                "description": "Access and download thread artifacts and generated files",
            },
            {
                "name": "uploads",
                "description": "Upload and manage user files for threads",
            },
            {
                "name": "threads",
                "description": "Manage SinopharmClaw thread-local filesystem data",
            },
            {
                "name": "agents",
                "description": "Create and manage custom agents with per-agent config and prompts",
            },
            {
                "name": "suggestions",
                "description": "Generate follow-up question suggestions for conversations",
            },
            {
                "name": "input-polish",
                "description": "Polish composer draft input before sending",
            },
            {
                "name": "channels",
                "description": "Manage IM channel integrations (Feishu, Slack, Telegram)",
            },
            {
                "name": "assistants-compat",
                "description": "LangGraph Platform-compatible assistants API (stub)",
            },
            {
                "name": "runs",
                "description": "LangGraph Platform-compatible runs lifecycle (create, stream, cancel)",
            },
            {
                "name": "health",
                "description": "Health check and system status endpoints",
            },
        ],
    )

    # 认证:拒绝向非公用路径(无法关闭的安全网)提出的未经认证的请求
    app.add_middleware(AuthMiddleware)

    # 为扩展贡献的路由提供中立的管理员校验方式，避免直接导入宿主内部依赖。
    # 优先读取认证中间件写入的用户信息，兼容独立挂载和测试环境。
    def _resolve_extension_principal(request):
        """Project the host's auth context into the neutral extension shape.

        Deliberately a projection, not a handle: an extension gets the
        questions it may ask (who, is that an admin, and what role they
        hold), not the host's AuthContext, which would pin every extension to
        its internals.
        """
        user = getattr(request.state, "user", None)
        if user is None:
            return None
        system_role = getattr(user, "system_role", None)
        # PAT 凭据永远不携带管理员能力#5041:压制每一个管理员信号——既
        # ``is_admin`` 又 ``admin`` 角色——所以一个
        # 管理员拥有的 PAT 不能通过扩展侧 require_admin,镜像
        # deps.is_admin_user 的后卫 PAT 来收复管理员。
        auth_source = getattr(request.state, "auth_source", None)
        is_pat = auth_source == AUTH_SOURCE_PAT
        is_admin = system_role == "admin" and not is_pat
        roles = () if is_pat and system_role == "admin" else (system_role,) if isinstance(system_role, str) and system_role else ()
        return ExtensionPrincipal(
            user_id=str(user.id),
            is_admin=is_admin,
            is_internal=auth_source == AUTH_SOURCE_INTERNAL,
            # 主机唯一的角色概念是单曲 system_role 一
            # 栏 e.g. "admin","user"——没有多
            # 功能系统可以投影，所以设定的角色成为了单元素的tuple,
            # 而不是读取用户模型从未有过的"roles"属性。
            roles=roles,
        )

    setattr(app.state, EXTENSION_PRINCIPAL_RESOLVER_KEY, _resolve_extension_principal)

    # 贡献管理路由通过中性 ``bool | None``
    # 的答案询问工具路径所使用的相同提供方。 主机拥
    # 有插件命名空间验证和请求范围提供方。处理器只询问。
    setattr(app.state, EXTENSION_PLUGIN_AUTHZ_RESOLVER_KEY, _resolve_extension_plugin_management)
    setattr(app.state, EXTENSION_PLUGIN_AUTHZ_RESOLVER_ASYNC_KEY, _resolve_extension_plugin_management_async)

    def _resolve_extension_run_evidence_reader(request):
        """Bind evidence access to the principal stamped by AuthMiddleware."""
        principal = _resolve_extension_principal(request)
        auth = getattr(request.state, "auth", None)
        if principal is None or not principal.user_id or auth is None or not auth.has_permission("runs", "read"):
            raise PermissionError("run evidence requires an authenticated user with runs:read")
        factory = getattr(app.state, "run_evidence_reader_factory", None)
        if factory is None:
            return None
        return factory.for_principal(principal)

    setattr(app.state, RUN_EVIDENCE_READER_RESOLVER_KEY, _resolve_extension_run_evidence_reader)

    from sinopharm_extension_api.agent_runs import AGENT_RUNS_RESOLVER_KEY

    def _resolve_extension_agent_runs(request):
        host = getattr(app.state, "agent_runs_host", None)
        return host.bind(request) if host is not None else None

    setattr(app.state, AGENT_RUNS_RESOLVER_KEY, _resolve_extension_agent_runs)

    # CSRF:用于状态变化请求的双向 Cookie 模式
    app.add_middleware(CSRFMiddleware)

    # CORS: 统一的nginx端点默认是同源的。 分块的
    # 浏览器客户端必须选择使用此明文网关许可列表，这样 CORS
    # 和 CSRF 源检查共享同一来源的真伪。它们还需要
    # 运行id,在非安全列表的响应头中返回网关。 不披露它
    # SDK 从未报告创建的运行， 所以一个新的会话保留它。
    # 占位符路径和固定会话上设置的每个
    # 动作都保持隐藏，直到重新装入页面。
    cors_origins = sorted(get_configured_cors_origins())
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=list(CORS_EXPOSED_HEADERS),
        )

    # 请求微量关联: 绑定一个微量id per 网关 HTTP 请
    # 求并将其写入响应起始头。 未加加加分，所以它没有一个
    # config.yaml 工作，不需要重启。
    # logging.enhance.enabled 仅决定该id是否被打印入日志记录。
    from app.gateway.operations import OperationsMiddleware

    app.add_middleware(OperationsMiddleware)
    app.add_middleware(TraceMiddleware)

    # Python 一次在网关app构建时的扩展负载。
    # 智能体中间器件制造器通过过程单通消耗相同的不可变
    # 的设定。 app.state 暴露于网关运行时。
    from sinopharm.extensions import (
        EMPTY_EXTENSIONS,
        ExtensionLoadError,
        initialize_runtime_diagnostics,
        load_extensions,
        record_runtime_diagnostics,
        set_loaded_extensions,
    )

    # create_app() 在模块导入时执行，运行期由 lifespan 管理。
    # 已有配置无效时直接报错，缺少配置文件时允许完成导入，正式启动前仍须严格校验。
    try:
        configured_plugins = get_app_config().plugins
    except FileNotFoundError:
        logger.debug("config.yaml not found while constructing Gateway app; loading no extensions for this app instance")
        configured_plugins = []

    try:
        loaded_extensions, extension_diagnostics = load_extensions(configured_plugins)
    except ExtensionLoadError:
        # `required: true` 使延长成为起步合同的一部分。
        # 没有它就无动于衷地改变所配置的行为。
        raise
    except Exception:
        logger.exception("Extension loading failed; continuing with no extensions")
        loaded_extensions, extension_diagnostics = EMPTY_EXTENSIONS, []
    set_loaded_extensions(loaded_extensions)
    app.state.extensions = loaded_extensions
    app.state.extension_diagnostics = initialize_runtime_diagnostics(extension_diagnostics)

    # 包含路由器型号 API 安
    # 装于 /api/models
    from app.gateway.routers import managed_models

    app.include_router(managed_models.router)
    app.include_router(models.router)

    # 功能开关（Features）API，挂载于 /api/features
    app.include_router(features.router)

    # 控制台 API (可跨行观察性)安装在 /api/console
    app.include_router(console.router)

    # 行政用户管理(名单+角色分配。 RFC )#4063/#3462)2个缺口。
    # 只有在启用了认证时才注册——表面没有意义 (而守卫无法到达),没有经过认证的调用方。
    from app.gateway.routers import admin_users, applications, business_roles, management, organization

    app.include_router(admin_users.router)
    app.include_router(business_roles.router)
    app.include_router(management.router)
    app.include_router(organization.router)
    app.include_router(database_sources.router)
    app.include_router(skill_studio.router)
    app.include_router(applications.router)
    from app.gateway.routers import (
        application_breakdowns,
        application_closing,
        application_dictionary,
        application_glossary,
        application_health,
        application_intelligence,
        application_joint_preview,
        application_lineage,
        application_mapping,
        application_metric_preview,
        application_reviews,
    )

    app.include_router(application_breakdowns.router)
    app.include_router(application_closing.router)
    app.include_router(application_dictionary.router)
    app.include_router(application_glossary.router)
    app.include_router(application_health.router)
    app.include_router(application_joint_preview.router)
    app.include_router(application_lineage.router)
    app.include_router(application_mapping.router)
    app.include_router(application_metric_preview.router)
    app.include_router(application_reviews.router)
    app.include_router(application_intelligence.router)
    app.include_router(application_intelligence.personal)
    from app.gateway.routers import admin_ops, intelligent_dispatch

    app.include_router(admin_ops.router)
    app.include_router(intelligent_dispatch.router)

    # MCP API 安装在 /api/mcp
    app.include_router(capabilities.router)
    app.include_router(mcp.router)
    app.include_router(personal_mcp.router)

    # 持久 MCP 的任务范围由自己承担会话。
    app.include_router(mcp_tasks.router)
    app.include_router(subagent_batches.router)

    # 记忆 API 装机号为 /api/memory
    app.include_router(memory.router)

    # 技能 API 安装在 /api/skills
    app.include_router(skills.router)
    app.include_router(skill_mutations.router)

    # 首方合并 API 安装于 /api/integrations
    app.include_router(integrations.router)

    # 只读RAGFlow目录用于聊天知识镜选择。
    app.include_router(knowledge.router)

    # 产出物（Artifacts）API，挂载于 /api/threads/{thread_id}/artifacts
    app.include_router(artifacts.router)

    # 浏览器 API 被挂载在 /api/threads/ { thread_id } /browser
    app.include_router(browser.router)

    # 上传 API 是挂载在 /api/threads/ { thread_id } /uploads
    app.include_router(uploads.router)

    # 会话清理 API 被安装在 /api/threads/ { thread_id }
    app.include_router(threads.router)

    # 用户活动种子( 拥有前缀， 所以 /api/threads/ { thread_id } 从未捕获)
    app.include_router(thread_activity.router)

    # 预定任务 API 安装在 /api/scheduled-tasks
    app.include_router(scheduled_tasks.router)

    # 智能体 API 装机号为 /api/agents
    app.include_router(agents.router)
    # 项目 API 安装在 /api/projects
    app.include_router(projects.router)
    # 项目文件架 API 安装于 /api/projects/ {id} /documents
    app.include_router(project_documents.router)
    # 项目对口文件视图挂载于 /api/projects/ {id} /thread-files
    app.include_router(project_thread_files.router)
    # 回收站（Trash）API，挂载于 /api/trash
    app.include_router(trash.router)

    # 部署级别子智能体目录和行政管理。
    app.include_router(subagents.router)

    # 建议 API 安装在 /api/threads/ { thread_id } /suggestions
    app.include_router(suggestions.router)

    # 输入抛光 API 安装在 /api/input-polish
    app.include_router(input_polish.router)

    # 用户-显示器 IM 通道连接 API 安装于 /api/channels
    app.include_router(channel_connections.router)

    # 通道 API 安装于 /api/channels
    app.include_router(channels.router)

    # 助理兼容性 API LangGraph 平台分接点
    app.include_router(assistants_compat.router)

    app.include_router(plugins.router)

    # 身份认证（Auth）API，挂载于 /api/v1/auth
    app.include_router(auth.router)
    app.include_router(user_preferences.router)
    app.include_router(im_notification_preferences.router)

    # 反馈 API 安装在 /api/threads/ { thread_id } /runs/ { run_id } /feedback }
    app.include_router(feedback.router)

    # 会话运行（Thread Runs）API，兼容 LangGraph 平台运行生命周期
    app.include_router(thread_runs.router)

    # 无国籍运行 API (流/等待而未有先有会话)
    app.include_router(runs.router)

    # GitHub Webhook 由 X-Hub-Signature-256 验证请求签名，不使用会话认证。
    # 引入此路由会顺带导入 app.gateway.github，并注册 GitHub 通道的 ChannelRunPolicy。
    if github_webhooks.is_route_enabled():
        app.include_router(github_webhooks.router)
        logger.info("GitHub webhooks route mounted at /api/webhooks/github")
    else:
        logger.warning("GitHub webhooks route NOT mounted: GITHUB_WEBHOOK_SECRET unset and DEER_FLOW_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS not set. /api/webhooks/github will respond 404. Configure either env var to enable the route.")

    @app.get("/health", tags=["health"])
    async def health_check() -> dict[str, str]:
        """Health check endpoint.

        Returns:
            Service health status information.
        """
        return {"status": "healthy", "service": "deer-flow-gateway"}

    @app.get("/health/ready", tags=["health"])
    async def readiness_check(request: Request, response: Response) -> dict[str, str]:
        """Readiness endpoint: 200 when the backends behind agent runs are reachable.

        Probes the ORM engine behind ``database:``, the effective LangGraph
        checkpointer/Store backend (legacy ``checkpointer:`` section, otherwise
        derived from ``database:``) and the stream bridge's Redis backend
        concurrently beneath one bounded deadline, and reports the sandbox
        provisioner's own ``/health`` without gating on it. Targets come from
        the startup snapshot recorded by ``langgraph_runtime`` (never
        hot-reloaded config), so orchestrators can gate on the gateway actually
        being ready rather than merely alive. Returns 503 with
        ``status: degraded`` when a gating probe fails or a startup target
        cannot be resolved; the provisioner verdict is informational because
        every replica shares one provisioner.
        """
        state = request.app.state
        status_code, payload = await readiness_payload(
            getattr(state, READINESS_CHECKPOINTER_CONFIG_ATTR, None),
            stream_bridge=getattr(state, "stream_bridge", None),
            provisioner_url=getattr(state, READINESS_PROVISIONER_URL_ATTR, None),
        )
        response.status_code = status_code
        return payload

    # 扩展路径是故意的最后一个: FastAPI/Starlette 发送按注册顺序，因此每个主机路径(包括有条件的路径和 /health ) 都保持优先。 定数阴影被拒绝，
    # 并带有一个归属性诊断， 而无关的扩展路由仍然挂载。
    from sinopharm.extensions.gateway import include_contributed_routers

    record_runtime_diagnostics(include_contributed_routers(app, loaded_extensions))

    return app


# 创建供 uvicorn 加载的 ASGI 应用实例
app = create_app()
