import asyncio
import hashlib
import json
import logging
import tempfile
import threading
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.datastructures import FormData, Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.gateway.authz import (
    _AuthorizationUnavailable,
    _is_internal_caller,
    resolve_skill_authorization,
)
from app.gateway.deps import get_config, get_optional_user_from_request, require_admin_user
from app.gateway.path_utils import resolve_thread_virtual_path
from app.gateway.skill_export import ExportClientDisconnected, SkillExportManifestResponse, SkillExportResponse, export_http_error, run_export_work
from sinopharm.agents.lead_agent.prompt import (
    SkillCacheResetPublishError,
    clear_skills_system_prompt_cache,
    publish_skills_cache_reset,
    refresh_skills_system_prompt_cache_async,
    refresh_user_skills_system_prompt_cache_async,
)
from sinopharm.config.app_config import AppConfig
from sinopharm.config.extensions_config import (
    ExtensionsConfig,
    atomic_write_extensions_config,
    extensions_config_file_lock,
    extensions_config_write_lock,
    get_extensions_config,
    read_raw_extensions_config,
    reload_extensions_config,
    set_raw_skill_enabled,
    validate_raw_extensions_config,
)
from sinopharm.runtime.user_context import get_effective_user_id
from sinopharm.skills import Skill
from sinopharm.skills.diagnostics import SkillLoadDiagnostic
from sinopharm.skills.export import SkillExportError, build_skill_export, export_manifest
from sinopharm.skills.installer import SkillAlreadyExistsError, SkillSecurityScanError
from sinopharm.skills.security_scanner import scan_skill_content
from sinopharm.skills.security_static_scanner import (
    StaticFinding,
    StaticScanBlockedError,
    StaticScannerError,
    enforce_static_scan,
)
from sinopharm.skills.storage import SkillStorage, get_or_new_user_skill_storage
from sinopharm.skills.types import SKILL_MD_FILE, SkillCategory
from sinopharm.utils.atomic_write import cleanup_failed_atomic_write
from sinopharm.utils.file_io import await_drained
from sinopharm.utils.thread_id import ThreadId

logger = logging.getLogger(__name__)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

router = APIRouter(prefix="/api", tags=["skills"])

_ADMIN_REQUIRED_DETAIL = "Admin privileges required to manage skills."
_MAX_SKILL_ARCHIVE_UPLOAD_BYTES = 100 * 1024 * 1024
_MAX_SKILL_ARCHIVE_MULTIPART_OVERHEAD_BYTES = 1024 * 1024
_UPLOAD_COPY_CHUNK_BYTES = 1024 * 1024


class _SkillArchiveUploadTooLargeError(MultiPartException):
    """Abort multipart parsing while Starlette can still close spool files."""


class _BoundedSkillArchiveMultiPartParser(MultiPartParser):
    """Apply a byte limit to file parts before Starlette writes them to disk."""

    def __init__(self, headers: Headers, stream: AsyncGenerator[bytes, None], *, max_file_bytes: int) -> None:
        super().__init__(headers, stream, max_files=1, max_fields=0)
        self._max_file_bytes = max_file_bytes
        self._current_file_bytes = 0

    def on_part_begin(self) -> None:
        super().on_part_begin()
        self._current_file_bytes = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is not None:
            self._current_file_bytes += end - start
            if self._current_file_bytes > self._max_file_bytes:
                raise _SkillArchiveUploadTooLargeError(_skill_archive_upload_limit_message())
        super().on_part_data(data, start, end)


class SkillResponse(BaseModel):
    """Response model for skill information."""

    name: str = Field(..., description="Name of the skill")
    description: str = Field(..., description="Description of what the skill does")
    license: str | None = Field(None, description="License information")
    category: SkillCategory = Field(..., description="Category of the skill (public, custom, or legacy)")
    enabled: bool = Field(default=True, description="Whether this skill is enabled")
    editable: bool = Field(default=False, description="Whether this skill can be edited/deleted (true only for custom)")


class SkillsListResponse(BaseModel):
    """Response model for listing all skills."""

    skills: list[SkillResponse]


class SkillDiagnosticsResponse(BaseModel):
    diagnostics: list[SkillLoadDiagnostic]


class SkillUpdateRequest(BaseModel):
    """Request model for updating a skill."""

    enabled: bool = Field(..., description="Whether to enable or disable the skill")


class SkillInstallRequest(BaseModel):
    """Request model for installing a skill from a .skill file."""

    thread_id: ThreadId = Field(..., description="The thread ID where the .skill file is located")
    path: str = Field(..., description="Virtual path to the .skill file (e.g., mnt/user-data/outputs/my-skill.skill)")


class SkillInstallResponse(BaseModel):
    """Response model for skill installation."""

    success: bool = Field(..., description="Whether the installation was successful")
    skill_name: str = Field(..., description="Name of the installed skill")
    message: str = Field(..., description="Installation result message")


class SkillReloadResponse(BaseModel):
    """Response model for skill cache invalidation."""

    success: bool = Field(..., description="Whether the skill caches were invalidated")
    scope: Literal["shared_config", "process"] = Field(
        ...,
        description="Whether the reset was published through the shared extensions-config directory (every Gateway process mounting it rescans on its next prompt build) or only reached this process",
    )
    message: str = Field(..., description="Human-readable reload status")


class CustomSkillContentResponse(SkillResponse):
    content: str = Field(..., description="Raw SKILL.md content")


class CustomSkillUpdateRequest(BaseModel):
    content: str = Field(..., description="Replacement SKILL.md content")


class CustomSkillHistoryResponse(BaseModel):
    history: list[dict]
    current_content: str | None
    revision: str


class SkillRollbackRequest(BaseModel):
    history_index: int = Field(default=-1, description="History entry index to restore from, defaulting to the latest change.")
    expected_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


# 编辑、删除和回滚都需要先读取旧版本、更新文件，再写入历史。这三步必须串行执行。
# 否则并发编辑可能覆盖尚未归档的版本，导致管理员无法回滚。
# 按技能所有者隔离写锁，避免同一账号的两次变更交错执行。
# 不同账号的技能目录与历史相互独立，可以并行访问各自的文件。
_custom_skill_mutation_locks: dict[str, threading.Lock] = {}
_custom_skill_mutation_locks_guard = threading.Lock()


def _custom_skill_mutation_lock(storage: SkillStorage) -> threading.Lock:
    """Return the process-local part of the owning user's mutation lock."""
    scope = _custom_skill_mutation_scope(storage)
    with _custom_skill_mutation_locks_guard:
        return _custom_skill_mutation_locks.setdefault(scope, threading.Lock())


def _custom_skill_mutation_scope(storage: SkillStorage) -> str:
    """The storage scope whose custom-skill mutations must serialize together.

    User-scoped storage reports the canonical root its mutations touch, so two
    users never share a lock while two storage objects for one user always do.
    Legacy local storage uses its global custom root. Non-filesystem test
    doubles have one process-local scope.
    """
    get_user_custom_root = getattr(storage, "get_user_custom_root", None)
    if callable(get_user_custom_root):
        return str(Path(get_user_custom_root()).resolve())
    get_skills_root_path = getattr(storage, "get_skills_root_path", None)
    if callable(get_skills_root_path):
        return str((Path(get_skills_root_path()) / SkillCategory.CUSTOM.value).resolve())
    return "global"


@contextmanager
def _custom_skill_mutation(storage: SkillStorage) -> Iterator[None]:
    """Hold read → write → history across threads and peer Gateway processes.

    Use a stable sidecar outside the skill tree, distinct from projection's
    lock: write/delete acquire the projection lock while this one is held.
    Acquiring that same file lock twice would deadlock on POSIX. Both locks
    are acquired and released in the drained mutation worker, off the loop.
    """
    with _custom_skill_mutation_lock(storage):
        scope = _custom_skill_mutation_scope(storage)
        if scope == "global":
            yield
            return
        root = Path(scope)
        lock_path = root.parent / f".{root.name}.mutation.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
            else:  # pragma: no cover - Windows
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)
                else:  # pragma: no cover - Windows
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


def _skill_to_response(skill: Skill) -> SkillResponse:
    """Convert a Skill object to a SkillResponse."""
    return SkillResponse(
        name=skill.name,
        description=skill.description,
        license=skill.license,
        category=skill.category,
        enabled=skill.enabled,
        editable=skill.category == SkillCategory.CUSTOM,
    )


def _static_scan_http_detail(error: StaticScanBlockedError) -> dict:
    return {
        "message": str(error),
        "skill_name": error.skill_name,
        "findings": error.findings,
    }


async def _scan_static_skill_markdown_or_raise(skill_name: str, content: str, *, app_config: AppConfig) -> list[StaticFinding]:
    def _scan_markdown() -> list[StaticFinding]:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / skill_name
            skill_dir.mkdir(parents=True)
            # 静态扫描和安装必须使用同一份原始字节，避免 Windows 文本模式自动转换换行符。
            (skill_dir / SKILL_MD_FILE).write_text(content, encoding="utf-8", newline="")
            return enforce_static_scan(skill_dir, skill_name=skill_name, app_config=app_config)

    try:
        return await asyncio.to_thread(_scan_markdown)
    except StaticScanBlockedError as e:
        raise HTTPException(status_code=400, detail=_static_scan_http_detail(e)) from e
    except StaticScannerError as e:
        raise HTTPException(status_code=400, detail=f"Static security scan failed for skill '{skill_name}': {e}") from e


def _get_user_skill_storage(config: AppConfig) -> SkillStorage:
    """Return a user-scoped skill storage for custom skill operations.

    Uses the effective user_id from the request context (set by auth middleware).
    For public skill reads, the global singleton storage is still used.
    """
    return get_or_new_user_skill_storage(get_effective_user_id(), app_config=config)


async def _drain_skill_mutation[T](op: str, persist: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run one skill mutation tail drained, logging failures cancellation would swallow.

    ``await_drained`` consumes the drained task's exception before re-raising a
    caller cancellation, which would make a cancelled-then-failed mutation
    silent (the managed-models precedent). Skill archives and history records
    carry user data, so only the exception type is logged — full detail is
    re-raised to the endpoint handlers for connected callers. Caller-facing
    4xx ``HTTPException`` contracts stay unlogged.
    """
    try:
        return await persist()
    except HTTPException as exc:
        if exc.status_code >= 500:
            logger.error("Skills %s failed inside the drained mutation tail (HTTP %d)", op, exc.status_code)
        raise
    except Exception as exc:
        logger.error("Skills %s failed inside the drained mutation tail (%s)", op, type(exc).__name__)
        raise


async def _publish_skills_cache_reset(user_id: str | None) -> str | None:
    """Publish the shared skills cache reset marker off the event loop.

    Every caller runs this at the end of a tail wrapped in
    ``await_drained(_drain_skill_mutation(...))`` -- the install, edit, delete,
    rollback and toggle tails, and the ``/skills/reload`` refresh -- after the
    change is durable on disk and this process has refreshed its own prompt
    caches. The drain is what keeps a cancelled caller from skipping this step
    and leaving peer Gateway processes serving the previous skill set; a call
    outside such a tail would not have that guarantee. ``user_id`` scopes the
    reset to one user's custom skills; ``None`` retires every user's caches
    (public-skill state and whole-catalog reloads). Path resolution, the
    sidecar lock and the atomic replace are filesystem work.

    Failures surface as :class:`SkillCacheResetPublishError` (never an
    ``OSError``), so the handlers' ``FileNotFoundError -> 404`` and
    ``ValueError -> 400`` mappings cannot claim a successfully applied change
    was not found; every handler reports it through its generic 500 branch.
    """
    return await asyncio.to_thread(publish_skills_cache_reset, user_id=user_id)


def _load_user_skills(config: AppConfig) -> list[Skill]:
    """Load every skill visible to the caller's storage, enabled or not.

    Blocking filesystem IO: always call this via ``asyncio.to_thread``.
    Resolving the user-scoped storage builds absolute paths, and
    ``load_skills`` walks every public and custom skill directory and parses
    each ``SKILL.md`` -- work that scales with the number of installed skills
    (#5747 moved the same call off the loop for ``get_custom_skill``).
    """
    return _get_user_skill_storage(config).load_skills(enabled_only=False)


def _copy_uploaded_skill_archive(source: BinaryIO) -> Path:
    """Copy an uploaded archive to a bounded temporary file off the event loop.

    A size-limit or read failure is the error the caller sees. Removing the
    partial temporary is best-effort and must not replace that error.
    """
    destination: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="sinopharm-skill-", suffix=".skill", delete=False) as target:
            destination = Path(target.name)
            total = 0
            while chunk := source.read(_UPLOAD_COPY_CHUNK_BYTES):
                total += len(chunk)
                if total > _MAX_SKILL_ARCHIVE_UPLOAD_BYTES:
                    raise _SkillArchiveUploadTooLargeError(_skill_archive_upload_limit_message())
                target.write(chunk)
        return destination
    except Exception:
        if destination is not None:
            cleanup_failed_atomic_write(destination)
        raise


def _skill_archive_upload_limit_message() -> str:
    return f"Skill archive exceeds the {_MAX_SKILL_ARCHIVE_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit"


async def _bounded_skill_archive_request_stream(request: Request) -> AsyncGenerator[bytes, None]:
    """Reject oversized multipart bodies while they are still being received."""
    request_limit = _MAX_SKILL_ARCHIVE_UPLOAD_BYTES + _MAX_SKILL_ARCHIVE_MULTIPART_OVERHEAD_BYTES
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            declared_length = None
        if declared_length is not None and declared_length > request_limit:
            raise _SkillArchiveUploadTooLargeError(_skill_archive_upload_limit_message())

    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > request_limit:
            raise _SkillArchiveUploadTooLargeError(_skill_archive_upload_limit_message())
        yield chunk


async def _parse_skill_archive_form(request: Request) -> FormData:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.partition(";")[0].strip().casefold()
    if media_type != "multipart/form-data":
        raise HTTPException(status_code=422, detail="Expected a multipart form upload")

    parser = _BoundedSkillArchiveMultiPartParser(
        request.headers,
        _bounded_skill_archive_request_stream(request),
        max_file_bytes=_MAX_SKILL_ARCHIVE_UPLOAD_BYTES,
    )
    return await parser.parse()


async def _install_skill_archive(archive_path: Path, config: AppConfig) -> SkillInstallResponse:
    async def _persist_install() -> SkillInstallResponse:
        # 首次构造个人技能目录会解析项目根目录并访问磁盘，应移出事件循环。
        storage = await asyncio.to_thread(_get_user_skill_storage, config)
        result = await storage.ainstall_skill_from_archive(archive_path)
        # 安装成功后刷新本地提示缓存，再发布共享的失效标记，避免其他实例继续展示旧技能。
        user_id = get_effective_user_id()
        await refresh_user_skills_system_prompt_cache_async(user_id)
        await _publish_skills_cache_reset(user_id)
        return SkillInstallResponse(**result)

    try:
        return await await_drained(_drain_skill_mutation("install", _persist_install))
    except SkillCacheResetPublishError as e:
        # 技能已经安装成功。这里只是通知其他实例刷新缓存失败，重试时不应重复安装。
        # 单独处理这类异常，避免把服务端错误归为客户端上传失败。
        logger.error("Skill installed but the shared cache reset could not be published", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to install skill: {str(e)}") from e
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except SkillAlreadyExistsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SkillSecurityScanError as e:
        if e.findings:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": str(e),
                    "skill_name": e.skill_name,
                    "findings": e.findings,
                },
            ) from e
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to install skill: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to install skill: {str(e)}") from e


async def _filter_visible_skills(
    request: Request,
    config: AppConfig,
    skills: list[Skill],
) -> list[Skill]:
    """Apply the per-caller skill visibility filter (mirrors ``list_models``).

    Anonymous callers are not filtered. Provider resolution or decision
    errors follow ``authorization.fail_closed``: fail-closed returns an
    empty list (nothing visible), fail-open returns the unfiltered input.
    """
    visible = await _visible_skill_names(request, config, [skill.name for skill in skills])
    return [skill for skill in skills if skill.name in visible]


async def _visible_skill_names(request: Request, config: AppConfig, names: list[str]) -> set[str]:
    # 已删除的技能不在目录中，也必须按原技能名校验权限才能恢复。
    fail_closed = config.authorization.fail_closed

    user = await get_optional_user_from_request(request)
    if user is None:
        return set(names)

    try:
        provider, principal = await asyncio.to_thread(resolve_skill_authorization, user, is_internal=_is_internal_caller(request, user))
    except _AuthorizationUnavailable as exc:
        return set() if exc.fail_closed else set(names)

    if provider is None or principal is None:
        return set(names)

    try:
        allowed_names = provider.filter_resources(principal, "skill", names)
        if not isinstance(allowed_names, list) or any(not isinstance(name, str) for name in allowed_names):
            raise TypeError("AuthorizationProvider.filter_resources must return list[str]")
        return set(allowed_names).intersection(names)
    except Exception:
        logger.warning("Authorization provider failed while filtering skills", exc_info=True)
        return set() if fail_closed else set(names)


@router.get(
    "/skills",
    response_model=SkillsListResponse,
    summary="List All Skills",
    description=("Retrieve a list of all available skills from both public and custom directories. When authorization is enabled, only skills visible to the caller's role are returned."),
)
async def list_skills(request: Request, config: AppConfig = Depends(get_config)) -> SkillsListResponse:
    """List all skills visible to the caller.

    Uses user-scoped storage: loads public (global) + custom (user-level +
    fallback) skills.

    When ``authorization.enabled`` is true, only skills the caller's role may
    see are returned (filtered via ``provider.filter_resources`` with
    ``resource_type="skill"``, mirroring ``list_models``). A provider error
    yields an empty list (fail-closed) or all skills (fail-open).
    """
    try:
        skills = await asyncio.to_thread(_load_user_skills, config)
    except Exception as e:
        logger.error(f"Failed to load skills: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load skills.") from e

    visible_skills = await _filter_visible_skills(request, config, skills)

    return SkillsListResponse(skills=[_skill_to_response(skill) for skill in visible_skills])


@router.post(
    "/skills/install",
    response_model=SkillInstallResponse,
    summary="Install Skill",
    description="Install a skill from a .skill file (ZIP archive) located in the thread's user-data directory.",
)
async def install_skill(request: Request, body: SkillInstallRequest, config: AppConfig = Depends(get_config)) -> SkillInstallResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        skill_file_path = resolve_thread_virtual_path(body.thread_id, body.path)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return await _install_skill_archive(skill_file_path, config)


@router.post(
    "/skills/install/upload",
    response_model=SkillInstallResponse,
    summary="Upload and Install Skill",
    description="Upload a local .skill archive and install it for the current user.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["archive"],
                        "properties": {"archive": {"type": "string", "format": "binary"}},
                    }
                }
            },
        }
    },
)
async def upload_and_install_skill(
    request: Request,
    config: AppConfig = Depends(get_config),
) -> SkillInstallResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)

    form: FormData | None = None
    temporary_path: Path | None = None
    try:
        form = await _parse_skill_archive_form(request)
        archive = form.get("archive")
        if not isinstance(archive, UploadFile):
            raise HTTPException(status_code=422, detail="Multipart field 'archive' must contain a file")

        filename = archive.filename or ""
        if not filename.casefold().endswith(".skill"):
            raise HTTPException(status_code=400, detail="Skill archive filename must end with .skill")

        await archive.seek(0)
        temporary_path = await asyncio.to_thread(_copy_uploaded_skill_archive, archive.file)
        return await _install_skill_archive(temporary_path, config)
    except _SkillArchiveUploadTooLargeError as e:
        raise HTTPException(status_code=413, detail=e.message) from e
    except MultiPartException as e:
        raise HTTPException(status_code=400, detail=e.message) from e
    finally:
        # 先清除待处理状态再关闭临时文件，避免关闭异常阻断清理工作。
        if temporary_path is not None:
            await asyncio.to_thread(cleanup_failed_atomic_write, temporary_path)
        if form is not None:
            with suppress(Exception):
                await form.close()


@router.post(
    "/skills/reload",
    response_model=SkillReloadResponse,
    summary="Reload Skills",
    description=(
        "Invalidate skill prompt caches for all users, then publish a reset marker beside the shared extensions config so every Gateway process "
        "mounting that directory rescans the configured skill directories before its next prompt build. Running tasks are unaffected."
    ),
)
async def reload_skills(request: Request) -> SkillReloadResponse:
    """Invalidate skill prompt caches after external file changes.

    The local refresh runs first; the shared marker is published only once it
    succeeded, and a publication failure is a server error. A ``200`` therefore
    never means that only the handling process was refreshed. The refresh and
    the publication run as one drained tail, like every other mutation in this
    router: a caller that disconnects between the two cannot leave peer
    processes serving the old skill set -- the one outcome this operator hook
    for external mount writes exists to prevent. Without a resolvable
    extensions config path there is no shared directory to publish into and
    the response reports ``scope="process"``.
    """
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)

    async def _refresh_and_publish() -> str | None:
        await refresh_skills_system_prompt_cache_async()
        return await _publish_skills_cache_reset(None)

    try:
        generation = await await_drained(_drain_skill_mutation("reload", _refresh_and_publish))
    except Exception as exc:
        logger.exception("Failed to invalidate skills cache")
        raise HTTPException(status_code=500, detail="Failed to invalidate skills cache.") from exc

    if generation is None:
        return SkillReloadResponse(
            success=True,
            scope="process",
            message="Skill caches invalidated; subsequent runs in this Gateway process will rescan the latest skills.",
        )
    return SkillReloadResponse(
        success=True,
        scope="shared_config",
        message="Skill cache reset published through the shared config directory; subsequent runs in every Gateway process sharing it will rescan the latest skills.",
    )


@router.get(
    "/skills/custom",
    response_model=SkillsListResponse,
    summary="List Custom Skills",
    description=("Retrieve the caller's user-owned custom skills. When authorization is enabled, only skills visible to the caller's role are returned."),
)
async def list_custom_skills(request: Request, config: AppConfig = Depends(get_config)) -> SkillsListResponse:
    """List only user-owned custom skills (SkillCategory.CUSTOM).

    Legacy shared skills (SkillCategory.LEGACY) are NOT included here —
    they are read-only and appear in the full ``list_skills`` endpoint.
    The frontend should use ``list_skills`` to display all available
    skills including legacy ones.

    When ``authorization.enabled`` is true, the same per-caller visibility
    filter as ``list_skills`` applies — without it this endpoint would
    surface names the main listing hides.
    """
    try:
        skills = [skill for skill in await asyncio.to_thread(_load_user_skills, config) if skill.category == SkillCategory.CUSTOM]
        visible_skills = await _filter_visible_skills(request, config, skills)
        return SkillsListResponse(skills=[_skill_to_response(skill) for skill in visible_skills])
    except Exception as e:
        logger.error("Failed to list custom skills: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list custom skills.") from e


@router.get("/skills/diagnostics/custom", response_model=SkillDiagnosticsResponse, summary="List Owned Custom Skill YAML Errors")
async def list_custom_skill_diagnostics(request: Request, response: Response, config: AppConfig = Depends(get_config)) -> SkillDiagnosticsResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    response.headers["Cache-Control"] = "no-store"

    def scan() -> list[SkillLoadDiagnostic]:
        return _get_user_skill_storage(config).load_custom_skill_diagnostics()

    try:
        return SkillDiagnosticsResponse(diagnostics=await asyncio.to_thread(scan))
    except Exception as exc:
        logger.error("Failed to load custom skill diagnostics (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Failed to load custom skill diagnostics.") from exc


@router.get("/skills/custom/{skill_name}/export-manifest", response_model=SkillExportManifestResponse, response_model_exclude_unset=True, summary="Preview Custom Skill Export")
async def preview_custom_skill_export(skill_name: str, request: Request, response: Response, config: AppConfig = Depends(get_config)) -> SkillExportManifestResponse | Response:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        result, lease = await run_export_work(lambda cancel: export_manifest(_get_user_skill_storage(config), skill_name, cancel), request)
    except ExportClientDisconnected:
        return Response(status_code=204)
    except SkillExportError as error:
        raise export_http_error(error) from error
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, detail={"code": "skill_export_failed", "message": "Could not prepare the skill export."}) from None
    try:
        response.headers["Cache-Control"] = "private, no-store"
        return SkillExportManifestResponse.model_validate(result)
    finally:
        lease.release()


@router.get("/skills/custom/{skill_name}/export", summary="Download Custom Skill Archive")
async def download_custom_skill_export(
    skill_name: str,
    request: Request,
    expected_revision: str = Query(..., pattern=r"^[a-f0-9]{64}$"),
    config: AppConfig = Depends(get_config),
) -> Response:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        archive, lease = await run_export_work(lambda cancel: build_skill_export(_get_user_skill_storage(config), skill_name, expected_revision, cancel), request)
    except ExportClientDisconnected:
        return Response(status_code=204)
    except SkillExportError as error:
        raise export_http_error(error) from error
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, detail={"code": "skill_export_failed", "message": "Could not prepare the skill export."}) from None
    return SkillExportResponse(archive, skill_name, lease)


@router.get("/skills/custom/{skill_name}", response_model=CustomSkillContentResponse, summary="Get Custom Skill Content")
async def get_custom_skill(skill_name: str, request: Request, config: AppConfig = Depends(get_config)) -> CustomSkillContentResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    return await _read_custom_skill_response(skill_name, config)


async def _read_custom_skill_response(skill_name: str, config: AppConfig) -> CustomSkillContentResponse:
    try:
        skill_name = skill_name.replace("\r\n", "").replace("\n", "")

        def _load_response_parts() -> tuple[Skill | None, str | None]:
            # 列出技能和读取自定义文件都要访问磁盘，交给工作线程执行。
            storage = _get_user_skill_storage(config)
            skills = storage.load_skills(enabled_only=False)
            skill = next((s for s in skills if s.name == skill_name and s.category == SkillCategory.CUSTOM), None)
            if skill is None:
                return None, None
            return skill, storage.read_custom_skill(skill_name)

        skill, content = await asyncio.to_thread(_load_response_parts)
        if skill is None:
            raise HTTPException(status_code=404, detail=f"Custom skill '{skill_name}' not found")
        return CustomSkillContentResponse(**_skill_to_response(skill).model_dump(), content=content)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get custom skill %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get custom skill: {str(e)}")


@router.put("/skills/custom/{skill_name}", response_model=CustomSkillContentResponse, summary="Edit Custom Skill")
async def update_custom_skill(skill_name: str, body: CustomSkillUpdateRequest, request: Request, config: AppConfig = Depends(get_config)) -> CustomSkillContentResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        skill_name = skill_name.replace("\r\n", "").replace("\n", "")

        def _check_editable_content() -> SkillStorage:
            # 在工作线程中定位存储、确认可编辑性并检查 Markdown 文件头，避免阻塞事件循环。
            storage = _get_user_skill_storage(config)
            storage.ensure_custom_skill_is_editable(skill_name)
            storage.validate_skill_markdown_content(skill_name, body.content)
            return storage

        storage = await asyncio.to_thread(_check_editable_content)
        static_findings = await _scan_static_skill_markdown_or_raise(skill_name, body.content, app_config=config)
        scan = await scan_skill_content(body.content, executable=False, location=f"{skill_name}/{SKILL_MD_FILE}", app_config=config, static_findings=static_findings)
        if scan.decision == "block":
            raise HTTPException(status_code=400, detail=f"Security scan blocked the edit: {scan.reason}")

        async def _persist_edit() -> None:
            def _write_and_record() -> None:
                # 文件内容和历史记录必须对应同一次变更，两步结束后再释放写锁。
                # 在所有者的写锁内读取当前内容、更新文件并追加历史，避免并发写入使版本错位。
                # 遗漏被覆盖的版本会导致后续回滚失败。
                with _custom_skill_mutation(storage):
                    prev_content = storage.read_custom_skill(skill_name)
                    storage.write_custom_skill(skill_name, SKILL_MD_FILE, body.content)
                    storage.append_history(
                        skill_name,
                        {
                            "action": "human_edit",
                            "author": "human",
                            "thread_id": None,
                            "file_path": SKILL_MD_FILE,
                            "prev_content": prev_content,
                            "new_content": body.content,
                            "scanner": {"decision": scan.decision, "reason": scan.reason, "static_findings": static_findings},
                        },
                    )

            await asyncio.to_thread(_write_and_record)
            user_id = get_effective_user_id()
            await refresh_user_skills_system_prompt_cache_async(user_id)
            await _publish_skills_cache_reset(user_id)

        await await_drained(_drain_skill_mutation("edit", _persist_edit))
        return await _read_custom_skill_response(skill_name, config)
    except HTTPException:
        raise
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Failed to update custom skill %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update custom skill: {str(e)}")


@router.delete("/skills/custom/{skill_name}", summary="Delete Custom Skill")
async def delete_custom_skill(skill_name: str, request: Request, config: AppConfig = Depends(get_config)) -> dict[str, bool]:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        skill_name = skill_name.replace("\r\n", "").replace("\n", "")
        # 先验证技能名称，再取得当前管理员的自定义技能存储。
        SkillStorage.validate_skill_name(skill_name)
        storage = await asyncio.to_thread(_get_user_skill_storage, config)

        async def _persist_delete() -> None:
            # 删除和写入历史共用修改锁。即使请求取消，也要完成缓存失效通知。
            def _delete_and_record() -> None:
                with _custom_skill_mutation(storage):
                    storage.delete_custom_skill(
                        skill_name,
                        history_meta={
                            "action": "human_delete",
                            "author": "human",
                            "thread_id": None,
                            "file_path": SKILL_MD_FILE,
                            "prev_content": None,
                            "new_content": None,
                            "scanner": {"decision": "allow", "reason": "Deletion requested."},
                        },
                    )

            await asyncio.to_thread(_delete_and_record)
            user_id = get_effective_user_id()
            await refresh_user_skills_system_prompt_cache_async(user_id)
            await _publish_skills_cache_reset(user_id)

        await await_drained(_drain_skill_mutation("delete", _persist_delete))
        return {"success": True}
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Failed to delete custom skill %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete custom skill: {str(e)}")


async def _private_history_response(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


async def _history_storage(skill_name: str, request: Request, config: AppConfig) -> SkillStorage:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        SkillStorage.validate_skill_name(skill_name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    storage = await _session_storage(request, config)
    if not await _visible_skill_names(request, config, [skill_name]):
        raise HTTPException(404, "技能不可用")
    return storage


def _history_snapshot(storage: SkillStorage, name: str) -> CustomSkillHistoryResponse:
    """调用方持有个人修改锁，使历史、正文和封存状态来自同一次读取。"""
    from sinopharm.skills.mutations.guard import read_optional_text
    from sinopharm.skills.storage.vault import read_document, vault_file

    path = storage.get_skill_history_file(name)
    if vault_file(storage, name).exists() or path.parent.is_symlink() or path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise HTTPException(404, "技能不可用")
    current = None
    if storage.custom_skill_exists(name):
        try:
            # 复用正文入口的目录与文件检查，再保留原始换行和 BOM，供审计与恢复使用。
            read_document(storage, name, "custom")
            current = read_optional_text(storage, storage.get_custom_skill_file(name))
            if current is None:
                raise HTTPException(404, "技能文档不可用")
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "技能文档不可用") from exc
    history = storage.read_history(name)
    # 兼容管理员恢复此前删除的个人技能。目录缺失本身不构成恢复依据。
    if current is None and (not history or history[-1].get("action") != "human_delete"):
        raise HTTPException(404, f"Custom skill '{name}' not found")
    # 保留原始下标。附件与被拦截的变更不提供正文，也不作为恢复目标。
    for entry in history:
        if entry.get("file_path", SKILL_MD_FILE) != SKILL_MD_FILE or (entry.get("scanner") or {}).get("decision") == "block":
            entry.pop("prev_content", None)
            entry.pop("new_content", None)
    raw = json.dumps([name, current, history], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return CustomSkillHistoryResponse(history=history, current_content=current, revision=hashlib.sha256(raw).hexdigest())


def _read_history_snapshot(storage: SkillStorage, name: str) -> CustomSkillHistoryResponse:
    with _custom_skill_mutation(storage):
        return _history_snapshot(storage, name)


@router.get("/skills/custom/{skill_name}/history", response_model=CustomSkillHistoryResponse, summary="Get Custom Skill History", dependencies=[Depends(_private_history_response)])
async def get_custom_skill_history(skill_name: str, request: Request, config: AppConfig = Depends(get_config)) -> CustomSkillHistoryResponse:
    storage = await _history_storage(skill_name, request, config)
    try:
        return await asyncio.to_thread(_read_history_snapshot, storage, skill_name)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to read history for %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to read history: {str(e)}")


@router.post("/skills/custom/{skill_name}/rollback", response_model=CustomSkillContentResponse, summary="Rollback Custom Skill", dependencies=[Depends(_private_history_response)])
async def rollback_custom_skill(skill_name: str, body: SkillRollbackRequest, request: Request, config: AppConfig = Depends(get_config)) -> CustomSkillContentResponse:
    storage = await _history_storage(skill_name, request, config)
    try:
        snapshot = await asyncio.to_thread(_read_history_snapshot, storage, skill_name)
        if body.expected_revision is not None and body.expected_revision != snapshot.revision:
            raise HTTPException(409, "技能已变更，请重新预览")
        history = snapshot.history
        if not history:
            raise HTTPException(status_code=400, detail=f"Custom skill '{skill_name}' has no history")
        record = history[body.history_index]
        target_content = record.get("prev_content")
        if not isinstance(target_content, str):
            raise HTTPException(status_code=400, detail="Selected history entry has no previous content to roll back to")
        await asyncio.to_thread(storage.validate_skill_markdown_content, skill_name, target_content)
        static_findings = await _scan_static_skill_markdown_or_raise(skill_name, target_content, app_config=config)
        scan = await scan_skill_content(target_content, executable=False, location=f"{skill_name}/{SKILL_MD_FILE}", app_config=config, static_findings=static_findings)
        # 扫描可能持续较久。重新核对授权，再在锁内校验正文和封存状态。
        if not await _visible_skill_names(request, config, [skill_name]):
            raise HTTPException(404, "技能不可用")

        async def _persist_rollback() -> None:
            def _restore_and_record() -> None:
                with _custom_skill_mutation(storage):
                    current = _history_snapshot(storage, skill_name)
                    if current.revision != snapshot.revision:
                        raise HTTPException(409, "技能已变更，请重新预览")
                    blocked = scan.decision == "block"
                    if not blocked:
                        storage.write_custom_skill(skill_name, SKILL_MD_FILE, target_content)
                    try:
                        storage.append_history(
                            skill_name,
                            {
                                "action": "rollback",
                                "author": "human",
                                "thread_id": None,
                                "file_path": SKILL_MD_FILE,
                                "prev_content": current.current_content,
                                "new_content": target_content,
                                "rollback_from_ts": record.get("ts"),
                                "scanner": {"decision": scan.decision, "reason": scan.reason, "static_findings": static_findings},
                            },
                        )
                    except Exception:
                        # 审计写入失败时保留原正文，避免无迹可查地覆盖当前版本。
                        if not blocked and current.current_content is not None:
                            storage.write_custom_skill(skill_name, SKILL_MD_FILE, current.current_content)
                        raise
                    if blocked:
                        raise HTTPException(status_code=400, detail=f"Rollback blocked by security scanner: {scan.reason}")

            await asyncio.to_thread(_restore_and_record)
            user_id = get_effective_user_id()
            await refresh_user_skills_system_prompt_cache_async(user_id)
            await _publish_skills_cache_reset(user_id)

        await await_drained(_drain_skill_mutation("rollback", _persist_rollback))
        return await _read_custom_skill_response(skill_name, config)
    except HTTPException:
        raise
    except IndexError:
        raise HTTPException(status_code=400, detail="history_index is out of range")
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        # 历史文件 JSON 损坏或编码无效属于服务端故障，不能当作不存在历史记录。
        logger.error("Failed to roll back custom skill %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to roll back custom skill: {str(e)}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Failed to roll back custom skill %s: %s", skill_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to roll back custom skill: {str(e)}")


async def _session_storage(request: Request, config: AppConfig):
    from app.gateway.routers.auth import require_session_source
    from sinopharm.config.paths import make_safe_user_id

    require_session_source(request)
    user = await get_optional_user_from_request(request)
    storage = await asyncio.to_thread(_get_user_skill_storage, config)
    if not user or getattr(storage, "user_id", None) != make_safe_user_id(str(user.id)):
        raise HTTPException(403, "请使用本人的登录会话")
    return storage


@router.get("/skills/library", summary="查看内置技能库与个人加密清单")
async def skill_library(request: Request, response: Response, config: AppConfig = Depends(get_config)):
    from sinopharm.skills.projection import _load_public_skills
    from sinopharm.skills.storage.vault import locked_names

    response.headers["Cache-Control"] = "private, no-store"
    storage = await _session_storage(request, config)

    def inventory():
        entries = _load_public_skills(storage, enabled_only=False)
        states = ExtensionsConfig.from_file()
        return entries, states, locked_names(storage)

    entries, states, locked = await asyncio.to_thread(inventory)
    visible = await _filter_visible_skills(request, config, entries)
    return {
        "builtins": [{"name": s.name, "description": s.description, "removed": getattr(states.skills.get(s.name), "removed", False), "enabled": states.is_skill_enabled(s.name, "public")} for s in sorted(visible, key=lambda v: v.name)],
        "locked": locked,
    }


@router.get("/skills/document/{skill_name}", summary="查看当前用户可见的技能说明文件")
async def skill_document(skill_name: str, category: Literal["public", "custom"], request: Request, response: Response, config: AppConfig = Depends(get_config)):
    from sinopharm.skills.storage.vault import read_document

    response.headers["Cache-Control"] = "private, no-store"
    storage = await _session_storage(request, config)
    matches = [s for s in await asyncio.to_thread(storage.load_skills, enabled_only=False) if s.name == skill_name and s.category == category]
    if not matches or not await _filter_visible_skills(request, config, matches):
        raise HTTPException(404, "技能不可用")
    try:
        return {"content": await asyncio.to_thread(read_document, storage, skill_name, category)}
    except (ValueError, OSError) as exc:
        raise HTTPException(404, "技能文档不可用") from exc


@router.delete("/skills/library/{skill_name}", summary="从工作区移除内置技能")
@router.post("/skills/library/{skill_name}", summary="恢复内置技能")
async def change_builtin(skill_name: str, request: Request, config: AppConfig = Depends(get_config)):
    from sinopharm.skills.projection import _load_public_skills

    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    storage = await _session_storage(request, config)
    entries = await asyncio.to_thread(_load_public_skills, storage, enabled_only=False)
    if not await _filter_visible_skills(request, config, [s for s in entries if s.name == skill_name]):
        raise HTTPException(404, "内置技能不存在")
    removed = request.method == "DELETE"

    async def persist():
        await asyncio.to_thread(_write_extensions_skill_state, storage, skill_name, not removed, rebuild_public_projection=True, removed=removed)
        await asyncio.to_thread(clear_skills_system_prompt_cache)
        await _publish_skills_cache_reset(None)

    await await_drained(_drain_skill_mutation("library", persist))
    return {"removed": removed}


@router.post("/skills/vault/{skill_name}/{action}", summary="加密、私密查看或恢复本人创建的技能")
async def private_skill(skill_name: str, action: Literal["lock", "view", "restore"], request: Request, response: Response, config: AppConfig = Depends(get_config)):
    from sinopharm.skills.storage.vault import lock_skill, unlock_skill

    response.headers["Cache-Control"] = "private, no-store"
    storage = await _session_storage(request, config)
    # 手动验证请求体，防止框架在校验错误中回显口令。
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "请使用 JSON 提交口令")
    try:
        payload = await request.json()
        password = payload.get("password") if isinstance(payload, dict) else None
        if not isinstance(password, str):
            raise ValueError("请输入加密口令")
        SkillStorage.validate_skill_name(skill_name)
    except ValueError as exc:
        raise HTTPException(400, "请检查技能名称与口令") from exc

    def perform():
        with _custom_skill_mutation(storage):
            if action == "lock":
                lock_skill(storage, skill_name, password)
                return ""
            return unlock_skill(storage, skill_name, password, view_only=action == "view")

    async def persist():
        content = await asyncio.to_thread(perform)
        if action != "view":
            # 共享智能体的使用者也可能缓存了技能提示词。
            await asyncio.to_thread(clear_skills_system_prompt_cache)
            await _publish_skills_cache_reset(None)
        return {"content": content}

    try:
        return await await_drained(_drain_skill_mutation("vault", persist))
    except FileNotFoundError as exc:
        raise HTTPException(404, "本人空间中没有该技能") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get(
    "/skills/{skill_name}",
    response_model=SkillResponse,
    summary="Get Skill Details",
    description=("Retrieve detailed information about a specific skill by its name. When authorization is enabled, a skill hidden from the caller's role returns 404, indistinguishable from a missing skill."),
)
async def get_skill(skill_name: str, request: Request, config: AppConfig = Depends(get_config)) -> SkillResponse:
    try:
        skill_name = skill_name.replace("\r\n", "").replace("\n", "")
        skills = await asyncio.to_thread(_load_user_skills, config)
        skill = next((s for s in skills if s.name == skill_name), None)

        if skill is None:
            raise HTTPException(status_code=404, detail=f"Skill '{skill_name}' not found")

        # 列出技能前按当前账号的发现权限过滤，避免通过名称泄露不可见的技能。
        visible_skills = await _filter_visible_skills(request, config, [skill])
        if not visible_skills:
            raise HTTPException(status_code=404, detail=f"Skill '{skill_name}' not found")

        return _skill_to_response(visible_skills[0])
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get skill {skill_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get skill.") from e


def _write_extensions_skill_state(
    storage: SkillStorage,
    skill_name: str,
    enabled: bool,
    *,
    rebuild_public_projection: bool,
    removed: bool | None = None,
) -> None:
    """Read-modify-write a skill's enabled state in the shared extensions_config.json.

    Blocking filesystem IO: always call this via ``asyncio.to_thread``. It takes
    the same-name mutation fence before the public projection, process-local,
    and cross-process extensions config locks. The projection lock keeps the
    enabled-only view synchronized across workers; the latter two prevent this
    router and the MCP router from interleaving writes to the shared file. All
    locks are held by the worker, so request cancellation cannot release them
    while the write or projection rebuild is still running.
    """
    from contextlib import nullcontext

    from sinopharm.skills.projection import skill_projection_mutation
    from sinopharm.skills.storage.local_skill_storage import LocalSkillStorage

    removal_names = (skill_name,) if not enabled else ()
    projection_update = skill_projection_mutation(storage, "public", remove_names=removal_names) if rebuild_public_projection and isinstance(storage, LocalSkillStorage) else nullcontext()
    config_path = ExtensionsConfig.resolve_config_path()
    if config_path is None:
        config_path = ExtensionsConfig.default_config_path()
        logger.info(f"No existing extensions config found. Creating new config at: {config_path}")

    from sinopharm.skills.mutations.guard import managed_global_state_write

    with managed_global_state_write(storage, skill_name), projection_update:
        with extensions_config_write_lock, extensions_config_file_lock(config_path):
            # 文件锁可跨进程生效，但每个进程仍有自己的目录缓存，变更后需要通知其他实例。
            if config_path.exists():
                raw_config = read_raw_extensions_config(config_path)
            else:
                raw_config = {"skills": {name: {"enabled": state.enabled} for name, state in get_extensions_config().skills.items()}}
            set_raw_skill_enabled(raw_config, skill_name, enabled)
            if removed is not None:
                raw_config["skills"][skill_name]["removed"] = removed

            validate_raw_extensions_config(raw_config)
            atomic_write_extensions_config(config_path, raw_config)

            logger.info(f"Skills configuration updated and saved to: {config_path}")
            reload_extensions_config()


@router.put(
    "/skills/{skill_name}",
    response_model=SkillResponse,
    summary="Update Skill",
    description=("Update a skill's enabled status (admin only). Public skills persist to the shared extensions_config.json; custom/legacy skills persist to per-user storage when available, otherwise to the shared configuration."),
)
async def update_skill(skill_name: str, body: SkillUpdateRequest, request: Request, config: AppConfig = Depends(get_config)) -> SkillResponse:
    # 修改启用状态前检查当前调用方的管理权限。
    # 内置技能使用共享配置，自定义和旧版技能使用个人状态文件。
    # 切换内置技能后刷新所有用户的目录，个人技能只刷新对应所有者的目录。
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    try:
        skill_name = skill_name.replace("\r\n", "").replace("\n", "")

        def _load_storage_and_skills() -> tuple[SkillStorage, list[Skill]]:
            # 创建存储对象和列出技能都要扫描文件系统，放在工作线程中执行。
            storage = _get_user_skill_storage(config)
            return storage, storage.load_skills(enabled_only=False)

        storage, skills = await asyncio.to_thread(_load_storage_and_skills)
        skill = next((s for s in skills if s.name == skill_name), None)

        if skill is None:
            raise HTTPException(status_code=404, detail=f"Skill '{skill_name}' not found")

        async def _persist_state() -> None:
            # 内置技能的全局开关写入 extensions_config.json。
            # 自定义和旧版技能的开关保存在每个用户各自的 _skill_states.json 中。
            if skill.category == SkillCategory.PUBLIC:
                await asyncio.to_thread(
                    _write_extensions_skill_state,
                    storage,
                    skill_name,
                    body.enabled,
                    rebuild_public_projection=True,
                )
            else:
                # 只更新当前用户的个人技能状态。
                from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage

                if isinstance(storage, UserScopedSkillStorage):
                    await asyncio.to_thread(storage.set_skill_enabled_state, skill_name, body.enabled)
                else:
                    # 没有按用户隔离的旧存储实现仍使用共享配置文件。
                    # 读取和更新共享文件时持有同一把锁，防止覆盖其他并发操作。
                    await asyncio.to_thread(
                        _write_extensions_skill_state,
                        storage,
                        skill_name,
                        body.enabled,
                        rebuild_public_projection=False,
                    )

            # 内置技能的启用状态由全局扩展配置统一管理。
            # 将状态写入、清理缓存和发布更新通知作为同一次变更处理。
            if skill.category == SkillCategory.PUBLIC:
                # 清理系统提示词缓存是同步操作，在工作线程中完成。
                await asyncio.to_thread(clear_skills_system_prompt_cache)
                await _publish_skills_cache_reset(None)
            else:
                user_id = get_effective_user_id()
                await refresh_user_skills_system_prompt_cache_async(user_id)
                await _publish_skills_cache_reset(user_id)

        await await_drained(_drain_skill_mutation("state update", _persist_state))

        skills = await asyncio.to_thread(_load_user_skills, config)
        updated_skill = next((s for s in skills if s.name == skill_name), None)

        if updated_skill is None:
            raise HTTPException(status_code=500, detail=f"Failed to reload skill '{skill_name}' after update")

        logger.info(f"Skill '{skill_name}' enabled status updated to {body.enabled}")
        return _skill_to_response(updated_skill)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update skill {skill_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update skill: {str(e)}")
