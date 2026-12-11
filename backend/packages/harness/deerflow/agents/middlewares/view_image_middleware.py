"""Middleware for injecting image details into the model request."""

import base64
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import override
from uuid import uuid4

from deerflow_extension_api import ContentKind, provenance_kwargs
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from deerflow.agents.thread_state import ThreadState
from deerflow.sandbox.download import MAX_IMAGE_BYTES as _MAX_IMAGE_BYTES
from deerflow.sandbox.lease import run_sync_lifecycle_operation

logger = logging.getLogger(__name__)

_MAX_CONTEXT_IMAGES = 4
_MAX_CONTEXT_BASE64_BYTES = 28 * 1024 * 1024
_IMAGE_CONTEXT_MESSAGE_ID_PREFIX = "view-image-context:"
_IMAGE_CONTEXT_MESSAGE_MARKER_KEY = "deerflow_view_image_context"


class ViewImageMiddlewareState(ThreadState):
    """Reuse the thread state so reducer-backed keys keep their annotations."""


class ViewImageMiddleware(AgentMiddleware[ViewImageMiddlewareState]):
    """Injects image details into the model request when view_image tool calls have completed.

    This middleware:
    1. Wraps each LLM call
    2. Checks if the last assistant message contains view_image tool calls
    3. Verifies all tool calls in that message have been completed (have corresponding ToolMessages)
    4. If conditions are met, appends a human message with recent viewed image details (including base64 data)
    5. Hands the augmented request to the model so it can see and analyze the images

    This enables the LLM to automatically receive and analyze images that were loaded via view_image tool,
    without requiring explicit user prompts to describe the images.

    Injection happens in ``wrap_model_call`` on purpose: the message exists only
    in ``ModelRequest.messages`` and is never returned as a state update, so no
    checkpoint carries the base64 payload and an interrupted run cannot strand it
    in history. Do not move this back to a ``before_model``/``after_model`` pair
    -- that writes the payload into state and can only take it out again
    afterwards (see #4267).
    """

    state_schema = ViewImageMiddlewareState

    def __init__(
        self,
        *,
        max_injected_images: int = 4,
        max_injected_total_chars: int = 32_000_000,
    ) -> None:
        """Bound the per-request image context injected after view_image rounds.

        ``viewed_images`` only grows (#6825): every model call that follows a
        ``view_image`` round re-encodes and re-sends every entry ever viewed,
        so a long PDF-inspection thread pushes the request body past provider
        limits (e.g. Anthropic's 32 MB) even though each single image is
        capped. A request admits at most four images and 28 MiB of base64.
        These knobs may further cap how many images and how much payload
        (in data-url characters) may be injected per model call; admission
        runs newest-first so the most recently viewed images survive, and
        over-budget entries keep their text bullet with a placeholder, so
        nothing silently disappears. The 32M-character default keeps a single
        max-size image injectable (20 MiB source -> ~27 MB base64) while
        bounding accumulation below typical provider request limits.
        """
        self._max_injected_images = max(1, int(max_injected_images))
        self._max_injected_total_chars = max(1, int(max_injected_total_chars))

    @staticmethod
    def _is_image_context_message(message: object) -> bool:
        """Return whether a message is trusted transient image context."""
        return isinstance(message, HumanMessage) and bool(message.id) and message.id.startswith(_IMAGE_CONTEXT_MESSAGE_ID_PREFIX) and message.additional_kwargs.get(_IMAGE_CONTEXT_MESSAGE_MARKER_KEY) is True

    def _get_last_assistant_message(self, messages: list) -> AIMessage | None:
        """Get the last assistant message from the message list.

        Args:
            messages: List of messages

        Returns:
            Last AIMessage or None if not found
        """
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                return msg
        return None

    def _has_view_image_tool(self, message: AIMessage) -> bool:
        """Check if the assistant message contains view_image tool calls.

        Args:
            message: Assistant message to check

        Returns:
            True if message contains view_image tool calls
        """
        if not hasattr(message, "tool_calls") or not message.tool_calls:
            return False

        return any(tool_call.get("name") == "view_image" for tool_call in message.tool_calls)

    def _all_tools_completed(self, messages: list, assistant_msg: AIMessage) -> bool:
        """Check if all tool calls in the assistant message have been completed.

        Args:
            messages: List of all messages
            assistant_msg: The assistant message containing tool calls

        Returns:
            True if all tool calls have corresponding ToolMessages
        """
        if not hasattr(assistant_msg, "tool_calls") or not assistant_msg.tool_calls:
            return False

        # 从助理消息中获取全部工具调用ID
        tool_call_ids = {tool_call.get("id") for tool_call in assistant_msg.tool_calls if tool_call.get("id")}

        # 查找助理消息的索引
        try:
            assistant_idx = messages.index(assistant_msg)
        except ValueError:
            return False

        # 助理消息后全部获取 ToolMessages
        completed_tool_ids = set()
        for msg in messages[assistant_idx + 1 :]:
            if isinstance(msg, ToolMessage) and msg.tool_call_id:
                completed_tool_ids.add(msg.tool_call_id)

        # 检查是否全部工具调用完成
        return tool_call_ids.issubset(completed_tool_ids)

    @staticmethod
    def _encode_image_bytes(
        image_bytes: bytes,
        mime_type: str,
        expected_size: int,
        expected_sha256: str | None = None,
    ) -> str | None:
        """Validate image bytes against recorded metadata and return a data URL."""
        current_size = len(image_bytes)
        if current_size != expected_size or current_size > _MAX_IMAGE_BYTES:
            return None
        if expected_sha256 is not None and hashlib.sha256(image_bytes).hexdigest() != expected_sha256:
            return None
        base64_data = base64.b64encode(image_bytes).decode("utf-8")
        return f"data:{mime_type};base64,{base64_data}"

    @classmethod
    def _read_host_image_as_data_url(
        cls,
        actual_path: str,
        mime_type: str,
        expected_size: int,
        expected_sha256: str | None = None,
    ) -> str | None:
        """Read a validated host mirror and return a data URL, or None on failure.

        Callers must first bind ``actual_path`` to the current run's user,
        thread, and virtual image path. The host path remains the compatibility
        path for local execution and older checkpoints. Provenance-aware
        checkpoints additionally verify the exact SHA-256 before a synchronized
        host copy can stand in for bytes from an earlier sandbox generation.
        """
        try:
            file_path = Path(actual_path)
            if not file_path.exists() or not file_path.is_file():
                return None
            current_size = file_path.stat().st_size
            if current_size != expected_size or current_size > _MAX_IMAGE_BYTES:
                return None
            with open(file_path, "rb") as f:
                image_bytes = f.read()
            return cls._encode_image_bytes(
                image_bytes,
                mime_type,
                expected_size,
                expected_sha256,
            )
        except OSError:
            return None

    @classmethod
    def _read_blob_image_as_data_url(
        cls,
        blob_ref_data: Mapping[str, object] | None,
        mime_type: str,
        expected_size: int,
        expected_sha256: str | None,
    ) -> str | None:
        """Resolve a trusted checkpoint blob ref, rejecting metadata drift."""
        if blob_ref_data is None or expected_sha256 is None:
            return None

        from deerflow.storage import BlobRef, get_blob_store_if_enabled

        try:
            ref = BlobRef.model_validate(dict(blob_ref_data))
        except (TypeError, ValueError):
            return None
        if ref.kind != "viewed-image" or ref.sha256 != expected_sha256 or ref.size != expected_size or ref.content_type != mime_type:
            return None

        try:
            store = get_blob_store_if_enabled()
            if store is None:
                return None
            image_bytes = store.get_bytes(ref)
        except Exception:
            logger.warning(
                "Failed to resolve viewed image blob %s",
                ref.sha256[:12],
                exc_info=True,
            )
            return None
        return cls._encode_image_bytes(
            image_bytes,
            mime_type,
            expected_size,
            expected_sha256,
        )

    @classmethod
    def _read_image_as_data_url(
        cls,
        state: ViewImageMiddlewareState,
        image_path: str,
        actual_path: str,
        mime_type: str,
        expected_size: int,
        expected_sha256: str | None,
        source_sandbox_id: str | None,
        blob_ref_data: Mapping[str, object] | None = None,
        *,
        allow_host_copy: bool = False,
    ) -> str | None:
        """Read the exact image bytes represented by ``viewed_images`` metadata.

        A live sandbox is authoritative only for metadata recorded from that same
        sandbox generation. If the thread now points at a replacement sandbox,
        the previous image can be reconstructed from the synchronized host mirror
        only when its SHA-256 exactly matches the bytes that ``view_image`` saw.
        Legacy metadata without a digest never authorizes this cross-generation
        fallback. When no live sandbox exists, the historical host compatibility
        path remains available (digest-checked when present).
        """
        blob_data_url = cls._read_blob_image_as_data_url(
            blob_ref_data,
            mime_type,
            expected_size,
            expected_sha256,
        )
        if blob_data_url is not None:
            return blob_data_url

        from deerflow.sandbox.overwrite import unwrap_sandbox
        from deerflow.sandbox.sandbox_provider import get_sandbox_provider

        sandbox_state, _ = unwrap_sandbox(state.get("sandbox"))
        sandbox_id = sandbox_state.get("sandbox_id") if isinstance(sandbox_state, dict) else None
        sandbox = get_sandbox_provider().get(sandbox_id) if sandbox_id else None

        if sandbox is not None:
            provenance_matches_live = source_sandbox_id == sandbox_id
            provenance_identifies_other_source = expected_sha256 is not None and source_sandbox_id != sandbox_id

            if provenance_identifies_other_source:
                # 当前客户端属于不同的一代(或者图像最
                # 初是从主机读取). Replode
                # the 准确的历史字节，而不是让一
                # 个不相干同路径文件在替换中沙箱取胜。
                if actual_path and allow_host_copy:
                    host_data_url = cls._read_host_image_as_data_url(
                        actual_path,
                        mime_type,
                        expected_size,
                        expected_sha256,
                    )
                    if host_data_url is not None:
                        return host_data_url
                try:
                    image_bytes = sandbox.download_file(image_path, max_bytes=_MAX_IMAGE_BYTES)
                except Exception:
                    logger.warning(
                        "Failed to recover viewed image %s from replacement sandbox %s",
                        image_path,
                        sandbox_id,
                        exc_info=True,
                    )
                    return None
                return cls._encode_image_bytes(
                    image_bytes,
                    mime_type,
                    expected_size,
                    expected_sha256,
                )

            if not provenance_matches_live and expected_sha256 is None:
                # 一个遗产检查点无法证明哪个沙箱世代提
                # 供了这些字节。不要默默地通过新活动
                # 的远程文件系统重新解释历史图像背景。
                return None

            try:
                image_bytes = sandbox.download_file(image_path, max_bytes=_MAX_IMAGE_BYTES)
            except Exception:
                logger.warning("Failed to read viewed image %s from sandbox %s", image_path, sandbox_id, exc_info=True)
                return None
            return cls._encode_image_bytes(
                image_bytes,
                mime_type,
                expected_size,
                expected_sha256,
            )

        if not actual_path or not allow_host_copy:
            return None
        return cls._read_host_image_as_data_url(
            actual_path,
            mime_type,
            expected_size,
            expected_sha256,
        )

    def _create_image_details_message(
        self,
        state: ViewImageMiddlewareState,
        *,
        host_path_allowed: Callable[[str, str], bool] | None = None,
    ) -> list[str | dict]:
        """Create bounded image context, prioritizing the most recently viewed paths.

        Reads image files on-demand from the active sandbox when available and
        encodes them as base64 for the model. The base64 data is NOT persisted in
        state -- only lightweight metadata (path, mime_type, size, digest, and
        source sandbox id when applicable) is stored in ``viewed_images``,
        avoiding large duplicate payloads across every checkpoint (see #4138).

        Content blocks are emitted oldest-first, but budget admission itself
        runs newest-first (reversed insertion order) so the most recently
        viewed images survive the caps (see #6825); an entry over budget keeps
        its text bullet plus a placeholder instead of its base64 payload.

        Args:
            state: Current state containing viewed_images

        Returns:
            List of content blocks (text and images) for the HumanMessage
        """
        viewed_images = state.get("viewed_images", {})
        if not viewed_images:
            # 返回一个格式化的文本块， 而不是纯字符串数组
            return [{"type": "text", "text": "No images have been viewed."}]

        # 首先选择最新内容， 因此旧条目无法在启
        # 动此模式调用图像之前消耗预算。 保留时
        # 间顺序输出和每个图像省略的占位符上游。
        content_blocks: list[str | dict] = [{"type": "text", "text": "Here are the images you've viewed:"}]
        selected: list[list[dict]] = []
        encoded_bytes = 0
        admitted_chars = 0
        attempted_images = 0
        omitted = 0
        for image_path, image_data in reversed(list(viewed_images.items())):
            mime_type = image_data.get("mime_type", "unknown")
            actual_path = image_data.get("actual_path", "")
            expected_size = image_data.get("size", 0)
            expected_sha256 = image_data.get("sha256")
            source_sandbox_id = image_data.get("source_sandbox_id")
            blob_ref = image_data.get("blob_ref")

            estimated_bytes = 4 * ((expected_size + 2) // 3) if isinstance(expected_size, int) and expected_size >= 0 else _MAX_CONTEXT_BASE64_BYTES + 1
            estimated_chars = estimated_bytes + len(f"data:{mime_type};base64,")
            blocks = [{"type": "text", "text": f"\n- **{image_path}** ({mime_type})"}]
            # 读取失败也会消耗槽， 以潜在远程读取尝试为范围。
            if attempted_images >= min(_MAX_CONTEXT_IMAGES, self._max_injected_images) or encoded_bytes + estimated_bytes > _MAX_CONTEXT_BASE64_BYTES or admitted_chars + estimated_chars > self._max_injected_total_chars:
                omitted += 1
                blocks.append({"type": "text", "text": "  (omitted: image injection budget reached; call view_image again to re-view this image)"})
                selected.append(blocks)
                continue
            attempted_images += 1
            admitted_chars += estimated_chars

            # 点名后读取图像文件， 编码为模型的基数64
            data_url = self._read_image_as_data_url(
                state,
                image_path,
                actual_path,
                mime_type,
                expected_size,
                expected_sha256 if isinstance(expected_sha256, str) else None,
                source_sandbox_id if isinstance(source_sandbox_id, str) else None,
                blob_ref if isinstance(blob_ref, Mapping) else None,
                allow_host_copy=host_path_allowed(image_path, actual_path) if host_path_allowed is not None else False,
            )
            if data_url:
                encoded_bytes += estimated_bytes
                blocks.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url},
                    }
                )
            else:
                blocks.append({"type": "text", "text": f"  (file unavailable or changed: {image_path})"})
            selected.append(blocks)

        if omitted:
            content_blocks.append({"type": "text", "text": f"Omitted viewed images: {omitted}. Call view_image again to inspect a specific image."})
        for blocks in reversed(selected):
            content_blocks.extend(blocks)

        return content_blocks

    def _should_inject_image_message(self, messages: list[AnyMessage]) -> bool:
        """Determine if we should append an image details message.

        Args:
            messages: Messages about to be sent to the model

        Returns:
            True if we should append the message
        """
        if not messages:
            return False

        # 获取最后的助理消息
        last_assistant_msg = self._get_last_assistant_message(messages)
        if not last_assistant_msg:
            return False

        # 请检查access-date=中的日期值 (帮助) 是否 view_image 工具调用
        if not self._has_view_image_tool(last_assistant_msg):
            return False

        # 检查所有工具是否已经完成
        if not self._all_tools_completed(messages, last_assistant_msg):
            return False

        # 当图像细节已经存在时跳过。 ``_inject``
        # 现在已经剥去这个中间件的自带信件， 所以
        # 在标记存在之前所写的检查点剩下的没有标记的留言
        # —— 这些不能被明确告知， 除了用户写的文本之
        # 外， 因此它们被保留在原地， 并且完全不重复。
        assistant_idx = messages.index(last_assistant_msg)
        for msg in messages[assistant_idx + 1 :]:
            if isinstance(msg, HumanMessage):
                content_str = str(msg.content)
                if "Here are the images you've viewed" in content_str or "Here are the details of the images you've viewed" in content_str:
                    # 已经添加了，别再添加了
                    return False

        return True

    @staticmethod
    def _create_image_context_message(content: list[str | dict]) -> HumanMessage:
        """Create an identifiable, model-only image context message."""
        return HumanMessage(
            id=f"{_IMAGE_CONTEXT_MESSAGE_ID_PREFIX}{uuid4().hex}",
            content=content,
            additional_kwargs={
                "hide_from_ui": True,
                _IMAGE_CONTEXT_MESSAGE_MARKER_KEY: True,
                **provenance_kwargs(ContentKind.IMAGE_PAYLOAD, "view_image"),
            },
        )

    @staticmethod
    def _authorization_context(request: ModelRequest) -> Mapping:
        context = getattr(request.runtime, "context", None)
        return context if isinstance(context, Mapping) else {}

    @classmethod
    def _host_path_matches_request(cls, request: ModelRequest, image_path: str, actual_path: str) -> bool:
        """Bind a stored host copy to the authenticated run's user and thread."""
        from deerflow.config.paths import VIRTUAL_PATH_PREFIX, get_paths
        from deerflow.runtime.user_context import resolve_runtime_user_id
        from deerflow.sandbox.tools import resolve_and_validate_user_data_path, validate_local_tool_path
        from deerflow.tools.builtins.view_image_tool import _is_allowed_image_virtual_path

        if not isinstance(image_path, str) or not isinstance(actual_path, str) or not _is_allowed_image_virtual_path(image_path):
            return False

        from langgraph.config import get_config

        context_thread_id = cls._authorization_context(request).get("thread_id")
        try:
            configurable = get_config().get("configurable")
            configured_thread_id = configurable.get("thread_id") if isinstance(configurable, Mapping) else None
        except RuntimeError:
            configured_thread_id = None
        if configured_thread_id and context_thread_id and configured_thread_id != context_thread_id:
            return False
        thread_id = configured_thread_id or context_thread_id
        if not isinstance(thread_id, str) or not thread_id:
            return False

        try:
            user_id = resolve_runtime_user_id(request.runtime)
            thread_data = (request.state or {}).get("thread_data")
            if isinstance(thread_data, Mapping):
                # ThreadDataMiddleware 可能使用自定义路
                # 径基础。 将其选中的根绑入此运行后， 才能用它解决主机副本。
                root_name = image_path.removeprefix(f"{VIRTUAL_PATH_PREFIX}/").split("/", 1)[0]
                root_path = thread_data.get(f"{root_name}_path")
                if not isinstance(root_path, str) or not root_path:
                    return False
                root = Path(root_path).resolve()
                if root.parts[-6:] != ("users", user_id, "threads", thread_id, "user-data", root_name):
                    return False
                validate_local_tool_path(image_path, thread_data, read_only=True)
                expected_path = Path(resolve_and_validate_user_data_path(image_path, thread_data))
            else:
                expected_path = get_paths().resolve_virtual_path(thread_id, image_path, user_id=user_id)
            return Path(actual_path).resolve() == expected_path
        except (OSError, PermissionError, TypeError, ValueError):
            return False

    def _image_injection_plan(self, request: ModelRequest) -> tuple[list[AnyMessage], bool, bool]:
        """Share message cleanup and read eligibility across sync/async paths."""
        messages = [message for message in request.messages if not self._is_image_context_message(message)]
        should_inject = self._should_inject_image_message(messages)
        needs_authorization = should_inject and bool((request.state or {}).get("viewed_images"))
        return messages, should_inject, needs_authorization

    def _inject(self, request: ModelRequest, *, authorization_checked: bool = False) -> ModelRequest:
        """Rebuild the request's image context from ``viewed_images``.

        Args:
            request: The pending model request
            authorization_checked: True only after ``awrap_model_call`` has
                enforced ``sandbox:execute`` for this exact request; skips the
                synchronous recheck inside its worker thread.

        Returns:
            A request whose messages carry exactly the image context this call
            warrants -- one freshly built message, or none -- leaving the
            original request untouched when there is nothing to change
        """
        # 这个中间软件拥有图像上下文，并且从 ``viewed_images``
        # 每通呼叫中重建，所以将已经放在列表中的任何副本都放下。
        # 由更早的 before_model /
        # after_model 对口的A会话可以携带一个已到达状态
        # 但从未被移除的跑道(在模式呼叫中被取消);在以后的
        # 每一次请求中都会留下它去搭载会话。 相配需要保留
        # ID 前缀和服务器拥有的标记，以及网关标记的条。
        # 从客户端输入，所以这绝不可能掉入用户授权的消息。
        messages, should_inject, needs_authorization = self._image_injection_plan(request)
        dropped_stranded = len(messages) != len(request.messages)
        if dropped_stranded:
            logger.debug("Dropping %d stranded image context message(s) from the model request", len(request.messages) - len(messages))

        if not should_inject:
            return request.override(messages=messages) if dropped_stranded else request

        if needs_authorization and not authorization_checked:
            from deerflow.authz.sandbox_authz import authorize_sandbox_execution, safe_app_config
            from deerflow.sandbox.exceptions import SandboxAuthorizationError

            try:
                authorize_sandbox_execution(context=self._authorization_context(request), app_config=safe_app_config())
            except SandboxAuthorizationError:
                # 恢复的视图可能比角色/政策变化早。 不
                # 允许为未经授权的请求读取主镜或远程沙箱。
                return request.override(messages=messages) if dropped_stranded else request

        # 仅用于模型的混合内容(文本+图像),所以隐藏在
        # 聊天 UI 和 IM 频道(匹配其他中相软件被
        # 注入上下文消息)上，尽管它从未离开过这个请求。
        image_content = self._create_image_details_message(
            request.state or {},
            host_path_allowed=lambda image_path, actual_path: self._host_path_matches_request(request, image_path, actual_path),
        )
        logger.debug("Injecting image details message with images into the model request")

        return request.override(messages=[*messages, self._create_image_context_message(image_content)])

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        # 同步注入执行此调用堆栈的内置。 没有脱落的
        # 工人需要排出: 外侧沙箱租赁无法到达其最终
        # / 释放边界， 直至此阻断读取返回或升出。
        return handler(self._inject(request))

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        # 图像读取了+ Base64 编码可以慢(
        # 可达20MB),因此卸载被封杀的工作而不
        # 允许被取消以超过一个沙箱客户端操作。 外
        # 跑租赁可能会在取消推广后立即释放客户端。
        messages, _, needs_authorization = self._image_injection_plan(request)
        if needs_authorization:
            from deerflow.authz.sandbox_authz import authorize_sandbox_execution_async, safe_app_config_async
            from deerflow.sandbox.exceptions import SandboxAuthorizationError

            try:
                await authorize_sandbox_execution_async(context=self._authorization_context(request), app_config=await safe_app_config_async())
            except SandboxAuthorizationError:
                # 仍然在将请求递交之前扫描任何旧的只使用模
                # 型的图像上下文。 不要在工人中安排读取。
                return await handler(request.override(messages=messages))

        injected_request = await run_sync_lifecycle_operation(self._inject, request, authorization_checked=True)
        return await handler(injected_request)
