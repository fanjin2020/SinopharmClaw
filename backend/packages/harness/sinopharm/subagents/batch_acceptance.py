"""Run the existing checklist for a durable item without a parent tool runtime."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sinopharm.config.app_config import AppConfig
from sinopharm.subagents.acceptance_checks import AcceptanceVerdict, check_acceptance_criteria, parse_file_criterion
from sinopharm.subagents.report_contract import normalize_acceptance_criteria


def _thread_data(thread_id: str, user_id: str) -> dict[str, str]:
    from sinopharm.config.paths import get_paths

    paths = get_paths()
    return {
        "workspace_path": str(paths.sandbox_work_dir(thread_id, user_id=user_id)),
        "uploads_path": str(paths.sandbox_uploads_dir(thread_id, user_id=user_id)),
        "outputs_path": str(paths.sandbox_outputs_dir(thread_id, user_id=user_id)),
    }


async def check_batch_acceptance(
    criteria: list[str],
    *,
    batch: dict[str, Any],
    app_config: AppConfig,
    bash_executions: list[dict[str, Any]] | None,
) -> AcceptanceVerdict | None:
    from sinopharm.authz.sandbox_authz import authorize_sandbox_execution_async
    from sinopharm.sandbox.lease import SANDBOX_LEASE_OWNER_CONTEXT_KEY, acquire_sandbox_client_lease, run_sync_lifecycle_operation
    from sinopharm.sandbox.sandbox_provider import get_sandbox_provider

    criteria = await run_sync_lifecycle_operation(normalize_acceptance_criteria, criteria)
    if not criteria:
        return None
    thread_id, user_id = batch["thread_id"], batch["user_id"]
    spec = batch["execution_spec"]
    context = {key: spec.get(key) for key in ("user_role", "oauth_provider", "oauth_id", "channel_user_id", "is_internal", "authz_attributes")}
    context.update(thread_id=thread_id, user_id=user_id)
    thread_data = await run_sync_lifecycle_operation(_thread_data, thread_id, user_id)
    runtime = SimpleNamespace(state={"thread_data": thread_data}, context=context, config={"configurable": {"thread_id": thread_id}})
    lease = None
    try:
        # 仅凭证据/无支持的条件需要编号沙箱。 文件检查使用
        # 一个经授权的，所有者范围范围的共享持有人会话沙箱。
        if any(parse_file_criterion(criterion) is not None for criterion in criteria):
            await authorize_sandbox_execution_async(context=context, app_config=app_config)
            provider = await run_sync_lifecycle_operation(get_sandbox_provider)
            lease = await acquire_sandbox_client_lease(provider, thread_id, user_id=user_id, owner_prefix="batch-acceptance")
            runtime.state["sandbox"] = {"sandbox_id": lease.sandbox_id}
            context[SANDBOX_LEASE_OWNER_CONTEXT_KEY] = lease.owner_id
        # 排水阻断在释放持有人之前读取，包括关闭。
        return await run_sync_lifecycle_operation(check_acceptance_criteria, criteria, runtime=runtime, thread_data=thread_data, bash_executions=bash_executions)
    finally:
        if lease is not None:
            await lease.release()
