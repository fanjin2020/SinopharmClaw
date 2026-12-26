"""Gateway router for inbound GitHub webhook deliveries.

Receives GitHub App / repository webhook events at ``POST /api/webhooks/github``.
This route is intentionally exempt from both the auth and CSRF middleware
(see ``auth_middleware._PUBLIC_PATH_PREFIXES`` and
``csrf_middleware.should_check_csrf``) because GitHub neither sends a
session cookie nor an ``X-CSRF-Token`` header.

Authenticity is enforced via the HMAC-SHA256 signature in the
``X-Hub-Signature-256`` request header, compared in constant time against
the shared secret in the ``GITHUB_WEBHOOK_SECRET`` environment variable.

**The route is fail-closed by default.** If ``GITHUB_WEBHOOK_SECRET`` is
unset, the route is not mounted at all (`/api/webhooks/github` responds
404) so a misconfigured deployment cannot accept forged deliveries. Set
``SINOPHARM_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS=1`` to mount the route
anyway for local development or loopback testing — every delivery is
then accepted unverified with a WARNING log line.

After verification the payload is fanned out by :func:`fanout_event` into
:class:`InboundMessage` instances on the channel bus, one per matching
custom agent binding. The :class:`GitHubChannel` (registered alongside
Feishu/Slack/etc.) takes care of posting the agent's reply back to GitHub.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from app.gateway.github.dispatcher import fanout_event
from app.gateway.utils import constant_time_equals
from app.production_policy import UNVERIFIED, development_exception

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

_SECRET_ENV_VAR = "GITHUB_WEBHOOK_SECRET"
_ALLOW_UNVERIFIED_ENV_VAR = UNVERIFIED

# 我们明确承认的事件。 其他的都仍然返回200(所以
# GitHub 不会重试),而是被记录为“未处理”的能见度。
_KNOWN_EVENTS: frozenset[str] = frozenset(
    {
        "ping",
        "issues",
        "issue_comment",
        "pull_request",
        "pull_request_review",
        "pull_request_review_comment",
    }
)


def _get_webhook_secret() -> str | None:
    """Return the configured webhook secret, or None if unset.

    Read at request time so operators can rotate the secret without a
    full process restart. Treats empty strings as "unset" so a stray
    ``GITHUB_WEBHOOK_SECRET=`` in ``.env`` does not silently disable
    signature verification.
    """
    value = os.environ.get(_SECRET_ENV_VAR)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _unverified_webhooks_allowed() -> bool:
    """Return True iff the explicit dev opt-in for unverified deliveries is set.

    Truthy values: ``1``, ``true``, ``yes``, ``on`` (case-insensitive).
    Anything else (including unset) is False.
    """
    return development_exception(os.environ, UNVERIFIED)


def is_route_enabled() -> bool:
    """Return True iff the GitHub webhook route should be mounted.

    Mounted when either:
        * ``GITHUB_WEBHOOK_SECRET`` is set (production / staging path), or
        * ``SINOPHARM_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS=1`` is set
          (explicit dev/loopback opt-in for testing without a real secret).

    When neither is set the route is intentionally absent — a fresh
    deployment with no secret in env cannot serve forged deliveries
    even by accident. Called by :mod:`app.gateway.app` at router
    inclusion time.
    """
    return _get_webhook_secret() is not None or _unverified_webhooks_allowed()


def _verify_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    """Verify the GitHub ``X-Hub-Signature-256`` HMAC.

    Expected header format: ``sha256=<hex>``. Returns False if the header
    is missing, malformed, or fails constant-time comparison.
    """
    if not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    provided = signature_header.removeprefix("sha256=").strip()
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return constant_time_equals(provided, expected)


def _summarise_event(event: str, payload: dict[str, Any]) -> str:
    """Build a short, human-readable summary for the log line.

    Pulls the most useful identifiers per event type. Falls back to the
    raw action if anything unexpected shows up so we never crash here.
    """
    try:
        action = payload.get("action")
        repo = (payload.get("repository") or {}).get("full_name")

        if event == "ping":
            zen = payload.get("zen")
            hook_id = (payload.get("hook") or {}).get("id")
            return f"ping zen={zen!r} hook_id={hook_id} repo={repo}"

        if event == "pull_request":
            pr = payload.get("pull_request") or {}
            number = pr.get("number") or payload.get("number")
            title = pr.get("title")
            url = pr.get("html_url")
            return f"pull_request action={action} repo={repo} #{number} title={title!r} url={url}"

        if event == "pull_request_review":
            pr = payload.get("pull_request") or {}
            number = pr.get("number")
            review = payload.get("review") or {}
            state = review.get("state")  # 核定数 changes_requested | commented
            author = (review.get("user") or {}).get("login")
            return f"pull_request_review action={action} repo={repo} #{number} state={state} author={author}"

        if event == "issues":
            issue = payload.get("issue") or {}
            number = issue.get("number")
            title = issue.get("title")
            url = issue.get("html_url")
            return f"issues action={action} repo={repo} #{number} title={title!r} url={url}"

        if event == "issue_comment":
            issue = payload.get("issue") or {}
            number = issue.get("number")
            is_pr = "pull_request" in issue
            author = (payload.get("comment") or {}).get("user", {}).get("login")
            return f"issue_comment action={action} repo={repo} #{number} is_pr={is_pr} author={author}"

        if event == "pull_request_review_comment":
            pr = payload.get("pull_request") or {}
            number = pr.get("number")
            author = (payload.get("comment") or {}).get("user", {}).get("login")
            path = (payload.get("comment") or {}).get("path")
            return f"pull_request_review_comment action={action} repo={repo} #{number} path={path} author={author}"

        return f"{event} action={action} repo={repo}"
    except Exception as exc:  # pragma: no cover - defensive
        return f"{event} (summary failed: {exc!r})"


@router.post("/github")
async def receive_github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None, alias="X-GitHub-Event"),
    x_github_delivery: str | None = Header(default=None, alias="X-GitHub-Delivery"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
) -> dict[str, Any]:
    """Receive a GitHub webhook delivery.

    - Verifies the HMAC-SHA256 signature against ``GITHUB_WEBHOOK_SECRET``.
    - Logs the event + delivery id + a one-line payload summary.
    - Returns ``{"ok": True, ...}`` on successful (or no-op) dispatch so
      GitHub marks the delivery successful and does not retry.

    **Transient fan-out failures return 503**, not 200. GitHub does NOT
    automatically retry a failed delivery of any kind — 5xx, timeout, or
    connection error are all simply recorded as failed; see
    https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries.
    Swallowing a transient registry filesystem error or bus publish
    failure into a 200 would mark the delivery successful, so it never
    surfaces as failed in GitHub's Recent Deliveries / Deliveries API and
    a scheduled recovery script filtering on non-OK status (the pattern
    GitHub's own docs recommend) will never flag it for redelivery. That
    is a discoverability problem, not literal unrecoverability — GitHub's
    manual "Redeliver" button and its REST/App redelivery endpoints place
    no failed-status precondition on the delivery id (see
    https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks),
    so an operator who independently identifies this exact delivery can
    still redeliver it by hand within GitHub's ~3-day redelivery window —
    they just get no automated signal telling them to. Returning 503
    keeps the delivery correctly recorded as failed instead, so that same
    manual click, REST call, or recovery script actually finds it rather
    than merely being capable of redelivering it if asked, well inside
    the window the underlying outage usually clears in. The
    `is_route_enabled()` startup check still handles *configuration*
    errors fail-closed (route absent → 404); 503 is reserved for runtime
    failures worth making discoverable and recoverable this way.
    Permanent / non-retryable conditions (unknown event, missing channel
    service) keep returning 200.

    The route is fail-closed: :func:`is_route_enabled` should have already
    prevented this handler from being mounted when no secret is configured.
    The runtime guard below is a defense-in-depth fallback in case
    ``GITHUB_WEBHOOK_SECRET`` was unset *after* startup (e.g. an operator
    rotating env vars without restarting) — without the secret and without
    the explicit unverified opt-in, return 503 rather than accept a
    forgeable delivery.
    """
    role = getattr(request.app.state, "gateway_role", "all")
    if role == "worker":
        raise HTTPException(status_code=404, detail="Not found")
    body = await request.body()

    secret = _get_webhook_secret()
    if secret is None:
        if not _unverified_webhooks_allowed():
            # 如果启动时间 is_route_enabled
            # 被尊重，那么就应该无法到达，但是，不重新启动
            # 就清除秘密的运行时轮回会降落在这里。拒绝交付。
            logger.error(
                "github_webhook: %s is not set and %s=1 not set; rejecting delivery (event=%s delivery=%s)",
                _SECRET_ENV_VAR,
                _ALLOW_UNVERIFIED_ENV_VAR,
                x_github_event,
                x_github_delivery,
            )
            raise HTTPException(
                status_code=503,
                detail=f"Webhook signature verification not configured. Set {_SECRET_ENV_VAR} or {_ALLOW_UNVERIFIED_ENV_VAR}=1 for unverified dev mode.",
            )
        logger.warning(
            "github_webhook: accepting UNVERIFIED delivery (event=%s delivery=%s). %s=1 is set — dev/loopback mode ONLY. Do not use in production.",
            x_github_event,
            x_github_delivery,
            _ALLOW_UNVERIFIED_ENV_VAR,
        )
    else:
        if not _verify_signature(secret, body, x_hub_signature_256):
            logger.warning(
                "github_webhook: signature verification FAILED (event=%s delivery=%s)",
                x_github_event,
                x_github_delivery,
            )
            raise HTTPException(status_code=401, detail="Invalid or missing X-Hub-Signature-256")

    if not x_github_event:
        raise HTTPException(status_code=400, detail="Missing X-GitHub-Event header")

    # 签字核实后进行(核实-当时的)第 JSON (请求数据段。
    try:
        payload: dict[str, Any] = json.loads(body) if body else {}
    except json.JSONDecodeError as exc:
        logger.warning(
            "github_webhook: invalid JSON body (event=%s delivery=%s): %s",
            x_github_event,
            x_github_delivery,
            exc,
        )
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    if x_github_event in _KNOWN_EVENTS:
        logger.info(
            "github_webhook delivery=%s | %s",
            x_github_delivery,
            _summarise_event(x_github_event, payload),
        )
        handled = True
        # 在通道总线上发布入境信息， 因此 ChannelManager 将信件接上并引导它们到正确的习惯智能体。 这里没有直接代理运行的调用。
        from app.channels.service import get_channel_service

        service = get_channel_service()
        if role == "web" and (service is None or service.webhook_inbox is None):
            raise HTTPException(status_code=503, detail="Webhook inbox unavailable")
        if service is None:
            # 永久状态， 而非瞬间失败: ``channels.github``
            # 无法在此部署中启用。 返回503
            # 将标记此送出“ 失败 ”, 并邀请手动“ 转
            # 发” 或操作员的恢复脚本进行重试 —— 毫无意义，
            # 因为每次重试都会击中相同的禁用通道状态， 直到
            # 配置更改。请在200号上继
            # 续检查操作员检查重递的原因。
            # page.
            logger.warning(
                "github_webhook: channel service not available — no agents fired (delivery=%s event=%s)",
                x_github_delivery,
                x_github_event,
            )
            dispatch_result: dict[str, Any] | None = {
                "error": "channel_service_not_available",
                "hint": "add channels.github.enabled: true to config.yaml",
            }
        elif not service.is_channel_enabled("github"):
            # ``channels.github.enabled: false``
            # 是 GitHub 集成的有文件记载的操作员的杀-开关。
            # Webhook 路径本身由 ``GITHUB_WEBHOOK_SECRET``
            # 来管理(未设定时无法关闭),所以一个操作员只要
            # 翻转 ``enabled: false`` 而不解开秘密就会保存
            # 开火智能体每一件货物， 智能体然后发回 GitHub
            # 途经 ``gh``,与文件的关闭开关相矛
            # 盾。 ``fanout_event`` 无法到
            # 达巴士消费者的车厢 ChannelManager.
            # 留在200(永久状态，不短暂)上，而不是在
            # 发送失败，请使用无意义的手写/文字
            # 重发。在 dispatch_result
            # 中显示最近交付面板的原因。
            logger.info(
                "github_webhook: channels.github.enabled=false — skipping fan-out (delivery=%s event=%s)",
                x_github_delivery,
                x_github_event,
            )
            dispatch_result = {"skipped": "channel_disabled"}
        elif role == "web":
            if not x_github_delivery or len(x_github_delivery) > 128:
                raise HTTPException(status_code=400, detail="Invalid or missing X-GitHub-Delivery")
            try:
                await service.webhook_inbox.enqueue(x_github_delivery, x_github_event, payload)
            except Exception as exc:
                logger.error("GitHub 回调入队失败，delivery=%s error=%s", x_github_delivery, type(exc).__name__)
                raise HTTPException(status_code=503, detail="Webhook inbox unavailable") from exc
            dispatch_result = {"queued": True}
        else:
            # 从活的中拉出操作员设置默认的提示控件 ``channels.github``
            # 块，以便调度器可以用作回退既无触发，
            # 又无触发智能体属于自己的 ``github.bot_login``
            # 宣布一个。 CLAUDE.md 文档此字段为全
            # 局默认值 ``require_mention`` 触发器;
            # 读取活配置(它跟踪 UI - 驱动翻转通过
            # ``configure_channel`` ),使所记录的
            # 合同保持诚实，而不会迫使操作员重新启动进程来调试。
            github_channel_config = service.get_channel_config("github") or {}
            raw_default_mention = github_channel_config.get("default_mention_login")
            operator_default_mention_login = raw_default_mention.strip() if isinstance(raw_default_mention, str) else None

            # 让粉丝出场的例外以503,而不是200来宣传。
            # ``fanout_event`` 调用注册(文
            # 件系统)和消息总线。两者都可以瞬间故障(盘打出，
            # 公交队排满,Ayncio取消). 将那些拆入
            # 200会隐藏一个真正的失败: GitHub 将
            # 200作为最终成功，并且从不自动重复任何失败,
            # 包括5xx(见
            # https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries).
            # 200个交货仍可手动重新交付—— GitHub
            # 手动"Redelivers"按钮，
            # REST 再交付终点没有故障状态的先决条件(见
            # https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks)
            # – 但没有任何标记显示操作员或恢复脚本可以这
            # 样做。 503 将发送正确记录为失败， 以便
            # 同一手动点击 REST 呼叫， 或恢复脚本实
            # 际找到并恢复。 启动时间
            # ``is_route_enabled`` 检查仍覆盖了失败关闭
            # * 配置 * 错误。
            try:
                dispatch_result = await fanout_event(
                    service.bus,
                    x_github_event,
                    x_github_delivery,
                    payload,
                    operator_default_mention_login=operator_default_mention_login,
                )
            except Exception as exc:  # noqa: BLE001 — re-raised as 503 below
                logger.exception(
                    "github_webhook: fanout failed (delivery=%s event=%s) — returning 503 (recoverable via manual/API redelivery)",
                    x_github_delivery,
                    x_github_event,
                )
                raise HTTPException(
                    status_code=503,
                    detail=f"fan-out failed for delivery {x_github_delivery!r}: {exc!r}",
                ) from exc
    else:
        logger.info(
            "github_webhook delivery=%s | unhandled event=%s action=%s repo=%s",
            x_github_delivery,
            x_github_event,
            payload.get("action"),
            (payload.get("repository") or {}).get("full_name"),
        )
        handled = False
        dispatch_result = None

    return {
        "ok": True,
        "event": x_github_event,
        "delivery": x_github_delivery,
        "handled": handled,
        "dispatch": dispatch_result,
    }
