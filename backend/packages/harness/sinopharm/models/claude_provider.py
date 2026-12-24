"""Custom Claude provider with OAuth Bearer auth, prompt caching, and smart thinking.

Supports two authentication modes:
  1. Standard API key (x-api-key header) — default ChatAnthropic behavior
  2. Claude Code OAuth token (Authorization: Bearer header)
     - Detected by sk-ant-oat prefix
     - Requires anthropic-beta: oauth-2025-04-20,claude-code-20250219
     - Requires billing header in system prompt for all OAuth requests

Auto-loads credentials from explicit runtime handoff:
  - $ANTHROPIC_API_KEY environment variable
  - $CLAUDE_CODE_OAUTH_TOKEN or $ANTHROPIC_AUTH_TOKEN
  - $CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR
  - $CLAUDE_CODE_CREDENTIALS_PATH
  - ~/.claude/.credentials.json
"""

import hashlib
import json
import logging
import os
import re
import socket
import time
import uuid
from typing import Any

import anthropic
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import BaseMessage
from pydantic import PrivateAttr

from sinopharm.utils.retry_after import bounded_retry_after_ms, parse_retry_after_date_ms

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
THINKING_BUDGET_RATIO = 0.8
MIN_THINKING_BUDGET_TOKENS = 1024
INTERLEAVED_THINKING_BETA = "interleaved-thinking-2025-05-14"
# 手动互接由Sonnet 4/4.5/4.6和Opus 4/4.1/4.5
# 支持，包括4-0同名别名和日期为代号的ID. Haiku
# 4.5和Opus 4.6接受β头并不会在手动思维模式下互接。
_MANUAL_INTERLEAVED_MODEL = re.compile(r"claude-(?:sonnet-4(?:-[056])?|opus-4(?:-[015])?)(?:-\d{8})?")

# 使用Anthropic API 要求的计费头 OAuth 符号访问。
# 必须是第一个系统快取块。 Format memors Claude Code CLI.
# 由 ANTHROPIC_BILLING_HEADER env var 所覆盖，如果硬码版本漂移。
_DEFAULT_BILLING_HEADER = "x-anthropic-billing-header: cc_version=2.1.85.351; cc_entrypoint=cli; cch=6c6d5;"
OAUTH_BILLING_HEADER = os.environ.get("ANTHROPIC_BILLING_HEADER", _DEFAULT_BILLING_HEADER)


class ClaudeChatModel(ChatAnthropic):
    """ChatAnthropic with OAuth Bearer auth, prompt caching, and smart thinking.

    Config example:
        - name: claude-sonnet-4.6
          use: sinopharm.models.claude_provider:ClaudeChatModel
          model: claude-sonnet-4-6
          max_tokens: 16384
          enable_prompt_caching: true
    """

    # 自定义字段
    enable_prompt_caching: bool = True
    prompt_cache_size: int = 3
    auto_thinking_budget: bool = True
    retry_max_attempts: int = MAX_RETRIES
    _is_oauth: bool = PrivateAttr(default=False)
    _oauth_access_token: str = PrivateAttr(default="")

    model_config = {"arbitrary_types_allowed": True}

    def _validate_retry_config(self) -> None:
        if self.retry_max_attempts < 1:
            raise ValueError("retry_max_attempts must be >= 1")

    def model_post_init(self, __context: Any) -> None:
        """Auto-load credentials and configure OAuth if needed."""
        from pydantic import SecretStr

        from sinopharm.models.credential_loader import (
            OAUTH_ANTHROPIC_BETAS,
            is_oauth_token,
            load_claude_code_credential,
        )
        from sinopharm.models.request_admission import RequestAdmission

        self._validate_retry_config()
        if isinstance(self.rate_limiter, RequestAdmission):
            # 这些包装回放，如 SDK 回放，绕行 BaseChatModel
            # 的入门钩。 将节奏回放到 LLM 中件上。
            if self.retry_max_attempts != 1:
                logger.warning("Request admission enabled; ignoring configured retry_max_attempts=%d; provider retries are handled by middleware", self.retry_max_attempts)
            self.retry_max_attempts = 1

        # 提取实际密钥值 SecretStr.str () 返回 “%%% ”
        current_key = ""
        if self.anthropic_api_key:
            if hasattr(self.anthropic_api_key, "get_secret_value"):
                current_key = self.anthropic_api_key.get_secret_value()
            else:
                current_key = str(self.anthropic_api_key)

        # 如果没有有效的密钥，请尝试明确 Claude 代码 OAuth 的交接源。
        if not current_key or current_key in ("your-anthropic-api-key",):
            cred = load_claude_code_credential()
            if cred:
                current_key = cred.access_token
                logger.info(f"Using Claude Code CLI credential (source: {cred.source})")
            else:
                logger.warning("No Anthropic API key or explicit Claude Code OAuth credential found.")

        # 检测 OAuth 符号并配置 Bearer 认证
        if is_oauth_token(current_key):
            self._is_oauth = True
            self._oauth_access_token = current_key
            # 将令牌暂时设定为 api_key (将在客户端上被交换为 auth_token )
            self.anthropic_api_key = SecretStr(current_key)
            # 添加 OAuth 所需的β信头
            self.default_headers = {
                **(self.default_headers or {}),
                "anthropic-beta": OAUTH_ANTHROPIC_BETAS,
            }
            # OAuth 指使符的限值为 4 cache_control 个块—— 禁用快缓存
            self.enable_prompt_caching = False
            logger.info("OAuth token detected — will use Authorization: Bearer header")
        else:
            if current_key:
                self.anthropic_api_key = SecretStr(current_key)

        # 确保 api_key 为 SecretStr
        if isinstance(self.anthropic_api_key, str):
            self.anthropic_api_key = SecretStr(self.anthropic_api_key)

        super().model_post_init(__context)

        # 创建后立即为 OAuth Bearer auuth 提供补丁客户端。
        # 必须在超级()之后发生，因为客户端是懒惰地创建的。
        if self._is_oauth:
            self._patch_client_oauth(self._client)
            self._patch_client_oauth(self._async_client)

    def _patch_client_oauth(self, client: Any) -> None:
        """Swap api_key → auth_token on an Anthropic SDK client for OAuth Bearer auth."""
        if hasattr(client, "api_key") and hasattr(client, "auth_token"):
            client.api_key = None
            client.auth_token = self._oauth_access_token

    def _get_request_payload(
        self,
        input_: Any,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict:
        """Override to inject prompt caching, thinking budget, and OAuth billing."""
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)

        if self._is_oauth:
            self._apply_oauth_billing(payload)

        if self.enable_prompt_caching:
            self._apply_prompt_caching(payload)
        else:
            # 在分叉被放入复制品之前写的检查点可以
            # 将标记放在旧的地块上;a会话，其中超过
            # 四个不能仅仅因为被切开而一直被打破。
            self._strip_cache_control(payload)

        if self.auto_thinking_budget:
            self._apply_thinking_budget(payload)

        return payload

    def _apply_oauth_billing(self, payload: dict) -> None:
        """Inject the billing header block required for all OAuth requests.

        The billing block is always placed first in the system list, removing any
        existing occurrence to avoid duplication or out-of-order positioning.
        """
        billing_block = {"type": "text", "text": OAUTH_BILLING_HEADER}

        system = payload.get("system")
        if isinstance(system, list):
            # 删除任何现有的计费块，然后在索引 0 插入一个单块。
            filtered = [b for b in system if not (isinstance(b, dict) and OAUTH_BILLING_HEADER in b.get("text", ""))]
            payload["system"] = [billing_block] + filtered
        elif isinstance(system, str):
            if OAUTH_BILLING_HEADER in system:
                payload["system"] = [billing_block]
            else:
                payload["system"] = [billing_block, {"type": "text", "text": system}]
        else:
            payload["system"] = [billing_block]

        # 增加 API ) OAuth 账单审定所需 metadata.user_id
        if not isinstance(payload.get("metadata"), dict):
            payload["metadata"] = {}
        if "user_id" not in payload["metadata"]:
            # 从机器主机名生成一个稳定 device_id
            hostname = socket.gethostname()
            device_id = hashlib.sha256(f"sinopharm-{hostname}".encode()).hexdigest()
            session_id = str(uuid.uuid4())
            payload["metadata"]["user_id"] = json.dumps(
                {
                    "device_id": device_id,
                    "account_uuid": "sinopharm",
                    "session_id": session_id,
                }
            )

    def _apply_prompt_caching(self, payload: dict) -> None:
        """Apply ephemeral cache_control to system, recent messages, and last tool definition.

        Uses a budget of MAX_CACHE_BREAKPOINTS (4) breakpoints — the hard limit
        enforced by both the Anthropic API and AWS Bedrock.  Breakpoints are
        placed on the *last* eligible blocks because later breakpoints cover a
        larger prefix and yield better cache hit rates.

        Thinking and redacted-thinking blocks cannot carry cache_control.
        Preserve them in the cached prefix, but exclude them as breakpoints.

        The budget covers the whole request, so markers already present are
        dropped first.  Checkpoints written before breakpoints were placed on
        copies can still carry markers on old blocks, and those would otherwise
        push every later request of the thread past the limit.  A marked block
        is always a copy; ``_strip_cache_control`` explains why.

        The system prompt is expected to be fully static (no per-user memory or
        current date).  Dynamic context is injected per-turn via
        DynamicContextMiddleware as a <system-reminder> in the first HumanMessage.
        """
        MAX_CACHE_BREAKPOINTS = 4

        # 必须在前面运行: 剥去所有列表和信件的下方为此所
        # 有请求数据，因此替换一个候选槽(并写 msg [
        # "内容"])对任何人来说都是安全的。 请求数据。
        self._strip_cache_control(payload)

        # 按文件顺序收集候选槽(列表，索引):
        #   1. 系统文本块
        #   2. 最后一个 prompt_cache_size 信件的内容块
        #   3. 最后一个工具定义
        candidates: list[tuple[list, int]] = []

        # 1. 系统块
        system = payload.get("system")
        if system and isinstance(system, list):
            for index, block in enumerate(system):
                if isinstance(block, dict) and block.get("type") == "text":
                    candidates.append((system, index))
        elif system and isinstance(system, str):
            payload["system"] = [{"type": "text", "text": system}]
            candidates.append((payload["system"], 0))

        # 2. 最近的消息块
        messages = payload.get("messages", [])
        cache_start = max(0, len(messages) - self.prompt_cache_size)
        for i in range(cache_start, len(messages)):
            msg = messages[i]
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                for index, block in enumerate(content):
                    if isinstance(block, dict) and block.get("type") not in ("thinking", "redacted_thinking"):
                        candidates.append((content, index))
            elif isinstance(content, str) and content:
                msg["content"] = [{"type": "text", "text": content}]
                candidates.append((msg["content"], 0))

        # 3. 上一个工具定义
        tools = payload.get("tools", [])
        if tools and isinstance(tools[-1], dict):
            candidates.append((tools, len(tools) - 1))

        # 仅对最后一名候选人 MAX_CACHE_BREAKPOINTS
        # 人)适用 cache_control,以在 API 人限额内。
        for container, index in candidates[-MAX_CACHE_BREAKPOINTS:]:
            container[index] = {**container[index], "cache_control": {"type": "ephemeral"}}

    def _uses_manual_interleaved_thinking(self, payload: dict) -> bool:
        """Resolve the beta header with the Anthropic SDK's request precedence."""
        if not payload.get("tools") or not _MANUAL_INTERLEAVED_MODEL.fullmatch(payload.get("model", self.model)):
            return False

        headers = dict(self.default_headers or {})
        betas = payload.get("betas")
        if isinstance(betas, (list, tuple)):
            headers["anthropic-beta"] = ",".join(str(beta) for beta in betas)
        headers.update(payload.get("extra_headers") or {})
        return any(INTERLEAVED_THINKING_BETA in (beta.strip() for beta in value.split(",")) for key, value in headers.items() if key.lower() == "anthropic-beta" and isinstance(value, str))

    def _apply_thinking_budget(self, payload: dict) -> None:
        """Validate manual thinking and allocate an unset budget (80% of max_tokens)."""
        thinking = payload.get("thinking")
        if not thinking or not isinstance(thinking, dict):
            return
        if thinking.get("type") != "enabled":
            return
        interleaved = self._uses_manual_interleaved_thinking(payload)
        max_tokens = payload.get("max_tokens", 8192)
        minimum_max_tokens = 0 if interleaved else MIN_THINKING_BUDGET_TOKENS
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= minimum_max_tokens:
            raise ValueError(f"Claude extended thinking requires integer max_tokens > {minimum_max_tokens}; got {max_tokens}")

        budget_tokens = thinking.get("budget_tokens")
        if budget_tokens is not None:
            if not isinstance(budget_tokens, int) or isinstance(budget_tokens, bool) or budget_tokens < MIN_THINKING_BUDGET_TOKENS or (not interleaved and budget_tokens >= max_tokens):
                upper_bound = "" if interleaved else f" and strictly less than max_tokens ({max_tokens})"
                raise ValueError(f"Claude extended thinking requires budget_tokens to be an integer at least {MIN_THINKING_BUDGET_TOKENS}{upper_bound}; got {budget_tokens}")
            return

        payload["thinking"] = {
            **thinking,
            "budget_tokens": max(
                MIN_THINKING_BUDGET_TOKENS,
                int(max_tokens * THINKING_BUDGET_RATIO),
            ),
        }

    @staticmethod
    def _strip_cache_control(payload: dict) -> None:
        """Remove cache_control markers without writing into the payload's objects.

        Every request is stripped: prompt caching strips before placing its own
        breakpoints, a request without caching is stripped in
        ``_get_request_payload``, and OAuth requests again before they reach
        Anthropic.

        The payload shares objects with the caller.  langchain-anthropic passes
        Claude-native blocks (an image or document with a ``source``, a search
        result) and list-form system blocks through by reference, and a reused
        tool binding passes its own tool dicts.  Changing them in place changes
        the thread's messages, and a marker written there is checkpointed with
        them.  So a block that carries a marker is copied without it, and the
        system, message, content and tool lists and every message dict are
        replaced with copies.  langchain-anthropic already builds fresh message
        dicts and content lists, so those copies are defensive; they are what
        lets ``_apply_prompt_caching`` write into them for any payload.
        """

        def without_markers(items: list) -> list:
            return [{key: value for key, value in item.items() if key != "cache_control"} if isinstance(item, dict) and "cache_control" in item else item for item in items]

        system = payload.get("system")
        if isinstance(system, list):
            payload["system"] = without_markers(system)

        messages = payload.get("messages")
        if isinstance(messages, list):
            copied: list = []
            for message in messages:
                if isinstance(message, dict):
                    message = {key: value for key, value in message.items() if key != "cache_control"}
                    if isinstance(message.get("content"), list):
                        message["content"] = without_markers(message["content"])
                copied.append(message)
            payload["messages"] = copied

        tools = payload.get("tools")
        if isinstance(tools, list):
            payload["tools"] = without_markers(tools)

    def _create(self, payload: dict) -> Any:
        if self._is_oauth:
            self._strip_cache_control(payload)
        return super()._create(payload)

    async def _acreate(self, payload: dict) -> Any:
        if self._is_oauth:
            self._strip_cache_control(payload)
        return await super()._acreate(payload)

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, **kwargs: Any) -> Any:
        """Override with OAuth patching and retry logic."""
        if self._is_oauth:
            self._patch_client_oauth(self._client)

        last_error = None
        for attempt in range(1, self.retry_max_attempts + 1):
            try:
                return super()._generate(messages, stop=stop, **kwargs)
            except anthropic.RateLimitError as e:
                last_error = e
                if attempt >= self.retry_max_attempts:
                    raise
                wait_ms = self._calc_backoff_ms(attempt, e)
                logger.warning(f"Rate limited, retrying attempt {attempt}/{self.retry_max_attempts} after {wait_ms}ms")
                time.sleep(wait_ms / 1000)
            except anthropic.InternalServerError as e:
                last_error = e
                if attempt >= self.retry_max_attempts:
                    raise
                wait_ms = self._calc_backoff_ms(attempt, e)
                logger.warning(f"Server error, retrying attempt {attempt}/{self.retry_max_attempts} after {wait_ms}ms")
                time.sleep(wait_ms / 1000)
        raise last_error

    async def _agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None, **kwargs: Any) -> Any:
        """Async override with OAuth patching and retry logic."""
        import asyncio

        if self._is_oauth:
            self._patch_client_oauth(self._async_client)

        last_error = None
        for attempt in range(1, self.retry_max_attempts + 1):
            try:
                return await super()._agenerate(messages, stop=stop, **kwargs)
            except anthropic.RateLimitError as e:
                last_error = e
                if attempt >= self.retry_max_attempts:
                    raise
                wait_ms = self._calc_backoff_ms(attempt, e)
                logger.warning(f"Rate limited, retrying attempt {attempt}/{self.retry_max_attempts} after {wait_ms}ms")
                await asyncio.sleep(wait_ms / 1000)
            except anthropic.InternalServerError as e:
                last_error = e
                if attempt >= self.retry_max_attempts:
                    raise
                wait_ms = self._calc_backoff_ms(attempt, e)
                logger.warning(f"Server error, retrying attempt {attempt}/{self.retry_max_attempts} after {wait_ms}ms")
                await asyncio.sleep(wait_ms / 1000)
        raise last_error

    @staticmethod
    def _calc_backoff_ms(attempt: int, error: Exception) -> int:
        """Exponential backoff with a fixed 20% buffer."""
        backoff_ms = 2000 * (1 << (attempt - 1))
        jitter_ms = int(backoff_ms * 0.2)
        total_ms = backoff_ms + jitter_ms

        if hasattr(error, "response") and error.response is not None:
            retry_after = error.response.headers.get("Retry-After")
            if retry_after:
                try:
                    hint_ms = bounded_retry_after_ms(int(retry_after) * 1000)
                    if hint_ms is not None:
                        total_ms = hint_ms
                except (ValueError, TypeError, OverflowError):
                    hint_ms = parse_retry_after_date_ms(retry_after, now=time.time())
                    if hint_ms is not None:
                        total_ms = hint_ms

        return total_ms
