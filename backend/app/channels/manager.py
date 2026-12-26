"""ChannelManager — consumes inbound messages and dispatches them to the SinopharmClaw agent via Gateway."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import mimetypes
import stat
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException
from langgraph_sdk.errors import ConflictError

from app.channels import buzz_run_policy as _buzz_run_policy  # noqa: F401
from app.channels import feishu_run_policy as _feishu_run_policy  # noqa: F401
from app.channels.capabilities import CHANNEL_CAPABILITIES
from app.channels.connection_identity import lookup_thread_id
from app.channels.dedupe_store import InboundDedupeStore, MemoryInboundDedupeStore
from app.channels.inbound_readers import INBOUND_FILE_READERS as INBOUND_FILE_READERS
from app.channels.inbound_readers import MAX_INBOUND_URL_FILE_BYTES as MAX_INBOUND_URL_FILE_BYTES
from app.channels.inbound_readers import WECOM_ALLOWED_MEDIA_HOST_SUFFIXES as WECOM_ALLOWED_MEDIA_HOST_SUFFIXES
from app.channels.inbound_readers import InboundFileReader as InboundFileReader
from app.channels.inbound_readers import _inbound_file_label as _inbound_file_label
from app.channels.inbound_readers import _is_allowed_wecom_media_url as _is_allowed_wecom_media_url
from app.channels.inbound_readers import _read_http_inbound_file as _read_http_inbound_file
from app.channels.inbound_readers import _read_wechat_inbound_file as _read_wechat_inbound_file
from app.channels.inbound_readers import _read_wecom_inbound_file as _read_wecom_inbound_file
from app.channels.inbound_readers import _reader_error_summary as _reader_error_summary
from app.channels.inbound_readers import _url_host as _url_host
from app.channels.inbound_readers import _wecom_extra_media_host_suffixes as _wecom_extra_media_host_suffixes
from app.channels.inbound_readers import register_inbound_file_reader as register_inbound_file_reader
from app.channels.message_bus import (
    INBOUND_FILE_CONTENT_KEY,
    InboundMessage,
    InboundMessageType,
    MessageBus,
    OutboundMessage,
    ResolvedAttachment,
    cleanup_inbound_files,
)
from app.channels.reply_locale import ReplyLocaleResolver

# 兼容已有路由与扩展的导入路径。新调用方应从职责对应的模块导入。
from app.channels.response_stream import (  # noqa: F401
    _accumulate_stream_text,
    _extract_artifacts,
    _format_artifact_text,
    _is_hidden_human_control_message,
    _merge_stream_text,
)
from app.channels.run_policy import CHANNEL_RUN_POLICY, ChannelRunPolicy
from app.channels.store import ChannelStore
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, generate_csrf_token

# 导入内置通道运行政策登记员急切地认为，建造工程 ChannelManager 的政策图与网关初始化图相同。
from app.gateway.github import run_policy as _github_run_policy  # noqa: F401
from app.gateway.internal_auth import create_internal_auth_headers
from app.gateway.path_utils import resolve_outputs_confined_path
from sinopharm.config.agents_config import load_agent_config
from sinopharm.runtime import StreamBridge
from sinopharm.runtime.keyed_lock import AsyncKeyedLockTable
from sinopharm.runtime.user_context import get_effective_user_id
from sinopharm.skills.storage import get_or_new_skill_storage
from sinopharm.skills.storage.skill_storage import SkillStorage
from sinopharm.trace_context import ensure_trace_context
from sinopharm.uploads.manager import apply_upload_sandbox_permits

from .channel_commands import ChannelCommandsMixin as ChannelCommandsMixin
from .channel_context import BOUND_IDENTITY_REQUIRED_MESSAGE as BOUND_IDENTITY_REQUIRED_MESSAGE
from .channel_context import CUSTOM_AGENT_NAME_PATTERN as CUSTOM_AGENT_NAME_PATTERN
from .channel_context import DEFAULT_ASSISTANT_ID as DEFAULT_ASSISTANT_ID
from .channel_context import FOLLOWUP_BLOCK_TAG as FOLLOWUP_BLOCK_TAG
from .channel_context import FOLLOWUP_BUFFER_MAX_PER_THREAD as FOLLOWUP_BUFFER_MAX_PER_THREAD
from .channel_context import FOLLOWUP_DRAIN_BATCH_SIZE as FOLLOWUP_DRAIN_BATCH_SIZE
from .channel_context import IDEMPOTENCY_KEY_HEADER as IDEMPOTENCY_KEY_HEADER
from .channel_context import INBOUND_DEDUPE_METADATA_KEYS as INBOUND_DEDUPE_METADATA_KEYS
from .channel_context import MAX_CHANNEL_AGENT_DESCRIPTION_CHARS as MAX_CHANNEL_AGENT_DESCRIPTION_CHARS
from .channel_context import MAX_CHANNEL_AGENT_LIST_ITEMS as MAX_CHANNEL_AGENT_LIST_ITEMS
from .channel_context import InvalidChannelSessionConfigError as InvalidChannelSessionConfigError
from .channel_context import SlashSkillCommandResolutionError as SlashSkillCommandResolutionError
from .channel_context import StalePinRecovery as StalePinRecovery
from .channel_context import (
    _apply_effective_owner,
    _apply_explicit_agent_choice,
    _apply_explicit_model_choice,
    _apply_run_origin,
    _as_dict,
    _auth_disabled_owner_user_id,
    _BoundIdentityRejection,
    _channel_storage_user_id,
    _FollowupEntry,
    _is_admitted_run_conflict,
    _is_run_status_result,
    _is_thread_busy_error,
    _merge_dicts,
    _normalize_custom_agent_name,
    _owner_headers,
    _run_request_headers,
    _select_carried_agent_name,
    _select_carried_model_name,
    _SerializedThreadRunState,
    _slim_metadata,
    _step_limit_text,
    _turn_of_message,
)
from .channel_context import _format_followup_block as _format_followup_block
from .channel_context import _resolve_slash_skill_command as _resolve_slash_skill_command
from .channel_followups import ChannelFollowupsMixin as ChannelFollowupsMixin
from .channel_messages import _extract_human_input_payload as _extract_human_input_payload
from .channel_messages import _extract_response_text, _has_current_turn_clarification, _human_input_message_with_channel_response, _response_metadata, _response_metadata_with_clarification, _thread_channel_metadata
from .channel_messages import _human_input_message as _human_input_message

logger = logging.getLogger(__name__)

DEFAULT_LANGGRAPH_URL = "http://localhost:8001/api"
DEFAULT_GATEWAY_URL = "http://localhost:8001"
DEFAULT_CHANNEL_MAX_CONCURRENCY = 5
DEFAULT_CHANNEL_SHUTDOWN_GRACE_PERIOD_SECONDS = 3.0
CHANNEL_AGENT_METADATA_KEY = "channel_agent_name"
THREAD_AGENT_METADATA_KEY = "agent_name"
CHANNEL_MODEL_METADATA_KEY = "channel_model_name"
# 为管理器的每条线程缓存(代理/模型针，同
# 步-元数据簿记)进行程序约束。一个常数，所
# 以清晰的压定约束不能在呼叫站点之间漂移。
IN_PROCESS_CACHE_MAX_ENTRIES = 4096

# 这里没有主智能体重现预算: 如网关 API 运行， IM 运行得到网关配置的顶级 ``recursion_limit`` (由下列人士宣布)
# ``max_recursion_limit``)除非某届会议 ``config.recursion_limit`` 设置。预算只计算主图超步骤: a `task()`
# 发送运行整个子智能体内 ONE 工具节点前导步骤，以及子智能体执行
# 其自有限制通过 `subagents.max_turns` (见 SubagentExecutor.
DEFAULT_RUN_CONFIG: dict[str, Any] = {}
DEFAULT_RUN_CONTEXT: dict[str, Any] = {
    "thinking_enabled": True,
    "is_plan_mode": False,
    "subagent_enabled": False,
}
STREAM_UPDATE_MIN_INTERVAL_SECONDS = 1.0
STREAM_UPDATE_MIN_CHARS = 60  # 当这许多字符从运行时和 SSE 事件名称中累积
# 请求的流模式，消息-通流可能到达时立即冲出:
# 嵌入式运行时(和 LangGraph 平台)将
# 所请求的"消息-通"模式作为事件"消息"交付。
STREAM_MODES = ["messages-tuple", "values"]
MESSAGE_STREAM_EVENTS = ("messages-tuple", "messages")
THREAD_BUSY_MESSAGE = "This conversation is already processing another request. Please wait for it to finish and try again."

# IM 运行必须超过创建它们的要求。管理者持有一个 ``runs.wait``
# / ``runs.stream`` 请求打开整个运
# 行，该请求随这个网关实例而失效:领导者交接、滚动重启、崩溃。网关
# 的默认 ``on_disconnect="cancel"`` 将
# 取消运行本身。 ``continue`` 让它结束并持续运行会话
# 状态，所以用户仍然在网络中找到答案 UI,尽管 IM 的
# 回复随着传输丢失。 ``runs.create`` (火
# 与被遗忘)不需要这样的政策:一旦运行等待，其请求就返回。
CHANNEL_RUN_ON_DISCONNECT = "continue"

# 运行受理是幂等上键: 重送超过输入的去dupe窗口( 或重新启动， 或打开的去dupe商店) 的运行网关已默认，而不是第二个。文摘中列出了入境的去dupe密钥。
# 网关仅按所有者查看内部呼叫器的密钥，所以请求在会话 ``/new`` 以后绑定
# 仍然满足被允许的跑步(a 409),而不是开始另一跑步。
_RUN_IDEMPOTENCY_KEY_PREFIX = "channel-inbound:v1:"
# 网关重用一个键盘运行只用于相同的输入，因此一个键盘消息
# 的人文消息id是从同一个键来得到的，而不是uuid4.
_HUMAN_MESSAGE_ID_NAMESPACE = uuid.UUID("5b7c1e0e-8f5a-4d43-9a63-0c5b2f1d7e21")
ALREADY_ADMITTED_MESSAGE = "This message is already being processed. Its answer will appear in this conversation in SinopharmClaw."
_LIVE_RUN_STATUSES = frozenset({"pending", "running"})


@dataclass
class _RunAdmission:
    """How far one inbound message's run request got, for dedupe release.

    ``requested`` flips right before the run request leaves the manager;
    ``confirmed`` once the Gateway proved it admitted the run (a run id, a
    stream frame, a completed response). See ``_keep_dedupe_key_after``.
    """

    requested: bool = False
    confirmed: bool = False


_RUN_ADMISSION: ContextVar[_RunAdmission | None] = ContextVar("deerflow_channel_run_admission", default=None)

# 只有在网关运输故障之后才能发生， 读取请求:
# 运行被允许并继续 ``on_disconnect: continue``,
# 因此提供方重交付必须保留重复。
# 连接失败和 HTTP 状态错误意味着网关从未承认。
_RUN_REQUEST_REACHED_GATEWAY_ERRORS = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError)


class _RunFailedFrame(RuntimeError):
    """The stream's ``error`` frame: the run ended, so a retry is not a duplicate."""


@contextmanager
def _run_admission_scope(*, fresh: bool = False) -> Iterator[_RunAdmission]:
    """Install the admission record for one inbound message.

    The worker loop installs a fresh one per message; direct callers of
    ``_handle_message`` get one only when none is installed yet.
    """
    existing = _RUN_ADMISSION.get()
    if existing is not None and not fresh:
        yield existing
        return
    admission = _RunAdmission()
    token = _RUN_ADMISSION.set(admission)
    try:
        yield admission
    finally:
        _RUN_ADMISSION.reset(token)


def _note_run_requested() -> None:
    if (admission := _RUN_ADMISSION.get()) is not None:
        admission.requested = True


def _note_run_confirmed() -> None:
    if (admission := _RUN_ADMISSION.get()) is not None:
        admission.requested = True
        admission.confirmed = True


# 恢复回复必须表示转弯被放弃:启动前拒
# 绝运行，因此触发信息从未到达智能体。


BOUND_IDENTITY_UNAVAILABLE_MESSAGE = "Channel connection verification is temporarily unavailable. Please try again later or contact the SinopharmClaw operator."
# 入境再递解出窗口。 dupe状态活于
# ``self._inbound_dedupe_store``:默认的入境过程记忆商店
# 是本地的这个过程网关 (一个被记录的密钥仅能活出商店的 TTL
# /入境封顶并经过了重启),而Postgres后置的商店则在
# 被共享的被共享到各舱。 10分钟是一个故意被捆绑的窗口: 长
# 足以吸收同一事件近期的再交付——无
# 论是提供方自己自动重试还是操作员再
# 发——而无需保留不断增长的分类账。
#
# 用于 GitHub 具体来说: GitHub 已经 NOT 自
# 动重试或重交付失败的交付( 非-2xx 响应、 超时或连接出错)
# —— 它被简单地记录为失败。 见 GitHub自己的文档 :
# https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries.
# 同样的每一次重送 ``X-GitHub-Delivery``
# GUID 因此，它是一个明确的动作——repo/App“
# Redelivers”按钮，即 REST API,或操作员自己预定的恢复
# 脚本投票失败的结束点(模式) GitHub自己的文件推荐)——
# 从不自动 GitHub- 侧面重试，这个 TTL 以吸收这些明确
# 近期重放。
#
# 边界上:在* TTL 已过后，或网关重启后，一个手动
# 重递 e.g. GitHub 的"再递"按钮被点击，
# 在此不再确认为重复——该密钥已被拆卸，或新过程中从未存
# 在。它的运行请求仍然带有同一去dupe密钥产生的
# ``Idempotency-Key``,所以该命令是:
# 网关手握它第一次发送时所承认运行(无论结果如何),
# 而不是再次运行转弯。 只有没有去dupe键(没有
# 稳定提供方消息id或工作空间)的信息才能运行两次。
# 提供方，持续 connection.workspace_id = chat_id (电报
# /feishu/wechat upsert_connection ). 未入行的入境没有联系，所以
# msg.workspace_id 是未定的。 chat_id 仍然是租户范围，对于去地键是安全的。
# 黑被故意排除:其通道标识并非全球独有。
CHAT_SCOPED_WORKSPACE_CHANNELS = frozenset({"telegram", "feishu", "wechat"})


def _resolve_attachments(thread_id: str, artifacts: list[str], *, user_id: str | None = None) -> list[ResolvedAttachment]:
    """Resolve virtual artifact paths to host filesystem paths with metadata.

    Only paths under ``/mnt/user-data/outputs/`` are accepted; any other
    virtual path is rejected with a warning to prevent exfiltrating uploads
    or workspace files via IM channels.

    Skips artifacts that cannot be resolved (missing files, invalid paths)
    and logs warnings for them.
    """
    attachments: list[ResolvedAttachment] = []
    effective_user_id = user_id or get_effective_user_id()
    for virtual_path in artifacts:
        # 安全性:只有智能体输出目录下的文件才能离开会话。 共享帮
        # 助者拒绝同父异母 ``uploads/`` /
        # ``workspace/`` 路径，既从逻辑上 ``..``,又从
        # 同母异母的解析度后，因此这一规则不能从产物编辑器上漂移。
        try:
            actual = resolve_outputs_confined_path(thread_id, virtual_path, user_id=effective_user_id)
        except HTTPException as exc:
            logger.warning("[Manager] rejected artifact path outside outputs: %s (%s)", virtual_path, exc.detail)
            continue
        try:
            if not actual.is_file():
                logger.warning("[Manager] artifact not found on disk: %s -> %s", virtual_path, actual)
                continue
            mime, _ = mimetypes.guess_type(str(actual))
            mime = mime or "application/octet-stream"
            attachments.append(
                ResolvedAttachment(
                    virtual_path=virtual_path,
                    actual_path=actual,
                    filename=actual.name,
                    mime_type=mime,
                    size=actual.stat().st_size,
                    is_image=mime.startswith("image/"),
                )
            )
        except (ValueError, OSError) as exc:
            logger.warning("[Manager] failed to resolve artifact %s: %s", virtual_path, exc)
    return attachments


def _prepare_artifact_delivery(
    thread_id: str,
    response_text: str,
    artifacts: list[str],
    *,
    user_id: str | None = None,
) -> tuple[str, list[ResolvedAttachment]]:
    """Resolve attachments and append filename fallbacks to the text response.

    Blocking: every artifact is resolved through ``realpath`` and checked with
    ``stat``, so the async reply paths call this through ``asyncio.to_thread``.
    """
    attachments: list[ResolvedAttachment] = []
    if not artifacts:
        return response_text, attachments

    attachments = _resolve_attachments(thread_id, artifacts, user_id=user_id)
    resolved_virtuals = {attachment.virtual_path for attachment in attachments}
    unresolved = [path for path in artifacts if path not in resolved_virtuals]

    if unresolved:
        artifact_text = _format_artifact_text(unresolved)
        response_text = (response_text + "\n\n" + artifact_text) if response_text else artifact_text

    # 总是将已解析的附件文件作为文本回退， 因此
    # 即使上传被跳过或失败， 文件仍然可以发现。
    if attachments:
        resolved_text = _format_artifact_text([attachment.virtual_path for attachment in attachments])
        response_text = (response_text + "\n\n" + resolved_text) if response_text else resolved_text

    return response_text, attachments


def _make_inbound_file_sandbox_readable(file_path: Path) -> None:
    """Make a channel-downloaded upload readable by the sandbox process.

    The gateway writes inbound files as root with 0o600; in AIO/Docker sandbox
    mode the sandbox runs as a non-root user on the bind-mounted path and
    cannot read the file without group/other read bits. Delegates to the shared
    apply_upload_sandbox_permits helper so the permission change stays bound to
    the validated upload inode (O_NOFOLLOW + fchmod) and cannot be redirected
    through a symlink swapped in after validation.
    """
    apply_upload_sandbox_permits(file_path, stat.S_IRGRP | stat.S_IROTH)


async def _ingest_inbound_files(thread_id: str, msg: InboundMessage, *, user_id: str | None = None) -> list[dict[str, Any]]:
    try:
        return await _ingest_inbound_files_impl(thread_id, msg, user_id=user_id)
    finally:
        await cleanup_inbound_files(msg.files)


async def _ingest_inbound_files_impl(thread_id: str, msg: InboundMessage, *, user_id: str | None = None) -> list[dict[str, Any]]:
    if not msg.files:
        return []

    from sinopharm.uploads.manager import (
        UnsafeUploadPathError,
        claim_unique_filename,
        ensure_uploads_dir,
        normalize_filename,
        write_upload_file_no_symlink,
    )

    def _prepare_uploads_dir() -> tuple[Path, set[str]]:
        # 建目录和读取已有文件列表都在工作线程完成。
        target = ensure_uploads_dir(thread_id, user_id=user_id)
        existing = {entry.name for entry in target.iterdir() if entry.is_file()}
        return target, existing

    uploads_dir, seen_names = await asyncio.to_thread(_prepare_uploads_dir)

    created: list[dict[str, Any]] = []
    channel_reader = INBOUND_FILE_READERS.get(msg.channel_name)
    file_reader = channel_reader if channel_reader is not None else _read_http_inbound_file
    # 仅在需要下载时创建客户端。同一消息复用连接，提前退出时也会关闭。
    client = None
    async with AsyncExitStack() as stack:
        for idx, f in enumerate(msg.files):
            if not isinstance(f, dict):
                continue

            ftype = f.get("type") if isinstance(f.get("type"), str) else "file"
            filename = f.get("filename") if isinstance(f.get("filename"), str) else ""

            inline_content = f.pop(INBOUND_FILE_CONTENT_KEY, None)
            if isinstance(inline_content, bytes):
                data = inline_content
            elif isinstance(inline_content, (bytearray, memoryview)):
                data = bytes(inline_content)
            else:
                # 默认下载需要 URL，专用读取器可以仅凭渠道内的附件标识取数。
                if channel_reader is None and not f.get("url"):
                    continue
                if client is None:
                    # 客户端构造会同步读取证书，避免阻塞同一事件循环的其他附件任务。
                    http = await asyncio.to_thread(httpx.AsyncClient, timeout=httpx.Timeout(20.0))
                    client = await stack.enter_async_context(http)
                try:
                    data = await file_reader(f, client)
                except Exception as exc:
                    # 异常正文或回溯可能带有签名下载地址，日志只记录脱敏后的错误摘要。
                    logger.warning(
                        "[Manager] failed to read inbound file: channel=%s, file=%s, error=%s",
                        msg.channel_name,
                        _inbound_file_label(f, idx=idx),
                        _reader_error_summary(exc),
                    )
                    continue

            if data is None:
                logger.warning(
                    "[Manager] inbound file reader returned no data: channel=%s, file=%s",
                    msg.channel_name,
                    _inbound_file_label(f, idx=idx),
                )
                continue

            if not filename:
                ext = ".bin"
                if ftype == "image":
                    ext = ".png"
                filename = f"{msg.thread_ts or 'msg'}_{idx}{ext}"

            try:
                safe_name = claim_unique_filename(normalize_filename(filename), seen_names)
            except ValueError:
                logger.warning(
                    "[Manager] skipping inbound file with unsafe filename: channel=%s, file=%r",
                    msg.channel_name,
                    filename,
                )
                continue

            dest = uploads_dir / safe_name
            try:
                while True:
                    try:
                        dest = await asyncio.to_thread(write_upload_file_no_symlink, uploads_dir, safe_name, data, exclusive=True)
                        break
                    except FileExistsError:
                        # 下载期间其他上传可能抢先使用该名称，重新分配后仍需排他写入。
                        safe_name = claim_unique_filename(safe_name, seen_names)
                # 与网页上传保持一致，让沙箱用户可以读取已写入的附件。
                await asyncio.to_thread(_make_inbound_file_sandbox_readable, dest)
            except UnsafeUploadPathError:
                logger.warning("[Manager] skipping inbound file with unsafe destination: %s", safe_name)
                continue
            except Exception:
                logger.exception("[Manager] failed to write inbound file: %s", dest)
                continue

            created.append(
                {
                    # 返回排他写入最终确定的文件名。
                    "filename": dest.name,
                    "size": len(data),
                    "path": f"/mnt/user-data/uploads/{dest.name}",
                    "is_image": ftype == "image",
                }
            )

    return created


class ChannelManager(ChannelFollowupsMixin, ChannelCommandsMixin):
    """Core dispatcher that bridges IM channels to the SinopharmClaw agent.

    It reads from the MessageBus inbound queue, creates/reuses threads on
    Gateway's LangGraph-compatible API, sends messages via ``runs.wait``, and publishes
    outbound responses back through the bus.
    """

    def __init__(
        self,
        bus: MessageBus,
        store: ChannelStore,
        *,
        max_concurrency: int = DEFAULT_CHANNEL_MAX_CONCURRENCY,
        shutdown_grace_period_seconds: float = DEFAULT_CHANNEL_SHUTDOWN_GRACE_PERIOD_SECONDS,
        langgraph_url: str = DEFAULT_LANGGRAPH_URL,
        gateway_url: str = DEFAULT_GATEWAY_URL,
        assistant_id: str = DEFAULT_ASSISTANT_ID,
        default_session: dict[str, Any] | None = None,
        channel_sessions: dict[str, Any] | None = None,
        connection_repo: Any | None = None,
        require_bound_identity: bool = False,
        inbound_dedupe_store: InboundDedupeStore | None = None,
        get_stream_bridge: Callable[[], StreamBridge | None] | None = None,
        reply_locale: ReplyLocaleResolver | None = None,
    ) -> None:
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency <= 0:
            raise ValueError("max_concurrency must be a positive integer")
        if isinstance(shutdown_grace_period_seconds, bool) or not isinstance(shutdown_grace_period_seconds, (int, float)) or not math.isfinite(shutdown_grace_period_seconds) or shutdown_grace_period_seconds < 0:
            raise ValueError("shutdown_grace_period_seconds must be a non-negative finite number")
        self.bus = bus
        self.store = store
        self._max_concurrency = max_concurrency
        self._shutdown_grace_period_seconds = float(shutdown_grace_period_seconds)
        self._langgraph_url = langgraph_url
        self._gateway_url = gateway_url
        self._assistant_id = assistant_id
        self._default_session = _as_dict(default_session)
        self._channel_sessions = dict(channel_sessions or {})
        self._connection_repo = connection_repo
        self._require_bound_identity = require_bound_identity
        # 语言 /goal 回复。 ChannelService 通过了
        # 主人-意识解析器， 以及 en- US 中直接构建的管理员回复。
        self._reply_locale = reply_locale or ReplyLocaleResolver()
        # 用于 FastAPI 应用 StreamBridge 单通， 线条从 app.py
        # 寿命从 start_channel_service() ->
        # ChannelService._init-(如何模仿) ScheduledTaskService
        # 获得一个 launch_run 关闭结束 `app` ),在寿命函数中。
        # None 电线没有接通时( E)e.g. a ChannelManager 直接在
        # 在测试中，后续消息仍会进入缓冲，但系统不会创建处理缓冲的监视器。
        # 参见 _maybe_spawn_followup_watcher。
        self._get_stream_bridge = get_stream_bridge
        self._client = None  # 懒惰的内置—— langgraph_sdk async客户端
        self._channel_metadata_synced: set[str] = set()
        # 明确 /agent 选取被钉入新创会话。
        # 缓存耐用会话元数据，因此热道在每次转弯前
        # 没有 GET 相同会话。 None 区
        # 分了检查的默认会话和尚未被检查的a会话。
        self._thread_agent_names: dict[str, str | None] = {}
        # 明确 /model 选择被绑定在当前会话中，与
        # _thread_agent_names 相同
        # 的缓存语义: None 标记 a 会话检查过，
        # 没有针头。 智能体针( 仅在会话模型针在活性
        # 上变异会话，因此，这个缓存仅在一个进程内一致:
        # a 缓存一个条目的被子库，在缓存清除或被子库
        # 重启之前，不会看到由其他被子库设置的被子库。
        # IM 提供方保持了单一的长寿连接，因此被子库
        # 的写作者和阅读者在实践中运行在相同的网关过程
        # 中。如果被子库需要读取过被子库，则重新审视。
        self._thread_model_names: dict[str, str | None] = {}
        # 被冲出每个模型-cache突变(平面或清压式驱逐).
        # 冷载在飞行前 threads.get 被捕获，移动
        # 时被反射——驱逐时绝不能让更古老的快照覆盖一个成功承
        # 诺的接头(见_load_thread_model).
        self._model_cache_generation = 0
        # 将冷针负载与sistrict+cache发布相接
        # 序列:没有它，捕获前端元数据的慢 threads.get
        # 可以在同时 /model 写出并用分
        # 数覆盖了新缓存条目(命令不是运行序列化)后着陆。
        self._model_pin_lock = asyncio.Lock()
        # 服务员- 意识/ 对话锁防止同时输入的信息产生重复会话。 参与者在等待前会检查出， 因此无法让延迟的调用方通过新的锁代绕过已经排队的创建者。
        self._thread_create_locks = AsyncKeyedLockTable[tuple[str, str, str | None]]()
        # per-thread运行锁定，用于希望进行内控序列化的通道，而不是浏览运行时的通用繁忙回覆。
        self._serialized_thread_runs: dict[tuple[str, str], _SerializedThreadRunState] = {}
        self._skill_storage: SkillStorage | None = None
        self._csrf_token = generate_csrf_token()
        self._running = False
        # 区别于 self._running:这面旗帜也是
        # False 在最开始()之前(因此，测试中称内
        # 部排水/手动方法直接不经过起步 /stop ()保
        # 持工作不变). self._stopped 具体
        # 来说是行站()是否运行，为下面的后续排水管警卫。
        self._stopped = False
        # 固定的、长寿的工作进程拥有信件处理结束。 池子大小是唯一能够存在的处理器接合管。 输入的突起仍为有限制的队列条目， 而不是等待任务/ 消息的扇出。
        self._worker_tasks: set[asyncio.Task[None]] = set()
        # 入行 Webhook dedupe store. 默
        # 认为在行记忆 store(前-#4120行为). 多波
        # 部署注入了共享商店，从而重复交付登陆不同舱位被崩溃。
        self._inbound_dedupe_store = inbound_dedupe_store if inbound_dedupe_store is not None else MemoryInboundDedupeStore()
        # 适配器在平台副作用复制之前通过总线声称同样
        # 的密钥不得重复(Discord 会话创建).
        self.bus.set_inbound_claim(self._claim_inbound, self._release_inbound_claim)
        # 繁忙 fire_and_forget 通道的平行道后继缓冲器，选择了 ChannelRunPolicy. buffer_followups_on_busy (发号#4121 Slice
        # 2) 由 thread_id -> OrderedDict [ dedupe_key ->入门]键入，最古老-第一， 倒照了去都普商店的形状，但以硬顶而不用全局 TTL 的平行道下方(见).
        # 涉及 _buffer_followup 和 _enforce_followup_cap。
        self._followup_buffers: dict[str, OrderedDict[str, _FollowupEntry]] = {}
        # 由_maybe_spawn_followup_watcher
        # 产生的背景监视器任务，跟踪到此站点()可以取消+等待它们，而
        # 不是让他们成为孤儿的火灾和遗忘任务，这些任务可能在这个管理
        # 器关闭后仍会启动后续运行。通过同一任务完成的召回(见
        # _maybe_spawn_followup_watcher)而放弃。
        self._followup_watcher_tasks: set[asyncio.Task] = set()

    @staticmethod
    def _notify_channel_thread_replaced(channel_name: str, old_thread_id: str) -> None:
        """Tell the channel adapter that a thread was replaced (``/new``)."""
        from .service import get_channel_service

        service = get_channel_service()
        if service:
            channel = service.get_channel(channel_name)
            if channel is not None:
                channel.on_thread_replaced(old_thread_id)

    @staticmethod
    def _channel_supports_streaming(channel_name: str) -> bool:
        from .service import get_channel_service

        service = get_channel_service()
        if service:
            channel = service.get_channel(channel_name)
            if channel is not None:
                return channel.supports_streaming
        return CHANNEL_CAPABILITIES.get(channel_name, {}).get("supports_streaming", False)

    def _resolve_session_layer(self, msg: InboundMessage) -> tuple[dict[str, Any], dict[str, Any]]:
        channel_layer = _as_dict(self._channel_sessions.get(msg.channel_name))
        users_layer = _as_dict(channel_layer.get("users"))
        user_layer = _as_dict(users_layer.get(msg.user_id))
        return channel_layer, user_layer

    def _resolve_message_assistant_id(self, msg: InboundMessage) -> str | None:
        """Per-message agent override (e.g. GitHub webhook fan-out: multiple
        agents may bind the same repo, each gets its own inbound message with
        its own agent_name in metadata). Honors the same shape as channel/user
        session config: the bare agent name routes through the lead_agent +
        agent_name context pattern in ``_resolve_run_params``."""
        msg_metadata = msg.metadata if isinstance(msg.metadata, dict) else {}
        meta_assistant_id = msg_metadata.get("assistant_id") or msg_metadata.get("agent_name")
        if isinstance(meta_assistant_id, str) and meta_assistant_id.strip():
            return meta_assistant_id
        return None

    def _resolve_assistant_id(
        self,
        *,
        message_assistant_id: str | None,
        thread_assistant_id: str | None,
        user_layer: Mapping,
        channel_layer: Mapping,
    ) -> str:
        """Resolve the assistant a run on this thread would use.

        Single source of truth for assistant precedence, shared by the run
        path and the ``/model`` status reply: per-message override, thread
        pin, then session layers (user > channel > default), falling back
        to the manager default.
        """
        assistant_id = message_assistant_id or thread_assistant_id or user_layer.get("assistant_id") or channel_layer.get("assistant_id") or self._default_session.get("assistant_id") or self._assistant_id
        if not isinstance(assistant_id, str) or not assistant_id.strip():
            assistant_id = self._assistant_id
        return assistant_id

    def _resolve_stream_bridge(self) -> StreamBridge | None:
        """Resolve the current StreamBridge via the injected accessor, if any."""
        if self._get_stream_bridge is None:
            return None
        try:
            return self._get_stream_bridge()
        except Exception:
            logger.exception("[Manager] get_stream_bridge callable raised; follow-up watch disabled for this run")
            return None

    async def _publish_progress_update(self, msg: InboundMessage, thread_id: str, text: str) -> None:
        await self.bus.publish_outbound(
            OutboundMessage(
                channel_name=msg.channel_name,
                chat_id=msg.chat_id,
                thread_id=thread_id,
                text=text,
                is_final=False,
                thread_ts=msg.thread_ts,
                connection_id=msg.connection_id,
                owner_user_id=msg.owner_user_id,
                metadata=_response_metadata(msg.metadata),
            )
        )

    def _resolve_run_params(self, msg: InboundMessage, thread_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        channel_layer, user_layer = self._resolve_session_layer(msg)

        # 每封邮件智能体覆盖和助理优先级链 _resolve_message_assistant_id / _resolve_assistant_id, 与 /model 状态回复，
        # 所以两条路径解析相同智能体。
        message_assistant_id = self._resolve_message_assistant_id(msg)
        thread_assistant_id = self._thread_agent_names.get(thread_id)
        assistant_id = self._resolve_assistant_id(
            message_assistant_id=message_assistant_id,
            thread_assistant_id=thread_assistant_id,
            user_layer=user_layer,
            channel_layer=channel_layer,
        )

        # 会话配置依次合并默认值、渠道和用户设置，后者优先。
        # _select_carried_model_name
        # 与 /model 状态响应使用同一规则，后者
        # 由 _resolve_configured_model_name
        # 读取。调整层级顺序时同步更新两处。
        run_config = _merge_dicts(
            DEFAULT_RUN_CONFIG,
            self._default_session.get("config"),
            channel_layer.get("config"),
            user_layer.get("config"),
        )

        configurable = run_config.get("configurable")
        if isinstance(configurable, Mapping):
            configurable = dict(configurable)
        else:
            configurable = {}
        run_config["configurable"] = configurable
        # Pin 通道触发运行到根图命名空间， 因此后续转会从同一对话检查点继续。
        configurable["checkpoint_ns"] = ""
        configurable["thread_id"] = thread_id

        # ``user_id`` 驱动器 SinopharmClaw - 拥有记忆，文档，和会话桶。
        # 对于浏览器连接的 IM 频道，更喜欢拥有连接的
        # SinopharmClaw 账户。 预留 ``channel_user_id``
        # 下的原始平台用户，用于平台的造型取景和审计。
        run_context_identity: dict[str, Any] = {"thread_id": thread_id}
        # ``channel_name`` 让出内出代码 e.g. ``_make_lead_agent`` 决定一个工具是否安全可以被曝光进行这次运行。 Webhook 通道携带了不可信外部提示
        # GitHub 的评论，来自非所有者的Telegram聊天等),因此在启动运行时会丢出像 ``update_agent`` 这样的被管理者形状的工具。
        # 大门见 ``_make_lead_agent``,请看。
        run_context_identity["channel_name"] = msg.channel_name
        # 运行身份的单一真源:同样是用于瞄准输入文件和出行产物的帮助者，所以智能体的活桶读取/写出总是匹配通道文件所上演的地方。
        run_user_id = _channel_storage_user_id(msg)
        if run_user_id:
            run_context_identity["user_id"] = run_user_id
        if msg.user_id:
            run_context_identity["channel_user_id"] = msg.user_id

        run_context = _merge_dicts(
            DEFAULT_RUN_CONTEXT,
            self._default_session.get("context"),
            channel_layer.get("context"),
            user_layer.get("context"),
            run_context_identity,
        )

        # 明确 /model pinn 胜过每个会话配置层。 自
        # 定义智能体's ``model`` 仍然输在它智能体工
        # 厂(单位:所``_resolve_model_name``
        # 更喜欢所请求的名称，在隐含配置之前保留明确的选择。
        pinned_model_name = self._thread_model_names.get(thread_id)
        if pinned_model_name:
            _apply_explicit_model_choice(run_config, run_context, pinned_model_name)

        explicit_agent_choice = message_assistant_id is not None or thread_assistant_id is not None
        # 自定义智能体作为 lead_agent + agent_name 上下文执行。
        # 保留设置 assistant_id 的通道配置的后向兼容性:通过 lead_agent 路由运行的"客户代理名".
        if assistant_id != DEFAULT_ASSISTANT_ID:
            normalized_agent_name = _normalize_custom_agent_name(assistant_id)
            if explicit_agent_choice:
                _apply_explicit_agent_choice(run_config, run_context, normalized_agent_name)
            else:
                run_context.setdefault("agent_name", normalized_agent_name)
            assistant_id = DEFAULT_ASSISTANT_ID
        elif explicit_agent_choice:
            # 明确 lead_agent 的选择也是个正针:在
            # 每一个网关支持的载体中丢弃一个配置的智能体，这样
            # /agent use lead_agent cannot claim to reset the conversation
            # 却默默地在别处行走
            _apply_explicit_agent_choice(run_config, run_context, None)

        # 应用每道运行策略 recursion_limit 来
        # 计算 Webhook 通道等。 以 channel_name
        # 来查看策略 GitHub —— 将特定取出这
        # 个方法 — 添加下道 Webhook 是一行
        # CHANNEL_RUN_POLICY, 而不是新的如果分支。
        policy = CHANNEL_RUN_POLICY.get(msg.channel_name)
        if policy is not None and policy.default_recursion_limit is not None:
            # 消息覆盖( 通过 msg.metadata[channel_name) 尊重操作员明确表示的智能体 recursion_limit 逐字记录——包括通道默认值以下的数值。安全意识
            # ``github.recursion_limit: 50`` 仅限审查智能体现停于50个超步，如文件所示 GitHubAgentConfig,转而
            # 默认状态。当没有覆盖时，默认状态
            # 将起到一个下层作用，凌驾于所提
            # 供的会话配置之上(较高值获胜)。
            channel_meta = (msg.metadata or {}).get(msg.channel_name, {})
            override = channel_meta.get("recursion_limit") if isinstance(channel_meta, dict) else None
            if isinstance(override, int) and override > 0:
                run_config["recursion_limit"] = override
            else:
                run_config["recursion_limit"] = max(run_config.get("recursion_limit", 0), policy.default_recursion_limit)

        return assistant_id, run_config, run_context

    async def _apply_channel_policy(self, msg: InboundMessage, run_context: dict[str, Any]) -> ChannelRunPolicy | None:
        """Apply per-channel run policy that needs ``run_context`` access.

        Run AFTER ``_resolve_run_params`` (which produced ``run_context``)
        and BEFORE the agent runs. Covers:

        * ``disable_clarification`` for non-interactive channels —
          ``ClarificationMiddleware`` would otherwise dead-end a webhook
          run waiting for a synchronous reply that only arrives as a
          later, separate webhook delivery.
        * Channel-specific credentials provider — e.g. the GitHub channel
          installs a token-mint callable so ``bash_tool`` can resolve a
          fresh installation token on every invocation (longer than the
          1h GitHub TTL).

        ``recursion_limit`` is applied inside :meth:`_resolve_run_params`
        instead because it lives on ``run_config`` (not ``run_context``)
        and the resolver already builds ``run_config``.

        Returns the resolved :class:`ChannelRunPolicy` (or ``None`` when
        the channel has no entry) so :meth:`_handle_chat` can branch on
        flags like ``fire_and_forget`` without doing a second dict
        lookup.
        """
        policy = CHANNEL_RUN_POLICY.get(msg.channel_name)
        if policy is None:
            return None
        if policy.interaction_mode is not None:
            run_context["interaction_mode"] = policy.interaction_mode
            # 保持遗留消费者(包括沙箱个)网络审批)的一致。
            if policy.interaction_mode != "interactive":
                run_context["disable_clarification"] = True
        elif not policy.is_interactive:
            run_context["disable_clarification"] = True
        if policy.credentials_provider is not None:
            try:
                await policy.credentials_provider(msg, run_context)
            except Exception:
                # 信誉失败必须 NOT 放弃交付—
                # —提供方自己所记录的伐木原因。
                # 我们保持跑步只读比没有反应更好。
                logger.warning(
                    "[Manager] channel=%s credentials_provider raised; run proceeds without injected credentials",
                    msg.channel_name,
                    exc_info=True,
                )
        return policy

    def _resolve_available_skill_names(self, msg: InboundMessage, thread_id: str) -> set[str] | None:
        """*thread_id* comes from ``_lookup_thread_id`` (``""`` when unmapped); never
        re-read the JSON store here, which holds no mapping for bound messages."""
        _, _, run_context = self._resolve_run_params(msg, thread_id)
        if run_context.get("is_bootstrap"):
            return {"bootstrap"}

        agent_name = run_context.get("agent_name")
        if not isinstance(agent_name, str) or not agent_name.strip():
            return None

        # 读取运行所用的同一所有者桶的智能体配置:
        # ``run_context["user_id"]`` 是解析出的所有者
        # ``_channel_storage_user_id``,但没有解析出 ``load_agent_config``,则会回
        # 落到发报环的未定上下文var ``"default"`` ),读取错误的用户每个用户的习惯智能体。
        agent_config = load_agent_config(_normalize_custom_agent_name(agent_name), user_id=run_context.get("user_id"))
        if agent_config and agent_config.skills is not None:
            return set(agent_config.skills)
        return None

    # -- 按需初始化 LangGraph SDK 客户端 --

    def _csrf_headers(self) -> dict[str, str]:
        """Return the double-submit CSRF pair for state-changing Gateway calls.

        Internal auth does not exempt a request from ``CSRFMiddleware``, so every
        Gateway mutation the manager sends must carry this pair.
        """
        return {
            CSRF_HEADER_NAME: self._csrf_token,
            "Cookie": f"{CSRF_COOKIE_NAME}={self._csrf_token}",
        }

    def _get_client(self):
        """Return the ``langgraph_sdk`` async client, creating it on first use."""
        if self._client is None:
            from langgraph_sdk import get_client

            self._client = get_client(
                url=self._langgraph_url,
                headers={**create_internal_auth_headers(), **self._csrf_headers()},
            )
        return self._client

    def _get_skill_storage(self) -> SkillStorage:
        if self._skill_storage is None:
            self._skill_storage = get_or_new_skill_storage()
        return self._skill_storage

    # ——生命周期-------------------------------------------------------------------------------------------------------------------------------------------------- -------------------------

    async def start(self) -> None:
        """Open inbound admission and start the fixed message-worker pool."""
        if self._running:
            return
        unfinished_workers = {task for task in self._worker_tasks if not task.done()}
        if unfinished_workers:
            raise RuntimeError("cannot restart ChannelManager while workers are still running")
        self._worker_tasks.clear()
        self._running = True
        self._stopped = False
        self.bus.open_inbound()
        self._worker_tasks = {
            asyncio.create_task(
                self._worker_loop(worker_index),
                name=f"sinopharm-channel-worker-{worker_index}",
            )
            for worker_index in range(self._max_concurrency)
        }
        for task in self._worker_tasks:
            task.add_done_callback(self._log_task_error)
            task.add_done_callback(self._worker_tasks.discard)
        logger.info(
            "ChannelManager started (workers=%d, inbound_queue_maxsize=%d, shutdown_grace=%.1fs)",
            self._max_concurrency,
            self.bus.inbound_queue_maxsize,
            self._shutdown_grace_period_seconds,
        )

    def begin_shutdown(self) -> int:
        """Close admission while leaving workers alive to drain accepted work."""
        self._running = False
        self._stopped = True
        return self.bus.close_inbound()

    async def stop(self) -> None:
        """Drain accepted work, then cancel and await every owned task.

        Admission closes immediately, but workers keep processing the accepted
        queue for ``shutdown_grace_period_seconds`` so provider acknowledgments
        are normally followed by a final response. Once that grace expires,
        workers are cancelled. A successful return means no worker or follow-up
        watcher can continue using channel resources. The Gateway lifespan owns
        the process-level timeout; if it cancels this coroutine, transports stay
        attached to the service and shutdown can be retried.
        """
        invalidated_reservations = self.begin_shutdown()
        loop = asyncio.get_running_loop()
        grace_deadline = loop.time() + self._shutdown_grace_period_seconds
        worker_tasks = list(self._worker_tasks)
        watcher_tasks = list(self._followup_watcher_tasks)

        # 观察者可以创建后续运行， 并且不会承认这个已接受的排队。 立即停止。 仍然允许在职工作进程在宽限期内完成当前/ 排队的信息。
        for task in watcher_tasks:
            task.cancel()

        join_task = asyncio.create_task(self.bus.join_inbound(), name="sinopharm-channel-inbound-drain")
        drained = False
        try:
            done, _ = await asyncio.wait({join_task}, timeout=max(0.0, grace_deadline - loop.time()))
            drained = join_task in done and not join_task.cancelled() and join_task.exception() is None
        except asyncio.CancelledError:
            for task in worker_tasks:
                task.cancel()
            discarded_messages = await self._discard_pending_inbound()
            if not join_task.done():
                join_task.cancel()
            if invalidated_reservations or discarded_messages:
                logger.warning(
                    "[Manager] cancelled shutdown rejected pending inbound work: reservations=%d, queued_messages=%d",
                    invalidated_reservations,
                    discarded_messages,
                )
            raise

        if not drained:
            logger.warning(
                "[Manager] graceful shutdown period expired after %.1fs; cancelling active handlers",
                self._shutdown_grace_period_seconds,
            )

        for task in worker_tasks:
            task.cancel()

        # 任何仍在排队的作品都从未开始，在工作进程被取消后， 不得保留 Queue.join ()等待。
        discarded_messages = await self._discard_pending_inbound()
        if not join_task.done():
            join_task.cancel()

        owned_tasks = {task for task in (*worker_tasks, *watcher_tasks, join_task) if not task.done()}
        if owned_tasks:
            await asyncio.gather(*owned_tasks, return_exceptions=True)

        for task in tuple(self._worker_tasks):
            if task.done():
                self._worker_tasks.discard(task)
        for task in tuple(self._followup_watcher_tasks):
            if task.done():
                self._followup_watcher_tasks.discard(task)

        if invalidated_reservations or discarded_messages:
            logger.warning(
                "[Manager] shutdown rejected pending inbound work: reservations=%d, queued_messages=%d",
                invalidated_reservations,
                discarded_messages,
            )

        logger.info("ChannelManager stopped")

    async def _discard_pending_inbound(self) -> int:
        """Release attachments, and adapter dedupe claims, of messages shutdown never dispatched.

        An adapter-claimed message (``dedupe_claimed``) recorded its dedupe key
        before it was queued; dropped unprocessed, it must give the key back so
        a redelivery on a peer is not refused for the rest of the TTL.
        """
        discarded = 0
        while True:
            try:
                msg = self.bus.get_inbound_nowait()
            except asyncio.QueueEmpty:
                return discarded
            try:
                await cleanup_inbound_files(msg.files)
                if msg.dedupe_claimed:
                    try:
                        await self._release_inbound_dedupe_key(msg)
                    except Exception:
                        logger.exception("[Manager] failed to release the dedupe claim of a discarded inbound message")
            finally:
                self.bus.inbound_task_done()
            discarded += 1

    # ——工作进程池 -- --"工"字。

    async def _worker_loop(self, worker_index: int) -> None:
        logger.info("[Manager] inbound worker %d started", worker_index)
        # 关闭受理翻页 ``_running`` 到 False, 但排队的消息已被接受(而提供方可能已经受理了它们 )。 继续排水，直到排队被空。 停() 然后取消闲置的工作进程
        # get_inbound ())。
        while self._running or not self.bus.inbound_queue.empty():
            try:
                msg = await self.bus.get_inbound()
            except asyncio.CancelledError:
                raise

            # 输入 IM 信息是非 HTTP 切入点:通道保持长寿命提供方连接，所以没有 ASGI 中间软件为它们运行。 范围是每个消息一个跟踪的ID,这里是后台任务任务长寿命和重复使用，
            # 因此范围必须与信息相接，而不是漏入下一个信息。
            with ensure_trace_context(), _run_admission_scope(fresh=True):
                dedupe_recorded = False
                try:
                    # 登入"收到"之前的Dedupe如此提供方重
                    # 试事件 N 时间不日志 N 接受。 提供方
                    # ock副作用可能仍然会发生于此管理器级的去
                    # dupe之前，除非适配器声称其前方的钥匙。
                    if not msg.dedupe_claimed and await self._is_duplicate_inbound(msg):
                        continue
                    dedupe_recorded = self._inbound_dedupe_key(msg) is not None
                    logger.info(
                        "[Manager] received inbound: channel=%s, chat_id=%s, type=%s, text_len=%d, files=%d",
                        msg.channel_name,
                        msg.chat_id,
                        msg.msg_type.value,
                        len(msg.text or ""),
                        len(msg.files),
                    )
                    # 刻意等待内在:从不创建每条消息的任务。
                    await self._handle_message(msg)
                except asyncio.CancelledError as exc:
                    # 解除受理后取消提供方必须重新交付， 而不是保留一个 TTL —— 无法完成的工作的长键—— 除非网关可能已经执行运行，这比这个工作进程活得久。
                    if dedupe_recorded and not self._keep_dedupe_key_after(msg, exc):
                        try:
                            await self._release_inbound_dedupe_key(msg)
                        except Exception:
                            logger.exception("[Manager] failed to release inbound dedupe key during worker cancellation")
                    raise
                except Exception as exc:
                    logger.exception(
                        "[Manager] inbound worker %d failed handling channel=%s chat_id=%s",
                        worker_index,
                        msg.channel_name,
                        msg.chat_id,
                    )
                    if dedupe_recorded and not self._keep_dedupe_key_after(msg, exc):
                        try:
                            await self._release_inbound_dedupe_key(msg)
                        except Exception:
                            # 脱尘后端的出水量不能通过让清理人员逃脱这个循环而缩小固定工作进程池。
                            logger.exception("[Manager] failed to release inbound dedupe key after worker error")
                finally:
                    try:
                        await cleanup_inbound_files(msg.files)
                    finally:
                        self.bus.inbound_task_done()

    @staticmethod
    def _inbound_dedupe_key(msg: InboundMessage) -> tuple[str, str, str, str] | None:
        metadata = msg.metadata or {}
        message_id = None
        for key in INBOUND_DEDUPE_METADATA_KEYS:
            value = metadata.get(key)
            if value:
                message_id = str(value)
                break
        if message_id is None:
            raw_message = metadata.get("raw_message")
            if isinstance(raw_message, Mapping):
                for key in INBOUND_DEDUPE_METADATA_KEYS:
                    value = raw_message.get(key)
                    if value:
                        message_id = str(value)
                        break
        if message_id is None:
            return None

        if msg.channel_name == "discord":
            # 消息ID是全球雪花 ``channel_id``
            # 是消息发布的地方，每个实例都认为同样的方式;
            # ``chat_id`` 取决于此例
            # 的会话跟踪(一个没有跟踪的会话回复
            # 被路由为孤儿). 直接消息没有盾。
            return ("discord", str(metadata.get("guild_id") or "dm"), str(metadata.get("channel_id") or msg.chat_id), message_id)

        # 失败时拒绝访问: 没有工作空间/团队/盾标识符，我们无法区
        # 分两个工作空间(e.g。 黑通道的ID不是全球独有的， 因
        # 此跳过去dupe 而不是冒着崩溃的风险工作空间的单独信息。
        # 两种倒回被后附后并被门门接上每一个更早的源被缺出，
        # 因此只能将"无键"变成一个键——永远不改变一个。
        # A conversation_id 不重复使用 a提供方自己再交付会降解
        # 为今天的无活字行为，永不倒塌出两个对话 chat_id 和 message_id
        # 留在tuple. conversation_id 被覆盖
        # DingTalk (组+ P2P );聊天范围提供方被反落到 chat_id.
        workspace_id = msg.workspace_id or metadata.get("workspace_id") or metadata.get("team_id") or metadata.get("guild_id") or metadata.get("aibotid") or metadata.get("conversation_id")
        if not workspace_id and msg.channel_name in CHAT_SCOPED_WORKSPACE_CHANNELS:
            workspace_id = msg.chat_id or None
        if not workspace_id:
            return None
        return (msg.channel_name, str(workspace_id), msg.chat_id, message_id)

    @staticmethod
    def _run_idempotency_key(msg: InboundMessage) -> str | None:
        """``Idempotency-Key`` for *msg*'s run, or ``None`` when it has no dedupe key."""
        key = ChannelManager._inbound_dedupe_key(msg)
        if key is None:
            return None
        digest = hashlib.sha256(json.dumps(list(key), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        return f"{_RUN_IDEMPOTENCY_KEY_PREFIX}{digest}"

    @staticmethod
    def _human_message_id(msg: InboundMessage) -> str | None:
        """Human message id stable across redeliveries of *msg*, or ``None`` when unkeyed."""
        idempotency_key = ChannelManager._run_idempotency_key(msg)
        return str(uuid.uuid5(_HUMAN_MESSAGE_ID_NAMESPACE, idempotency_key)) if idempotency_key else None

    async def _claim_inbound(self, msg: InboundMessage) -> bool:
        """Record *msg*'s dedupe key before the adapter's platform side effects.

        Installed as the bus's inbound claim. ``False`` means another delivery
        (a peer instance's session, an earlier redelivery) owns the message.
        Once recorded, ``msg.dedupe_claimed`` tells the worker not to record
        it again; the adapter copies the flag onto the message it publishes.
        """
        if self._inbound_dedupe_key(msg) is None:
            return True
        if await self._is_duplicate_inbound(msg):
            return False
        msg.dedupe_claimed = True
        return True

    async def _release_inbound_claim(self, msg: InboundMessage) -> None:
        """Undo ``_claim_inbound`` for a message the adapter never handed off."""
        if msg.dedupe_claimed:
            await self._release_inbound_dedupe_key(msg)

    async def _is_duplicate_inbound(self, msg: InboundMessage) -> bool:
        key = self._inbound_dedupe_key(msg)
        if key is None:
            return False

        # 委托给共享/ per- pod dedupe 商店。 商
        # 店拥有 TTL 拆迁和容量限制。 try_record
        # 返回 True 键已经存在 i.e。 这是重复的送出来。
        is_duplicate = await self._inbound_dedupe_store.try_record(key)
        if is_duplicate:
            logger.info(
                "[Manager] duplicate inbound ignored: channel=%s, chat_id=%s, message_id=%s",
                msg.channel_name,
                msg.chat_id,
                key[-1],
            )
        return is_duplicate

    async def _release_inbound_dedupe_key(self, msg: InboundMessage) -> None:
        """Drop a recorded dedupe key so a provider redelivery can be reprocessed.

        Called only on transient/unexpected handling failures: the key was
        recorded on receipt so retries arriving *while* the message is being
        handled are still deduped, but if handling fails we must not turn a
        recoverable error into a TTL-long black hole for the same message_id.
        Generic failure paths ask ``_keep_dedupe_key_after`` first; sites that
        know the Gateway rejected the run (busy thread, stale pin) release
        unconditionally.
        """
        key = self._inbound_dedupe_key(msg)
        if key is not None:
            await self._inbound_dedupe_store.release(key)

    @staticmethod
    def _keep_dedupe_key_after(msg: InboundMessage, exc: BaseException | None) -> bool:
        """Whether *msg*'s dedupe key must outlive a failed or cancelled handling.

        Runs are created with ``on_disconnect: continue``, so once the Gateway
        may have admitted this message's run, the run outlives the request and
        a provider redelivery must stay a duplicate: a second run would repeat
        the first one's side effects. The key is released, so the redelivery
        can retry, only while the manager still owns the outcome: before the
        run request leaves it, when the Gateway provably rejected the request
        (an HTTP status error, a connection that never opened), or after a
        terminal ``error`` frame ended the run. ``/wait`` confirms admission
        only with its final response, so a cancellation or a post-request
        transport failure while it is in flight counts as admitted rather than
        risking a duplicate run.
        """
        admission = _RUN_ADMISSION.get()
        if admission is None or not admission.requested or isinstance(exc, _RunFailedFrame):
            return False
        if admission.confirmed or isinstance(exc, (asyncio.CancelledError, *_RUN_REQUEST_REACHED_GATEWAY_ERRORS)):
            logger.info(
                "[Manager] keeping inbound dedupe key, the run may continue on the Gateway: channel=%s, chat_id=%s, cause=%s",
                msg.channel_name,
                msg.chat_id,
                type(exc).__name__ if exc is not None else "completed",
            )
            return True
        return False

    @staticmethod
    def _log_task_error(task: asyncio.Task) -> None:
        """Surface unhandled exceptions from background tasks."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error("[Manager] unhandled error in message task: %s", exc, exc_info=exc)

    async def _handle_message(self, msg: InboundMessage) -> None:
        try:
            with _run_admission_scope():
                await self._dispatch_message(msg)
        finally:
            await cleanup_inbound_files(msg.files)

    async def _dispatch_message(self, msg: InboundMessage) -> None:
        msg = _apply_effective_owner(msg)
        try:
            # 命令在下面处理，因为提供方适配器在管理器调度前
            # 会消耗绑定命令， _handle_command
            # () 将自己的录入门应用到管理器级命令中去。
            bound_identity_rejection = None
            if msg.msg_type != InboundMessageType.COMMAND:
                bound_identity_rejection = await self._get_bound_identity_rejection(msg)
            if bound_identity_rejection is not None:
                await self._reject_unbound_channel_message(msg, bound_identity_rejection=bound_identity_rejection)
                return

            if msg.msg_type == InboundMessageType.COMMAND:
                await self._handle_command(msg)
            else:
                await self._handle_chat(msg, bound_identity_checked=True)
        except InvalidChannelSessionConfigError as exc:
            logger.warning(
                "Invalid channel session config for %s (chat=%s): %s",
                msg.channel_name,
                msg.chat_id,
                exc,
            )
            await self._send_error(msg, str(exc))
        except SlashSkillCommandResolutionError as exc:
            logger.warning(
                "Slash skill command resolution failed for %s (chat=%s): %s",
                msg.channel_name,
                msg.chat_id,
                exc,
            )
            await self._send_error(msg, str(exc))
        except Exception as exc:
            logger.exception(
                "Error handling message from %s (chat=%s)",
                msg.channel_name,
                msg.chat_id,
            )
            # 瞬态/ 意外失败: 释放去dupe 键， 以便提供
            # 方重发送同一信件可以恢复， 而不是被丢弃去去去dupe
            # TTL -- -- 除非运行可能已经在执行中。
            # Stale /model 接取的入座失败在跑
            # 道创建站点处理，这些站点知道所使用的跑道选择。
            if not self._keep_dedupe_key_after(msg, exc):
                await self._release_inbound_dedupe_key(msg)
            await self._send_error(msg, "An internal error occurred. Please try again.")

    # -- 对话处理 --

    async def _get_bound_identity_rejection(self, msg: InboundMessage) -> _BoundIdentityRejection | None:
        """Return None when *msg* may proceed; otherwise return rejection routing hints.

        The returned object means the message lacks a verified bound identity.
        Its fields are intentionally limited to server-side values re-read from
        the connection repository, so rejection outbounds never trust a rejected
        inbound message's asserted connection metadata.
        """
        if not self._require_bound_identity:
            return None
        # 网络验证频道(GitHub)选择退出
        # ChannelRunPolicy.requires_bound_identity
        # =False。验证在 Webhook 路由从 HMAC,和"
        # 发音" SinopharmClaw 用户“绑定”在智能体's
        # config.yaml 所有权，不在频道连接表内——没有每个投标人
        # /connect handshake to perform.
        policy = CHANNEL_RUN_POLICY.get(msg.channel_name)
        if policy is not None and not policy.requires_bound_identity:
            return None
        if _auth_disabled_owner_user_id():
            return None

        has_connection = bool(msg.connection_id)
        has_owner = bool(msg.owner_user_id)
        if not (has_connection and has_owner):
            return _BoundIdentityRejection()
        if self._connection_repo is None:
            return _BoundIdentityRejection(message=BOUND_IDENTITY_UNAVAILABLE_MESSAGE)

        # 管理器是运行创建安全边界， 因此它自己不会信
        # 任可变 InboundMessage 身份字
        # 段。 在创建 SinopharmClaw 会话或运行前，
        # 重读提供方身份。 如果所宣称的身份不匹配，
        # 仅保留服务器侧连接字段作为出行路由提示。
        connection = await self._connection_repo.find_connection_by_external_identity(
            provider=msg.channel_name,
            external_account_id=msg.user_id,
            workspace_id=msg.workspace_id or None,
        )
        if connection is None:
            return _BoundIdentityRejection()

        connection_id = connection.get("id")
        owner_user_id = connection.get("owner_user_id")
        if connection_id == msg.connection_id and owner_user_id == msg.owner_user_id:
            return None
        return _BoundIdentityRejection(outbound_connection_id=connection_id, outbound_owner_user_id=owner_user_id)

    async def _reject_unbound_channel_message(
        self,
        msg: InboundMessage,
        *,
        bound_identity_rejection: _BoundIdentityRejection,
    ) -> None:
        logger.info(
            "[Manager] rejecting unbound channel message: channel=%s, chat_id=%s",
            msg.channel_name,
            msg.chat_id,
        )
        outbound = OutboundMessage(
            channel_name=msg.channel_name,
            chat_id=msg.chat_id,
            thread_id="",
            text=bound_identity_rejection.message,
            thread_ts=msg.thread_ts,
            connection_id=bound_identity_rejection.outbound_connection_id,
            owner_user_id=bound_identity_rejection.outbound_owner_user_id,
            metadata=_slim_metadata(msg.metadata),
        )
        await self.bus.publish_outbound(outbound)

    async def _lookup_thread_id(self, msg: InboundMessage) -> str | None:
        return await lookup_thread_id(msg, repo=self._connection_repo, store=self.store)

    async def _store_thread_id(self, msg: InboundMessage, thread_id: str) -> None:
        if msg.connection_id and msg.owner_user_id and self._connection_repo is not None:
            await self._connection_repo.set_thread_id(
                connection_id=msg.connection_id,
                owner_user_id=msg.owner_user_id,
                provider=msg.channel_name,
                external_conversation_id=msg.chat_id,
                external_topic_id=msg.topic_id,
                thread_id=thread_id,
            )
            return

        await self.store.set_thread_id(
            msg.channel_name,
            msg.chat_id,
            thread_id,
            topic_id=msg.topic_id,
            user_id=msg.user_id,
        )

    async def _claim_thread_id(self, msg: InboundMessage, thread_id: str) -> str:
        """Bind *msg*'s conversation to *thread_id* unless bound already; return the bound thread."""
        if msg.connection_id and msg.owner_user_id and self._connection_repo is not None:
            return await self._connection_repo.claim_thread_id(
                connection_id=msg.connection_id,
                owner_user_id=msg.owner_user_id,
                provider=msg.channel_name,
                external_conversation_id=msg.chat_id,
                external_topic_id=msg.topic_id,
                thread_id=thread_id,
            )
        return await self.store.claim_thread_id(msg.channel_name, msg.chat_id, thread_id, topic_id=msg.topic_id, user_id=msg.user_id)

    def _remember_thread_agent(self, thread_id: str, agent_name: str | None) -> None:
        if len(self._thread_agent_names) > IN_PROCESS_CACHE_MAX_ENTRIES:
            self._thread_agent_names.clear()
        self._thread_agent_names[thread_id] = agent_name

    async def _load_thread_agent(self, client, msg: InboundMessage, thread_id: str) -> str | None:
        """Load an explicit channel agent selection from durable thread metadata."""
        if thread_id in self._thread_agent_names:
            return self._thread_agent_names[thread_id]

        get_kwargs: dict[str, Any] = {}
        if owner_headers := _owner_headers(msg):
            get_kwargs["headers"] = owner_headers
        thread = await client.threads.get(thread_id, **get_kwargs)
        metadata = thread.get("metadata") if isinstance(thread, Mapping) else None
        raw_agent_name = metadata.get(CHANNEL_AGENT_METADATA_KEY) if isinstance(metadata, Mapping) else None
        agent_name: str | None = None
        if isinstance(raw_agent_name, str) and raw_agent_name.strip():
            if raw_agent_name.strip().lower() == DEFAULT_ASSISTANT_ID:
                agent_name = DEFAULT_ASSISTANT_ID
            else:
                try:
                    agent_name = _normalize_custom_agent_name(raw_agent_name)
                except InvalidChannelSessionConfigError as exc:
                    raise InvalidChannelSessionConfigError("This conversation has an invalid stored agent selection. Use /agent use <name> to start a valid conversation.") from exc
        self._remember_thread_agent(thread_id, agent_name)
        return agent_name

    def _remember_thread_model(self, thread_id: str, model_name: str | None) -> None:
        self._model_cache_generation += 1
        if len(self._thread_model_names) > IN_PROCESS_CACHE_MAX_ENTRIES:
            self._thread_model_names.clear()
        self._thread_model_names[thread_id] = model_name

    async def _load_thread_model(self, client, msg: InboundMessage, thread_id: str) -> str | None:
        """Load an explicit /model pin from durable thread metadata.

        Reading is deliberately lenient: a stale pin (a model later removed
        from the configured allowlist) is left in place and rejected at run
        admission, where the run-creation paths route the failure to
        ``_stale_pin_recovery`` so the user gets an actionable reply instead
        of the generic fallback. Anything that is not a non-empty string reads
        as "no pin".

        The ``threads.get`` deliberately runs *outside* ``_model_pin_lock``:
        one slow GET must not serialize every conversation's preload and every
        ``/model`` write process-wide. Writes are the deliberate exception:
        ``/model`` writes and stale-pin resets hold the lock across the durable
        ``threads.update`` itself (see ``_persist_model_pin``), so the durable
        write and the cache publication stay atomic against a cold load's
        older snapshot — and the post-GET re-check below then sees the fresh
        value, so the older snapshot loses.
        """
        if thread_id in self._thread_model_names:
            return self._thread_model_names[thread_id]

        get_kwargs: dict[str, Any] = {}
        if owner_headers := _owner_headers(msg):
            get_kwargs["headers"] = owner_headers
        for attempt in (0, 1):
            generation = self._model_cache_generation
            thread = await client.threads.get(thread_id, **get_kwargs)
            metadata = thread.get("metadata") if isinstance(thread, Mapping) else None
            raw_model_name = metadata.get(CHANNEL_MODEL_METADATA_KEY) if isinstance(metadata, Mapping) else None
            model_name = raw_model_name.strip() if isinstance(raw_model_name, str) and raw_model_name.strip() else None

            async with self._model_pin_lock:
                # A /model 写着在 GET
                # 飞行中已经公布在锁下时所犯。
                # 它的价值胜过这个更古老的快照。
                if thread_id in self._thread_model_names:
                    return self._thread_model_names[thread_id]
                if attempt == 0 and generation != self._model_cache_generation:
                    # 写出或被清压的驱逐在 GET 出行
                    # 时着陆——缓存入行可能在写出后被拆出，
                    # 因此上面的内切重检无法看到。
                    # shapt可能已经被 state; 一
                    # 次反省，而不是在承诺的选择上发表。
                    continue
                self._remember_thread_model(thread_id, model_name)
                return model_name

    async def _persist_model_pin(
        self,
        client,
        msg: InboundMessage,
        thread_id: str,
        model_name: str | None,
        failure_reply: str,
    ) -> str | None:
        """Persist (or, with ``None``, clear) the ``/model`` pin.

        Returns ``failure_reply`` when the thread update fails so callers can
        return it verbatim; returns ``None`` on success. Callers hold
        ``_model_pin_lock`` so the durable write and the cache publication
        stay atomic against a cold load's older ``threads.get`` snapshot.
        """
        update_kwargs: dict[str, Any] = {"metadata": {CHANNEL_MODEL_METADATA_KEY: model_name}}
        if owner_headers := _owner_headers(msg):
            update_kwargs["headers"] = owner_headers
        try:
            await client.threads.update(thread_id, **update_kwargs)
        except Exception:
            logger.exception(
                "[Manager] failed to persist model pin (model_name=%s) for thread_id=%s",
                model_name,
                thread_id,
            )
            return failure_reply
        return None

    async def _resolve_configured_model_name(
        self,
        client,
        msg: InboundMessage,
        thread_id: str | None,
    ) -> tuple[str | None, str | None]:
        """Resolve the model the next run would use without a ``/model`` pin.

        Returns ``(model_name, source)`` with source ``"session"`` (a session
        config layer carried the model) or ``"agent"`` (a custom agent's
        configured ``model`` applies as the runtime fallback). The layer
        merge reuses the exact ``_merge_dicts`` shapes of
        ``_resolve_run_params`` (a later layer replaces a nested carrier
        wholesale), and ``_select_carried_model_name`` is the single
        definition of which carrier wins — no third replication of the
        Gateway precedence. When no layer carries a model, the fallback
        mirrors the agent factory's ``_resolve_model_name(requested or
        agent_model_name)``: the effective agent is resolved from the same
        merged carriers the run would use (explicit message/thread choice,
        then carrier ``agent_name``, then session ``assistant_id``), and its
        configured ``model`` is the next run's model.
        """
        channel_layer, user_layer = self._resolve_session_layer(msg)
        merged_config = _merge_dicts(
            DEFAULT_RUN_CONFIG,
            self._default_session.get("config"),
            channel_layer.get("config"),
            user_layer.get("config"),
        )
        merged_context = _merge_dicts(
            DEFAULT_RUN_CONTEXT,
            self._default_session.get("context"),
            channel_layer.get("context"),
            user_layer.get("context"),
        )
        carried = _select_carried_model_name(merged_config, merged_context)
        if carried:
            return carried, "session"

        thread_assistant_id: str | None = None
        if thread_id:
            try:
                thread_assistant_id = await self._load_thread_agent(client, msg, thread_id)
            except Exception:
                logger.warning(
                    "[Manager] failed to load thread agent for /model status (thread_id=%s)",
                    thread_id,
                    exc_info=True,
                )
        # 解决运行路径和运行路径运行时的有效方式智能体，将:每个
        # 航母 ``_apply_explicit_agent_choice``
        # 都有一个明确的按信息或线条标注的选
        # 择。否则合并后航母 ``agent_name`` 获胜，
        # 因为运行路径只默认 * 助理生成的名称进入上层上下文
        # 与 ``setdefault``;否则，会话层 ``assistant_id``
        # applies.
        agent_name: str | None = None
        explicit_assistant = self._resolve_message_assistant_id(msg) or thread_assistant_id
        if explicit_assistant is not None:
            if explicit_assistant != DEFAULT_ASSISTANT_ID:
                agent_name = explicit_assistant
        else:
            agent_name = _select_carried_agent_name(merged_config, merged_context)
            if agent_name is None:
                assistant_id = self._resolve_assistant_id(
                    message_assistant_id=None,
                    thread_assistant_id=None,
                    user_layer=user_layer,
                    channel_layer=channel_layer,
                )
                if assistant_id != DEFAULT_ASSISTANT_ID:
                    agent_name = assistant_id
        if agent_name:
            try:
                agent_config = await asyncio.to_thread(
                    load_agent_config,
                    _normalize_custom_agent_name(agent_name),
                    user_id=_channel_storage_user_id(msg),
                )
            except Exception:
                logger.warning(
                    "[Manager] failed to load agent config %r for /model status",
                    agent_name,
                    exc_info=True,
                )
            else:
                agent_model = agent_config.model if agent_config else None
                if isinstance(agent_model, str) and agent_model.strip():
                    return agent_model.strip(), "agent"
        return None, None

    async def _create_thread(
        self,
        client,
        msg: InboundMessage,
        *,
        agent_name: str | None = None,
    ) -> str:
        """Create a new thread through Gateway and rebind the conversation to it (``/new``)."""
        thread_id, _ = await self._create_gateway_thread(client, msg, agent_name=agent_name)
        await self._store_thread_id(msg, thread_id)
        self._remember_thread_agent(thread_id, agent_name)
        logger.info("[Manager] new thread created through Gateway: thread_id=%s for chat_id=%s topic_id=%s", thread_id, msg.chat_id, msg.topic_id)
        return thread_id

    async def _create_first_thread(self, client, msg: InboundMessage) -> tuple[str, bool]:
        """Create the conversation's first thread unless another instance bound one first.

        Returns ``(thread_id, created)``. Two instances that both missed the
        lookup each create a Gateway thread; the binding is claimed
        insert-if-absent, so the loser adopts the winner's thread (and deletes
        the one it created, which nothing references) instead of overwriting
        the binding and splitting the conversation.
        """
        thread_id, minted = await self._create_gateway_thread(client, msg)
        bound = await self._claim_thread_id(msg, thread_id)
        if bound != thread_id:
            logger.info(
                "[Manager] chat_id=%s topic_id=%s was bound to thread_id=%s concurrently; adopting it instead of thread_id=%s",
                msg.chat_id,
                msg.topic_id,
                bound,
                thread_id,
            )
            if minted:
                await self._delete_unbound_thread(client, msg, thread_id)
            return bound, False
        self._remember_thread_agent(thread_id, None)
        logger.info("[Manager] new thread created through Gateway: thread_id=%s for chat_id=%s topic_id=%s", thread_id, msg.chat_id, msg.topic_id)
        return thread_id, True

    async def _delete_unbound_thread(self, client, msg: InboundMessage, thread_id: str) -> None:
        delete_kwargs: dict[str, Any] = {}
        if owner_headers := _owner_headers(msg):
            delete_kwargs["headers"] = owner_headers
        try:
            await client.threads.delete(thread_id, **delete_kwargs)
        except Exception:
            logger.warning("[Manager] failed to delete thread_id=%s after losing the conversation binding; it stays empty", thread_id, exc_info=True)

    async def _create_gateway_thread(
        self,
        client,
        msg: InboundMessage,
        *,
        agent_name: str | None = None,
    ) -> tuple[str, bool]:
        """Create a thread through Gateway; ``(thread_id, minted)``.

        ``minted`` is False for a channel-supplied preferred id: ``POST
        /threads`` returns an existing thread for it, which may hold history
        and must never be deleted as a lost first-binding race.
        """
        metadata = _thread_channel_metadata(msg)
        if agent_name is not None:
            metadata[CHANNEL_AGENT_METADATA_KEY] = agent_name
            # 网页会话搜索只返回元数据。保存
            # pathOfThread
            # 使用的规范键，在浏览器打开该消
            # 息会话时可复用同一自定义智能
            # 体。主智能体使用常规会话路由。
            if agent_name != DEFAULT_ASSISTANT_ID:
                metadata[THREAD_AGENT_METADATA_KEY] = agent_name
        owner_headers = _owner_headers(msg)
        # 有些渠道(主要是 GitHub )提供一种决定性偏好会话id
        # so 仓库， PR /issual number) 总是
        # 在同一处 LangGraph 上着陆会话，即使在商店被擦后
        # 也是如此。 缺席时，网关薄荷会像以前一样随机地喷出一个ID.
        meta = msg.metadata if isinstance(msg.metadata, dict) else {}
        preferred_thread_id = meta.get("preferred_thread_id")
        create_kwargs: dict[str, Any] = {"metadata": metadata}
        if isinstance(preferred_thread_id, str) and preferred_thread_id:
            create_kwargs["thread_id"] = preferred_thread_id
        if owner_headers:
            create_kwargs["headers"] = owner_headers
        try:
            thread = await client.threads.create(**create_kwargs)
        except ConflictError as exc:
            # True 种族: 2 Webhook 为同一项目提供货
            # 物(仓库，数量)在相同毫秒内着陆 preferred_thread_id。
            # 该词网关 ``POST /threads``
            # 路径是幂等,顺序读取(它返回了当前记录),因此
            # 这个分支只为真正的同时产生的冲突放火，而这种冲突是基础
            # 存储为409。
            #
            # 将恢复范围缩小到 ConflictError:其他任
            # 何例外(短暂 DB 出局，网络出错,5xx),也曾在
            # 此登陆，并默地将 ``preferred_thread_id``
            # 写入商店，将后来 Webhook 映
            # 射到从未创建的会话a-每一次后跑会永远404去而无。
            # 重试路径，这些非冲突失败现在被传播，所以调用方会干净地失败。
            if not (isinstance(preferred_thread_id, str) and preferred_thread_id):
                # 没有首选身份证明，我们就无法确定能否恢复。
                raise
            # 校验赛跑写入目标在我们缓存绘图之前是否确
            # 实存在。如果 ConflictError
            # 火烧了 threads.get 也拒绝，
            # 下面的商店状态不一我们看清故障而不是下
            # 毒绘制未来每一次关于这个议题的投递PR.
            try:
                get_kwargs: dict[str, Any] = {}
                if owner_headers:
                    get_kwargs["headers"] = owner_headers
                await client.threads.get(preferred_thread_id, **get_kwargs)
            except Exception as verify_exc:
                logger.warning(
                    "[Manager] threads.create raced on preferred_thread_id=%s (%s) but follow-up threads.get failed (%s); not caching the mapping",
                    preferred_thread_id,
                    exc.__class__.__name__,
                    verify_exc.__class__.__name__,
                )
                raise
            logger.info(
                "[Manager] threads.create raced on preferred_thread_id=%s (%s); reusing the deterministic id",
                preferred_thread_id,
                exc.__class__.__name__,
            )
            return preferred_thread_id, False
        return thread["thread_id"], "thread_id" not in create_kwargs

    async def _get_or_create_thread(self, client, msg: InboundMessage) -> tuple[str, bool]:
        """Return ``(thread_id, created)``, creating a thread only if needed.

        Each inbound message is dispatched on its own task, so two messages that
        arrive close together for the same chat would both look up a missing
        thread and then both create one — the second store silently overwrites
        the first, orphaning a Gateway thread and splitting the conversation.
        Serialize the create path per conversation and re-check inside the lock
        so only the first message creates a thread and the rest reuse it; across
        instances the binding claim in ``_create_first_thread`` converges them.
        """
        thread_id = await self._lookup_thread_id(msg)
        if thread_id:
            return thread_id, False

        key = (msg.channel_name, msg.chat_id, msg.topic_id)
        async with self._thread_create_locks.hold(key):
            # 同一聊天的同步消息在我们等
            # 待锁时可能已经创建了会话。
            thread_id = await self._lookup_thread_id(msg)
            if thread_id:
                return thread_id, False
            return await self._create_first_thread(client, msg)

    async def _update_thread_channel_metadata(self, client, msg: InboundMessage, thread_id: str) -> None:
        """Best-effort source metadata backfill for existing IM-created threads."""
        # 提供/聊天/专题的元数据是恒定的会话，因此
        # 每个管理人员一生中成功一次回填就够了——在
        # 以后的每封入境信息上省略冗余 PATCH.
        if thread_id in self._channel_metadata_synced:
            return
        update_kwargs: dict[str, Any] = {"metadata": _thread_channel_metadata(msg)}
        if owner_headers := _owner_headers(msg):
            update_kwargs["headers"] = owner_headers
        try:
            await client.threads.update(thread_id, **update_kwargs)
        except Exception:
            logger.debug("[Manager] failed to update channel metadata for thread_id=%s", thread_id, exc_info=True)
            return
        if len(self._channel_metadata_synced) > IN_PROCESS_CACHE_MAX_ENTRIES:
            self._channel_metadata_synced.clear()
        self._channel_metadata_synced.add(thread_id)

    async def admit_webhook(self, msg: InboundMessage) -> None:
        """通过原有身份检查和运行幂等键接纳持久回调。"""
        if msg.channel_name != "github" or msg.msg_type != InboundMessageType.CHAT or self._run_idempotency_key(msg) is None:
            raise ValueError("Invalid durable channel webhook")
        await self._handle_chat(_apply_effective_owner(msg), durable_webhook=True)

    async def _handle_chat(
        self,
        msg: InboundMessage,
        extra_context: dict[str, Any] | None = None,
        *,
        bound_identity_checked: bool = False,
        durable_webhook: bool = False,
    ) -> None:
        # 正常的入门路径已经运行了在 _handle_message() 或 _handle_command() 中的极限身份检查。 请保留此默认值 False,
        # 直接调用方和未来的内部路径仍然失败时拒绝访问。
        bound_identity_rejection = None if bound_identity_checked else await self._get_bound_identity_rejection(msg)
        if bound_identity_rejection is not None:
            await self._reject_unbound_channel_message(msg, bound_identity_rejection=bound_identity_rejection)
            return

        client = self._get_client()
        storage_user_id = _channel_storage_user_id(msg)

        # 查取现有的 SinopharmClaw 会话，如果这是聊天的第
        # 一个消息，则创建一个。 topic_id 可能是
        # None e.g. Telegram私人聊天——商店通过
        # 使用"通道: chat_id "键处理，没有话题后缀。
        thread_id, created = await self._get_or_create_thread(client, msg)
        if not created:
            logger.info("[Manager] reusing thread: thread_id=%s for topic_id=%s", thread_id, msg.topic_id)
            await self._update_thread_channel_metadata(client, msg, thread_id)
            await self._load_thread_agent(client, msg, thread_id)
            try:
                await self._load_thread_model(client, msg, thread_id)
            except Exception:
                # 瞬态 threads.get 出故障时，不得
                # 将普通聊天信息变成通类错误回执:故障时没有
                # 被缓存，因此被接取的针会被卸下并被重试接取。
                logger.warning(
                    "[Manager] failed to preload model pin for thread_id=%s; continuing without it",
                    thread_id,
                    exc_info=True,
                )

        serial_state, queued = self._begin_serialized_thread_run(
            channel_name=msg.channel_name,
            thread_id=thread_id,
        )
        serial_lock_acquired = False
        try:
            if queued:
                await self._publish_progress_update(
                    msg,
                    thread_id,
                    "Queued behind another request in this conversation. I’ll start working on this as soon as it finishes.",
                )
            if serial_state is not None:
                await serial_state.lock.acquire()
                serial_lock_acquired = True
            if queued:
                await self._publish_progress_update(msg, thread_id, "thinking...")
            await self._handle_chat_on_thread(
                client,
                msg,
                thread_id,
                extra_context=extra_context,
                storage_user_id=storage_user_id,
                durable_webhook=durable_webhook,
            )
        finally:
            self._finish_serialized_thread_run(
                channel_name=msg.channel_name,
                thread_id=thread_id,
                state=serial_state,
                lock_acquired=serial_lock_acquired,
            )

    async def _handle_chat_on_thread(
        self,
        client,
        msg: InboundMessage,
        thread_id: str,
        *,
        extra_context: dict[str, Any] | None = None,
        storage_user_id: str | None = None,
        durable_webhook: bool = False,
    ) -> None:
        if storage_user_id is None:
            storage_user_id = _channel_storage_user_id(msg)
        # 附件下载可能改写消息文本，先用原始消息计算幂等键和消息编号。
        idempotency_key = self._run_idempotency_key(msg)
        human_message_id = self._human_message_id(msg)

        assistant_id, run_config, run_context = self._resolve_run_params(msg, thread_id)
        # 记录提交瞬间选择的模型。旧请求迟到的拒绝结果不能清除用户随后指定的新模型。
        pinned_model_value = run_context.get("model_name")
        expected_pin = pinned_model_value.strip() if isinstance(pinned_model_value, str) and pinned_model_value.strip() else None

        # 按通道注册表注入运行凭据和回调处理策略。
        policy = await self._apply_channel_policy(msg, run_context)

        # 如果输入信件包含文件附件，则让信道实现(下載)
        # 并更新 msg.text 以包含沙箱文件路径。
        # 这可以下游模型通过路径访问用户上载的文件。
        # 不支持文件下载的通道将简单地返回原始消息。
        if msg.files:
            from .service import get_channel_service

            service = get_channel_service()
            channel = service.get_channel(msg.channel_name) if service else None
            logger.info("[Manager] preparing receive file context for %d attachments", len(msg.files))
            msg = await channel.receive_file(msg, thread_id, user_id=storage_user_id) if channel else msg
        if extra_context:
            run_context.update(extra_context)

        original_text = msg.text
        uploaded = await _ingest_inbound_files(thread_id, msg, user_id=storage_user_id)
        human_message = _human_input_message_with_channel_response(msg.text, metadata=msg.metadata, original_content=original_text, files=uploaded or None, message_id=human_message_id)

        if self._channel_supports_streaming(msg.channel_name):
            await self._handle_streaming_chat(
                client,
                msg,
                thread_id,
                assistant_id,
                run_config,
                run_context,
                human_message,
                storage_user_id=storage_user_id,
                idempotency_key=idempotency_key,
            )
            return

        run_kwargs: dict[str, Any] = {
            "input": {"messages": [human_message]},
            "config": run_config,
            "context": run_context,
            "multitask_strategy": "reject",
        }
        _apply_run_origin(run_kwargs, msg)
        if request_headers := _run_request_headers(msg, idempotency_key):
            run_kwargs["headers"] = request_headers

        if policy is not None and policy.fire_and_forget:
            # GitHub 等通道在沙箱内自行回复。这里只等待任务被接纳，避免长任务阻塞入站循环。
            # 同一会话忙碌时创建请求仍会同步返回冲突，交给上层重试。
            logger.info(
                "[Manager] invoking runs.create(thread_id=%s, text_len=%d) [fire_and_forget]",
                thread_id,
                len(msg.text or ""),
            )
            _note_run_requested()
            try:
                # 抓取返回值为新值( 问题 #4121 第 2 段):
                # 包含 ``run_id``,下面的后续监视器需要订阅
                # 此行的 StreamBridge 溪流。当
                # ``buffer_followups_on_busy`` 关闭
                # 时，它的行为与前行的 ``await`` 完全相同。
                result = await client.runs.create(thread_id, assistant_id, **run_kwargs)
            except Exception as exc:
                if _is_admitted_run_conflict(exc):
                    # 早点交货，结果会公布
                    _note_run_confirmed()
                    logger.info("[Manager] run already admitted for this message: thread_id=%s (%s)", thread_id, exc)
                    return
                if _is_thread_busy_error(exc):
                    logger.warning("[Manager] thread busy (concurrent run rejected): thread_id=%s", thread_id)
                    if durable_webhook:
                        # 收件箱保留该回调，等会话空闲后重新提交。
                        raise
                    if policy.buffer_followups_on_busy:
                        self._buffer_followup(thread_id, msg)
                    else:
                        # 被像一般的处理器一样吞没的不是: 释放钥
                        # 匙，这样提供方的再交付就可以在会话自由
                        # 后重新试取，而不是被丢去去去除 TTL.
                        await self._release_inbound_dedupe_key(msg)
                    await self._send_error(msg, THREAD_BUSY_MESSAGE)
                    return
                if recovery := await self._stale_pin_recovery(msg, exc, expected_pin=expected_pin, thread_id=thread_id):
                    await self._send_error(msg, recovery.text)
                    await self._release_inbound_dedupe_key(msg)
                    return
                raise
            _note_run_confirmed()
            # 重送会得到一个已经完成的跑回。它的流
            # 可能已经消失，所以只有活跑才值得观看。
            status = result.get("status") if isinstance(result, dict) else None
            if not durable_webhook and policy.buffer_followups_on_busy and (status is None or status in _LIVE_RUN_STATUSES):
                self._maybe_spawn_followup_watcher(thread_id, result, msg)
            return

        # 现在: ``runs.create`` 以上有没有 ``on_disconnect`` 参数。
        run_kwargs["on_disconnect"] = CHANNEL_RUN_ON_DISCONNECT
        logger.info("[Manager] invoking runs.wait(thread_id=%s, text_len=%d)", thread_id, len(msg.text or ""))
        _note_run_requested()
        try:
            result = await client.runs.wait(
                thread_id,
                assistant_id,
                **run_kwargs,
            )
        except Exception as exc:
            if _is_admitted_run_conflict(exc):
                _note_run_confirmed()
                logger.info("[Manager] run already admitted for this message: thread_id=%s (%s)", thread_id, exc)
                await self._send_error(msg, ALREADY_ADMITTED_MESSAGE)
                return
            if _is_thread_busy_error(exc):
                logger.warning("[Manager] thread busy (concurrent run rejected): thread_id=%s", thread_id)
                # 与上面的"火与忘"分支相同的原因:这个错误
                # 是在这里处理的而不是重新提出，所以明确释放。
                await self._release_inbound_dedupe_key(msg)
                await self._send_error(msg, THREAD_BUSY_MESSAGE)
                return
            if step_limit_text := _step_limit_text(exc):
                logger.warning("[Manager] run stopped at its step limit: thread_id=%s", thread_id)
                await self._send_error(msg, step_limit_text)
                # 运行结束， 如在终端错误框架之后: 仅
                # 在回复后释放密钥， 因此重递不能超过它。
                await self._release_inbound_dedupe_key(msg)
                return
            if recovery := await self._stale_pin_recovery(msg, exc, expected_pin=expected_pin, thread_id=thread_id):
                await self._release_inbound_dedupe_key(msg)
                await self._send_error(msg, recovery.text)
                return
            raise
        _note_run_confirmed()

        if _is_run_status_result(result):
            # 第一次交货时被允许的重送
            if result["status"] in _LIVE_RUN_STATUSES:
                logger.info("[Manager] run already admitted for this message is still %s: thread_id=%s", result["status"], thread_id)
                await self._send_error(msg, ALREADY_ADMITTED_MESSAGE)
                return
            result = await self._admitted_turn(client, msg, thread_id) or result

        response_text = _extract_response_text(result)
        pending_clarification = _has_current_turn_clarification(result)
        artifacts = _extract_artifacts(result)

        logger.info(
            "[Manager] agent response received: thread_id=%s, response_len=%d, artifacts=%d",
            thread_id,
            len(response_text) if response_text else 0,
            len(artifacts),
        )

        # 重新使用存储器所有者缓存在_handle_chat上，所以上传和
        # 产物交付总是会解决到同一个桶上，即使一个未来
        # channel.receive_file 返回了重写 InboundMessage.
        response_text, attachments = await asyncio.to_thread(_prepare_artifact_delivery, thread_id, response_text, artifacts, user_id=storage_user_id)

        if not response_text:
            if attachments:
                response_text = _format_artifact_text([a.virtual_path for a in attachments])
            else:
                response_text = "(No response from agent)"

        outbound = OutboundMessage(
            channel_name=msg.channel_name,
            chat_id=msg.chat_id,
            thread_id=thread_id,
            text=response_text,
            artifacts=artifacts,
            attachments=attachments,
            thread_ts=msg.thread_ts,
            connection_id=msg.connection_id,
            owner_user_id=msg.owner_user_id,
            metadata=_response_metadata_with_clarification(result, msg.metadata, pending_clarification=pending_clarification),
        )
        logger.info("[Manager] publishing outbound message to bus: channel=%s, chat_id=%s", msg.channel_name, msg.chat_id)
        await self.bus.publish_outbound(outbound)

    async def _admitted_turn(self, client, msg: InboundMessage, thread_id: str) -> dict[str, Any] | None:
        """This message's turn from the thread's durable state, for a reused run.

        A reused run's ``/wait`` answer carries no state, and its replayed
        stream may be gone (``gap``). The keyed human message id locates the
        turn the admitted run answered, even when later runs followed it.
        """
        message_id = self._human_message_id(msg)
        if message_id is None:
            return None
        get_kwargs: dict[str, Any] = {}
        if owner_headers := _owner_headers(msg):
            get_kwargs["headers"] = owner_headers
        try:
            state = await client.threads.get_state(thread_id, **get_kwargs)
        except Exception:
            logger.warning("[Manager] failed to read thread state for an admitted run: thread_id=%s", thread_id, exc_info=True)
            return None
        return _turn_of_message(state.get("values") if isinstance(state, dict) else None, message_id)

    async def _handle_streaming_chat(
        self,
        client,
        msg: InboundMessage,
        thread_id: str,
        assistant_id: str,
        run_config: dict[str, Any],
        run_context: dict[str, Any],
        human_message: dict[str, Any],
        storage_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        logger.info("[Manager] invoking runs.stream(thread_id=%s, text_len=%d)", thread_id, len(msg.text or ""))

        last_values: dict[str, Any] | list | None = None
        streamed_buffers: dict[str, str] = {}
        current_message_id: str | None = None
        latest_text = ""
        last_published_text = ""
        last_published_len = 0
        last_publish_at = 0.0
        stream_error: BaseException | None = None
        step_limit_text: str | None = None
        replay_gap = False
        pin_recovery_text: str | None = None
        pinned_model_value = run_context.get("model_name")
        expected_pin = pinned_model_value.strip() if isinstance(pinned_model_value, str) and pinned_model_value.strip() else None
        stream_kwargs: dict[str, Any] = {
            "input": {"messages": [human_message]},
            "config": run_config,
            "context": run_context,
            "stream_mode": list(STREAM_MODES),
            "multitask_strategy": "reject",
            "on_disconnect": CHANNEL_RUN_ON_DISCONNECT,
        }
        _apply_run_origin(stream_kwargs, msg)
        if request_headers := _run_request_headers(msg, idempotency_key):
            stream_kwargs["headers"] = request_headers

        _note_run_requested()
        try:
            async for chunk in client.runs.stream(
                thread_id,
                assistant_id,
                **stream_kwargs,
            ):
                # 任何框架都证明网关承认了这次跑步。
                _note_run_confirmed()
                event = getattr(chunk, "event", "")
                data = getattr(chunk, "data", None)

                if event in MESSAGE_STREAM_EVENTS:
                    accumulated_text, current_message_id = _accumulate_stream_text(streamed_buffers, current_message_id, data)
                    if accumulated_text:
                        latest_text = accumulated_text
                elif event == "error":
                    error_data = data if isinstance(data, dict) else {}
                    logger.warning(
                        "[Manager] stream error frame: thread_id=%s, error=%s: %s",
                        thread_id,
                        error_data.get("name", "Error"),
                        error_data.get("message", "unknown"),
                    )
                    # v1 SDK 将后端错误作为帧而不是例外来输出。
                    # 继续排出溪流并使用已存在的故障路径。
                    stream_error = _RunFailedFrame("Agent run failed.")
                    step_limit_text = _step_limit_text(error_data)
                elif event == "gap":
                    # 重复运行，其事件不再可以重播。
                    replay_gap = True
                elif event == "values" and isinstance(data, (dict, list)):
                    last_values = data
                    # 澄清文本仅出现在数值快照;
                    # 发布后用户即可看到中流问题。
                    if _has_current_turn_clarification(data):
                        clarification_text = _extract_response_text(data)
                        if clarification_text and clarification_text != latest_text:
                            latest_text = clarification_text

                if not latest_text or latest_text == last_published_text:
                    continue

                now = time.monotonic()
                new_chars = len(latest_text) - last_published_len
                # OR 逻辑:间隔相去 OR 时写回已积累足够多的字符
                if last_published_text:
                    if now - last_publish_at < STREAM_UPDATE_MIN_INTERVAL_SECONDS and new_chars < STREAM_UPDATE_MIN_CHARS:
                        continue

                display_text = latest_text + " ▉"
                await self.bus.publish_outbound(
                    OutboundMessage(
                        channel_name=msg.channel_name,
                        chat_id=msg.chat_id,
                        thread_id=thread_id,
                        text=display_text,
                        is_final=False,
                        thread_ts=msg.thread_ts,
                        connection_id=msg.connection_id,
                        owner_user_id=msg.owner_user_id,
                        metadata=_response_metadata(msg.metadata),
                    )
                )
                last_published_text = latest_text
                last_published_len = len(latest_text)
                last_publish_at = now
        except Exception as exc:
            stream_error = exc
            if _is_admitted_run_conflict(exc):
                _note_run_confirmed()
                logger.info("[Manager] run already admitted for this message: thread_id=%s (%s)", thread_id, exc)
            elif _is_thread_busy_error(exc):
                logger.warning("[Manager] thread busy (concurrent run rejected): thread_id=%s", thread_id)
            else:
                logger.exception("[Manager] streaming error: thread_id=%s", thread_id)
                # start_run 在任何 SSE 响应之前，这里有
                # 400个表面，因此 Stale-pin恢复必须在这条
                # 路径上运行——_handle_message的通用处理
                # 器从不看到流出故障，文本作为最后块中唯一的最终出局。
                pin_recovery = await self._stale_pin_recovery(msg, exc, expected_pin=expected_pin, thread_id=thread_id)
                pin_recovery_text = pin_recovery.text if pin_recovery else None
        finally:
            if replay_gap and last_values is None and not latest_text and stream_error is None:
                last_values = await self._admitted_turn(client, msg, thread_id)
            result = last_values if last_values is not None else {"messages": [{"type": "ai", "content": latest_text}]}
            response_text = _extract_response_text(result)
            pending_clarification = _has_current_turn_clarification(result)
            artifacts = _extract_artifacts(result)
            # 重新使用存储所有者通过_handle_chat解决，所以产物
            # 的交付与上传桶相匹配，我们避免在流出-错误路径上重跑
            # _safe_user_id_for_run(及其可能的文件系统触摸).
            response_text, attachments = await asyncio.to_thread(_prepare_artifact_delivery, thread_id, response_text, artifacts, user_id=storage_user_id)
            if step_limit_text:
                # 最后一段文字是任务中段的叙述:说跑道停止
                # 了，以代替通俗的失败，所以用户知道要继续。
                response_text = f"{response_text}\n\n{step_limit_text}" if response_text else step_limit_text

            if not response_text:
                if attachments:
                    response_text = _format_artifact_text([attachment.virtual_path for attachment in attachments])
                elif stream_error:
                    if _is_admitted_run_conflict(stream_error):
                        response_text = ALREADY_ADMITTED_MESSAGE
                    elif _is_thread_busy_error(stream_error):
                        response_text = THREAD_BUSY_MESSAGE
                    else:
                        response_text = pin_recovery_text or "An error occurred while processing your request. Please try again."
                else:
                    response_text = latest_text or "(No response from agent)"

            logger.info(
                "[Manager] streaming response completed: thread_id=%s, response_len=%d, artifacts=%d, error=%s",
                thread_id,
                len(response_text),
                len(artifacts),
                stream_error,
            )
            await self.bus.publish_outbound(
                OutboundMessage(
                    channel_name=msg.channel_name,
                    chat_id=msg.chat_id,
                    thread_id=thread_id,
                    text=response_text,
                    artifacts=artifacts,
                    attachments=attachments,
                    is_final=True,
                    thread_ts=msg.thread_ts,
                    connection_id=msg.connection_id,
                    owner_user_id=msg.owner_user_id,
                    metadata=_response_metadata_with_clarification(result, msg.metadata, pending_clarification=pending_clarification),
                )
            )
            if stream_error is not None and not self._keep_dedupe_key_after(msg, stream_error):
                # 这条路吞下它自己的错误，所以
                # _handle_message通用处理器从不运行， 也从
                # 不释放密钥。 只有在发布最终输出后才会释放。
                # 提供方重递不能超过此尝试的终端回复。 运
                # 行被允许后断掉的流会保留密钥: 运行继续。
                await self._release_inbound_dedupe_key(msg)

    # -- 命令处理 --

    async def _send_error(self, msg: InboundMessage, error_text: str) -> None:
        outbound = OutboundMessage(
            channel_name=msg.channel_name,
            chat_id=msg.chat_id,
            thread_id=await self._lookup_thread_id(msg) or "",
            text=error_text,
            thread_ts=msg.thread_ts,
            connection_id=msg.connection_id,
            owner_user_id=msg.owner_user_id,
            metadata=_slim_metadata(msg.metadata),
        )
        await self.bus.publish_outbound(outbound)
