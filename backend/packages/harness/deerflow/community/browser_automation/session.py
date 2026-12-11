"""Stateful, loop-affine browser sessions backed by Playwright.

Playwright's async objects (``Browser``/``BrowserContext``/``Page``) are affine
to the event loop that created them. DeerFlow tools may be awaited on the
Gateway loop, the TUI loop, or a fresh test loop, and a browser session must
survive across turns of the same thread. To decouple Playwright's loop from the
caller's loop, every Playwright operation runs on one private daemon event loop
(same approach the BoxLite provider uses for its loop-affine box handles); async
tools await the result via :func:`asyncio.wrap_future`.

Playwright itself is an optional dependency — it is imported lazily inside the
private loop so the core harness installs without it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeVar
from urllib.parse import urlparse

from .egress import BrowserEgressProxy, EgressResolver

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright

logger = logging.getLogger(__name__)

T = TypeVar("T")
ScreenshotType = Literal["png", "jpeg", "webp"]

# 元素角色/ 标记在构建一页快照时被视为交互。 模型通过
# ``data-df-ref`` 索引来处理元素， 以此快照邮票， 因
# 此它从不需要猜测 CSS 选择器或持有 Stale 元素控件。
_SNAPSHOT_JS = r"""
() => {
  // Clear ref stamps from any previous snapshot first. GitHub-style SPAs keep
  // stale (now-hidden) nodes in the DOM carrying old data-df-ref values; if we
  // don't strip them, a later click selector like [data-df-ref="5"] can match
  // the hidden leftover ahead of the current visible element in DOM order and
  // time out waiting for it to become actionable.
  for (const stale of document.querySelectorAll("[data-df-ref]")) {
    stale.removeAttribute("data-df-ref");
  }
  const INTERACTIVE = new Set(["A", "BUTTON", "INPUT", "TEXTAREA", "SELECT"]);
  const results = [];
  let ref = 0;
  const nodes = document.querySelectorAll(
    "a, button, input, textarea, select, [role=button], [role=link], [role=tab], [role=checkbox], [onclick]"
  );
  for (const el of nodes) {
    const rect = el.getBoundingClientRect();
    const visible = rect.width > 0 && rect.height > 0 &&
      window.getComputedStyle(el).visibility !== "hidden" &&
      window.getComputedStyle(el).display !== "none";
    if (!visible) continue;
    ref += 1;
    el.setAttribute("data-df-ref", String(ref));
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role") || "";
    const type = el.getAttribute("type") || "";
    let name = (el.getAttribute("aria-label") || el.getAttribute("name") ||
      el.getAttribute("placeholder") || el.innerText || el.value || "").trim();
    if (name.length > 120) name = name.slice(0, 120) + "…";
    results.push({ ref, tag, role, type, name });
    if (results.length >= 200) break;
  }
  return { url: location.href, title: document.title, elements: results };
}
"""


_WHEEL_SCROLL_JS = r"""
({ x, y, dx, dy }) => {
  const root = document.scrollingElement || document.documentElement;
  const candidates = [];
  let node = document.elementFromPoint(x, y);

  while (node && node !== document.documentElement) {
    if (node instanceof Element) {
      candidates.push(node);
    }
    node = node.parentElement;
  }
  candidates.push(root);

  const canScroll = (el, axis, delta) => {
    if (!delta || !el) {
      return false;
    }
    const max =
      axis === "y"
        ? el.scrollHeight - el.clientHeight
        : el.scrollWidth - el.clientWidth;
    if (max <= 0) {
      return false;
    }
    const current = axis === "y" ? el.scrollTop : el.scrollLeft;
    return delta < 0 ? current > 0 : current < max;
  };

  for (const el of candidates) {
    if (!canScroll(el, "y", dy) && !canScroll(el, "x", dx)) {
      continue;
    }
    const beforeLeft = el.scrollLeft;
    const beforeTop = el.scrollTop;
    el.scrollBy({ left: dx, top: dy, behavior: "auto" });
    return el.scrollLeft !== beforeLeft || el.scrollTop !== beforeTop;
  }

  const beforeX = window.scrollX;
  const beforeY = window.scrollY;
  window.scrollBy({ left: dx, top: dy, behavior: "auto" });
  return window.scrollX !== beforeX || window.scrollY !== beforeY;
}
"""


# 点击时的每个动作超时。 设置在会话默认值( 30s) 下， 因
# 此 stale/ 无效的 ref 快速失效， 模型可以重新拍
# 摄， 而不是屏蔽整个浏览回路( 并绊倒智能体循环检测安全站)。
_CLICK_TIMEOUT_MS = 8000
# 短而最优的结算在点击后等待。 SPA (客户端)
# 导航从不发射新负载事件， 因此这绝不能阻止动作。
_POST_CLICK_LOAD_TIMEOUT_MS = 3000
_LIVE_FRAME_JPEG_QUALITY = 85
_MANUAL_LIVE_FRAME_MIN_INTERVAL_S = 0.75
_LIVE_FRAME_INPUT_INTERVAL_S = 0.05
_LIVE_FRAME_SETTLE_DELAYS_S = (0.8, 2.0)

# 将每个线程的铬堆积在长期多用户上网关。
# 闲置超时的会话在下一次 get_session 呼
# 叫时被懒散地拆卸，一旦超过上限 LRU 会话即关闭。
_DEFAULT_MAX_SESSIONS = 32
_DEFAULT_IDLE_TIMEOUT_S = 30 * 60.0


# ``GATEWAY_WORKERS`` 是被记载的克诺克和一扇多克的前起为
# ``--workers``, ``backend/Dockerfile`` 和 ``scripts/serve.sh``
# 开始乌维克，完全没有工人的计数，乌维克克然后从 ``WEB_CONCURRENCY``
# 取出计数。 两者必须读取，否则这个门在它现有的拒绝部署中都保持惰性。
# ``app/gateway/routers/channel_connections.py``
# 读取同一种两种拼法，将空白值视为未同同一种，但在不可平分
# 的输入上却刻意有不同:该路由将其解决为0并拒绝，而这一道则倒入下一种拼法并保
# 持惰性，因为乌维克纳在服务前拒绝 ``--workers abc`` 本身。
_WORKER_COUNT_ENV_VARS = ("GATEWAY_WORKERS", "WEB_CONCURRENCY")


def _worker_count_from_env() -> tuple[int, str]:
    """Resolve the worker count and the variable that set it; a blank value is unset."""
    for name in _WORKER_COUNT_ENV_VARS:
        raw = os.environ.get(name)
        if not raw or not raw.strip():
            continue
        try:
            return int(raw), name
        except (TypeError, ValueError):
            # 这里不能隐藏其他拼法中的有效计数:出口的
            # ``GATEWAY_WORKERS=abc`` 在通过 ``--workers``
            # 的发射器上永远不能到达乌维克，所以
            # ``WEB_CONCURRENCY`` 仍然是决定开始多少个过程的由来。
            continue
    return 1, _WORKER_COUNT_ENV_VARS[0]


def browser_multi_worker_error(workers: int | None = None, env_name: str | None = None) -> str | None:
    """Return the fail-closed reason for process-local browser sessions.

    ``env_name`` is the spelling the caller resolved the count from; the refusal has to
    name it, because an operator who only ever set ``WEB_CONCURRENCY`` cannot act on a
    message about ``GATEWAY_WORKERS``. Without it the name is resolved from the
    environment, which is the same source the count came from.
    """
    if workers is None:
        workers, env_name = _worker_count_from_env()
    elif env_name is None:
        env_name = _worker_count_from_env()[1]
    if workers <= 1:
        return None
    return f"{env_name}={workers} cannot enable agentic browser tools: browser sessions are process-local and uvicorn does not provide thread affinity. Set {env_name}=1 or disable the browser_navigate tool."


def ensure_browser_worker_compatibility() -> None:
    """Reject runtime browser use when requests can land in another worker."""
    error = browser_multi_worker_error()
    if error is not None:
        raise RuntimeError(error)


class BrowserSessionCapacityError(RuntimeError):
    """Raised when the browser session cap has no evictable slot."""


class BrowserLiveViewerError(RuntimeError):
    """Raised when a second Live viewer tries to attach to a session."""


def _is_playwright_timeout_error(exc: Exception) -> bool:
    """Recognize Playwright timeouts without requiring Playwright at import time."""
    return exc.__class__.__name__ == "TimeoutError" and exc.__class__.__module__.startswith("playwright.")


def _consume_future_exception(future: asyncio.Future[Any]) -> None:
    """Retrieve detached close errors; the concurrent-future callback logs them."""
    if future.cancelled():
        return
    with contextlib.suppress(Exception):
        future.exception()


def redact_browser_url(url: str) -> str:
    """Drop query/fragment so a blocked-URL log line can't leak tokens/PII."""
    try:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:
        return "<unparsable-url>"


class _PlaywrightLoopThread:
    """A private asyncio event loop running on a dedicated daemon thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="deerflow-browser-loop", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def run(self, coro: Coroutine[Any, Any, T]) -> T:
        """Schedule *coro* on the private loop and await it from any loop."""
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return await asyncio.wrap_future(future)

    def submit(self, coro: Coroutine[Any, Any, Any]) -> Future[Any]:
        """Schedule *coro* on the private loop without blocking the caller."""
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)

        def _log_failure(done: Any) -> None:
            try:
                done.result()
            except Exception as exc:
                logger.debug("browser background task failed: %s", exc)

        future.add_done_callback(_log_failure)
        return future

    def run_sync(self, coro: Coroutine[Any, Any, T], timeout: float | None = None) -> T:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)


@dataclass
class SnapshotElement:
    ref: int
    tag: str
    role: str
    type: str
    name: str

    def render(self) -> str:
        label = self.role or self.tag
        detail = f" type={self.type}" if self.type else ""
        name = self.name or "(no text)"
        return f"[{self.ref}] {label}{detail}: {name}"


@dataclass
class PageSnapshot:
    url: str
    title: str
    elements: list[SnapshotElement] = field(default_factory=list)

    def render(self) -> str:
        lines = [f"URL: {self.url}", f"Title: {self.title}", ""]
        if not self.elements:
            lines.append("No interactive elements detected.")
        else:
            lines.append("Interactive elements (address them by [ref] number):")
            lines.extend(el.render() for el in self.elements)
        return "\n".join(lines)


@dataclass
class BrowserTab:
    index: int
    url: str
    title: str
    active: bool


class BrowserSession:
    """A single Playwright browser+page bound to the private loop."""

    def __init__(
        self,
        loop: _PlaywrightLoopThread,
        *,
        headless: bool,
        timeout_ms: int,
        viewport: dict[str, int],
        cdp_url: str | None = None,
        url_guard: Callable[[str], str | None] | None = None,
        egress_resolver: EgressResolver | None = None,
        on_activity: Callable[[], None] | None = None,
    ) -> None:
        self._loop = loop
        self._headless = headless
        self._timeout_ms = timeout_ms
        self._viewport = viewport
        # 选择 SSRF 浏览器请求边界时应用的守护符。 它返回一个错误字符串来
        # 阻断 a URL (redirect/ popup/ supressure)
        # 或 None 允许它。 明确导航 URL 由呼叫者筛选， 但
        # Playwright 遵循重定向并发布子资源/ popreservation
        # 请求， 绕过该单项检查—— 所以我们也验证了每一个请求的页面。
        # 捕捉到一个公众 URL 30x
        # 重定向到一个私人或云元数据主机。
        self._url_guard = url_guard
        self._request_guard_bound = False
        # 请求的警卫决定了 URL显示主机， 但是 Chromium
        # 再次决定连接。 因此， 启动的浏览器发送每个 TCP
        # 通过回回路连接 SOCKS5 一次解决的代理
        # ``egress_resolver`` 并且只连接到它审查过的地址，
        # 所以重新绑定 DNS 回答无法到达私人或元数据主持人。
        self._egress_resolver = egress_resolver
        self._egress_proxy: BrowserEgressProxy | None = None
        # 设定时， 附加到一个已经运行的 Chrome 通过
        # DevTools 协议( 类似 Codex 的"连接您的真
        # 实浏览器" ), 而不是启动一个私人无头实例。 用户会
        # 观看智能体驱动自己的可见浏览器， 并进行真实的登录会话。
        self._cdp_url = cdp_url
        self._on_activity = on_activity
        self._activity_lock = threading.Lock()
        self._active_refs = 0
        self._connected_over_cdp = False
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        # 工具调用和生命的转折 WebSocket 共享此会话，
        # 可以同时观察一个关闭的页面。 只有一位调用者可以重
        # 建浏览器的层次。 锁内部的第二个检查可以重用其结果。
        self._ensure_page_lock = asyncio.Lock()
        # Live screencast state. 流出后保留了
        # ``_on_frame``,这样可以将屏幕cast重新绑入一新页面——
        # 登录/OAuth流通常打开弹出或新鲜分页，用户必须看到(并驱动).
        self._on_frame: Callable[[bytes], None] | None = None
        # 实时屏幕播放器的 CDP 会话目前已经绑定。 帧来自
        # ``self._page`` ( 活的页), 但是
        # CDP 重漆信号被绑在了特定的页上。 当活的页偏离了这个页
        # 时， 我们必须重新组合这样一行的新页重漆来保持驱动框。
        self._screencast_page: Page | None = None
        # 防重入的警卫:虽然(重新)绑定了屏幕播放器，但我们可以拨
        # 打_ensure_page(这条线路经过
        # _set_active_page;没有这面旗子会安排另一次重入和再入。
        self._screencast_binding = False
        self._last_manual_live_frame_at = 0.0
        self._settle_live_frames_pending = False
        self._input_live_frame_generation = 0
        self._input_live_frame_pending = False
        self._page_listener_bound = False
        # 事件循环只保留了对任务的微弱引用，因此可以收集一个防火和遗忘
        # 的任务中执行。下面的调度器在 ``finally`` 块中清除
        # 他们的 ``*_pending`` 守卫，然后永远无法运行。
        self._background_tasks: set[asyncio.Future[Any]] = set()

    def _spawn_background(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run *coro* detached, keeping a strong reference until it settles."""
        task = asyncio.ensure_future(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    @property
    def active_refs(self) -> int:
        with self._activity_lock:
            return self._active_refs

    def _pin(self) -> None:
        """Keep this session in the manager while a caller owns it."""
        with self._activity_lock:
            self._active_refs += 1

    def _unpin(self) -> None:
        with self._activity_lock:
            self._active_refs = max(0, self._active_refs - 1)

    @contextlib.contextmanager
    def _activity(self):
        """Reference a real browser operation and refresh its recency."""
        self._pin()
        if self._on_activity is not None:
            self._on_activity()
        try:
            yield
        finally:
            self._unpin()

    async def _ensure_page(self) -> Page:
        if self._page is not None and not self._page.is_closed():
            return self._page
        async with self._ensure_page_lock:
            if self._page is not None and not self._page.is_closed():
                return self._page
            from playwright.async_api import async_playwright

            if self._playwright is None:
                self._playwright = await async_playwright().start()

            if self._cdp_url:
                # 附加到用户运行中 Chrome (以 --remote-debuging-port
                # 开始). 重用默认上下文+已存在的标签:
                # 调用 new_context()/new_page(a) 有关
                # CDP- 随身携带的真人 Chrome 行程“ 不支持浏览器
                # 上下文管理 ”, 因此我们采用标签 Chrome 已经打开了。
                if self._browser is None or not self._browser.is_connected():
                    self._browser = await self._playwright.chromium.connect_over_cdp(self._cdp_url)
                    self._connected_over_cdp = True
                    # 通过 CDP 接入的 Chrome 保留自
                    # 身浏览上下文，因此
                    # _install_request_guard 不会为它安装网关的
                    # SSRF 请求防护。运维说明中注明此行为，
                    # 并将 cdp_url 限于本机可信环境。
                    logger.warning(
                        "browser SSRF request guard is disabled for CDP-attached session (cdp_url=%s)",
                        redact_browser_url(self._cdp_url),
                    )
                self._context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
                self._context.set_default_timeout(self._timeout_ms)
                existing = self._context.pages
                self._set_active_page(existing[-1] if existing else await self._context.new_page())
                self._bind_new_page_listener()
                return self._page

            if self._browser is None or not self._browser.is_connected():
                self._browser = await self._playwright.chromium.launch(headless=self._headless, proxy=await self._egress_proxy_settings())
            # device_scale_factor =2 使视网
            # 膜密度的截图，所以在图像被放大以填充视图时面板保持脆。
            self._context = await self._browser.new_context(viewport=self._viewport, device_scale_factor=2)
            self._context.set_default_timeout(self._timeout_ms)
            await self._install_request_guard()
            self._set_active_page(await self._context.new_page())
            self._bind_new_page_listener()
            return self._page

    async def _egress_proxy_settings(self) -> dict[str, str] | None:
        if self._egress_resolver is None:
            return None
        if self._egress_proxy is None:
            self._egress_proxy = BrowserEgressProxy(self._egress_resolver)
        # Playwright 已经为铬提供了回路，除非环境超过
        # 它。 拼写它时， localhost 永远不会被豁免。
        return {"server": await self._egress_proxy.start(), "bypass": "<-loopback>"}

    def _set_active_page(self, page: Page) -> None:
        """Adopt *page* as the active page and keep the live screencast on it.

        Every path that changes the active page (initial/rebuilt page, popups and
        new tabs, explicit tab switches) routes through here so the live stream can
        never drift onto a stale page. The CDP screencast's repaint signal is bound
        to one page; when the active page diverges from the one the screencast is
        bound to, rebind it. Rebinding is scheduled with error handling so a
        transient failure cannot leave the callback un-awaited and silently
        swallowed (the previous fire-and-forget rebind could strand Live on the
        old page — address bar / snapshot moved on, frames did not).
        """
        self._page = page
        if self._on_frame is not None and not self._screencast_binding and page is not self._screencast_page:
            self._spawn_background(self._rebind_screencast_safe())

    def _bind_new_page_listener(self) -> None:
        """Follow popups/new tabs so auth flows stay visible and controllable.

        Login and OAuth consent screens routinely open a popup or a fresh tab.
        Without following it the user sees a frozen frame and cannot authorize.
        On a new page we adopt it as the active page and, if a screencast is
        running, re-bind it so the stream tracks the tab the user must act on.
        """
        if self._context is None or self._page_listener_bound:
            return

        def _on_new_page(page: Page) -> None:
            self._set_active_page(page)

        self._context.on("page", _on_new_page)
        self._page_listener_bound = True

    async def _install_request_guard(self) -> None:
        """Abort any request whose URL fails the SSRF guard.

        Runs at the context level so it covers the top navigation, every
        redirect hop, popups/new tabs, iframes, and subresource fetches — the
        paths a one-time initial-URL check cannot see. A public URL that
        redirects to ``http://169.254.169.254/...`` is aborted before the
        response is exposed through snapshots/text. Skipped for CDP-attached
        real Chrome, which owns its own browsing context.
        """
        if self._url_guard is None or self._context is None or self._request_guard_bound or self._cdp_url:
            return

        guard = self._url_guard

        async def _route(route: Any) -> None:
            url = ""
            with contextlib.suppress(Exception):
                url = route.request.url
            # 守护者会解决主机名。 不让该主机在共享浏览器回路中被关闭。
            if url.startswith(("http://", "https://")) and await asyncio.to_thread(guard, url) is not None:
                logger.warning("browser request blocked by SSRF guard: %s", redact_browser_url(url))
                with contextlib.suppress(Exception):
                    await route.abort("blockedbyclient")
                return
            with contextlib.suppress(Exception):
                await route.continue_()

        with contextlib.suppress(Exception):
            await self._context.route("**/*", _route)
            self._request_guard_bound = True

    async def _rebind_screencast(self) -> None:
        if self._on_frame is not None:
            await self._start_screencast(self._on_frame)

    async def _rebind_screencast_safe(self) -> None:
        try:
            await self._rebind_screencast()
        except Exception as exc:
            logger.debug("browser live screencast rebind failed: %s", exc)

    async def _navigate(self, url: str) -> PageSnapshot:
        page = await self._ensure_page()
        await page.goto(url, wait_until="domcontentloaded")
        return await self._snapshot_impl(page)

    async def _snapshot_impl(self, page: Page) -> PageSnapshot:
        data = await page.evaluate(_SNAPSHOT_JS)
        elements = [SnapshotElement(ref=int(e["ref"]), tag=e["tag"], role=e["role"], type=e["type"], name=e["name"]) for e in data["elements"]]
        return PageSnapshot(url=data["url"], title=data["title"], elements=elements)

    async def _snapshot(self) -> PageSnapshot:
        page = await self._ensure_page()
        return await self._snapshot_impl(page)

    async def _click(self, ref: int) -> PageSnapshot:
        page = await self._ensure_page()
        selector = f'[data-df-ref="{ref}"]'
        base = page.locator(selector)

        # 快速失败的悬疑裁判而不是阻断30s会话
        # 默认:在 a SPA 重新发回后， ref
        # 可能已经不存在，该模型应该重新发回并重试，而不
        # 是浏览回路被延后到行走智能体循环检测安全站。
        if await base.count() == 0:
            raise RuntimeError(f"element [{ref}] is no longer on the page; call browser_snapshot to get fresh refs")

        locator = base.first
        # 将目标带入视野。如果已经进入屏幕，则无害。
        try:
            await locator.scroll_into_view_if_needed(timeout=_CLICK_TIMEOUT_MS)
        except Exception as exc:
            if not _is_playwright_timeout_error(exc):
                raise

        try:
            await locator.click(timeout=_CLICK_TIMEOUT_MS)
        except Exception as exc:
            if not _is_playwright_timeout_error(exc):
                raise
            raise RuntimeError(f"element [{ref}] was not clickable within {_CLICK_TIMEOUT_MS // 1000}s; the page may have changed — call browser_snapshot and retry") from exc

        # SPA (客户端)导航从不发射新鲜的负载事件，
        # 因此这个结算等是最佳的，并且决不能屏蔽快照。
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=_POST_CLICK_LOAD_TIMEOUT_MS)
        except Exception as exc:
            if not _is_playwright_timeout_error(exc):
                raise

        return await self._snapshot_impl(page)

    async def _type(self, ref: int, text: str, submit: bool) -> PageSnapshot:
        page = await self._ensure_page()
        selector = f'[data-df-ref="{ref}"]'
        await page.fill(selector, text)
        if submit:
            await page.press(selector, "Enter")
            # 最佳效果结算。 客户端搜索/ 提交可能永远不会
            # 发射新负载事件， 因此这不能阻断30多秒的快照。
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=_POST_CLICK_LOAD_TIMEOUT_MS)
            except Exception as exc:
                if not _is_playwright_timeout_error(exc):
                    raise
        return await self._snapshot_impl(page)

    async def _get_text(self, max_chars: int) -> str:
        page = await self._ensure_page()
        text = await page.inner_text("body")
        return text[:max_chars]

    async def _screenshot_bytes(
        self,
        full_page: bool,
        image_type: ScreenshotType,
        quality: int | None,
    ) -> bytes:
        page = await self._ensure_page()
        if quality is None:
            return await page.screenshot(full_page=full_page, type=image_type)
        return await page.screenshot(full_page=full_page, type=image_type, quality=quality)

    async def _live_frame(self) -> bytes:
        page = await self._ensure_page()
        return await page.screenshot(type="jpeg", quality=_LIVE_FRAME_JPEG_QUALITY)

    async def _emit_live_frame(self) -> None:
        if self._on_frame is None:
            return
        with self._activity():
            self._on_frame(await self._live_frame())
            self._last_manual_live_frame_at = time.monotonic()

    async def _settle_live_frames(self) -> None:
        previous_delay = 0.0
        try:
            for delay in _LIVE_FRAME_SETTLE_DELAYS_S:
                await asyncio.sleep(max(0.0, delay - previous_delay))
                previous_delay = delay
                await self._emit_live_frame()
        finally:
            self._settle_live_frames_pending = False

    def _schedule_settle_live_frames(self) -> None:
        if self._settle_live_frames_pending:
            return
        self._settle_live_frames_pending = True
        self._spawn_background(self._settle_live_frames())

    async def _push_live_frame(self) -> None:
        if self._on_frame is None:
            return
        elapsed = time.monotonic() - self._last_manual_live_frame_at
        if elapsed >= _MANUAL_LIVE_FRAME_MIN_INTERVAL_S:
            await self._emit_live_frame()
        # 一个框架对于SPA来说往往太早: URL 在页
        # 面正文仍在渲染时可能已经改变。 添加一个小的，
        # 有界的解析快板而不再返回到连续的屏幕播放中。
        self._schedule_settle_live_frames()

    async def _flush_input_live_frames(self) -> None:
        try:
            # 将第一次爆破时的相接， 然后在输入继续进行时
            # 继续用有界的凸起来刷新。 跟踪防抖将会将可
            # 见的页面冻结， 直到轮子/键盘手势停止为止。
            await asyncio.sleep(_LIVE_FRAME_INPUT_INTERVAL_S)
            while self._on_frame is not None:
                generation = self._input_live_frame_generation
                await self._emit_live_frame()
                if generation == self._input_live_frame_generation:
                    self._schedule_settle_live_frames()
                    return
                await asyncio.sleep(_LIVE_FRAME_INPUT_INTERVAL_S)
        finally:
            self._input_live_frame_pending = False

    def _schedule_input_live_frame(self) -> None:
        self._input_live_frame_generation += 1
        if self._input_live_frame_pending:
            return
        self._input_live_frame_pending = True
        self._spawn_background(self._flush_input_live_frames())

    async def _back(self) -> PageSnapshot:
        page = await self._ensure_page()
        await page.go_back(wait_until="domcontentloaded")
        return await self._snapshot_impl(page)

    async def _current_url(self) -> str | None:
        page = await self._ensure_page()
        try:
            return page.url
        except Exception:
            return None

    async def _tabs(self) -> list[BrowserTab]:
        await self._ensure_page()
        if self._context is None:
            return []
        pages = [page for page in self._context.pages if not page.is_closed()]
        tabs: list[BrowserTab] = []
        for index, page in enumerate(pages):
            try:
                title = await page.title()
            except Exception:
                title = ""
            try:
                url = page.url
            except Exception:
                url = ""
            tabs.append(BrowserTab(index=index, url=url, title=title, active=page == self._page))
        return tabs

    async def _activate_tab(self, index: int) -> None:
        await self._ensure_page()
        if self._context is None:
            return
        pages = [page for page in self._context.pages if not page.is_closed()]
        if index < 0 or index >= len(pages):
            return
        target = pages[index]
        await target.bring_to_front()
        # 这个路径是async的，因此重新组合了屏幕播报的内线(等
        # 待)而不是通过_set_active_page预定的再
        # 集线——在这个调用返回之前保持了帧源与切换到分页的对齐。
        self._page = target
        if self._on_frame is not None and target is not self._screencast_page:
            await self._rebind_screencast()

    async def _close(self) -> None:
        try:
            with contextlib.suppress(Exception):
                await self._stop_screencast()
            if self._connected_over_cdp:
                # 附加在用户真实 Chrome 上下文或我们采
                # 用的标签上。 只需断开 Playwright。
                if self._browser is not None:
                    with contextlib.suppress(Exception):
                        await self._browser.close()
            else:
                if self._context is not None:
                    with contextlib.suppress(Exception):
                        await self._context.close()
                if self._browser is not None:
                    with contextlib.suppress(Exception):
                        await self._browser.close()
            if self._playwright is not None:
                with contextlib.suppress(Exception):
                    await self._playwright.stop()
            if self._egress_proxy is not None:
                with contextlib.suppress(Exception):
                    await self._egress_proxy.close()
        finally:
            self._egress_proxy = None
            self._playwright = None
            self._browser = None
            self._context = None
            self._page = None
            self._screencast_page = None
            self._connected_over_cdp = False
            self._on_frame = None
            self._settle_live_frames_pending = False
            self._input_live_frame_generation += 1
            self._page_listener_bound = False
            self._request_guard_bound = False

    async def _start_screencast(self, on_frame: Callable[[bytes], None]) -> None:
        """Start Live mode and send an initial JPEG frame.

        This used to attach Chrome's CDP screencast and then turn every repaint
        into a high-quality Playwright screenshot. That made GitHub-like pages
        expensive to open because a mostly static panel still kept the headless
        renderer/GPU busy. Live control now uses on-demand frames instead:
        initial connect, browser tool completion, and user input all push a
        throttled screenshot.
        """
        page = await self._ensure_page()
        if self._on_frame is not None and self._on_frame is not on_frame:
            raise BrowserLiveViewerError("Browser live stream already has an active viewer")
        await self._stop_screencast()
        self._on_frame = on_frame
        self._screencast_page = page
        await self._emit_live_frame()
        self._schedule_settle_live_frames()

    async def _stop_screencast(self, on_frame: Callable[[bytes], None] | None = None) -> None:
        if on_frame is not None and self._on_frame is not on_frame:
            return
        self._on_frame = None
        self._settle_live_frames_pending = False
        self._input_live_frame_generation += 1
        self._screencast_page = None

    async def _dispatch_input(self, event: dict) -> None:
        page = await self._ensure_page()
        vw = self._viewport.get("width", 1280)
        vh = self._viewport.get("height", 720)
        etype = event.get("type")
        if etype in {"click", "move", "down", "up"}:
            x = float(event.get("nx", 0)) * vw
            y = float(event.get("ny", 0)) * vh
            if etype == "click":
                await page.mouse.click(x, y)
            elif etype == "move":
                await page.mouse.move(x, y)
            elif etype == "down":
                await page.mouse.move(x, y)
                await page.mouse.down()
            elif etype == "up":
                await page.mouse.up()
        elif etype == "wheel":
            dx = float(event.get("dx", 0))
            dy = float(event.get("dy", 0))
            nx = event.get("nx")
            ny = event.get("ny")
            x = vw / 2
            y = vh / 2
            if nx is not None and ny is not None:
                try:
                    x = max(0.0, min(1.0, float(nx))) * vw
                    y = max(0.0, min(1.0, float(ny))) * vh
                    await page.mouse.move(x, y)
                except (TypeError, ValueError) as e:
                    logger.debug("invalid browser wheel coordinates: %s", e)
            try:
                handled = bool(await page.evaluate(_WHEEL_SCROLL_JS, {"x": x, "y": y, "dx": dx, "dy": dy}))
            except Exception as e:
                logger.debug("browser js scroll failed: %s", e)
                handled = False
            if not handled:
                await page.mouse.wheel(dx, dy)
        elif etype == "key":
            key = event.get("key")
            if key:
                await page.keyboard.press(key)
        elif etype == "text":
            text = event.get("text")
            if text:
                await page.keyboard.type(text)
        elif etype == "navigate":
            url = event.get("url")
            if url:
                await page.goto(url, wait_until="domcontentloaded")
        elif etype == "back":
            await page.go_back(wait_until="domcontentloaded")
        elif etype == "forward":
            await page.go_forward(wait_until="domcontentloaded")
        elif etype == "activate_tab":
            index = event.get("index")
            if isinstance(index, int) and not isinstance(index, bool):
                await self._activate_tab(index)
        if etype != "move":
            self._schedule_input_live_frame()

    # 公 API ——每个元帅都进入了私圈。
    async def navigate(self, url: str) -> PageSnapshot:
        with self._activity():
            return await self._loop.run(self._navigate(url))

    async def snapshot(self) -> PageSnapshot:
        with self._activity():
            return await self._loop.run(self._snapshot())

    async def click(self, ref: int) -> PageSnapshot:
        with self._activity():
            return await self._loop.run(self._click(ref))

    async def type_text(self, ref: int, text: str, submit: bool = False) -> PageSnapshot:
        with self._activity():
            return await self._loop.run(self._type(ref, text, submit))

    async def get_text(self, max_chars: int = 8000) -> str:
        with self._activity():
            return await self._loop.run(self._get_text(max_chars))

    async def screenshot_bytes(
        self,
        full_page: bool = False,
        *,
        image_type: ScreenshotType = "png",
        quality: int | None = None,
    ) -> bytes:
        with self._activity():
            return await self._loop.run(self._screenshot_bytes(full_page, image_type, quality))

    async def live_frame(self) -> bytes:
        with self._activity():
            return await self._loop.run(self._live_frame())

    async def push_live_frame(self) -> None:
        with self._activity():
            await self._loop.run(self._push_live_frame())

    def schedule_live_frames(self) -> None:
        self._loop.submit(self._push_live_frame())

    async def back(self) -> PageSnapshot:
        with self._activity():
            return await self._loop.run(self._back())

    async def current_url(self) -> str | None:
        with self._activity():
            return await self._loop.run(self._current_url())

    async def tabs(self) -> list[BrowserTab]:
        with self._activity():
            return await self._loop.run(self._tabs())

    async def start_screencast(self, on_frame: Callable[[bytes], None]) -> None:
        with self._activity():
            await self._loop.run(self._start_screencast(on_frame))

    async def stop_screencast(self, on_frame: Callable[[bytes], None] | None = None) -> None:
        with self._activity():
            await self._loop.run(self._stop_screencast(on_frame))

    async def dispatch_input(self, event: dict) -> None:
        with self._activity():
            await self._loop.run(self._dispatch_input(event))

    def _submit_close(self) -> Future[Any]:
        close_coro = self._close()
        try:
            return self._loop.submit(close_coro)
        except Exception:
            close_coro.close()
            raise

    async def close(self) -> None:
        close_future = asyncio.wrap_future(self._submit_close())
        close_future.add_done_callback(_consume_future_exception)
        await asyncio.shield(close_future)


class BrowserSessionManager:
    """Process-local registry of per-thread browser sessions.

    Sessions are keyed by ``thread_id`` and each owns a headless Chromium
    process, so a long-running multi-user gateway would otherwise accumulate one
    browser per thread that ever used the tools (a real memory/FD leak). To bound
    that, ``get_session`` lazily evicts sessions that have been idle past
    ``idle_timeout_s`` and enforces a ``max_sessions`` cap by closing the
    least-recently-used unpinned session. Active browser operations and Live
    WebSocket leases are reference-counted, so eviction never closes a session
    while it is in use. Admission is a hard bound: when every existing session
    is pinned, a new thread is rejected instead of exceeding ``max_sessions``.
    Eviction is fire-and-forget on the private Playwright loop so it never
    blocks the caller; the just-requested thread is always kept.
    """

    def __init__(self, *, max_sessions: int = _DEFAULT_MAX_SESSIONS, idle_timeout_s: float = _DEFAULT_IDLE_TIMEOUT_S) -> None:
        self._loop: _PlaywrightLoopThread | None = None
        self._sessions: dict[str, BrowserSession] = {}
        self._last_used: dict[str, float] = {}
        self._max_sessions = max_sessions
        self._idle_timeout_s = idle_timeout_s
        self._lock = threading.Lock()

    def _touch_session(self, key: str) -> None:
        with self._lock:
            if key in self._sessions:
                self._last_used[key] = time.monotonic()

    def _ensure_loop(self) -> _PlaywrightLoopThread:
        if self._loop is None:
            self._loop = _PlaywrightLoopThread()
        return self._loop

    def get_session(
        self,
        thread_id: str | None,
        *,
        headless: bool = True,
        timeout_ms: int = 30000,
        viewport: dict[str, int] | None = None,
        cdp_url: str | None = None,
        allow_unguarded_cdp: bool = False,
        url_guard: Callable[[str], str | None] | None = None,
        egress_resolver: EgressResolver | None = None,
        pin: bool = False,
    ) -> BrowserSession:
        ensure_browser_worker_compatibility()
        if cdp_url and not allow_unguarded_cdp:
            raise RuntimeError("cdp_url uses a browser context where DeerFlow cannot enforce its SSRF request guard; set allow_unguarded_cdp: true only for an explicitly trusted local Chrome session")
        key = thread_id or "default"
        now = time.monotonic()
        evicted: list[BrowserSession] = []
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                evicted.extend(self._collect_idle_locked(keep_key=key, now=now))
                if self._max_sessions > 0 and len(self._sessions) >= self._max_sessions:
                    lru = self._pop_lru_unpinned_locked(excluded_keys={key})
                    if lru is None:
                        raise BrowserSessionCapacityError(f"Browser session capacity is full ({self._max_sessions}); close an active Live browser before opening another")
                    evicted.append(lru)
                session = BrowserSession(
                    self._ensure_loop(),
                    headless=headless,
                    timeout_ms=timeout_ms,
                    viewport=viewport or {"width": 1280, "height": 720},
                    cdp_url=cdp_url,
                    url_guard=url_guard,
                    egress_resolver=egress_resolver,
                    on_activity=lambda: self._touch_session(key),
                )
                self._sessions[key] = session
            if pin:
                session._pin()
            self._last_used[key] = now
            evicted.extend(self._collect_evictable_locked(keep_key=key, now=now))
        for evicted_session in evicted:
            self._schedule_close(evicted_session)
        return session

    @contextlib.contextmanager
    def acquire_session(self, thread_id: str | None, **kwargs: Any):
        """Acquire an atomically pinned session for one browser operation."""
        key = thread_id or "default"
        session = self.get_session(key, pin=True, **kwargs)
        try:
            yield session
        finally:
            self.release_session(key, session)

    def release_session(self, thread_id: str | None, session: BrowserSession) -> None:
        """Release a lease and restore idle/LRU bounds when it becomes evictable."""
        key = thread_id or "default"
        session._unpin()
        now = time.monotonic()
        with self._lock:
            evicted = self._collect_evictable_locked(keep_key=None, now=now) if self._sessions.get(key) is session else []
        for evicted_session in evicted:
            self._schedule_close(evicted_session)

    def _collect_evictable_locked(self, *, keep_key: str | None, now: float) -> list[BrowserSession]:
        """Drop idle/over-cap sessions from the registry; return them for close.

        Must be called under ``self._lock``. When set, ``keep_key`` (the
        just-touched thread) is never evicted so a new request cannot lose its
        session. Lease release passes ``None`` so newly unpinned sessions can
        restore the configured bounds without waiting for another request.
        """
        to_close: list[BrowserSession] = []
        to_close.extend(self._collect_idle_locked(keep_key=keep_key, now=now))
        if self._max_sessions > 0:
            excluded = {keep_key} if keep_key is not None else set()
            while len(self._sessions) > self._max_sessions:
                session = self._pop_lru_unpinned_locked(excluded_keys=excluded)
                if session is None:
                    break
                to_close.append(session)
        return to_close

    def _collect_idle_locked(self, *, keep_key: str | None, now: float) -> list[BrowserSession]:
        """Drop idle, unpinned sessions from the registry."""
        to_close: list[BrowserSession] = []
        if self._idle_timeout_s > 0:
            for other_key, last_used in list(self._last_used.items()):
                if other_key == keep_key:
                    continue
                session = self._sessions.get(other_key)
                if session is not None and session.active_refs:
                    continue
                if now - last_used >= self._idle_timeout_s:
                    session = self._sessions.pop(other_key, None)
                    self._last_used.pop(other_key, None)
                    if session is not None:
                        to_close.append(session)
        return to_close

    def _pop_lru_unpinned_locked(self, *, excluded_keys: set[str]) -> BrowserSession | None:
        candidates = [(last_used, other_key) for other_key, last_used in self._last_used.items() if other_key not in excluded_keys and (session := self._sessions.get(other_key)) is not None and not session.active_refs]
        if not candidates:
            return None
        _, lru_key = min(candidates)
        session = self._sessions.pop(lru_key, None)
        self._last_used.pop(lru_key, None)
        return session

    def _schedule_close(self, session: BrowserSession) -> None:
        loop = self._loop
        if loop is None:
            return
        with contextlib.suppress(Exception):
            loop.submit(session._close())

    async def close_session(self, thread_id: str | None) -> bool:
        key = thread_id or "default"
        with self._lock:
            session = self._sessions.pop(key, None)
            self._last_used.pop(key, None)
        if session is None:
            return False
        await session.close()
        return True

    async def close_all_sessions(self) -> int:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._last_used.clear()
        close_futures: list[asyncio.Future[Any]] = []
        for session in sessions:
            try:
                close_future = asyncio.wrap_future(session._submit_close())
            except Exception as exc:
                logger.debug("browser session close submission failed: %s", exc)
                continue
            close_future.add_done_callback(_consume_future_exception)
            close_futures.append(close_future)
        if close_futures:
            close_group = asyncio.gather(*close_futures)
            close_group.add_done_callback(_consume_future_exception)
            await asyncio.shield(close_group)
        return len(sessions)


_manager: BrowserSessionManager | None = None
_manager_lock = threading.Lock()


def get_browser_session_manager() -> BrowserSessionManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = BrowserSessionManager()
    return _manager


def reset_browser_session_manager() -> None:
    """Test hook: drop the process-local manager without closing sessions."""
    global _manager
    with _manager_lock:
        _manager = None
