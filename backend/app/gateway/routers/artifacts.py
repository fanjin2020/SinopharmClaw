import asyncio
import functools
import hashlib
import logging
import mimetypes
import os
import stat
import tempfile
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.gateway.authz import SandboxRequestLease, require_permission, try_acquire_sandbox_for_request
from app.gateway.deps import get_run_manager
from app.gateway.internal_auth import get_trusted_internal_owner_user_id
from app.gateway.path_utils import normalize_outputs_virtual_path, resolve_outputs_confined_path, resolve_thread_virtual_path
from deerflow.authz.sandbox_authz import safe_app_config
from deerflow.config.paths import make_safe_user_id
from deerflow.runtime import ConflictError, ThreadOperationKind
from deerflow.runtime.user_context import get_effective_user_id
from deerflow.sandbox.sandbox_provider import get_sandbox_provider
from deerflow.utils.atomic_write import cleanup_failed_atomic_write
from deerflow.utils.file_io import await_drained
from deerflow.utils.text_detection import _is_active_content_mime_type, is_text_file_by_content
from deerflow.utils.thread_id import ThreadId

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["artifacts"])

# 活性内容 MIME 分类 ``_is_active_content_mime_type`` 活
# 性生活 ``deerflow.utils.text_detection``,与项目文件架共享。
MAX_SKILL_ARCHIVE_MEMBER_BYTES = 16 * 1024 * 1024
_SKILL_ARCHIVE_READ_CHUNK_SIZE = 64 * 1024
MAX_EDITABLE_ARTIFACT_BYTES = 2 * 1024 * 1024
MAX_VIEWED_IMAGE_BLOB_BYTES = 20 * 1024 * 1024
_ARTIFACT_EDIT_TEMP_PREFIX = ".artifact-edit-"


class ArtifactUpdateRequest(BaseModel):
    content: str
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArtifactUpdateResponse(BaseModel):
    path: str
    sha256: str
    size: int


@asynccontextmanager
async def reserve_artifact_write(request: Request, thread_id: str, *, user_id: str) -> AsyncIterator[None]:
    """Serialize an artifact edit against runs and other thread mutations."""
    run_manager = get_run_manager(request)
    async with run_manager.reserve_thread_operation(
        thread_id,
        kind=ThreadOperationKind.artifact_write,
        user_id=user_id,
    ):
        yield


def _normalize_editable_artifact_path(path: str) -> str:
    # 仅输出规则与频道附件提供共享 :
    # ``normalize_outputs_virtual_path`` 倒塌 ``..``
    # 在其前缀检查前再 ``resolve_outputs_confined_path``
    # 再检查已解析出的主机路径，因此所植入的编码 ``..`` 和同音链接
    # ``outputs/`` 都无法将编辑方向转向同音 ``user-data/`` 目录。
    virtual_path = normalize_outputs_virtual_path(path)
    if ".skill/" in virtual_path or virtual_path.endswith(".skill"):
        raise HTTPException(status_code=415, detail="Skill archives cannot be edited in the artifacts panel")
    return virtual_path


def _load_editable_artifact(actual_path: Path, path: str, expected_sha256: str) -> tuple[bytes, os.stat_result]:
    try:
        file_stat = os.lstat(actual_path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Artifact not found: {path}") from None
    if stat.S_ISLNK(file_stat.st_mode):
        raise HTTPException(status_code=415, detail="Symlinked artifacts cannot be edited")
    if not stat.S_ISREG(file_stat.st_mode):
        raise HTTPException(status_code=400, detail=f"Path is not a file: {path}")
    if file_stat.st_size > MAX_EDITABLE_ARTIFACT_BYTES:
        raise HTTPException(status_code=413, detail="Artifact is too large to edit")

    with actual_path.open("rb") as handle:
        current = handle.read(MAX_EDITABLE_ARTIFACT_BYTES + 1)
    if len(current) > MAX_EDITABLE_ARTIFACT_BYTES:
        raise HTTPException(status_code=413, detail="Artifact is too large to edit")
    if b"\x00" in current:
        raise HTTPException(status_code=415, detail="Binary artifacts cannot be edited")
    try:
        current.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Only UTF-8 text artifacts can be edited") from None

    current_sha256 = hashlib.sha256(current).hexdigest()
    if current_sha256 != expected_sha256:
        raise HTTPException(status_code=412, detail="Artifact changed since it was opened")
    return current, file_stat


def _encode_artifact_update(content: str) -> bytes:
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_EDITABLE_ARTIFACT_BYTES:
        raise HTTPException(status_code=413, detail="Artifact is too large to edit")
    if b"\x00" in encoded:
        raise HTTPException(status_code=415, detail="Binary content cannot be saved as an artifact")
    return encoded


def _replace_artifact_atomically(actual_path: Path, content: bytes, file_stat: os.stat_result) -> None:
    temp_fd, temp_path_str = tempfile.mkstemp(prefix=_ARTIFACT_EDIT_TEMP_PREFIX, dir=actual_path.parent)
    temp_path = Path(temp_path_str)
    try:
        # 尽可能保留所有权，并保持替换权限范围
        # 为所有者/组。共享输出目录允许挂载
        # 沙箱到达文件而不会使其具有世界写法。
        if hasattr(os, "fchown"):
            try:
                os.fchown(temp_fd, file_stat.st_uid, file_stat.st_gid)
            except OSError:
                logger.debug("Could not preserve artifact ownership: %s", actual_path, exc_info=True)
        # Windows没有fchmod,使用ACLs而不是 POSIX 模式位。
        # 将mkstemp权限保留在那里。保留了在暴露以
        # 描述为主的chmod上已有 POSIX 的行为。
        if hasattr(os, "fchmod"):
            os.fchmod(temp_fd, stat.S_IMODE(file_stat.st_mode) | 0o660)
        with os.fdopen(temp_fd, "wb") as handle:
            temp_fd = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, actual_path)
        # 编辑成功后， 无效 SHA - 256 缓存， 因此
        # 下次预览请求会计算新摘要。 编辑很少， 所以清理整个
        # 256 输入 LRU 费用不高( 见 PR 复读)。
        _sha256_of_file_cached.cache_clear()
    finally:
        # 帮助者保持已发布案例的沉默(临时名称已
        # 经去掉了),警告当一个已剩余临时无法去除
        # 时，绝不让清理出错误来取代编辑的结果。
        cleanup_failed_atomic_write(temp_path, temp_fd if temp_fd >= 0 else None)


def _sync_artifact_to_sandbox(sandbox, virtual_path: str, content: bytes) -> None:
    sandbox.update_file(virtual_path, content)


async def _commit_artifact_update(
    *,
    sandbox,
    virtual_path: str,
    actual_path: Path,
    current: bytes,
    updated: bytes,
    file_stat: os.stat_result,
) -> None:
    """Keep remote/local artifact mutation ownership until commit or rollback."""
    try:
        if sandbox is not None:
            await asyncio.to_thread(_sync_artifact_to_sandbox, sandbox, virtual_path, updated)
        await asyncio.to_thread(_replace_artifact_atomically, actual_path, updated, file_stat)
    except Exception:
        # 未取消的故障再次被外出路线处理器记录。
        # 保持这个内在日志，因为 await_drained
        # 在消耗了被耗尽的任务的例外后重新提出取消呼
        # 叫者，否则会使一个被取消的当时失败的承诺沉默。
        logger.exception("Failed to commit artifact update before rollback: %s", virtual_path)
        if sandbox is not None:
            try:
                await asyncio.to_thread(_sync_artifact_to_sandbox, sandbox, virtual_path, current)
            except Exception:
                logger.exception("Failed to roll back remote artifact after artifact update failure: %s", virtual_path)
        raise


def _build_content_disposition(disposition_type: str, filename: str) -> str:
    """Build an RFC 5987 encoded Content-Disposition header value."""
    return f"{disposition_type}; filename*=UTF-8''{quote(filename)}"


def _build_attachment_headers(filename: str, extra_headers: dict[str, str] | None = None) -> dict[str, str]:
    # nosniff:一个已宣布的二进制/文件类型绝不应被重新
    # 解释为 HTML ——未发包后运输级别保证 PDF 预览。
    headers = {"Content-Disposition": _build_content_disposition("attachment", filename), "X-Content-Type-Options": "nosniff"}
    if extra_headers:
        headers.update(extra_headers)
    return headers


def _slice_byte_range(content: bytes, range_header: str | None) -> tuple[bytes, int, dict[str, str]]:
    """Apply one RFC 9110 byte range to an in-memory archive member."""
    size = len(content)
    headers = {"Accept-Ranges": "bytes"}
    if range_header is None:
        return content, 200, headers

    def unsatisfied() -> HTTPException:
        return HTTPException(
            status_code=416,
            detail="Requested range is not satisfiable",
            headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes */{size}"},
        )

    if not range_header.startswith("bytes=") or "," in range_header:
        raise unsatisfied()
    range_spec = range_header.removeprefix("bytes=")
    if "-" not in range_spec:
        raise unsatisfied()
    start_text, end_text = range_spec.split("-", 1)
    try:
        if start_text:
            start = int(start_text)
            end = size - 1 if not end_text else min(int(end_text), size - 1)
        else:
            suffix_length = int(end_text)
            if suffix_length <= 0:
                raise unsatisfied()
            start = max(size - suffix_length, 0)
            end = size - 1
    except ValueError as exc:
        raise unsatisfied() from exc

    if size == 0 or start < 0 or start >= size or end < start:
        raise unsatisfied()
    ranged_content = content[start : end + 1]
    headers.update(
        {
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(len(ranged_content)),
        }
    )
    return ranged_content, 206, headers


def _read_skill_archive_member(zip_ref: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Read a .skill archive member while enforcing an uncompressed size cap."""
    if info.file_size > MAX_SKILL_ARCHIVE_MEMBER_BYTES:
        raise HTTPException(status_code=413, detail="Skill archive member is too large to preview")

    chunks: list[bytes] = []
    total_read = 0
    with zip_ref.open(info, "r") as src:
        while chunk := src.read(_SKILL_ARCHIVE_READ_CHUNK_SIZE):
            total_read += len(chunk)
            if total_read > MAX_SKILL_ARCHIVE_MEMBER_BYTES:
                raise HTTPException(status_code=413, detail="Skill archive member is too large to preview")
            chunks.append(chunk)
    return b"".join(chunks)


def _extract_file_from_skill_archive(zip_path: Path, internal_path: str) -> bytes | None:
    """Extract a file from a .skill ZIP archive.

    Args:
        zip_path: Path to the .skill file (ZIP archive).
        internal_path: Path to the file inside the archive (e.g., "SKILL.md").

    Returns:
        The file content as bytes, or None if not found.
    """
    if not zipfile.is_zipfile(zip_path):
        return None

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            # 列出归档中的所有文件
            infos_by_name = {info.filename: info for info in zip_ref.infolist()}

            # 先试走直接路径
            if internal_path in infos_by_name:
                return _read_skill_archive_member(zip_ref, infos_by_name[internal_path])

            # 尝试任意顶级目录前缀 e.g., "skill-name/ SKILL.md " )
            for name, info in infos_by_name.items():
                if name.endswith("/" + internal_path) or name == internal_path:
                    return _read_skill_archive_member(zip_ref, info)

            # 未找到
            return None
    except (zipfile.BadZipFile, KeyError):
        return None


def _load_skill_archive_member(actual_skill_path: Path, skill_file_path: str, internal_path: str) -> tuple[bytes, str | None]:
    """Worker-thread body for the ``.skill`` branch of ``get_artifact``.

    The ``exists`` / ``is_file`` probes, the ZIP open+extract, and the MIME
    sniff (``mimetypes`` lazily stats the system MIME database on first use) are
    blocking filesystem IO and must stay off the event loop. Raised
    ``HTTPException``s propagate through ``asyncio.to_thread`` unchanged,
    preserving status codes.
    """
    if not actual_skill_path.exists():
        raise HTTPException(status_code=404, detail=f"Skill file not found: {skill_file_path}")
    if not actual_skill_path.is_file():
        raise HTTPException(status_code=400, detail=f"Path is not a file: {skill_file_path}")
    content = _extract_file_from_skill_archive(actual_skill_path, internal_path)
    if content is None:
        raise HTTPException(status_code=404, detail=f"File '{internal_path}' not found in skill archive")
    mime_type, _ = mimetypes.guess_type(internal_path)
    return content, mime_type


def _read_artifact_payload(actual_path: Path, path: str, download: bool) -> tuple[str, str | None]:
    """Worker-thread body for the regular branch of ``get_artifact``.

    Stat probes and MIME sniffing (``mimetypes`` lazily stats the system MIME
    database on first use) are blocking filesystem IO. Returns a
    ``(kind, mime_type)`` plan the handler turns into a streamed
    ``FileResponse``. Inline text and binary previews both use FileResponse so
    clients can request a bounded byte range instead of buffering a whole file.
    """
    if not actual_path.exists():
        raise HTTPException(status_code=404, detail=f"Artifact not found: {path}")
    if not actual_path.is_file():
        raise HTTPException(status_code=400, detail=f"Path is not a file: {path}")
    mime_type, _ = mimetypes.guess_type(actual_path)
    # 活性内容/明确下载由 FileResponse 流出——此处不读。
    if download or _is_active_content_mime_type(mime_type):
        return ("file", mime_type)
    if mime_type and mime_type.startswith("text/"):
        return ("inline_file", mime_type)
    if is_text_file_by_content(actual_path):
        return ("inline_file", mime_type or "text/plain")
    return ("inline_file", mime_type)


def _sha256_of_file(path: Path) -> str:
    """Return the hex SHA-256 digest of *path* without loading it whole.

    Computing the digest on the Gateway lets the browser skip its own
    crypto.subtle-based hashing, which is unavailable in non-secure contexts
    (e.g. http://<lan-ip>:<port>) and otherwise breaks artifact preview +
    inline editing (see issue #4864).

    The digest is cached by path and file identity/change metadata so small ``Range``
    requests a browser issues while scrubbing/paginating a preview do not each
    re-hash a potentially huge artifact from scratch (raised in PR review).
    """
    stat = path.stat()
    # 沙箱同步和其他编剧可以在保存mtime的同时在解剖
    # 上替换同大小的文件。 身份将这些世代分开;ctime
    # 也会使文件系统暴露了更改时间的地方的就地写作无效。
    return _sha256_of_file_cached(
        str(path),
        stat.st_dev,
        stat.st_ino,
        stat.st_ctime_ns,
        stat.st_mtime_ns,
        stat.st_size,
    )


@functools.lru_cache(maxsize=256)
def _sha256_of_file_cached(path: str, device: int, inode: int, ctime_ns: int, mtime_ns: int, size: int) -> str:
    """Cached SHA-256 of *path*; metadata arguments separate file generations."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_etag(path: Path) -> str:
    """Keep content revisions for editable files and metadata-only tags for large files."""
    file_stat = path.stat()
    if file_stat.st_size <= MAX_EDITABLE_ARTIFACT_BYTES:
        return f'"{_sha256_of_file(path)}"'

    # 不要只为了验证一个小字节范围而读取过大产物。
    # 前缀保留了这个不透明的验证符与可编辑器 SHA 相区别——256.
    identity = f"{file_stat.st_dev}:{file_stat.st_ino}:{file_stat.st_ctime_ns}:{file_stat.st_mtime_ns}:{file_stat.st_size}"
    return f'"stat-{hashlib.sha256(identity.encode("ascii")).hexdigest()}"'


class _ArtifactFileResponse(FileResponse):
    """Require an ETag to authorize conditional ranges of replaceable artifacts."""

    def _should_use_range(self, http_if_range: str) -> bool:
        # 沙箱同步可以保存跨替换的 mtime,所以"最后修改"不是一个强大
        # 的验证符。 Date-form If-Range必须返回完整文件。
        return http_if_range == self.headers["etag"]


@router.get(
    "/threads/{thread_id}/artifacts/{path:path}",
    summary="Get Artifact File",
    description="Retrieve an artifact file generated by the AI agent. Text and binary files can be viewed inline, while active web content is always downloaded.",
)
@require_permission("threads", "read", owner_check=True)
async def get_artifact(thread_id: ThreadId, path: str, request: Request, download: bool = False) -> Response:
    """Get an artifact file by its path.

    The endpoint automatically detects file types and returns appropriate content types.
    Use the `download` query parameter to force file download for non-active content.

    Args:
        thread_id: The thread ID.
        path: The artifact path with virtual prefix (e.g., mnt/user-data/outputs/file.txt).
        request: FastAPI request object (automatically injected).

    Returns:
        The file content as a FileResponse with appropriate content type:
        - Active content (HTML and XML documents, including XHTML/SVG): Served as download attachment
        - Text files: Plain text with proper MIME type
        - Binary files: Inline display with download option

    Raises:
        HTTPException:
            - 400 if path is invalid or not a file
            - 403 if access denied (path traversal detected)
            - 404 if file not found

    Query Parameters:
        download (bool): If true, forces attachment download for file types that are
            otherwise returned inline or as plain text. Active HTML/XML content
            (including XHTML and SVG) is always downloaded regardless of this flag.

    Example:
        - Get text file inline: `/api/threads/abc123/artifacts/mnt/user-data/outputs/notes.txt`
        - Download file: `/api/threads/abc123/artifacts/mnt/user-data/outputs/data.csv?download=true`
        - Active web content such as `.html`, `.xhtml`, `.svg`, and `.xml` artifacts is always downloaded
    """
    # 受信任的内部呼叫者可以通过所有者-用户-代号头(只
    # 有在内部令牌验证后才能被尊重)代表会话的所有人行事。
    # 头部携带原始平台所有者ID,同时运行
    # make_safe_user_id 桶下存储文件(
    # 频道文件管道的同同常化和记忆路由器适用),因
    # 此解析使用已常态化的id. 浏览器/ API
    # 呼叫器在此得到 None 并倒回有效用户。
    raw_owner_user_id = get_trusted_internal_owner_user_id(request)
    owner_user_id = make_safe_user_id(raw_owner_user_id) if raw_owner_user_id else None

    # 请检查date=中的日期值 (帮助).skill archive e.g., xxx.skill / SKILL.md 内存文件请求
    if ".skill/" in path:
        # 将路径分拆为 “. skill/ ”, 以获取 ZIP 文件路径和内部路径
        skill_marker = ".skill/"
        marker_pos = path.find(skill_marker)
        skill_file_path = path[: marker_pos + len(".skill")]  # 例如 “mnt/user-data/outputs/my-skill.skill”
        internal_path = path[marker_pos + len(skill_marker) :]  # e.g., "SKILL.md"

        actual_skill_path = await asyncio.to_thread(resolve_thread_virtual_path, thread_id, skill_file_path, user_id=owner_user_id)

        # 卸下Stat探测器+ ZIP 开口/取出+ MIME 嗅觉(阻塞文件系统 IO.
        content, mime_type = await asyncio.to_thread(_load_skill_archive_member, actual_skill_path, skill_file_path, internal_path)

        # 添加缓存头来避免重复 ZIP 提取( 缓存5分钟)
        cache_headers = {"Cache-Control": "private, max-age=300"}
        download_name = Path(internal_path).name or actual_skill_path.stem
        if download or _is_active_content_mime_type(mime_type):
            return Response(content=content, media_type=mime_type or "application/octet-stream", headers=_build_attachment_headers(download_name, cache_headers))

        # 归档成员在提取时已经被限定。 在此保留字
        # 节语义， 这样前端只能请求它的预览预算，
        # 包括最后部分 UTF - 8 序列。
        request_headers = request.headers if request is not None else {}
        range_header = None if request_headers.get("if-range") else request_headers.get("range")
        ranged_content, status_code, range_headers = _slice_byte_range(content, range_header)
        inline_headers = {
            **cache_headers,
            **range_headers,
            "X-Content-Type-Options": "nosniff",
            # real SHA - 256,这样浏览器在预览/编辑产物#4864时
            # 可以跳过 crypto.subtle (在非安全上下文上无法获取).
            "ETag": f'"{hashlib.sha256(content).hexdigest()}"',
        }

        if mime_type and mime_type.startswith("text/"):
            return Response(content=ranged_content, status_code=status_code, media_type=mime_type, headers=inline_headers)

        # 默认为文本外观似为未知类型的纯文本
        try:
            content.decode("utf-8")
            return Response(content=ranged_content, status_code=status_code, media_type="text/plain", headers=inline_headers)
        except UnicodeDecodeError:
            return Response(
                content=ranged_content,
                status_code=status_code,
                media_type=mime_type or "application/octet-stream",
                headers=inline_headers,
            )

    actual_path = await asyncio.to_thread(resolve_thread_virtual_path, thread_id, path, user_id=owner_user_id)

    logger.info(f"Resolving artifact path: thread_id={thread_id}, requested_path={path}, actual_path={actual_path}")

    # 卸载路径stat + MIME snow (屏蔽文件
    # 系统 IO ). 每一个正常的产物反应都由
    # FileResponse 流出。 工人只报告处置和媒体类型。
    try:
        kind, mime_type = await asyncio.to_thread(_read_artifact_payload, actual_path, path, download)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        blob_response = await _get_viewed_image_blob_response(thread_id, path, request, download=download)
        if blob_response is not None:
            return blob_response
        raise

    if kind == "file":
        # 用户打开生成的产物时，总是强制下载活动
        # 内容类型，以防止应用程序源头的脚本执行。
        headers = {**_build_attachment_headers(actual_path.name)}
        headers["ETag"] = await asyncio.to_thread(_artifact_etag, actual_path)
        return _ArtifactFileResponse(
            path=actual_path,
            filename=actual_path.name,
            media_type=mime_type,
            headers=headers,
        )

    if kind == "inline_file":
        # FileResponse 尊重字节- 路程对大文本预览的要求和
        headers = {"Content-Disposition": _build_content_disposition("inline", actual_path.name), "X-Content-Type-Options": "nosniff"}
        headers["ETag"] = await asyncio.to_thread(_artifact_etag, actual_path)
        return _ArtifactFileResponse(
            path=actual_path,
            media_type=mime_type,
            headers=headers,
        )

    raise AssertionError(f"Unhandled artifact response kind: {kind!r}")


# 遗留的本地文件读取允许无轨会话。 共享检查点 blobs
# 必须重新检查一个幸存的授权记录，包括可信赖的内部所有者。
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def _get_viewed_image_blob_response(
    thread_id: str,
    path: str,
    request: Request,
    *,
    download: bool,
) -> Response | None:
    """Resolve a checkpointed viewed-image blob when this Gateway lacks the file.

    The checkpoint binds the content-addressed reference to the authorized
    thread and virtual path. Metadata and bytes are revalidated before serving;
    an absent or unusable reference leaves the normal artifact 404 in place.
    """
    from deerflow.storage import BlobRef, get_blob_store_if_enabled

    virtual_path = f"/{path.lstrip('/')}"
    try:
        store = await asyncio.to_thread(get_blob_store_if_enabled)
        if store is None:
            return None

        from app.gateway.services import build_thread_checkpoint_state_accessor

        accessor, config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id)
        snapshot = await accessor.aget(config)
        values = getattr(snapshot, "values", None)
        viewed_images = values.get("viewed_images") if isinstance(values, dict) else None
        metadata = viewed_images.get(virtual_path) if isinstance(viewed_images, dict) else None
        if metadata is None and isinstance(viewed_images, dict):
            metadata = viewed_images.get(path)
        if not isinstance(metadata, dict):
            return None

        expected_size = metadata.get("size")
        expected_sha256 = metadata.get("sha256")
        mime_type = metadata.get("mime_type")
        if (
            isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or not 0 <= expected_size <= MAX_VIEWED_IMAGE_BLOB_BYTES
            or not isinstance(expected_sha256, str)
            or not isinstance(mime_type, str)
            or not mime_type.startswith("image/")
        ):
            return None
        # 冷的MIME类型数据库在第一次检索时会进行统计/读取系统文件。
        path_mime_type, _ = await asyncio.to_thread(mimetypes.guess_type, virtual_path)
        if path_mime_type != mime_type:
            return None
        blob_ref_data = metadata.get("blob_ref")
        if not isinstance(blob_ref_data, dict):
            return None
        blob_ref = BlobRef.model_validate(blob_ref_data)
        if blob_ref.kind != "viewed-image" or blob_ref.sha256 != expected_sha256 or blob_ref.size != expected_size or blob_ref.content_type != mime_type:
            return None
        content = await asyncio.to_thread(store.get_bytes, blob_ref)
        if len(content) != expected_size or hashlib.sha256(content).hexdigest() != expected_sha256:
            return None
    except Exception as exc:
        logger.warning("Could not resolve viewed-image blob for thread artifact (%s)", type(exc).__name__)
        return None

    etag = f'"{expected_sha256}"'
    headers = {
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
    }
    if download or _is_active_content_mime_type(mime_type):
        headers.update(_build_attachment_headers(Path(virtual_path).name, headers))
    else:
        headers["Content-Disposition"] = _build_content_disposition("inline", Path(virtual_path).name)

    range_header = request.headers.get("range") if request is not None else None
    if_range = request.headers.get("if-range") if request is not None else None
    if if_range and if_range != etag:
        range_header = None
    ranged_content, status_code, range_headers = _slice_byte_range(content, range_header)
    headers.update(range_headers)
    return Response(content=ranged_content, status_code=status_code, media_type=mime_type, headers=headers)


@router.put(
    "/threads/{thread_id}/artifacts/{path:path}",
    response_model=ArtifactUpdateResponse,
    summary="Update Artifact File",
    description="Replace an existing UTF-8 text artifact after verifying that its content has not changed.",
)
@require_permission("threads", "write", owner_check=True, require_existing=True)
async def update_artifact(
    thread_id: ThreadId,
    path: str,
    body: ArtifactUpdateRequest,
    request: Request,
) -> ArtifactUpdateResponse:
    """Update an existing text artifact while the thread has no active run.

    For non-mounted providers, the sandbox copy is written before the host file
    so a local replacement failure can restore the previous remote bytes. The
    complete remote/local mutation is drained across caller cancellation before
    either reservation is released. Under ``authorization.enabled``, a caller
    denied ``sandbox:execute`` skips sandbox sync and updates only the host file.
    """
    virtual_path = _normalize_editable_artifact_path(path)
    raw_owner_user_id = get_trusted_internal_owner_user_id(request)
    effective_user_id = make_safe_user_id(raw_owner_user_id) if raw_owner_user_id else get_effective_user_id()

    sandbox_lease: SandboxRequestLease | None = None
    sandbox = None
    try:
        async with reserve_artifact_write(request, thread_id, user_id=effective_user_id):
            actual_path = await asyncio.to_thread(
                resolve_outputs_confined_path,
                thread_id,
                virtual_path,
                user_id=effective_user_id,
            )
            current, file_stat = await asyncio.to_thread(
                _load_editable_artifact,
                actual_path,
                virtual_path,
                body.expected_sha256,
            )
            updated = _encode_artifact_update(body.content)

            sandbox_provider = get_sandbox_provider()
            if not bool(getattr(sandbox_provider, "uses_thread_data_mounts", False)):
                # 阶段3:在获取前执行沙箱:——一个
                # 被拒绝的角色跳过沙箱同步。主机侧的
                # 产物更新仍然完成智能体，无论如何在沙
                # 箱执行被拒绝时，无法消耗沙箱副本。
                sandbox_lease = await try_acquire_sandbox_for_request(
                    request,
                    sandbox_provider,
                    thread_id,
                    user_id=effective_user_id,
                    app_config=safe_app_config(),
                    owner_prefix="gateway:artifact",
                )
                sandbox = sandbox_lease.sandbox
                if not sandbox_lease.denied and sandbox is None:
                    raise RuntimeError("Failed to acquire sandbox for artifact update")

            # 取消的请求不得解除线程操作保留或沙
            # 箱请求租赁，而工人的突变线程仍在运
            # 行。 排出完整的远程/局部事务，以便
            # 在取消宣传前达成一致的承诺或回滚。
            await await_drained(
                _commit_artifact_update(
                    sandbox=sandbox,
                    virtual_path=virtual_path,
                    actual_path=actual_path,
                    current=current,
                    updated=updated,
                    file_stat=file_stat,
                )
            )
    except ConflictError:
        raise HTTPException(status_code=409, detail="Thread has a run in flight. Save after the run finishes.") from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to update artifact %s for thread %s", path, thread_id)
        raise HTTPException(status_code=500, detail="Failed to update artifact") from None
    finally:
        if sandbox_lease is not None:
            try:
                await sandbox_lease.release()
            except Exception:
                logger.warning(
                    "Failed to release sandbox request lease after artifact update: %s",
                    sandbox_lease.sandbox_id,
                    exc_info=True,
                )

    content_sha256 = hashlib.sha256(updated).hexdigest()
    return ArtifactUpdateResponse(
        path=virtual_path,
        sha256=content_sha256,
        size=len(updated),
    )
