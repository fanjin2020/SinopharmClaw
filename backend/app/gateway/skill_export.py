"""Request-owned export workers and responses; slots follow temporary-file lifetime."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any, Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

from sinopharm.skills.export import SkillExportArchive, SkillExportError
from sinopharm.utils.file_io import run_file_io

logger = logging.getLogger(__name__)

# 进程共享总配额，同一账号最多持有一个，并在归档文件关闭后释放。
_slots = threading.BoundedSemaphore(2)
_lease_lock = threading.Lock()
_active_actors: set[str] = set()
TRANSFER_IDLE_TIMEOUT_SECONDS = 120.0
TRANSFER_MAX_SECONDS = 600.0


class ExportClientDisconnected(Exception):
    """A peer disconnect, distinct from cancellation of the server task."""


class SkillExportNotice(BaseModel):
    code: str
    message: str
    path: str | None = None


class SkillExportFile(BaseModel):
    path: str
    type: Literal["file", "directory"]
    size: int
    executable: bool


class SkillExportSecret(BaseModel):
    name: str
    optional: bool


class SkillExportRequirements(BaseModel):
    compatibility: str | None
    allowed_tools: list[str] | None
    required_secrets: list[SkillExportSecret] | None


class SkillExportManifestResponse(BaseModel):
    skill_name: str
    revision: str | None
    can_export: bool
    file_count: int
    directory_count: int
    total_bytes: int
    files: list[SkillExportFile]
    requirements: SkillExportRequirements
    warnings: list[SkillExportNotice]
    blockers: list[SkillExportNotice]


class ExportLease:
    def __init__(self, actor: str | None = None) -> None:
        self._actor = actor
        self._released = False

    @classmethod
    def acquire(cls, actor: str | None = None) -> ExportLease:
        with _lease_lock:
            if actor in _active_actors:
                raise HTTPException(429, detail={"code": "skill_export_busy", "message": "当前账号已有导出任务，请在完成后重试。"})
            if not _slots.acquire(blocking=False):
                raise HTTPException(429, detail={"code": "skill_export_busy", "message": "导出服务繁忙，请在现有任务完成后重试。"})
            if actor:
                _active_actors.add(actor)
            return cls(actor)

    def release(self) -> None:
        with _lease_lock:
            if not self._released:
                self._released = True
                if self._actor:
                    _active_actors.remove(self._actor)
                _slots.release()


async def _drain(task: asyncio.Task) -> None:
    # 取消 Asyncio 未来永远不会停止其文件- I/
    # O 工作。 重复取消时不能释放槽或关闭仍在使用的文件。
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break


async def _finish_io(func: Callable, *args):
    task = asyncio.create_task(run_file_io(func, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await _drain(task)
        if not task.cancelled():
            task.exception()
        raise


async def _disconnected(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def run_export_work(work: Callable[[threading.Event], Any], request: Request | None = None) -> tuple[Any, ExportLease]:
    """Transfer a successful result AND lease, or drain/clean them before raising."""
    actor = getattr(getattr(request.state, "user", None), "id", None) if request is not None else None
    lease = ExportLease.acquire(str(actor) if actor else None)
    cancel_event = threading.Event()
    task = asyncio.create_task(run_file_io(work, cancel_event))
    disconnected = asyncio.create_task(_disconnected(request)) if request is not None else None
    try:
        if disconnected is not None:
            done, _ = await asyncio.wait((task, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if disconnected in done:
                raise ExportClientDisconnected
        return await asyncio.shield(task), lease
    except BaseException:
        cancel_event.set()
        await _drain(task)
        try:
            if not task.cancelled():
                try:
                    result = task.result()
                except BaseException as task_exc:
                    logger.debug("Skill export cancelled task result ignored: %s", type(task_exc).__name__)
                else:
                    if isinstance(result, SkillExportArchive):
                        await _finish_io(result.close)
        finally:
            lease.release()
        raise
    finally:
        if disconnected is not None:
            disconnected.cancel()
            await _drain(disconnected)


class SkillExportResponse(StreamingResponse):
    """Own cleanup even if ASGI fails before it starts iterating the body."""

    def __init__(self, archive: SkillExportArchive, name: str, lease: ExportLease) -> None:
        self.archive, self.lease = archive, lease
        super().__init__(
            self._chunks(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{name}.skill"',
                "Content-Length": str(archive.size),
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def _chunks(self):
        while chunk := await _finish_io(self.archive.file.read, 1024 * 1024):
            yield chunk

    async def __call__(self, scope, receive, send) -> None:
        try:
            try:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + TRANSFER_MAX_SECONDS
                async with asyncio.timeout_at(min(deadline, loop.time() + TRANSFER_IDLE_TIMEOUT_SECONDS)) as idle_timeout:

                    async def send_with_progress(message):
                        await send(message)
                        # 发送进度可以延后空闲截止点，不能延后整次传输的截止点。
                        idle_timeout.reschedule(min(deadline, loop.time() + TRANSFER_IDLE_TIMEOUT_SECONDS))

                    await super().__call__(scope, receive, send_with_progress)
            except TimeoutError:
                # 可能已经发送信头。 中止不完整的传输 ;
                # 永远不要报告成功或附加 JSON 到部分 ZIP.
                raise ClientDisconnect from None
        finally:
            try:
                await _finish_io(self.archive.close)
            finally:
                self.lease.release()


def export_http_error(error: SkillExportError) -> HTTPException:
    detail = {"code": error.code, "message": error.message}
    if error.path is not None:
        detail["path"] = error.path
    return HTTPException(error.status, detail=detail)
