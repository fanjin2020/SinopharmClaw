from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from functools import partial
from pathlib import Path
from typing import Any

from deerflow.config import get_paths

from .diff import compare_snapshots, get_changed_paths
from .scanner import scan_workspace_roots
from .types import (
    WORKSPACE_CHANGES_EVENT_CATEGORY,
    WORKSPACE_CHANGES_EVENT_TYPE,
    WORKSPACE_CHANGES_METADATA_KEY,
    WorkspaceChangeLimits,
    WorkspaceRoot,
    WorkspaceSnapshot,
)

logger = logging.getLogger(__name__)


def build_thread_workspace_roots(thread_id: str, *, user_id: str | None = None) -> list[WorkspaceRoot]:
    paths = get_paths()
    return [
        WorkspaceRoot(
            name="workspace",
            host_path=paths.sandbox_work_dir(thread_id, user_id=user_id),
            virtual_prefix="/mnt/user-data/workspace",
        ),
        WorkspaceRoot(
            name="outputs",
            host_path=paths.sandbox_outputs_dir(thread_id, user_id=user_id),
            virtual_prefix="/mnt/user-data/outputs",
        ),
    ]


def _prepare_capture(thread_id: str, *, user_id: str | None, include_text: bool) -> tuple[list[WorkspaceRoot], Path | None]:
    # 工人线程:解决沙箱根会打入文件系统，
    # 而mkdtemp会创建文本缓存目录——
    # 两者都屏蔽 IO,必须远离事件循环。
    roots = build_thread_workspace_roots(thread_id, user_id=user_id)
    text_cache_dir = Path(tempfile.mkdtemp(prefix="deerflow-workspace-changes-")) if include_text else None
    return roots, text_cache_dir


async def _remove_text_cache_dir(text_cache_dir: str | Path) -> None:
    """Remove a snapshot's text cache off the event loop.

    Best-effort by contract: every caller is a failure or teardown path, so a
    cleanup error must never replace the exception or result already in flight.
    """
    try:
        await asyncio.to_thread(shutil.rmtree, text_cache_dir, ignore_errors=True)
    except Exception:
        logger.warning("Failed to remove workspace text cache %s", text_cache_dir, exc_info=True)


async def _reclaim_prepare_and_cleanup(prepare: asyncio.Future[tuple[list[WorkspaceRoot], Path | None]]) -> None:
    """Await a cancelled prepare handoff and remove any dir it created.

    Owned by its own task so that caller cancellation during reclaim can interrupt
    the *await* but never abandon a just-created text cache dir. Best-effort,
    mirroring `_remove_text_cache_dir`.
    """
    try:
        _, orphaned = await prepare
    except Exception:
        return  # 创建目录前的准备失败。 无要恢复的内容
    if orphaned is not None:
        await _remove_text_cache_dir(orphaned)


def _consume_cancelled_scan_outcome(scan: asyncio.Future[WorkspaceSnapshot], *, thread_id: str) -> None:
    """Consume a completed scan and retain diagnostics after caller cancellation."""
    try:
        scan.result()
    except asyncio.CancelledError:
        return
    except Exception:
        logger.warning(
            "Workspace scan failed after snapshot cancellation for thread %s",
            thread_id,
            exc_info=True,
        )


async def _drain_scan_and_cleanup(
    scan: asyncio.Future[WorkspaceSnapshot],
    text_cache_dir: Path,
    *,
    thread_id: str,
) -> None:
    """Let a cancelled scan finish before removing the cache it may still use."""
    if not scan.done():
        logger.info(
            "Waiting for cancelled workspace snapshot scan to finish before text-cache cleanup for thread %s",
            thread_id,
        )

    while not scan.done():
        try:
            await asyncio.shield(scan)
        except asyncio.CancelledError:
            pass
        except Exception:
            break

    # 取消仍然是呼叫器可见的结果，但消耗任何后期扫描
    # 失败，因此被耗尽的任务不能发出未获取的例外警告。
    _consume_cancelled_scan_outcome(scan, thread_id=thread_id)

    cleanup = asyncio.create_task(_remove_text_cache_dir(text_cache_dir))
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            pass


async def capture_workspace_snapshot(
    thread_id: str,
    *,
    user_id: str | None = None,
    limits: WorkspaceChangeLimits | None = None,
    include_text: bool = True,
    extra_excluded_dir_names: frozenset[str] | None = None,
) -> WorkspaceSnapshot:
    # `_prepare_capture` 在工人内部创建
    # 文本缓存目录，所以交接必须取消安全:如果在mkdtemp
    # 之后取消跑跑，但在获得路径之前，被屏蔽的工人仍然完
    # 成并重新恢复其结果，在重新提升之前去除被孤 dir.
    prepare = asyncio.ensure_future(asyncio.to_thread(_prepare_capture, thread_id, user_id=user_id, include_text=include_text))
    try:
        roots, text_cache_dir = await asyncio.shield(prepare)
    except asyncio.CancelledError:
        # `prepare` 被屏蔽，所以它会继续运行，并且可
        # 能在此取消后仍然会创建目录。在调用者无法放弃的任务中
        # 拥有回收+再移动:重复取消可以中断我们的等待，但不能
        # 中断任务，所以我们排出重复取消，直到清理结束，然后恢
        # 复它。 `shield()` 单凭等待，就让重赛跳过
        # 以物配主，以物配主，以物配主,
        cleanup = asyncio.ensure_future(_reclaim_prepare_and_cleanup(prepare))
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                pass
        raise

    scan = asyncio.ensure_future(
        asyncio.to_thread(
            scan_workspace_roots,
            roots,
            limits=limits,
            include_text=include_text,
            text_cache_dir=text_cache_dir,
            extra_excluded_dir_names=extra_excluded_dir_names,
        )
    )
    try:
        return await asyncio.shield(scan)
    except asyncio.CancelledError:
        # 仅限元数据扫描没有缓存资源可以保护。 用户取
        # 消后， 仍会在工人体内运行， 因此保留所有权
        # 的时间只能足够长， 以消耗/记录其最终结果，
        # 而不是将取消延迟到工作空间扫描完成后再进行。
        if text_cache_dir is None:
            scan.add_done_callback(partial(_consume_cancelled_scan_outcome, thread_id=thread_id))
            raise

        # 文本抓取不同:工人可能仍然读出/写入缓存，
        # 所以立即删除它会与扫描相竞争。在工人排水
        # 之前，保留缓存，然后在宣传取消之前删除它。
        # 重复取消不得放弃任何阶段。
        await _drain_scan_and_cleanup(scan, text_cache_dir, thread_id=thread_id)
        raise
    except Exception:
        if text_cache_dir is not None:
            await _remove_text_cache_dir(text_cache_dir)
        raise


async def record_workspace_changes(
    event_store: Any,
    thread_id: str,
    run_id: str,
    before: WorkspaceSnapshot,
    *,
    user_id: str | None = None,
    limits: WorkspaceChangeLimits | None = None,
    extra_excluded_dir_names: frozenset[str] | None = None,
) -> dict | None:
    try:
        roots = await asyncio.to_thread(build_thread_workspace_roots, thread_id, user_id=user_id)
        after_metadata = await asyncio.to_thread(
            scan_workspace_roots,
            roots,
            limits=limits,
            include_text=False,
            extra_excluded_dir_names=extra_excluded_dir_names,
        )
        changed_paths = get_changed_paths(before, after_metadata)
        after = await asyncio.to_thread(
            scan_workspace_roots,
            roots,
            limits=limits,
            include_text=True,
            text_paths=changed_paths,
            extra_excluded_dir_names=extra_excluded_dir_names,
        )
        result = compare_snapshots(before, after, limits=limits)
        if not result.has_changes():
            return None

        payload = result.to_dict()
        summary = result.summary
        changed_file_count = summary.created + summary.modified + summary.deleted + summary.symlink_created
        content = f"{changed_file_count} file{'s' if changed_file_count != 1 else ''} changed +{summary.additions} -{summary.deletions}"
        return await event_store.put(
            thread_id=thread_id,
            run_id=run_id,
            event_type=WORKSPACE_CHANGES_EVENT_TYPE,
            category=WORKSPACE_CHANGES_EVENT_CATEGORY,
            content=content,
            metadata={WORKSPACE_CHANGES_METADATA_KEY: payload},
        )
    finally:
        await _cleanup_snapshot_text_cache(before)


async def _cleanup_snapshot_text_cache(snapshot: WorkspaceSnapshot) -> None:
    if snapshot.text_cache_dir:
        await _remove_text_cache_dir(snapshot.text_cache_dir)
