"""Per-run policy hooks for the GitHub channel.

The generic ``ChannelManager`` looks up a :class:`ChannelRunPolicy`
keyed on ``msg.channel_name`` and applies it after ``_resolve_run_params``
but before the agent runs. The GitHub channel registers its policy
entry from :func:`register_policy`, called once from the gateway
bootstrap.

Keeping the GitHub-specific provider closure here (rather than inline
in ``ChannelManager``) lets every new webhook channel ship its own
``run_policy.py`` with the same shape, with no edits to the manager.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.channels.message_bus import InboundMessage

logger = logging.getLogger(__name__)


async def inject_github_credentials(msg: InboundMessage, run_context: dict[str, Any]) -> None:
    """Install a GitHub App installation token in ``run_context``.

    The GitHub fan-out dispatcher carries each binding's
    ``installation_id`` in ``msg.metadata["github"]``. We mint a
    short-lived (1h) installation token and put the resulting **string**
    into ``run_context["github_token"]``.

    Why a string and not a closure:
        ``run_context`` is passed to ``client.runs.wait(context=…)``
        on the ``langgraph_sdk`` HTTP client, which JSON-encodes the
        payload before sending it to Gateway's LangGraph-compatible
        runtime over HTTP — even when that runtime is embedded in the
        same process. A Python callable does not survive that
        encoding (``TypeError: Type is not JSON serializable: function``).
        The harness side (``_github_env_from_runtime`` in
        ``packages/harness/deerflow/sandbox/tools.py``) already accepts
        either a ``str`` or a zero-arg sync callable from
        ``runtime.context["github_token"]``; only the ``str`` shape
        round-trips through the SDK transport, so that is what we
        ship.

    Failure modes for autonomous runs that span past the 1h token TTL:
        The minted token is valid for 1h. Most agent runs complete well
        inside that window. Truly long coder runs (multi-hour refactors
        on the higher ``recursion_limit=250`` ceiling) may see a 401 on
        a late ``git push`` / ``gh pr create``. The fix for that —
        re-installing a token-refresh hook on the **runtime side** by
        pushing the ``installation_id`` through ``run_context`` and
        looking up a process-local provider in the harness — is
        deliberately deferred: it crosses the harness/app boundary
        (``tests/test_harness_boundary.py``) and needs a registered
        token-provider lookup, not a string-vs-closure switch.

    Minting on the bus-consumer side (not in the webhook route) keeps
    GitHub's 10s delivery timeout safe. Mint failures propagate up to
    :meth:`ChannelManager._apply_channel_policy`, which logs and lets
    the run proceed without credentials (read-only is better than no
    response).
    """
    if msg.channel_name != "github":
        return
    meta = msg.metadata if isinstance(msg.metadata, dict) else {}
    gh = meta.get("github")
    if not isinstance(gh, dict):
        return
    installation_id = gh.get("installation_id")
    if not isinstance(installation_id, int) or installation_id <= 0:
        return

    from app.gateway.github.app_auth import mint_installation_token

    # Mint并运送了"活字符号串". ``mint_installation_token``
    # 缓存有5min回放，因此随后会以同
    # 一装置为对，再利用被缓存的活字符号，直到~55分入其 TTL.
    # 失败(bad App id,错误 installation_id,
    # 缺失的私钥)传播到
    # ``_apply_channel_policy``,它处理伐木而不丢掉交货。
    token = await mint_installation_token(installation_id)
    run_context["github_token"] = token
    logger.info(
        "[github-run-policy] installed installation token for installation_id=%s (TTL ~1h)",
        installation_id,
    )


def register_policy() -> None:
    """Register the GitHub channel's :class:`ChannelRunPolicy` entry.

    Called once from the gateway bootstrap so the manager finds the
    policy on first delivery. Also invoked at module-import time below
    so test code that constructs a :class:`ChannelManager` directly
    (bypassing the gateway bootstrap) gets the same registration as
    soon as anything inside ``app.gateway.github`` is imported.
    Idempotent — registering twice just overwrites the same row.
    """
    from app.channels.run_policy import CHANNEL_RUN_POLICY, ChannelRunPolicy

    CHANNEL_RUN_POLICY["github"] = ChannelRunPolicy(
        # GitHub Webhook 没有同步人——
        # ask_clarification 会死而复生地跑。
        is_interactive=False,
        interaction_mode="webhook",
        # 自主编码器运行(clone- > edit->测试
        # ->push-> PR )通常需要100多个超步。
        # GitHubAgentConfig.recursion_limit 定义的智能体级设置仍优先。
        # ChannelManager._resolve_run_params 从 msg.metadata 读取它。
        default_recursion_limit=250,
        credentials_provider=inject_github_credentials,
        # GitHub 交货在 Webhook 路线上进行认证
        # HMAC ——从"sender"到 DeerFlow 的绑
        # 定用户编码在智能体所有权 config.yaml (不是频
        # 道连接表). )没有 /connect 每个发车人握手—
        # —选择退出限定身份的大门是让事件达到的 Webhook.
        # 编号智能体即便当 channel_connections
        # 启用=True 用于交互式 IM 频道在同一部署。
        requires_bound_identity=False,
        # GitHub 智能体将自己投放到这一问题/PR 通过 ``gh``
        # CLI 输入沙箱。 频道的 ``send`` 仅限日志的设计。我们
        # 不需要保留一个 HTTP 流线打开 ``runs.wait`` 备
        # 忘 ~6-minute 编码运行，然后看着它死在 SDK's 300s
        # ``httpx.ReadTimeout``. 火灾和遗忘的交换
        # 管理器呼叫 ``runs.create`` (一旦跑道被
        # ``pending`` 立即返回),并跳过忙地上会话的响
        # 应-取出+出行-publish块。 ``ConflictError``
        # 仍然被 ``start_run`` 同步提
        # 升，然后才接受跑道被接受，因此忙地行走的行走路径得以保留。
        fire_and_forget=True,
        # GitHub 's ``send`` 是只记录智能体的帖
        # 子通过 ``gh``,所以忙行行
        # ``THREAD_BUSY_MESSAGE`` 在其他方面是评论家看不见的—
        # —从他们的角度默地放下了同时的评论(问题#4121.).
        # 忙行结束直接固定了对于一个频道来说，缓冲+排水后续。
        # ,其中它是一个真实的，常规地触发的问题。其他
        # fire_and_forget 通道保留数据类默认值
        # False,直到它们拥有相同的只日志发送形状并明确选择。
        buffer_followups_on_busy=True,
    )


# 导入时自动注册。 将 CHANNEL_RUN_POLICY 拆分为
# ``app.channels.run_policy`` (不是
# ``manager`` ) 避免了否则会出现的循环导入: 此模块
# 是通过 github 包导入的， 管理者 shim 方法可以到达。
register_policy()
