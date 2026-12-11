"""In-memory RunStore. Used when database.backend=memory (default) and in tests.

Equivalent to the original RunManager._runs dict behavior.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

from deerflow.runtime.runs.store.base import (
    LeaseRenewal,
    RunIdempotencyConflict,
    RunStore,
    StatusFinalization,
    canonical_run_created_at,
    run_is_before_cursor,
    run_sort_key,
)


class MemoryRunStore(RunStore):
    def __init__(self) -> None:
        self._runs: dict[str, dict[str, Any]] = {}
        self._change_seq = 0
        # 二级指数: thread_id - > 插入顺序
        # run_id 集(命令集),与 ``_runs``
        # 因此，每行查询避免O(总的内存运行)全扫描。镜像索引
        # ``RunManager`` 保存着自己的记忆记录
        self._runs_by_thread: dict[str, dict[str, None]] = {}

    def _index_run(self, run_id: str, thread_id: str) -> None:
        """Register *run_id* under *thread_id* in the secondary index."""
        self._runs_by_thread.setdefault(thread_id, {})[run_id] = None

    def _unindex_run(self, run_id: str, thread_id: str) -> None:
        """Drop *run_id* from the *thread_id* bucket, removing the bucket when empty."""
        bucket = self._runs_by_thread.get(thread_id)
        if bucket is not None:
            bucket.pop(run_id, None)
            if not bucket:
                self._runs_by_thread.pop(thread_id, None)

    def _next_change_seq(self) -> int:
        self._change_seq += 1
        return self._change_seq

    def _mark_changed(self, run: dict[str, Any]) -> None:
        run["change_seq"] = self._next_change_seq()

    async def put(
        self,
        run_id,
        *,
        thread_id,
        assistant_id=None,
        user_id=None,
        model_name=None,
        status="pending",
        operation_kind="run",
        multitask_strategy="reject",
        metadata=None,
        kwargs=None,
        error=None,
        stop_reason=None,
        goal_verdict=None,
        created_at=None,
        owner_worker_id=None,
        lease_expires_at=None,
        idempotency_key=None,
        evidence_origin="unknown",
        evidence_agent_id=None,
        idempotency_request=None,
    ):
        now = datetime.now(UTC).isoformat()
        existing = self._runs.get(run_id)
        self._runs[run_id] = {
            "run_id": run_id,
            "thread_id": thread_id,
            "assistant_id": assistant_id,
            "evidence_origin": evidence_origin,
            "evidence_agent_id": evidence_agent_id,
            "user_id": user_id,
            "model_name": model_name,
            "status": status,
            "operation_kind": operation_kind,
            "multitask_strategy": multitask_strategy,
            "metadata": metadata or {},
            "kwargs": kwargs or {},
            "error": error,
            "stop_reason": stop_reason,
            "goal_verdict": copy.deepcopy(goal_verdict),
            "created_at": created_at or now,
            "updated_at": now,
            "owner_worker_id": owner_worker_id,
            "lease_expires_at": lease_expires_at,
            "idempotency_key": idempotency_key,
            "idempotency_request": copy.deepcopy(idempotency_request),
            # ``put`` 是幂等快照写出。保存一个取
            # 消请求，该请求可能已经重复了早先快照的尝试。
            "cancel_action": existing.get("cancel_action") if existing else None,
            "cancel_requested_at": existing.get("cancel_requested_at") if existing else None,
        }
        # 仅在替换快照建成后移动会员。失败
        # 的复制必须离开上行及其索引完整。
        if existing is not None and existing["thread_id"] != thread_id:
            self._unindex_run(run_id, existing["thread_id"])
        self._mark_changed(self._runs[run_id])
        self._index_run(run_id, thread_id)

    async def get(self, run_id, *, user_id=None):
        run = self._runs.get(run_id)
        if run is None:
            return None
        if user_id is not None and run.get("user_id") != user_id:
            return None
        return run

    async def list_changed(
        self,
        *,
        after_change_seq: int,
        after_run_id: str,
        user_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        cursor = (after_change_seq, after_run_id)
        results = [run for run in self._runs.values() if run.get("operation_kind", "run") == "run" and (user_id is None or run.get("user_id") == user_id) and (int(run.get("change_seq") or 0), run["run_id"]) > cursor]
        results.sort(key=lambda run: (int(run.get("change_seq") or 0), run["run_id"]))
        return results[:limit]

    async def list_by_thread(
        self,
        thread_id,
        *,
        user_id=None,
        limit=100,
        before_created_at=None,
        before_run_id=None,
    ):
        # 使用会话索引进行 O( 运行在行) 的搜索， 而不是扫描每一次运行。
        # ``self._runs.get`` 是防御深入的: 它将一个
        # stale id 仍然留在索引中， 但已经从 ``_runs`` 中消失。
        run_ids = self._runs_by_thread.get(thread_id)
        if not run_ids:
            return []
        results = [
            run
            for run_id in run_ids
            if (run := self._runs.get(run_id)) is not None
            and run.get("operation_kind", "run") == "run"
            and (user_id is None or run.get("user_id") == user_id)
            and run_is_before_cursor(
                run.get("created_at"),
                run["run_id"],
                before_created_at=before_created_at,
                before_run_id=before_run_id,
            )
        ]
        results.sort(key=lambda r: run_sort_key(r.get("created_at"), r["run_id"]), reverse=True)
        return results[:limit]

    async def list_by_thread_created_at(self, thread_id, *, user_id, created_at):
        target = canonical_run_created_at(created_at)
        matches = []
        for run_id in self._runs_by_thread.get(thread_id, ()):
            row = self._runs[run_id]
            if row.get("user_id") != user_id:
                continue
            try:
                if canonical_run_created_at(row["created_at"]) == target:
                    matches.append(row)
            except (TypeError, ValueError):
                continue
        return matches

    async def list_successful_regenerate_sources(self, thread_id, *, user_id=None):
        run_ids = self._runs_by_thread.get(thread_id) or ()
        sources: set[str] = set()
        for run_id in run_ids:
            run = self._runs.get(run_id)
            if run is None or run.get("operation_kind", "run") != "run" or run.get("status") != "success":
                continue
            if user_id is not None and run.get("user_id") != user_id:
                continue
            source = (run.get("metadata") or {}).get("regenerate_from_run_id")
            if isinstance(source, str) and source:
                sources.add(source)
        return sources

    async def list_edit_regenerate_runs(self, thread_id, *, user_id=None):
        run_ids = self._runs_by_thread.get(thread_id) or ()
        results = []
        for run_id in run_ids:
            run = self._runs.get(run_id)
            if run is None:
                continue
            if user_id is not None and run.get("user_id") != user_id:
                continue
            metadata = run.get("metadata") or {}
            source = metadata.get("regenerate_from_run_id")
            if metadata.get("replay_kind") == "edit" and isinstance(source, str) and source:
                results.append(run)
        results.sort(key=lambda r: r["created_at"])
        return results

    async def get_many_by_thread(self, thread_id, run_ids, *, user_id=None):
        thread_run_ids = self._runs_by_thread.get(thread_id) or ()
        return {run_id: run for run_id in thread_run_ids if run_id in run_ids and (run := self._runs.get(run_id)) is not None and run.get("operation_kind", "run") == "run" and (user_id is None or run.get("user_id") == user_id)}

    async def update_status(self, run_id, status, *, error=None, stop_reason=None, goal_verdict=None, owner_worker_id=None):
        run = self._runs.get(run_id)
        if run is None:
            return False
        if owner_worker_id is not None and not self._live_owner(run, owner_worker_id):
            return False
        if owner_worker_id is not None and run["status"] == "interrupted" and status != "error":
            return False
        if owner_worker_id is not None and status == "success" and (run["status"] not in ("pending", "running") or run.get("cancel_action") is not None):
            return False
        # 后卫:仅包含仍在运行的过渡行。 ``interrupted``
        # 包含回滚路径 ``interrupted → error``.
        if run["status"] not in ("pending", "running", "interrupted"):
            return False
        run["status"] = status
        if error is not None:
            run["error"] = error
        if stop_reason is not None:
            run["stop_reason"] = stop_reason
        if goal_verdict is not None:
            run["goal_verdict"] = copy.deepcopy(goal_verdict)
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return True

    async def start_run(self, run_id) -> bool:
        run = self._runs.get(run_id)
        if run is None or run["status"] != "pending":
            return False
        run["status"] = "running"
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return True

    async def update_model_name(self, run_id, model_name):
        if run_id in self._runs:
            self._runs[run_id]["model_name"] = model_name
            self._runs[run_id]["updated_at"] = datetime.now(UTC).isoformat()
            self._mark_changed(self._runs[run_id])

    async def delete(self, run_id, *, user_id=None):
        run = self._runs.pop(run_id, None)
        if run is not None:
            self._unindex_run(run_id, run["thread_id"])

    async def delete_by_thread(self, thread_id: str, *, user_id=None) -> int:
        """Delete a thread's historical runs, keeping internal operation rows.

        Mirrors ``RunRepository.delete_by_thread``: only ``operation_kind ==
        "run"`` rows are removed, so durable thread-operation reservations keep
        protecting the thread until their own release path drops them.
        """
        removed = 0
        for run_id in list(self._runs_by_thread.get(thread_id, {})):
            run = self._runs.get(run_id)
            if run is None or run.get("operation_kind", "run") != "run":
                continue
            if user_id is not None and run.get("user_id") != user_id:
                continue
            self._runs.pop(run_id, None)
            self._unindex_run(run_id, run["thread_id"])
            removed += 1
        return removed

    async def update_run_completion(self, run_id, *, status, require_terminal=False, owner_worker_id=None, **kwargs):
        run = self._runs.get(run_id)
        if run is None:
            return False
        current_status = run.get("status")
        if require_terminal and (status in ("pending", "running") or current_status != status or run.get("owner_worker_id") != owner_worker_id):
            return False
        allowed_sources = {"pending", "running", status}
        if status == "error":
            allowed_sources.add("interrupted")
        if current_status not in allowed_sources:
            return False
        run["status"] = status
        for key, value in kwargs.items():
            if require_terminal and key in ("error", "stop_reason", "goal_verdict"):
                continue
            if value is not None:
                run[key] = copy.deepcopy(value) if key == "goal_verdict" else value
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return True

    async def update_run_progress(self, run_id, **kwargs):
        if run_id in self._runs and self._runs[run_id].get("status") == "running":
            for key, value in kwargs.items():
                if value is not None:
                    self._runs[run_id][key] = value
            self._runs[run_id]["updated_at"] = datetime.now(UTC).isoformat()

    async def list_pending(self, *, before=None):
        now = before or datetime.now(UTC).isoformat()
        results = [r for r in self._runs.values() if r.get("operation_kind", "run") == "run" and r["status"] == "pending" and r["created_at"] <= now]
        results.sort(key=lambda r: r["created_at"])
        return results

    async def list_inflight(self, *, before=None):
        now = before or datetime.now(UTC).isoformat()
        results = [r for r in self._runs.values() if r["status"] in ("pending", "running") and r["created_at"] <= now]
        results.sort(key=lambda r: r["created_at"])
        return results

    async def aggregate_tokens_by_thread(self, thread_id: str, *, include_active: bool = False, user_id: str | None = None) -> dict[str, Any]:
        statuses = ("success", "error", "running") if include_active else ("success", "error")
        # 使用会话索引进行 O( 运行在行) 的搜索， 而不是扫描进程
        # 的每一跑( 镜像 ``list_by_thread`` )。
        run_ids = self._runs_by_thread.get(thread_id) or ()
        completed = [run for run_id in run_ids if (run := self._runs.get(run_id)) is not None and run.get("operation_kind", "run") == "run" and run.get("status") in statuses and (user_id is None or run.get("user_id") == user_id)]
        by_model: dict[str, dict] = {}
        for r in completed:
            usage_by_model = r.get("token_usage_by_model") or {}
            if usage_by_model:
                for model, usage in usage_by_model.items():
                    entry = by_model.setdefault(model, {"tokens": 0, "runs": 0})
                    entry["tokens"] += usage.get("total_tokens", 0)
                    entry["runs"] += 1
            else:
                # 回退，指在每款模式会计登陆前所写的行:
                # 将整个运行归为它的单曲
                # ``model_name``。 保留旧数据的遗留
                # 的仅铅行为，而不是默不作声地放弃它。
                model = r.get("model_name") or "unknown"
                entry = by_model.setdefault(model, {"tokens": 0, "runs": 0})
                entry["tokens"] += r.get("total_tokens", 0)
                entry["runs"] += 1
        return {
            "total_tokens": sum(r.get("total_tokens", 0) for r in completed),
            "total_input_tokens": sum(r.get("total_input_tokens", 0) for r in completed),
            "total_output_tokens": sum(r.get("total_output_tokens", 0) for r in completed),
            "total_runs": len(completed),
            "by_model": by_model,
            "by_caller": {
                "lead_agent": sum(r.get("lead_agent_tokens", 0) for r in completed),
                "subagent": sum(r.get("subagent_tokens", 0) for r in completed),
                "middleware": sum(r.get("middleware_tokens", 0) for r in completed),
            },
        }

    # ------------------------------------------------------------------
    # 多工人经营所有权方法
    # ------------------------------------------------------------------

    @staticmethod
    def _live_owner(run, owner_worker_id) -> bool:
        from deerflow.utils.time import is_lease_expired

        return run.get("owner_worker_id") == owner_worker_id and not is_lease_expired(run.get("lease_expires_at"), grace_seconds=0)

    async def update_lease(
        self,
        run_id: str,
        *,
        owner_worker_id: str,
        lease_expires_at: str,
        allow_interrupted: bool = False,
    ) -> bool:
        run = self._runs.get(run_id)
        if run is None:
            return False
        if run["status"] not in (("pending", "running", "interrupted") if allow_interrupted else ("pending", "running")):
            return False
        if not self._live_owner(run, owner_worker_id):
            return False
        if datetime.fromisoformat(lease_expires_at) <= datetime.now(UTC):
            return False
        run["owner_worker_id"] = owner_worker_id
        run["lease_expires_at"] = lease_expires_at
        run["updated_at"] = datetime.now(UTC).isoformat()
        return True

    async def renew_lease(
        self,
        run_id: str,
        *,
        owner_worker_id: str,
        lease_expires_at: str,
        allow_interrupted: bool = False,
    ) -> LeaseRenewal:
        # 透过 ``update_lease`` 来表
        # 示轻量级和测试以取代原始的遗迹保持同样的行为
        renewed = await self.update_lease(
            run_id,
            owner_worker_id=owner_worker_id,
            lease_expires_at=lease_expires_at,
            **({"allow_interrupted": True} if allow_interrupted else {}),
        )
        if not renewed:
            return LeaseRenewal(renewed=False)
        run = self._runs.get(run_id)
        return LeaseRenewal(
            renewed=True,
            cancel_action=run.get("cancel_action") if run is not None else None,
        )

    async def request_cancel(self, run_id: str, *, action: str) -> str | None:
        if action not in ("interrupt", "rollback"):
            raise ValueError(f"Unsupported cancellation action: {action}")
        run = self._runs.get(run_id)
        if run is None or run["status"] not in ("pending", "running"):
            return None
        if run.get("cancel_action") is None:
            run["cancel_action"] = action
            run["cancel_requested_at"] = datetime.now(UTC).isoformat()
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return run["cancel_action"]

    async def finalize_if_not_cancelled(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
        stop_reason: str | None = None,
        goal_verdict: dict[str, Any] | None = None,
        owner_worker_id: str | None = None,
    ) -> StatusFinalization:
        run = self._runs.get(run_id)
        if run is None:
            return StatusFinalization(finalized=False)
        if owner_worker_id is not None and (run["status"] not in ("pending", "running") or not self._live_owner(run, owner_worker_id)):
            return StatusFinalization(finalized=False)
        if run.get("cancel_action") is not None:
            return StatusFinalization(
                finalized=False,
                cancel_action=run["cancel_action"],
            )
        if run["status"] not in ("pending", "running"):
            return StatusFinalization(finalized=False)
        run["status"] = status
        if error is not None:
            run["error"] = error
        if stop_reason is not None:
            run["stop_reason"] = stop_reason
        if goal_verdict is not None:
            run["goal_verdict"] = copy.deepcopy(goal_verdict)
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return StatusFinalization(finalized=True)

    async def claim_for_takeover(
        self,
        run_id: str,
        *,
        grace_seconds: int,
        error: str,
        stop_reason: str | None = None,
    ) -> bool:
        from deerflow.utils.time import is_lease_expired

        run = self._runs.get(run_id)
        if run is None:
            return False
        if run["status"] not in ("pending", "running"):
            return False
        lease = run.get("lease_expires_at")
        if not is_lease_expired(lease, grace_seconds=grace_seconds):
            return False
        run["status"] = "error"
        run["error"] = error
        if stop_reason is not None:
            run["stop_reason"] = stop_reason
        run["updated_at"] = datetime.now(UTC).isoformat()
        self._mark_changed(run)
        return True

    async def list_inflight_with_expired_lease(
        self,
        *,
        before: str | None = None,
        grace_seconds: int = 10,
    ) -> list[dict[str, Any]]:
        now_dt = datetime.fromisoformat(before) if before else datetime.now(UTC)
        cutoff = datetime.now(UTC) - timedelta(seconds=grace_seconds)
        results = []
        for r in self._runs.values():
            if r["status"] not in ("pending", "running"):
                continue
            created_at = r.get("created_at", "")
            if not created_at:
                continue
            try:
                created_dt = datetime.fromisoformat(created_at)
            except (ValueError, TypeError):
                continue
            if created_dt > now_dt:
                continue
            lease = r.get("lease_expires_at")
            if lease is None:
                # 所有权前行:没有租赁意味着孤儿
                results.append(r)
            else:
                try:
                    lease_dt = datetime.fromisoformat(lease)
                    # 将天真值视为 UTC ——与
                    # ``coerce_iso`` 输入 SQL 以有识之士
                    # 为比较者 ``cutoff`` 不增加
                    # ``TypeError`` 当心跳被启用时
                    # SQLite (读取时会降低tzinfo).
                    if lease_dt.tzinfo is None:
                        lease_dt = lease_dt.replace(tzinfo=UTC)
                    if lease_dt < cutoff:
                        results.append(r)
                except (ValueError, TypeError):
                    results.append(r)
        results.sort(key=lambda r: r["created_at"])
        return results

    async def create_thread_operation_atomic(
        self,
        run_id: str,
        *,
        thread_id: str,
        owner_worker_id: str,
        lease_expires_at: str | None,
        operation_kind: str = "run",
        multitask_strategy: str = "reject",
        assistant_id: str | None = None,
        user_id: str | None = None,
        model_name: str | None = None,
        metadata: dict[str, Any] | None = None,
        kwargs: dict[str, Any] | None = None,
        created_at: str | None = None,
        grace_seconds: int = 10,
        idempotency_key: str | None = None,
        evidence_origin: str = "unknown",
        evidence_agent_id: str | None = None,
        idempotency_request: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        from deerflow.runtime.runs.manager import ConflictError

        now = datetime.now(UTC).isoformat()
        cutoff = datetime.now(UTC) - timedelta(seconds=grace_seconds)

        if idempotency_key is not None:
            for existing in self._runs.values():
                if existing.get("idempotency_key") == idempotency_key:
                    raise RunIdempotencyConflict(existing)

        # 拒绝: 检查是否存在任何活动运行
        if multitask_strategy == "reject":
            for r in self._runs.values():
                if r["thread_id"] == thread_id and r["status"] in ("pending", "running"):
                    raise ConflictError(f"Thread {thread_id} already has an active run")

        # 中断/回滚:飞行中的索赔。
        # 双通所以记忆路径映射 SQL 商店的交易
        # 语义学——如果任何候选人是另一个工人的活
        # 体经营，我们必须提高 ConflictError
        # WITHOUT 已经改变之前的
        # 候选人。 SQL 在那里，有沸腾的沸腾,
        # 整个事务回。
        claimed = []
        change_seq: int | None = None
        if multitask_strategy in ("interrupt", "rollback"):
            candidates: list[dict[str, Any]] = []
            for r in self._runs.values():
                if r["thread_id"] != thread_id:
                    continue
                if r["status"] not in ("pending", "running"):
                    continue
                lease_expired = False
                existing_lease = r.get("lease_expires_at")
                if existing_lease is not None:
                    try:
                        lease_dt = datetime.fromisoformat(existing_lease)
                        # 把天真值当作 UTC ——与 SQL 商店
                        # 和 ``coerce_iso`` 的同名公约，
                        # 因此，与 ``cutoff`` 知情人进
                        # 行比较不会引起 ``TypeError``.
                        if lease_dt.tzinfo is None:
                            lease_dt = lease_dt.replace(tzinfo=UTC)
                        lease_expired = lease_dt < cutoff
                        if lease_dt >= cutoff and r.get("owner_worker_id") != owner_worker_id:
                            # 由另一个工人拥有的活性运行 — — 不能打断，
                            # 部分独特的指数无论如何都会拒绝 INSERT.
                            # Surface as ConflictError,
                            # 所以呼叫者会得到干净的信号。
                            # 在任何突变之前提高， 这样商店就不会被破坏。
                            raise ConflictError(f"Thread {thread_id} already has an active run owned by another worker")
                    except (ValueError, TypeError):
                        pass
                if r.get("operation_kind", "run") != "run" and not lease_expired:
                    raise ConflictError(f"Thread {thread_id} has an active checkpoint write")
                candidates.append(r)
            # 一个位置覆盖了这组原子变化，有 ``run_id``
            # 命令链接。 SQL 商店从其单通钟
            # ``runtime/AGENTS.md`` 中为该集分配相同的单一值。
            # 标记每行将一个中断和替换在 ``(change_seq, run_id)``
            # 光标消费者页中分割成两个位置。
            # 。在上面只加价扫描后分配，这样一
            # 个被拒绝的操作就不会占用一个位置。
            change_seq = self._next_change_seq()
            for r in candidates:
                r["status"] = "interrupted"
                r["error"] = "Cancelled by newer run"
                r["owner_worker_id"] = owner_worker_id
                r["updated_at"] = now
                r["change_seq"] = change_seq
                claimed.append(r)

        new_row = {
            "run_id": run_id,
            "thread_id": thread_id,
            "assistant_id": assistant_id,
            "evidence_origin": evidence_origin,
            "evidence_agent_id": evidence_agent_id,
            "user_id": user_id,
            "model_name": model_name,
            "status": "pending",
            "operation_kind": operation_kind,
            "multitask_strategy": multitask_strategy,
            "metadata": metadata or {},
            "kwargs": kwargs or {},
            "error": None,
            "owner_worker_id": owner_worker_id,
            "lease_expires_at": lease_expires_at,
            "idempotency_key": idempotency_key,
            "idempotency_request": copy.deepcopy(idempotency_request),
            "cancel_action": None,
            "cancel_requested_at": None,
            "created_at": created_at or now,
            "updated_at": now,
        }
        if change_seq is None:
            change_seq = self._next_change_seq()
        new_row["change_seq"] = change_seq
        self._runs[run_id] = new_row
        self._index_run(run_id, thread_id)
        # 当后任作者在呼叫者等待收到结果时，
        # 在记忆行中变异时，承诺承认不得改变。
        return copy.deepcopy(new_row), copy.deepcopy(claimed)
