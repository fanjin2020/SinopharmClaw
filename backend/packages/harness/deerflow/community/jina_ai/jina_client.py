import asyncio
import logging
import math
import os
import random
import re
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from .request_admission import JinaAdmissionError, get_admission

logger = logging.getLogger(__name__)

_api_key_warned = False


_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_CLOCK = r"[0-9]{2}:[0-9]{2}:[0-9]{2}"
_HTTP_DATE = re.compile(
    rf"(?:{_DAY}, [0-9]{{2}} {_MONTH} [0-9]{{4}} {_CLOCK} GMT"
    rf"|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), [0-9]{{2}}-{_MONTH}-[0-9]{{2}} {_CLOCK} GMT"
    rf"|{_DAY} {_MONTH} (?:[0-9]{{2}}| [0-9]) {_CLOCK} [0-9]{{4}})"
)


def _retry_after(value: str | None) -> float | None:
    """Return a server floor, or None for an invalid HTTP Retry-After value."""
    if value is None:
        return None
    value = value.strip(" \t")
    if value and value.isascii() and value.isdecimal():
        digits = value.lstrip("0") or "0"
        # 束线整数转换工作。 无穷是有效、 不合适的地
        # 板， 不是分析失败， 可能导致早期回退重试。
        if len(digits) > 309:
            return math.inf
        seconds = int(digits)
        try:
            floor = float(seconds)
        except OverflowError:
            return math.inf
        return math.nextafter(floor, math.inf) if floor < seconds else floor
    if not _HTTP_DATE.fullmatch(value):
        return None
    try:
        date = parsedate_to_datetime(value).replace(tzinfo=UTC)
        now = time.time()
        if "-" in value:
            # RFC )850个二位数年:选择最近一个匹配年份，未
            # 来不超过50年 RFC )9110 第5.6.7节。
            current = datetime.fromtimestamp(now, UTC)
            year = (current.year + 50) // 100 * 100 + date.year % 100
            if (year, date.month, date.day, date.hour, date.minute, date.second) > (current.year + 50, current.month, current.day, current.hour, current.minute, current.second):
                year -= 100
            date = date.replace(year=year)
        return max(0.0, date.timestamp() - now)
    except (ValueError, OverflowError):
        return None


class _RetryBudgetExhausted(TimeoutError):
    """Distinguish the shared retry deadline from transport timeouts."""


@asynccontextmanager
async def _retry_budget_timeout_at(deadline: float | None):
    timeout = asyncio.timeout_at(deadline)
    try:
        async with timeout:
            yield
    except TimeoutError as exc:
        # Ayncio 超时对象记录了它自己的过期。 这里的重检
        # loop.time 是不可靠的， 其单音节时钟分辨率很粗糙的宿主。
        if timeout.expired():
            raise _RetryBudgetExhausted from exc
        raise


class _CleanupStream(httpx.AsyncByteStream):
    """Keep the lease until HTTPX's underlying close completes, even on cancel.

    HTTPX closes automatically at EOF and marks a response closed before awaiting
    its stream. Protect the stream close itself, including cancellation at EOF;
    a second response.aclose() alone cannot finish an interrupted stream close.
    """

    def __init__(self, stream: httpx.AsyncByteStream):
        self.stream = stream

    def __aiter__(self):
        return self.stream.__aiter__()

    async def aclose(self):
        await _finish_cleanup(self.stream.aclose())


async def _finish_cleanup(close):
    cleanup = asyncio.create_task(close)
    task = asyncio.current_task()
    # 当一个合成上下文管理器开始清理时， 取消可能已
    # 经是宣传。 请记住， 以后的关闭失败无法掩盖它。
    cancelled = bool(task is not None and task.cancelling())
    try:
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()
    finally:
        if cancelled:
            raise asyncio.CancelledError


async def _protect_response_cleanup(response: httpx.Response):
    # 响应钩在 HTTPX 前运行，消耗中间方向回转反应。
    response.stream = _CleanupStream(response.stream)


@asynccontextmanager
async def _admission_client(options):
    # 保留一个客户端通过复试，匹配默认的传输行为。
    # 清理工作仍然被屏蔽所以取消活动总是在关闭后进行推广。
    client = httpx.AsyncClient(**options)
    try:
        client.event_hooks["response"].append(_protect_response_cleanup)
        yield client
    finally:
        await _finish_cleanup(client.aclose())


class JinaClient:
    async def crawl(
        self,
        url: str,
        return_format: str = "html",
        timeout: int = 10,
        proxy: str | None = None,
        trust_env: bool = True,
        *,
        max_retries: int = 0,
        retry_budget_seconds: float = 30.0,
        max_response_bytes: int | None = None,
        request_admission: dict | None = None,
    ) -> str:
        """Fetch with optional bounded retries; cancellation always propagates."""
        diagnostic = logger.isEnabledFor(logging.DEBUG)
        started = time.monotonic() if diagnostic else 0.0
        attempts = 0
        backoff_seconds = 0.0
        outcome, reason = "error", "request_failure"
        pending_return = False
        try:
            global _api_key_warned
            headers = {
                "Content-Type": "application/json",
                "X-Return-Format": return_format,
                "X-Timeout": str(timeout),
            }
            if os.getenv("JINA_API_KEY"):
                headers["Authorization"] = f"Bearer {os.getenv('JINA_API_KEY')}"
            elif not _api_key_warned:
                _api_key_warned = True
                logger.warning("Jina API key is not set. Provide your own key to access a higher rate limit. See https://jina.ai/reader for more information.")
            data = {"url": url}
            deadline = None
            try:
                reason = "invalid_configuration"
                if max_response_bytes is not None and (isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes <= 0):
                    raise ValueError("max_response_bytes must be a positive integer or null")
                if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
                    raise ValueError("max_retries must be a non-negative integer")
                if isinstance(retry_budget_seconds, bool) or not isinstance(retry_budget_seconds, (int, float)) or not math.isfinite(retry_budget_seconds) or retry_budget_seconds <= 0:
                    raise ValueError("retry_budget_seconds must be a finite positive number")

                admission = get_admission(request_admission)
                reason = "request_failure"

                # 网络阶段 HTTPX 的超时。如果没有录取，外
                # 部期限将涵盖申请、等待和清理。 随着录取，清
                # 理可能会超过重新审核的预算。取消在关闭后推广。
                deadline = asyncio.get_running_loop().time() + retry_budget_seconds if max_retries else None
                async with _retry_budget_timeout_at(None if admission else deadline):
                    client_kwargs: dict[str, object] = {"trust_env": trust_env, "follow_redirects": True}
                    if proxy:
                        client_kwargs["proxy"] = proxy
                    async with _admission_client(client_kwargs) if admission else httpx.AsyncClient(**client_kwargs) as client:
                        delay = 0.5
                        for attempt in range(max_retries + 1):
                            remaining = deadline - asyncio.get_running_loop().time() if deadline is not None else None
                            if remaining is not None and remaining <= 0:
                                raise _RetryBudgetExhausted
                            server_floor = None
                            try:
                                async with admission.attempt(remaining) if admission else nullcontext() as lease:
                                    # 录入会消耗逻辑预算。 只有在获取后才会启
                                    # 动网络计时器， 队列过期后将保留在本地。
                                    async with _retry_budget_timeout_at(deadline if admission else None):
                                        if lease is not None:
                                            lease.check_deadline()
                                        remaining = deadline - asyncio.get_running_loop().time() if deadline is not None else None
                                        if remaining is not None and remaining <= 0:
                                            raise _RetryBudgetExhausted
                                        request_timeout = min(timeout, remaining) if remaining is not None else timeout
                                        if max_response_bytes is None and admission is None:
                                            attempts += 1
                                            response = await client.post("https://r.jina.ai/", headers=headers, json=data, timeout=request_timeout)
                                            response_text = response.text
                                        else:
                                            attempts += 1
                                            async with client.stream("POST", "https://r.jina.ai/", headers=headers, json=data, timeout=request_timeout) as response:
                                                content = bytearray()
                                                # 在保留块前， 计数解码字节。
                                                # HTTPX 解压缩器分配仍然在上限之外。
                                                async for chunk in response.aiter_bytes():
                                                    if max_response_bytes is not None and len(content) + len(chunk) > max_response_bytes:
                                                        reason = "response_limit"
                                                        pending_return = True
                                                        return f"Error: Jina API response exceeds max_response_bytes ({max_response_bytes})"
                                                    content.extend(chunk)
                                                response_text = content.decode(response.encoding or "utf-8", errors="replace")
                            except (httpx.ConnectError, httpx.ConnectTimeout):
                                if attempt == max_retries:
                                    reason = "attempt_exhaustion"
                                    raise
                            else:
                                if response.status_code == 200:
                                    if response_text and response_text.strip():
                                        outcome, reason = "success", "success"
                                        pending_return = True
                                        return response_text
                                    reason = "empty_response"
                                    error_message = "Jina API returned empty response"
                                    logger.error(error_message)
                                    pending_return = True
                                    return f"Error: {error_message}"
                                if response.status_code in {429, 503} and attempt < max_retries:
                                    server_floor = _retry_after(response.headers.get("Retry-After"))
                                retryable = response.status_code in {502, 503, 504} or (response.status_code == 429 and server_floor is not None)
                                if not retryable or attempt == max_retries:
                                    reason = "attempt_exhaustion" if retryable or (response.status_code == 429 and attempt == max_retries and attempt > 0) else "nonretryable_http"
                                    error_message = f"Jina API returned status {response.status_code}: {response_text}"
                                    logger.error(error_message)
                                    pending_return = True
                                    return f"Error: {error_message}"

                            # 只允许列出的失败到达非阻塞等。
                            remaining = deadline - asyncio.get_running_loop().time()
                            if server_floor is not None and server_floor >= remaining:
                                reason = "retry_after_unfit"
                                pending_return = True
                                return f"Error: Jina API returned status {response.status_code}: {response_text}"
                            if remaining <= 0:
                                raise _RetryBudgetExhausted
                            wait = min(delay, remaining) * random.uniform(0.5, 1.0)
                            if server_floor is not None:
                                wait = max(wait, server_floor)
                                if wait >= remaining:
                                    reason = "retry_after_unfit"
                                    pending_return = True
                                    return f"Error: Jina API returned status {response.status_code}: {response_text}"
                            async with _retry_budget_timeout_at(deadline if admission else None):
                                wait_started = time.monotonic() if diagnostic else 0.0
                                try:
                                    await asyncio.sleep(wait)
                                finally:
                                    if diagnostic:
                                        backoff_seconds += time.monotonic() - wait_started
                            delay = min(delay * 2, 4.0)
            except JinaAdmissionError as e:
                if pending_return:
                    outcome, reason = "error", "request_failure"
                error_message = f"Local Jina request admission rejected: {e}"
                logger.warning(error_message)
                return f"Error: {error_message}"
            except Exception as e:
                # 清理可以覆盖待决成功或错误返回。
                if pending_return:
                    outcome, reason = "error", "request_failure"
                if isinstance(e, _RetryBudgetExhausted):
                    reason = "budget_exhaustion"
                    error_message = "Request to Jina API failed: retry time budget exhausted"
                else:
                    error_message = f"Request to Jina API failed: {type(e).__name__}: {e}"
                logger.warning(error_message)
                return f"Error: {error_message}"
        except asyncio.CancelledError:
            outcome, reason = "cancelled", "cancellation"
            raise
        finally:
            if diagnostic:
                # 保留消息中的字段: 既平面格式又增强格式 JSON
                # 格式化器保留它。 现有的过滤器提供环境微量上下文。
                try:
                    logger.debug(
                        "Jina crawl completed outcome=%s reason=%s attempts=%d elapsed_seconds=%.6f backoff_seconds=%.6f",
                        outcome,
                        reason,
                        attempts,
                        time.monotonic() - started,
                        backoff_seconds,
                    )
                except (Exception, asyncio.CancelledError):
                    # 只有诊断性排放才是最佳努力。绝不用破
                    # 损的伐木处理器来掩盖结果或最初的注销。
                    pass
