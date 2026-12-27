"""网关 HTTP 路由按业务领域分组注册表。

将网关 50+ 个子路由按六大领域显式归组注册，保持原有 URL 前缀、鉴权依赖与模块路径 100% 兼容，
同时为 OpenAPI 契约导出与架构审计提供单一路由清单入口。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, FastAPI

from app.gateway.routers import (
    access_reviews,
    admin_ops,
    admin_users,
    agents,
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
    applications,
    artifacts,
    assistants_compat,
    auth,
    browser,
    business_roles,
    capabilities,
    channel_connections,
    channels,
    console,
    database_sources,
    features,
    feedback,
    im_notification_preferences,
    input_polish,
    integrations,
    intelligent_dispatch,
    knowledge,
    managed_models,
    management,
    mcp,
    mcp_tasks,
    memory,
    models,
    organization,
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
from app.gateway.routers import (
    github_webhooks as default_github_webhooks,
)

logger = logging.getLogger(__name__)

# 按六大业务领域显式归组的静态路由器序列（保持原有匹配优先级，如 thread_activity 与前缀精确路由优先）
ROUTER_DOMAIN_GROUPS: tuple[tuple[str, tuple[APIRouter, ...]], ...] = (
    (
        "platform_and_models",
        (
            managed_models.router,
            models.router,
            features.router,
            console.router,
            admin_ops.router,
            plugins.router,
        ),
    ),
    (
        "organization_and_identity",
        (
            admin_users.router,
            business_roles.router,
            management.router,
            access_reviews.personal,
            organization.router,
            auth.router,
            user_preferences.router,
            im_notification_preferences.router,
        ),
    ),
    (
        "applications_and_data_governance",
        (
            database_sources.router,
            applications.router,
            application_breakdowns.router,
            application_closing.router,
            application_dictionary.router,
            application_glossary.router,
            application_health.router,
            application_joint_preview.router,
            application_lineage.router,
            application_mapping.router,
            application_metric_preview.router,
            application_reviews.router,
            application_intelligence.router,
            application_intelligence.personal,
        ),
    ),
    (
        "capabilities_studio_and_dispatch",
        (
            skill_studio.router,
            intelligent_dispatch.router,
            capabilities.router,
            mcp.router,
            personal_mcp.router,
            mcp_tasks.router,
            subagent_batches.router,
            memory.router,
            skills.router,
            skill_mutations.router,
            integrations.router,
            knowledge.router,
            agents.router,
            subagents.router,
        ),
    ),
    (
        "threads_projects_and_runs",
        (
            artifacts.router,
            browser.router,
            uploads.router,
            threads.router,
            thread_activity.router,
            scheduled_tasks.router,
            projects.router,
            project_documents.router,
            project_thread_files.router,
            trash.router,
            suggestions.router,
            input_polish.router,
            assistants_compat.router,
            feedback.router,
            thread_runs.router,
            runs.router,
        ),
    ),
    (
        "messaging_channels",
        (
            channel_connections.router,
            channels.router,
        ),
    ),
)


def register_gateway_routers(app: FastAPI, *, github_webhooks_module: Any = default_github_webhooks) -> None:
    """按领域分组顺序将全部网关路由器挂载至 FastAPI 实例。"""
    for _domain, domain_routers in ROUTER_DOMAIN_GROUPS:
        for router in domain_routers:
            app.include_router(router)

    # GitHub Webhook 由 X-Hub-Signature-256 验证请求签名，不使用会话认证。
    if github_webhooks_module.is_route_enabled():
        app.include_router(github_webhooks_module.router)
        logger.info("GitHub webhooks route mounted at /api/webhooks/github")
    else:
        logger.warning("GitHub webhooks route NOT mounted: GITHUB_WEBHOOK_SECRET unset and SINOPHARM_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS not set. /api/webhooks/github will respond 404. Configure either env var to enable the route.")
