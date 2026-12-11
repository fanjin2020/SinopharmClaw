"""Buzz (Nostr) channel: DeerFlow as a member of a Buzz workspace relay.

One NIP-42-authenticated WebSocket to ``relay_url``. Inbound kind-9 chat events are
gated (pubkey allowlist, then mention/DM/thread-follow) and published to the bus;
outbound replies post one kind-9 message and then stream via kind-40003 in-place edits.

Subscriptions are CHANNEL-SCOPED, which is the shape the relay actually serves:

- ``REQ {"kinds":[9]}`` (global) is accepted and answered with EOSE, but the relay
  never fans a chat event out to it -- a connector subscribed that way authenticates
  successfully and then receives nothing, forever. Proved against a live relay.
- ``REQ {"kinds":[9], "#h":[uuid]}`` works, and a multi-value ``#h`` does NOT, so
  there is exactly one chat subscription per channel (matching Buzz's own agent
  harness, whose ``subscribe_channel_from`` is likewise per channel).

So each connection: authenticate, discover the channels this identity belongs to
with a historical ``kinds:[39000]`` REQ, open one ``#h`` chat subscription per
discovered channel, and keep a live ``kinds:[44100,44101] #p=<us>`` subscription so
channels we are added to (or removed from) later are picked up without a reconnect.

Every one of those subscriptions can be killed by a single relay ``CLOSED`` frame,
and each one dying is a *silent* outage (a dead chat subscription deafens one
channel; a dead ``buzz-membership`` stops us ever learning we were added to or
removed from a channel; a dead ``buzz-discovery`` kills the completeness sweep).
So a ``CLOSED`` is recovered rather than merely forgotten -- bounded by
``MAX_RESUBSCRIBE_ATTEMPTS`` per subscription per connection, and only when the
relay's stated reason suggests re-issuing the same REQ could work at all (see
``_is_transient_close``). Every subscription that goes unlistened is named at
WARNING, because "listening to nothing" must never again be indistinguishable from
"nothing is being said".

KNOWN BOUND (CLOSED): the relay caps historical delivery at 2000 events per
subscription and serves them NEWEST-FIRST, even with a ``since``, so a channel
that accumulated more than 2000 unread messages across one disconnect used to
lose the oldest of them -- the relay never sent them and the watermark advanced
past them. The live page's EOSE now drives a descending ``until`` walk over
separate backlog subscription ids (``_on_chat_page_complete``) until the page
comes back under the cap or reaches the ``since`` the walk started from, so the
oldest unread events are fetched instead of skipped. The walk is best effort and
additive: it never touches the live subscription's filter or the watermark, and
any failure simply leaves the pre-existing behaviour in place for the next
reconnect to retry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any
from urllib.parse import urlparse

from app.channels import buzz_nostr
from app.channels.allowed_users import parse_allowed_users, parse_channel_ids
from app.channels.base import Channel
from app.channels.buzz_seen_events import BuzzSeenEventStore
from app.channels.commands import is_known_channel_command
from app.channels.connection_identity import attach_connection_identity, lookup_thread_id
from app.channels.message_bus import InboundMessage, InboundMessageType, InboundQueueFullError, MessageBus, OutboundMessage

logger = logging.getLogger(__name__)

# 接力下的主厅为64KB编辑-内容封顶(kind-40003事件).
EDIT_MAX_BYTES = 60_000

# 最高数额用于计算一个同级供应商 ``created_at`` 在我们的时钟前多远时
# 段可能而且仍然在推进重新订阅水印(见 ``_advance_watermark``。
MAX_FUTURE_SKEW_SECONDS = 60

# 密码在类型39000(元数据缓存上。任何中继成员都
# 可以发布信道元数据，因此这个地图是远程的，并且会长
# 出，不会约束整个过程的寿命。驱逐最老的条目只花费
# 我们 DM 提到该频道的豁免，直到再次看到其元数据
# 在缓存误差上被关闭 ``_is_dm`` 为止)。
MAX_CACHED_CHANNELS = 512

# 描述一个连接可能持有的每道聊天订阅次数。 频道列表是远程的(
# knard- 39000) 元数据和亲友44100会员通知都关闭了
# 线，每个条目都是真实的 REQ 插座上，这个有两次的界限: 远
# 在蜂鸣中继器的每起连接的天花板下(``MAX_SUBSCRIPTIONS = 1024``
# 编号 REQ 并且远远高于任何可信的
# 工作空间。在上限时，我们 REFUSE 会
# 重新订阅和登录，而不是驱逐一个现有的:驱
# 逐会使一个正在工作的频道耳聋，而拒绝让每个
# 固定频道保持完整，并点出不合适的频道名称。
MAX_CHANNEL_SUBSCRIPTIONS = 256

# 订阅 ID。 确定订阅可以单独替换或关闭
# ``CLOSE``,而不扰动同一套接字上的其他人。
DISCOVERY_SUB_ID = "buzz-discovery"
MEMBERSHIP_SUB_ID = "buzz-membership"
CHAT_SUB_PREFIX = "buzz-chat-"
# 背面的页面会使用他们的 OWN 订阅ID, 永远不要使用直播聊天。
# A REQ 将包含 ``until`` 的每个事件都限定在转发器上，
# 因此重用直播ID会默默地停止现场发送， 即是打开页面的一瞬间。
BACKLOG_SUB_PREFIX = "buzz-backlog-"

# 多少次了? 多少遍了? - 多少次了，多少次? ONE 接通后可重
# 新开放订阅 ``CLOSED`` 它，每个连接和每个日期。重新发布
# 一个关闭的 REQ 即刻无条件是紧接接接力的接力圈，它不断关闭(每个
# 接力接力) CLOSED 激起一个 REQ 这激起一个 CLOSED
# 因此，预算是使恢复安全而不是后退:在顶部，我们停下来，大声地说,
# 留待下次重新连接， 它将重建每个订阅。
MAX_RESUBSCRIBE_ATTEMPTS = 3

# 重新订阅尝试之间的后退。 FIRST 重试是即时的: 一次性
# 接力打嗝是常见的情况， 并且应该修复而不设摊位。 以后的复试
# 会退后 (1s, 然后退后 2s), 即持续关闭接力得到的。
# 等待延迟的是在接发读取回回路中，而不是交给背景任务
# -- -- 每一次连接，每一次连接3次最坏情况延
# 迟帧处理比一次任务更便宜，因为任务可以超过自己的插
# 座，将一个 REQ 发射到一个已经不存在的连接中。
RESUBSCRIBE_BASE_DELAY_SECONDS = 1.0

# 接力回答 ONE 订阅 REQ 最多是这么多存储的事件，
# NEWEST - FIRST, 即使过滤器携带一个 ``since``。
# 返回的页面完全如此大小是饱和的: 接力可能挡住旧的匹配事
# 件。 见 ``_on_chat_page_complete``。
RELAY_HISTORY_LIMIT = 2000

# 一个频道的积压在单个连接上被带回了多少个下行 ``until``
# 页)。 在每页 ``RELAY_HISTORY_LIMIT``
# 个事件上，这个封面~100k的信息。绑定存在
# 这样一个不停地回答"饱和"的中继器永远无法给读取回回回环。
MAX_BACKLOG_PAGES = 50

# 接头开启会员订阅直播的距离 BEFORE 有多远。
#
# 没有 ``since`` 中继器重放其存储的全部44100/44101
# 历史，每条连接上:每个历史的"你被添加"读作活版(
# 从此之后我们被从每个事件中移除并重播一次发现的重新订阅频道),
# 每个历史的"你被移除"瞬间不订阅我们仍在使用的频道。
# Anchoring ``since`` 连接时会修正，但一无所有
# ``now`` 将打开一个洞:继电器邮票 ``created_at``
# 与 ITS 时钟，在连接/握手期间公布的会员变更，到
# REQ 出局时，已经真正存在。 这一漏洞既涵盖两个方面，也只可
# 能让会员变更的最后一分钟重播花费，即幂等
# ``_ensure_chat_subscription`` 在频道上已经没有了会员。
# 却只花了一秒钟时间,
MEMBERSHIP_LOOKBACK_SECONDS = 60

# 被约束在被取消的接力回路完成后，需要多长时间 ``stop()``.
STOP_TIMEOUT_SECONDS = 5.0

# NIP -42"机读" ``CLOSED`` "先""甲乙"的前缀。
#
# BEFORE 连接已经完成了 NIP - 42握手，这根本
# 不是拒绝 -- -- 这是预期的靴子序列。 ``_session``
# 故意立即打开控制订阅，以防中继器服务于未经认证
# 的读取。关闭中继答 ``auth-required:``
# 和 ``AUTH`` 挑战，认证分支随后重新打开每个订阅。
# 拒绝导致一个操作员的警告，声称发现/成员追踪在
# 即将到来的确切时间是 DOWN -- -- 观察
# 到现场，在发现完成的同一跑道上，每个频道都订阅，
# 一个全新的频道的型号44100在一秒后被取出。
#
# AFTER 握手同样的原因意味着中继停止接受我
# 们的认证会话， 这是一个真正的停电并保持大声。
#
# "完成了它的 NIP-42握手"意味着中继器有 ACKNOWLEDGED 我
# 们 AUTH 事件(一次) ``OK ... true`` 如果接力没有发出
# 一个... ``_confirm_auth_if_pending``'s 回
# 退),从不单纯地说我们 SENT 现场中继器被观察到仍在处理中。 AUTH
# 我们已发送当它关闭了刚刚重新打开的控制订阅与此相同的原因，所以一个旗帜设置在
# 错误地将它归类为后自动拒
# 绝而不是靴子赛，它仍然是。
_AUTH_REQUIRED_CLOSE_PREFIX = "auth-required:"

# NIP -01要求继电器给 ``CLOSED`` 一
# 个机器可读前缀。这些是重新发售 IDENTICAL
# REQ 无法成功的，所以重试只是与继电器进行斗争:
#   认证要求: -- 中继要 a NIP - 42 AUTH, 它发出
#                     一个 ``AUTH`` 的质疑来表示这样的话。 ``_session``
#                     认证分支一旦完成，每一次订阅都会重新打开，这是真正的恢复。
#   限制 : / 被封: / 哑: -- 此身份不允许读取此内容。
#   无效 : / pow: -- 过滤器本身被拒绝。 相同的过滤器将再次被否决。
_PERMANENT_CLOSE_PREFIXES = (_AUTH_REQUIRED_CLOSE_PREFIX, "restricted:", "blocked:", "mute:", "invalid:", "pow:")

# buzz-relay并不总是使用 NIP -01前缀 -- 当频道被取消访问
# 时，它关闭了一条频道的收发口 e.g. 该频道被存档，或者我们被从中被删除)
# -- NIP -01的通用类别 ``error:``,
# ``rate-limited:`` 离开人可读余下部分的实际状况，所以
# ``error: channel not found`` 是一个永久的穿戴可重试类别的近接口。
# 因此，无论前缀如何，都匹配道词。 匹配有意缩小而一切无
# 比 DEFAULTS TO TRANSIENT:这个整
# 体变化存在的去除失败是静默地耳聋，所以一个未识别的理由决
# 定了"保持听力", ``MAX_RESUBSCRIBE_ATTEMPTS``
# 将猜错的代价限定在这个方向上。
_PERMANENT_CLOSE_MARKERS = ("revoke", "not a member", "not a channel member", "no longer a member", "access denied", "unauthorized", "forbidden", "archiv", "not found", "does not exist")


def _chunk_text(text: str, limit: int = EDIT_MAX_BYTES) -> list[str]:
    """Split *text* into chunks whose UTF-8 ENCODED byte length never exceeds *limit*.

    Operates character-by-character (not on raw encoded bytes), so a multi-byte
    UTF-8 character is always appended to a chunk whole -- it is measured before
    being added and, if it would push the running byte total over *limit*, the
    chunk is flushed first and the character starts the next one. This makes a
    split-mid-character corruption structurally impossible, regardless of
    whether *limit* happens to be a multiple of any character's byte width.
    """
    chunks, current, size = [], [], 0
    for ch in text:
        b = len(ch.encode())
        if size + b > limit and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(ch)
        size += b
    if current:
        chunks.append("".join(current))
    return chunks or [""]


def _is_auth_required_close(reason: str) -> bool:
    """Does the relay's ``CLOSED`` reason say "authenticate first" (NIP-42)?"""
    return (reason or "").strip().lower().startswith(_AUTH_REQUIRED_CLOSE_PREFIX)


# DeerFlow 隐藏的模型- 文本包。 这些是字面标
# 记。 这个代码库注入模型输入， 并且从不输入助手的回覆:
# ``DynamicContextMiddleware`` 复记包装记忆内
# ``<memory>`` 和日期提醒 ``<system-reminder>``;
# ``DurableContextMiddleware`` 将对话
# 摘要、代表团分类账和主动技能 ``<durable_context_data>``。
# 匹配开口标记(而不是单词)是保持普通的回答，只是谈论记忆可出版。
_HIDDEN_CONTEXT_MARKERS = ("<memory>", "<durable_context_data>", "<system-reminder>")


def _hidden_context_marker(text: str) -> str | None:
    """Return the hidden-context wrapper *text* carries, if any."""
    lowered = (text or "").lower()
    return next((marker for marker in _HIDDEN_CONTEXT_MARKERS if marker in lowered), None)


def _is_transient_close(reason: str) -> bool:
    """Could re-issuing the identical REQ plausibly succeed?

    This is the whole distinction between "recover from a relay hiccup" and "fight
    the relay over a channel we are no longer in". It reads only the relay's stated
    reason, so it is exactly as good as what the relay chose to say -- which is why
    the two directions are weighted differently:

    - A recognised *permanent* reason (a NIP-01/NIP-42 category prefix, or
      revocation/removal prose anywhere in the message) is believed and NOT retried.
      Re-subscribing to a channel we have been thrown out of would achieve nothing
      and look like an attack from the relay's side.
    - Anything else -- a generic ``rate-limited:``/``error:`` category, or a
      ``CLOSED`` with no reason at all, which NIP-01 permits -- is treated as
      transient and retried. The connector's worst failure mode is going silently
      deaf, so an unknown reason resolves toward "keep listening";
      ``MAX_RESUBSCRIBE_ATTEMPTS`` is what stops that from becoming a loop when the
      guess is wrong.
    """
    text = (reason or "").strip().lower()
    if text.startswith(_PERMANENT_CLOSE_PREFIXES):
        return False
    return not any(marker in text for marker in _PERMANENT_CLOSE_MARKERS)


def _parse_member_pubkey(value: Any) -> str | None:
    """Return the member's hex pubkey, or None when the entry is not one.

    Shared parse_allowed_users coerces config entries through this, so a
    scalar pubkey is one member and an unusable entry is dropped with a
    warning instead of aborting channel construction.
    """
    try:
        return buzz_nostr.parse_pubkey(str(value))
    except ValueError:
        return None


def _parse_mention_free_channels(mention_free_channels: Any) -> frozenset[str]:
    """Parse Buzz mention exemptions without splitting scalar channel IDs."""
    return parse_channel_ids(
        mention_free_channels,
        logger=logger,
        channel_name="buzz",
        key_name="mention_free_channels",
        warn_on_scalar_separators=True,
    )


class BuzzChannel(Channel):
    _connect: Any = None  # 试验接合:可调用返回的合成接合-管理运输

    def __init__(self, bus: MessageBus, config: dict[str, Any]) -> None:
        super().__init__(name="buzz", bus=bus, config=config)
        self._relay_url = str(config.get("relay_url", "")).strip()
        if not self._relay_url.startswith(("ws://", "wss://")):
            raise ValueError("channels.buzz.relay_url must be a ws:// or wss:// URL")
        # 每接力一个社区 URL (参见设计多社区注释)
        # ,所以中继主机就是这个频道的工作空间: 它的
        # 瞄准范围是内入的去dupe,由。 `/connect`,
        # 而这种检查可以解决那条行回到进入的
        # 路径。计算一次，所以这三个用途永远无法分开。
        self._workspace_id = urlparse(self._relay_url).netloc
        self._private_key_raw = str(config.get("private_key", ""))
        self._keys: buzz_nostr.NostrKeys | None = None  # 解析开始( ), 所以硬币曲线保持懒惰
        self._allowed_users = (
            parse_allowed_users(
                config.get("allowed_users"),
                parse_user_id=_parse_member_pubkey,
                logger=logger,
                channel_name="buzz",
                expected_id="a 64-hex or npub1... member pubkey",
                valid_id_name="member pubkey",
                warn_on_scalar_separators=True,
            )
            or frozenset()
        )
        self._require_mention = bool(config.get("require_mention", True))
        self._mention_free: frozenset[str] = _parse_mention_free_channels(config.get("mention_free_channels"))
        self._channel_meta: dict[str, dict[str, Any]] = {}
        self._stream_targets: dict[tuple[str, str | None], str] = {}
        self._stream_tails: dict[tuple[str, str | None], list[str]] = {}  # 超过零分块的块 ID, 每次对话
        self._last_requester: dict[tuple[str, str | None], str] = {}
        self._pending_auth_challenge: str | None = None  # 从中继的 AUTH 帧设置。_session 中的 NIP-42 流程使用该值。
        self._seen_created_at: dict[str, int] = {}  # 频道 id - > 高水分标记为 PROCESSED created_at
        # (参见_advance_watermark) 持久处理事件
        # id记录。 重新订阅过滤器按设计重放( 包括 ``since`` ),
        # 管理器的输入去dupe在10分钟的进程中 TTL —— 所以没有
        # 持久的ID, 每一次中继重接网关重新启动) 重答每条中的最后一条信息
        # 。这里的 Dedupe 仅按确切事件 id, 从未加时标， 所以它不能
        # 跳过一个真正新的事件。 ``seen_event_store`` 是测试
        # 接合。 默认持续到 ``{base_dir}/channels/``。
        self._seen_events: BuzzSeenEventStore = config.get("seen_event_store") or BuzzSeenEventStore(config.get("seen_event_store_path"))
        self._chat_subscriptions: set[str] = set()  # 频道标识，每个频道有直播 REQ 自动调试 CURRENT 连接
        self._resubscribe_attempts: dict[str, int] = {}  # 子 id - > CLOSED - 回收尝试，用于当前连接/auth
        # Backlog 的寻回状态(见 `_on_chat_page_complete` )
        # :每个子账户对一个 REQ 的历史进行了多少回答，加上步行必须停止的地上。
        # 由子id键入，因为同一频道的活页和积
        # 压页是不同的查询，有不同的答案，一
        # 个事件必须被收取到实际发送它的订阅。
        self._page_seen: dict[str, int] = {}  # 子 id - > 其 REQ 以来的存储事件
        self._page_oldest: dict[str, int] = {}  # id - > 最老 created_at
        self._backlog_floor: dict[str, int | None] = {}  # 频道 id - > 频道 `since` 生活状况 REQ 被发送
        self._backlog_pages: dict[str, int] = {}  # 频道 id - > 下行页面已发布此连接
        self._backlog_until: dict[str, int] = {}  # 频道 id - > 当前积压页面要求的边界
        self._auth_completed = False  # 中继是否已确认此套接字的 NIP-42 握手？参见 _handle_auth_ok 和 _AUTH_REQUIRED_CLOSE_PREFIX。
        self._pending_auth_event_id: str | None = None  # 保存最近发送的 AUTH 事件 ID，等待对应 OK。参见 _handle_auth_ok 和 _confirm_auth_if_pending。
        self._session_started_at: int | None = None  # 打开 CURRENT 套接字的墙上钟。 锁定实况会员过滤器
        self._transport: Any = None
        self._task: asyncio.Task | None = None
        # 运输准入和清理完成是单独的生命周期状态:网关在
        # ``_running`` 清关后，可取消停站(),
        # ChannelService 保留这一具体实例，以便清理
        # retried.
        self._stop_complete = True
        self._seen_events.quiesce()
        self._publish = self.bus.publish_inbound  # 试验接缝 discord.py 平方厘米)

    @property
    def supports_streaming(self) -> bool:
        return True

    # ——生命周期-------------------------------------------------------------------------------------------------------------------------------------------------- -------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._keys = buzz_nostr.parse_private_key(self._private_key_raw)
        if not self._allowed_users:
            # 逐一拒绝是故意的(不像兄弟姐妹一样，空授权
            # 列表意味着“让所有”),所以这不可能是一次硬
            # 失败，而是一个配置的连接频道，它静静地将每
            # 条消息都降下，看起来就像一个中断的转发给操作
            # 员。大声地说一次，它是唯一可以行动的地方。
            logger.warning("[buzz] channels.buzz.allowed_users is empty: EVERY inbound chat message will be dropped (Buzz denies by default). Add member pubkeys (hex or npub) to enable the channel.")
        self._stop_complete = False
        self.bus.subscribe_outbound(self._on_outbound)
        self._spawn_connection()
        self._running = True
        self._seen_events.resume()
        logger.info("[buzz] channel started (relay=%s pubkey=%s allowed_users=%d)", self._relay_url, self._keys.pubkey_hex, len(self._allowed_users))

    def _spawn_connection(self) -> None:
        self._task = asyncio.create_task(self._run_loop(), name="buzz-relay-loop")

    async def stop(self) -> None:
        """Cancel the relay loop and drop every piece of per-connection state.

        Teardown is *bounded* and *coherent*, in that order:

        - Bounded: the cancelled task is awaited via ``asyncio.wait`` rather than
          ``asyncio.wait_for``. ``wait_for`` guarantees the awaited task is
          finished before it raises ``TimeoutError``, so a task that swallows
          ``CancelledError`` (a bug, but the exact case a timeout exists for)
          would hang ``stop()`` forever instead of the intended 5s.
          ``asyncio.wait`` returns after the timeout regardless and cancels
          nothing further, so this always returns.
        - Coherent: the reviewer's finding was that a timed-out ``_task`` was
          dropped while it might still own ``_transport``, leaving an abandoned
          task posting on a socket the channel believed it no longer held. The
          ``finally`` now clears ``_transport`` (so ``_post_event`` fails fast
          rather than writing through a socket nobody owns) alongside ``_task``,
          and the timeout is logged instead of passing silently.

        Per-connection bookkeeping (stream placeholders, overflow tails, last
        requester, half-consumed auth challenge, remote-fed channel metadata,
        per-channel chat subscriptions) is also cleared: those maps key on relay
        event ids and subscription ids from the session being torn down, so a
        later ``start()`` must not resume editing placeholders -- or believe it is
        still subscribed to anything -- from a previous process lifetime. The
        per-channel replay cursors (``_seen_created_at``) deliberately survive, so
        a restart resumes where it left off instead of replaying every channel.

        ``_running`` closes transport admission at the start of teardown, while
        ``_stop_complete`` is set only after the final seen-event flush. Keeping
        those states separate lets ChannelService retry this same instance when
        its outer shutdown timeout cancels ``stop()`` mid-cleanup.

        Seen-event scheduling is quiesced before even the already-stopped guard.
        A relay task abandoned after the bounded wait can therefore record late
        ids as dirty state, but cannot attach new callbacks to a channel the
        service may remove. A repeated ``stop()`` drains that dirty state, while
        ``start()`` explicitly resumes automatic scheduling.
        """
        self._seen_events.quiesce()
        if not self._running and self._stop_complete:
            await self._seen_events.aflush()
            return
        self._stop_complete = False
        self._running = False
        self.bus.unsubscribe_outbound(self._on_outbound)
        if self._task is not None:
            task = self._task
            task.cancel()
            try:
                _, pending = await asyncio.wait({task}, timeout=STOP_TIMEOUT_SECONDS)
                if pending:
                    logger.warning("[buzz] relay loop did not finish within %ss of cancellation; abandoning it", STOP_TIMEOUT_SECONDS)
                elif not task.cancelled() and task.exception() is not None:
                    # _run_loop 设计永远不要在普通连接错
                    # 误上结束(它反向关闭并重试，而查看它的
                    # docstring),但stop()必须仍然完整完成，
                    # 而不是重新提出继电器循环任务中真正的错误。
                    logger.error("[buzz] relay loop task ended with an error during stop: %s", task.exception())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[buzz] failed to await the relay loop task during stop")
            finally:
                self._task = None
                self._transport = None
        self._stream_targets.clear()
        self._stream_tails.clear()
        self._last_requester.clear()
        self._channel_meta.clear()
        self._chat_subscriptions.clear()
        self._resubscribe_attempts.clear()
        self._reset_backlog_state()
        self._auth_completed = False
        self._pending_auth_event_id = None
        self._session_started_at = None
        self._pending_auth_challenge = None
        # 可见的持久性是被连在一起的 FLUSH_DELAY_SECONDS;
        # 一个干净的站点不能丢失仍然留在窗口内的记录，而要重播重新开始。
        await self._seen_events.aflush()
        self._stop_complete = True
        logger.info("[buzz] channel stopped")

    # -- 订阅 --

    @staticmethod
    def _chat_sub_id(channel_id: str) -> str:
        return f"{CHAT_SUB_PREFIX}{channel_id}"

    @staticmethod
    def _backlog_sub_id(channel_id: str) -> str:
        return f"{BACKLOG_SUB_PREFIX}{channel_id}"

    def _reset_backlog_state(self) -> None:
        """Drop every backlog-paging cursor, wherever per-socket state is reset.

        A page cursor only means anything for the connection that opened its REQ: a
        new socket re-sends every subscription, so it must not believe an unfinished
        walk from a dead one is still in flight.
        """
        self._page_seen.clear()
        self._page_oldest.clear()
        self._backlog_floor.clear()
        self._backlog_pages.clear()
        self._backlog_until.clear()

    def _record_page_delivery(self, sub_id: str, ev: dict) -> None:
        """Count one stored event against the subscription that delivered it.

        Counted HERE, from the ``EVENT`` frame's own sub id and BEFORE any gate, so the
        count measures what the RELAY sent rather than what we chose to keep -- a page
        is saturated or not regardless of how many of its events the allowlist or
        mention gates drop. Reading the sub id (not the ``h`` tag) is also what keeps a
        live event from being charged to an in-flight backlog page for the same channel.
        """
        if sub_id not in self._page_seen or ev.get("kind") != buzz_nostr.KIND_CHAT:
            return
        self._page_seen[sub_id] += 1
        created_at = ev.get("created_at")
        if not isinstance(created_at, int):
            return
        current = self._page_oldest.get(sub_id)
        if current is None or created_at < current:
            self._page_oldest[sub_id] = created_at

    def _backlog_filter(self, channel_id: str, floor: int | None, until: int) -> dict:
        """The NIP-01 filter for ONE descending backlog page of *channel_id*.

        ``until`` is the oldest ``created_at`` the previous page carried, and it is
        INCLUSIVE on purpose: NIP-01 ``until`` is an upper bound, so a strict
        ``until - 1`` would drop any sibling event sharing that second with the page
        boundary that the relay's cap had cut off. Re-fetching the boundary second
        instead costs a replay the seen-id record absorbs, which is the direction this
        connector fails in everywhere else.

        ``floor`` is the ``since`` the live REQ was sent with -- frozen at that moment,
        NOT re-read from ``_seen_created_at`` here: processing the newest page advances
        the watermark, and using the moved cursor would exclude exactly the older
        events this query exists to fetch.
        """
        page_filter: dict = {"kinds": [buzz_nostr.KIND_CHAT], "#h": [channel_id], "until": until}
        if floor:
            page_filter["since"] = floor
        return page_filter

    @staticmethod
    def _page_channel(sub_id: str) -> str | None:
        """The channel a page's EOSE belongs to, or ``None`` for a sub we never page."""
        if sub_id.startswith(CHAT_SUB_PREFIX):
            return sub_id[len(CHAT_SUB_PREFIX) :] or None
        if sub_id.startswith(BACKLOG_SUB_PREFIX):
            return sub_id[len(BACKLOG_SUB_PREFIX) :] or None
        return None

    def _chat_filter(self, channel_id: str) -> dict:
        """The NIP-01 filter for ONE channel's chat subscription.

        ``#h`` is not an optimization -- it is the only shape the relay fans kind-9
        events out to (see the module docstring), and it may carry exactly one value.

        ``since`` rides along only once we have a watermark for THIS channel
        (``_seen_created_at``, advanced by ``_advance_watermark``): a channel we
        have not processed anything in yet gets no ``since``, so the relay's default
        backlog applies, and afterwards it is the newest ``created_at`` we have
        already processed in that channel -- so re-subscribing after a drop neither
        replays the whole channel nor silently skips what was published while we
        were disconnected.

        "Processed" means accepted-and-published (or a fully handled ``/connect``),
        never merely received. That is strictly safer for the skip direction: the
        cursor can only ever be lower than it would have been under an
        advance-on-everything rule, so any event that rule would have covered is
        still covered. What it costs is replay -- events we already dropped come
        back after a reconnect and are dropped again by the same gates, which is
        idempotent -- plus one guaranteed redelivery of the boundary event itself,
        since NIP-01 ``since`` is inclusive; the manager's inbound dedupe (keyed on
        our ``event_id`` metadata within this workspace) is what keeps that from
        starting a second run.

        ``since`` narrows the query but does not lift the relay's cap on how much
        history one subscription may be served -- buzz-relay answers with at most
        ``RELAY_HISTORY_LIMIT`` stored events, NEWEST-FIRST. A page that comes back
        saturated is therefore walked back with descending ``until`` queries by
        ``_on_chat_page_complete`` (on ``BACKLOG_SUB_PREFIX`` ids, never this one), so
        the oldest unread events are reached instead of being skipped.
        """
        chat_filter: dict = {"kinds": [buzz_nostr.KIND_CHAT], "#h": [channel_id]}
        since = self._seen_created_at.get(channel_id)
        if since:
            chat_filter["since"] = since
        return chat_filter

    def _discovery_filter(self) -> dict:
        """Historical kind-39000 query: which channels is this identity a member of?

        Deliberately unfiltered beyond the kind. The relay scopes kind-39000 by
        membership itself, returning one stored event per channel we belong to
        followed by EOSE -- adding ``#p`` (an obvious-looking narrowing) matches
        nothing and returns zero channels, verified against a live relay.
        """
        return {"kinds": [buzz_nostr.KIND_CHANNEL_META]}

    def _membership_filter(self) -> dict:
        """Live membership notifications addressed to us: added to / removed from a channel.

        ``since`` is not an optimization, it is the difference between "live" and
        "the entire history of this identity's membership, replayed as news".
        buzz-relay STORES 44100/44101 events and serves history newest-first with a
        default limit of 2000, so an unscoped filter meant every connection:

        - logged "added to channel ...; subscribing" once per historical add, each
          re-issuing the discovery REQ, so one connect produced M+1 discovery passes
          over N stored kind-39000 events (the two "channel discovery complete"
          lines seen live, and the channel that logged as ``<unnamed>`` because the
          44100 path subscribed before its metadata had arrived);
        - re-subscribed every channel we were EVER added to, including ones we have
          since been removed from, burning subscription-cap slots; and
        - let a historical 44101 unsubscribe (and ``_channel_meta.pop``) a channel we
          are still in -- recovered only incidentally, because newest-first ordering
          happens to deliver the oldest add last.

        The window this must not lose is a membership change published DURING the
        connect/auth handshake: it is genuinely live, but the relay stamps it with
        its own clock and it is already in the past by the time the post-auth REQ
        goes out. ``MEMBERSHIP_LOOKBACK_SECONDS`` of slack behind the moment the
        socket opened covers both that window and relay/DeerFlow clock skew. Cost of
        the slack: at most the last minute of membership changes replayed, which is
        idempotent (``_ensure_chat_subscription`` no-ops on an already-subscribed
        channel, and ``_handle_membership_event`` only re-runs discovery when the
        channel's metadata is actually missing). Cost of not having it: a channel we
        were added to during the handshake is never heard from until a reconnect.
        """
        assert self._keys is not None
        started_at = self._session_started_at if self._session_started_at is not None else int(time.time())
        since = max(0, started_at - MEMBERSHIP_LOOKBACK_SECONDS)
        return {"kinds": [buzz_nostr.KIND_MEMBER_ADDED, buzz_nostr.KIND_MEMBER_REMOVED], "#p": [self._keys.pubkey_hex], "since": since}

    async def _open_control_subscriptions(self, ws) -> None:
        """Channel discovery plus membership notifications: the two per-connection subscriptions."""
        await ws.send(buzz_nostr.req_frame(DISCOVERY_SUB_ID, self._discovery_filter()))
        await ws.send(buzz_nostr.req_frame(MEMBERSHIP_SUB_ID, self._membership_filter()))

    async def _ensure_chat_subscription(self, channel_id: str) -> None:
        """Open this channel's chat subscription unless it is already open on this connection.

        Never raises: it runs from the relay read loop, where a failed REQ must not
        take down the connection. A failure simply leaves the channel unsubscribed
        and out of ``_chat_subscriptions``, so the discovery EOSE sweep (or the next
        kind-39000 for it, or a reconnect) retries.
        """
        if not channel_id or channel_id in self._chat_subscriptions:
            return
        transport = self._transport
        if transport is None:
            return  # 连接不存在时，订阅仍按套接字分开维护，并由 _session 重建。
        if len(self._chat_subscriptions) >= MAX_CHANNEL_SUBSCRIPTIONS:
            logger.warning("[buzz] per-channel subscription limit reached (%d); not listening to channel %s", MAX_CHANNEL_SUBSCRIPTIONS, channel_id)
            return
        live_sub_id = self._chat_sub_id(channel_id)
        try:
            await transport.send(buzz_nostr.req_frame(live_sub_id, self._chat_filter(channel_id)))
        except Exception:
            logger.warning("[buzz] failed to subscribe to channel %s; will retry", channel_id, exc_info=True)
            return
        # 瞬间 CLOSED 重新打开活子，而同一频道的积压
        # 页面可能仍然开放，并重新打开活子 REQ 取代行走:
        # 光标对这个窗口 REQ 没有任何意义，所以关
        # 闭孤页，而不是在接线器上留下一个有限度的订阅。
        if self._backlog_pages.get(channel_id) is not None:
            await self._finish_backlog_walk(channel_id, self._backlog_sub_id(channel_id))
        # 冻结这个 REQ 窗口并开始计算它交付的东西，因此它的 EOSE
        # 可以从一个完整的页面中分辨出饱和的一页(后面的更多历史).
        self._backlog_floor[channel_id] = self._seen_created_at.get(channel_id)
        self._page_seen[live_sub_id] = 0
        self._page_oldest.pop(live_sub_id, None)
        self._chat_subscriptions.add(channel_id)
        logger.info("[buzz] listening to channel %s (%s)", self._channel_meta.get(channel_id, {}).get("name") or "<unnamed>", channel_id)

    async def _close_chat_subscription(self, channel_id: str) -> None:
        """Stop listening to one channel, leaving every other subscription on this socket alone."""
        subscribed = channel_id in self._chat_subscriptions
        self._chat_subscriptions.discard(channel_id)
        await self._finish_backlog_walk(channel_id, self._chat_sub_id(channel_id))
        if not subscribed:
            return
        transport = self._transport
        if transport is None:
            return
        try:
            await transport.send(buzz_nostr.close_frame(self._chat_sub_id(channel_id)))
        except Exception:
            logger.warning("[buzz] failed to unsubscribe from channel %s", channel_id, exc_info=True)

    def _claim_resubscribe_attempt(self, sub_id: str) -> int | None:
        """Spend one retry from *sub_id*'s budget for this connection; ``None`` once spent.

        The counter deliberately does NOT reset when a re-subscribe succeeds. A relay
        that accepts the REQ and then closes it again is the exact loop the budget
        exists to bound, and "it worked for a moment" is not evidence that it is
        working. The whole map is reset when the socket (or the auth epoch) changes,
        which is the only event that genuinely makes the past irrelevant.

        Keys are our own subscription ids and only ever added for subscriptions we
        actually held, but a long-lived connection can cycle through many channels,
        so the map is FIFO-capped like the other per-channel maps. Eviction only ever
        hands a channel a fresh retry budget.
        """
        used = self._resubscribe_attempts.get(sub_id, 0)
        if used >= MAX_RESUBSCRIBE_ATTEMPTS:
            return None
        self._resubscribe_attempts[sub_id] = used + 1
        while len(self._resubscribe_attempts) > MAX_CACHED_CHANNELS:
            self._resubscribe_attempts.pop(next(iter(self._resubscribe_attempts)))
        return used + 1

    async def _resubscribe_backoff(self, attempt: int) -> None:
        """Pause before re-issuing a closed REQ; the first attempt is immediate."""
        if attempt <= 1:
            return
        await asyncio.sleep(RESUBSCRIBE_BASE_DELAY_SECONDS * 2 ** (attempt - 2))

    async def _handle_closed(self, sub_id: str, reason: str) -> None:
        """Route a relay ``CLOSED`` frame to the recovery its subscription needs.

        A ``CLOSED`` is the relay dropping a subscription, and EVERY subscription on
        this socket fails silently when that happens: a chat subscription deafens one
        channel, ``buzz-membership`` stops us learning about channels we are added to
        or removed from, ``buzz-discovery`` kills the completeness sweep and the
        "no channels" warning. Forgetting the subscription is therefore only half a
        response -- something has to re-open it, or the connector runs the rest of
        that socket's life quietly missing traffic it believes it is receiving.

        The one close that is NOT an outage is ``auth-required:`` before this
        socket has completed its NIP-42 handshake: that is the bootstrap sequence
        working as designed (opportunistic pre-auth REQs, refused by a closed
        relay, re-opened wholesale by ``_session``'s auth branch). It is handled
        here, ahead of every recovery path, so it consumes neither the
        permanent-refusal branch nor the retry budget and says nothing alarming --
        the previous behaviour warned that discovery/membership tracking was down
        at the exact moment it was coming up. A chat subscription is still dropped
        from the live set, because it genuinely is not subscribed from this moment
        and the auth branch/discovery sweep is what re-opens it.
        """
        if _is_auth_required_close(reason) and not self._auth_completed and not sub_id.startswith(BACKLOG_SUB_PREFIX):
            if sub_id.startswith(CHAT_SUB_PREFIX):
                channel_id = sub_id[len(CHAT_SUB_PREFIX) :]
                self._chat_subscriptions.discard(channel_id)
                await self._finish_backlog_walk(channel_id, sub_id)
            logger.debug("[buzz] relay closed %s pending NIP-42 auth (%s); the auth handshake re-opens it", sub_id, reason or "<no reason>")
            return
        if sub_id == DISCOVERY_SUB_ID or sub_id == MEMBERSHIP_SUB_ID:
            await self._recover_control_subscription(sub_id, reason)
        elif sub_id.startswith(CHAT_SUB_PREFIX):
            await self._recover_chat_subscription(sub_id[len(CHAT_SUB_PREFIX) :], reason)
        elif sub_id.startswith(BACKLOG_SUB_PREFIX):
            # 积压页是最佳努力:失去它只能结束 THIS 连接的行走。
            # 现场订阅没有被触及，接下来的重接会从它的 EOSE 中
            # 重新走出，所以没有什么可以恢复的，也没有令人震惊的报告。
            channel_id = sub_id[len(BACKLOG_SUB_PREFIX) :]
            self._backlog_pages.pop(channel_id, None)
            self._backlog_floor.pop(channel_id, None)
            self._backlog_until.pop(channel_id, None)
            self._page_seen.pop(sub_id, None)
            self._page_oldest.pop(sub_id, None)
            logger.debug("[buzz] relay closed backlog page %s: %s; the live subscription is unaffected", sub_id, reason or "<no reason>")
        else:
            logger.info("[buzz] relay closed unrecognized subscription %s: %s", sub_id, reason or "<no reason>")

    async def _recover_control_subscription(self, sub_id: str, reason: str) -> None:
        """Re-issue a closed ``buzz-discovery`` / ``buzz-membership`` REQ, bounded.

        These two are opened ONLY by ``_open_control_subscriptions`` -- at session
        start and in the auth branch -- so before this existed a post-auth ``CLOSED``
        for either one was terminal for the connection: nothing else in the process
        would ever send that REQ again.

        A permanent reason is not retried here, and for ``auth-required:`` that is
        not a gap: the relay pairs it with an ``AUTH`` challenge, and ``_session``'s
        auth branch re-opens both control subscriptions once the NIP-42 handshake
        completes. Re-issuing here as well would only race that. (The *pre*-auth
        ``auth-required:`` case never reaches this function at all -- see
        ``_handle_closed`` -- because there nothing is down.)

        The two permanent branches are logged separately because they are not the
        same outage. A relay demanding re-authentication mid-session is recovered
        by the next ``AUTH`` challenge; a ``restricted:``/``blocked:``/``invalid:``
        refusal is not recovered until the connection is rebuilt. Saying "down
        until the next reconnect or NIP-42 re-auth" for both was what made the
        bootstrap warning read as an outage report.
        """
        logger.warning("[buzz] relay closed control subscription %s: %s", sub_id, reason or "<no reason>")
        if not _is_transient_close(reason):
            if _is_auth_required_close(reason):
                logger.warning("[buzz] relay demanded re-authentication for %s AFTER this connection completed NIP-42 auth. It stays down until the relay's next AUTH challenge re-opens it, or until the next reconnect.", sub_id)
            else:
                logger.warning("[buzz] not re-opening %s: the relay refused it. Channel discovery/membership tracking is down until the next reconnect.", sub_id)
            return
        attempt = self._claim_resubscribe_attempt(sub_id)
        if attempt is None:
            logger.warning("[buzz] gave up re-opening control subscription %s after %d attempts; it stays down until the next reconnect", sub_id, MAX_RESUBSCRIBE_ATTEMPTS)
            return
        await self._resubscribe_backoff(attempt)
        transport = self._transport
        if transport is None:
            return  # 等待重试期间套接字已关闭，由 _session 重建状态。
        sub_filter = self._discovery_filter() if sub_id == DISCOVERY_SUB_ID else self._membership_filter()
        try:
            await transport.send(buzz_nostr.req_frame(sub_id, sub_filter))
        except Exception:
            logger.warning("[buzz] failed to re-open control subscription %s", sub_id, exc_info=True)
            return
        logger.info("[buzz] re-opened control subscription %s (attempt %d/%d)", sub_id, attempt, MAX_RESUBSCRIBE_ATTEMPTS)

    async def _recover_chat_subscription(self, channel_id: str, reason: str) -> None:
        """Re-open one channel's chat subscription after the relay closed it, bounded.

        Only for a subscription we actually held. A ``CLOSED`` frame is relay-supplied
        input, so treating one for an unknown channel as a recovery would let any
        relay induce a chat subscription to a channel of its choosing simply by naming
        it -- and would also let it grow ``_resubscribe_attempts`` without bound.

        The channel is dropped from ``_chat_subscriptions`` first, unconditionally: it
        is genuinely not subscribed from this moment, and leaving it there would make
        the retry (and any later kind-44100 or discovery sweep) a no-op -- the original
        reason ``_forget_subscription`` existed.
        """
        if channel_id not in self._chat_subscriptions:
            logger.info("[buzz] relay closed chat subscription for channel %s, which we were not subscribed to: %s", channel_id, reason or "<no reason>")
            return
        self._chat_subscriptions.discard(channel_id)
        await self._finish_backlog_walk(channel_id, self._chat_sub_id(channel_id))
        name = self._channel_meta.get(channel_id, {}).get("name") or "<unnamed>"
        logger.warning("[buzz] relay closed the chat subscription for channel %s (%s), so it is now UNLISTENED: %s", name, channel_id, reason or "<no reason>")
        if not _is_transient_close(reason):
            # 被从频道删除，或未授权阅读:重新订阅将会在不再是我们频道的
            # 频道上与接力相对抗。 元数据条目被故意被单独留置——下一
            # 张发现口是关于会员身份的权威性，而
            # ``_on_discovery_complete`` 已经记录了一个被忽略条目
            # 的一- REQ -per-stale-channel成本。
            logger.warning("[buzz] not re-subscribing to channel %s: the relay's reason says the subscription is no longer ours", channel_id)
            return
        attempt = self._claim_resubscribe_attempt(self._chat_sub_id(channel_id))
        if attempt is None:
            logger.warning("[buzz] gave up re-subscribing to channel %s (%s) after %d attempts; it stays unlistened until the next reconnect", name, channel_id, MAX_RESUBSCRIBE_ATTEMPTS)
            return
        await self._resubscribe_backoff(attempt)
        await self._ensure_chat_subscription(channel_id)

    def _confirm_auth_if_pending(self) -> None:
        """Fallback NIP-42 confirmation for a relay that never sends an ``OK`` for AUTH.

        NIP-42 says a relay SHOULD reply ``OK`` to an AUTH event, but "should" is
        not "does", and this connector must not depend on relay behaviour it
        cannot control to ever leave its pre-auth-confirmed state. Without this
        fallback, a relay that silently accepts the AUTH but never sends an ``OK``
        would leave ``_auth_completed`` false for the rest of the connection, and
        EVERY later ``auth-required:`` close would misclassify as bootstrap noise
        -- the same lie this whole fix removes, just permanently instead of for
        one race window.

        Chosen over a bounded sleep/timeout: this is driven by the relay's own
        response rather than the wall clock, so it needs no sleep, cannot fire
        early, and adds no unbounded wait to the read loop. Reaching the discovery
        subscription's EOSE is a safe signal because it only happens on a REQ the
        relay actually served: an auth-rejecting relay CLOSEs the just-reopened
        control subscriptions instead (routed to ``_handle_closed``, never here),
        so seeing EOSE without a CLOSED first is itself proof the AUTH we sent was
        accepted, explicit ``OK`` or not.

        Scoped to "we sent an AUTH and have not yet seen an ``OK`` for it"
        (``_pending_auth_event_id`` set) so it can never fire before an AUTH was
        even attempted -- where "not yet authenticated" is already the correct
        read and this must stay a no-op.
        """
        if self._pending_auth_event_id is None:
            return
        self._pending_auth_event_id = None
        self._auth_completed = True
        logger.info("[buzz] treating successful discovery as implicit NIP-42 confirmation (relay sent no explicit OK for our AUTH event)")

    async def _on_discovery_complete(self) -> None:
        """EOSE for the discovery subscription: every channel we belong to has now been sent.

        Chat subscriptions are opened as each kind-39000 arrives, so this is normally
        a no-op sweep. It exists because that is the point where the result can be
        relied on: a channel whose REQ failed mid-discovery is retried here, and a
        connector that discovered nothing is called out rather than sitting silent.

        The sweep runs over the whole metadata cache rather than only what this
        connection discovered, which can re-subscribe to a channel we were removed
        from while disconnected (kind-44101 prunes the cache, but only if we were
        connected to receive it). That is self-correcting and deliberately not
        engineered around: the relay answers with ``CLOSED``, whose reason names a
        removal or a revocation, so ``_recover_chat_subscription`` classifies it as
        permanent, drops the subscription, and does NOT retry -- the cost is one REQ
        per stale channel per reconnect and never a wrong-channel message, since the
        allowlist and signature gates are what decide whether anything is acted on.

        Also the (fallback) point where ``_confirm_auth_if_pending`` is given its
        chance to run: reaching this EOSE at all is only possible on a REQ the
        relay actually served, which is evidence the AUTH we sent was accepted even
        if the relay never sent an explicit ``OK`` for it. See that method's
        docstring for why this is a safe signal and why a bounded sleep was not
        used instead.
        """
        self._confirm_auth_if_pending()
        for channel_id in list(self._channel_meta):
            await self._ensure_chat_subscription(channel_id)
        if self._chat_subscriptions:
            logger.info("[buzz] channel discovery complete: listening to %d channel(s)", len(self._chat_subscriptions))
        else:
            logger.warning("[buzz] channel discovery returned no channels: this identity is not a member of any channel on %s (add it with `buzz channels add-member`)", self._relay_url)

    async def _on_chat_page_complete(self, sub_id: str) -> None:
        """EOSE for a chat or backlog page: walk the backlog back if the page was saturated.

        The relay serves at most ``RELAY_HISTORY_LIMIT`` stored events per REQ,
        newest-first, so a channel that accumulated more than that while we were
        disconnected has its OLDEST unread events simply never sent -- and the
        watermark advances past them as the newer ones are processed. That was the one
        remaining path in this connector that could skip a message outright.

        A page that came back at exactly the cap is the signal: there may be older
        matching events the relay held back. This re-asks with ``until`` set to the
        oldest ``created_at`` that page carried -- on a SEPARATE backlog subscription id,
        so the bounded query can never replace the live one -- and repeats until a page
        comes back under the cap (the history is exhausted) or reaches the ``since`` the
        walk started from (everything at or before that is already processed).

        If a saturated backlog page does not descend past its requested ``until``,
        stop and warn instead of repeating the same inclusive timestamp bucket.
        Moving ``until`` back a second could skip unread events in that bucket.
        A channel removal or live-subscription close also ends the walk; queued
        backlog events and EOSEs cannot continue it after cleanup.

        A floor (the live REQ's ``since``, frozen in ``_backlog_floor``) is REQUIRED:
        without one the walk has no semantic stop short of ``MAX_BACKLOG_PAGES``, which
        is the case on a channel's first connect (no stored watermark) and again after a
        ``MAX_CACHED_CHANNELS`` eviction of its cursor. Walking there would turn the
        newest-2000 first-connect replay into up to ``MAX_BACKLOG_PAGES *
        RELAY_HISTORY_LIMIT`` events per channel, so the walk is skipped and first-connect
        behaviour stays exactly as it was. The backlog-loss case this method exists for
        always has a watermark (``_seen_created_at`` survives reconnects and restarts),
        so it always has a floor.

        Best effort by construction: every exit here (no transport, a raised ``send``,
        no floor, the page bound, a page under the cap) only means no further page is
        fetched -- exactly the behaviour that existed before this method did. Nothing
        about the live subscription, its filter, or the watermark is touched, so a
        failure can never make delivery worse than it already was.
        """
        channel_id = self._page_channel(sub_id)
        if channel_id is None or channel_id not in self._chat_subscriptions or sub_id not in self._page_seen:
            return
        oldest = self._page_oldest.get(sub_id)
        saturated = oldest is not None and self._page_seen.get(sub_id, 0) >= RELAY_HISTORY_LIMIT
        floor = self._backlog_floor.get(channel_id)
        # 没有地板就意味着没有行走——见道克弦:首先连接和被拆的光
        # 标没有东西可以停住，所以它们保持了最新的2000年行为。
        if not saturated or floor is None or oldest <= floor:
            await self._finish_backlog_walk(channel_id, sub_id)
            return
        previous_until = self._backlog_until.get(channel_id)
        if sub_id == self._backlog_sub_id(channel_id) and previous_until is not None and oldest >= previous_until:
            # NIP -01的兼容 `until` 可以回还同为全时戳活桶。
            # 切掉第二秒就可以跳过那桶里未读到的事件
            logger.warning("[buzz] stopped paging channel %s backlog: no timestamp progress below created_at=%d; remaining history was not fetched on this connection", channel_id, previous_until)
            await self._finish_backlog_walk(channel_id, sub_id)
            return
        pages = self._backlog_pages.get(channel_id, 0)
        if pages >= MAX_BACKLOG_PAGES:
            logger.warning("[buzz] stopped paging channel %s backlog after %d page(s); history older than created_at=%d was not fetched on this connection", channel_id, pages, oldest)
            await self._finish_backlog_walk(channel_id, sub_id)
            return
        transport = self._transport
        if transport is None:
            return  # 无套接字: 下一个连接从活页 EOSE 重走此段
        backlog_sub_id = self._backlog_sub_id(channel_id)
        self._backlog_pages[channel_id] = pages + 1
        self._backlog_until[channel_id] = oldest
        self._page_seen[backlog_sub_id] = 0
        self._page_oldest.pop(backlog_sub_id, None)
        try:
            await transport.send(buzz_nostr.req_frame(backlog_sub_id, self._backlog_filter(channel_id, floor, oldest)))
        except Exception:
            logger.warning("[buzz] failed to page channel %s backlog below created_at=%d; older history stays unread until the next reconnect", channel_id, oldest, exc_info=True)
            await self._finish_backlog_walk(channel_id, sub_id)
            return
        logger.info("[buzz] paging back channel %s backlog (page %d) below created_at=%d", channel_id, self._backlog_pages[channel_id], oldest)

    async def _finish_backlog_walk(self, channel_id: str, sub_id: str) -> None:
        """Clear a channel's walk state and close its backlog page if one is open.

        Closing matters: a backlog REQ carries ``until``, so leaving it open would keep
        a bounded, non-live subscription alive on the relay for the rest of the socket's
        life for no benefit.
        """
        backlog_sub_id = self._backlog_sub_id(channel_id)
        backlog_open = self._backlog_pages.pop(channel_id, None) is not None
        self._backlog_floor.pop(channel_id, None)
        self._backlog_until.pop(channel_id, None)
        for tracked in {sub_id, self._chat_sub_id(channel_id), backlog_sub_id}:
            self._page_seen.pop(tracked, None)
            self._page_oldest.pop(tracked, None)
        if backlog_open:
            transport = self._transport
            if transport is not None:
                try:
                    await transport.send(buzz_nostr.close_frame(backlog_sub_id))
                except Exception:
                    logger.debug("[buzz] failed to close backlog page %s", backlog_sub_id, exc_info=True)

    def _handle_auth_ok(self, event_id: str, accepted: bool, message: str) -> None:
        """React to a relay ``OK`` acknowledgment, specifically for our outstanding NIP-42 AUTH event.

        NIP-01 sends ``["OK", <event_id>, <accepted>, <message>]`` for every event
        this connector publishes -- a chat post, an edit, an AUTH -- not only AUTH,
        and this connector does not otherwise track its own published event ids to
        correlate them against. So anything that is not the one outstanding AUTH
        event id is silently ignored here: a rejected chat publish is a delivery
        problem for ``send()``'s own retry path, not this session's auth
        bookkeeping.

        This -- the relay's own affirmative reply for the EXACT event id we sent
        -- is what is allowed to flip ``_auth_completed``, never the act of
        sending the AUTH event itself. Sending only means we tried: a live relay
        was observed still processing the AUTH it would eventually accept while it
        closed the just-reopened control subscriptions with ``auth-required:``, and
        a flag set at send-time misread that ordinary bootstrap tail as a genuine
        post-auth refusal (see ``_AUTH_REQUIRED_CLOSE_PREFIX`` and
        ``_handle_closed``). A relay that never sends an ``OK`` at all is covered
        by ``_confirm_auth_if_pending``'s fallback instead.

        ``OK ... false`` is the other half of this fix: the relay REJECTED our
        AUTH, which is a real, actionable problem (a bad key, clock skew outside
        the relay's tolerance, a relay-side policy) and is logged loudly here
        rather than silently leaving the connection merely "not yet
        authenticated". It must never set ``_auth_completed`` -- the session stays
        in its pre-auth-confirmed state, quiet-recoverable the normal way if a
        fresh ``AUTH`` challenge arrives.
        """
        if event_id != self._pending_auth_event_id:
            return
        self._pending_auth_event_id = None
        if accepted:
            self._auth_completed = True
            logger.info("[buzz] relay acknowledged our NIP-42 AUTH event")
        else:
            logger.warning("[buzz] relay REJECTED our NIP-42 AUTH event: %s", message or "<no reason given>")

    async def _session(self, ws) -> None:
        """Run one relay connection's lifetime: authenticate, discover, subscribe, read frames.

        ``self._transport`` is set for the duration of this connection so ``send()``
        / ``_post_event()`` can post outbound events on it, and is unconditionally
        cleared in ``finally`` on the way out -- including on error -- so a stale
        reference can never survive past this connection (``_post_event`` reads it
        fresh on every call and raises when it is ``None``; see its docstring).
        ``_chat_subscriptions`` is per-socket bookkeeping and is cleared alongside
        it, so the next connection re-sends every REQ instead of believing
        subscriptions from a dead socket are still live.

        NIP-42 auth is opportunistic, not upfront: discovery/membership REQs are
        sent immediately in case the relay allows unauthenticated reads, but
        ``handle_relay_frame`` records any ``AUTH`` challenge the relay sends onto
        ``self._pending_auth_challenge``, and this loop reacts to it the next time
        around by signing and sending the AUTH event and then RE-RUNNING DISCOVERY
        -- our relay is closed, so the pre-auth REQs may have been rejected, and
        without redoing them we would end up authenticated but listening to nothing.
        The per-channel subscription set is dropped at the same moment for the same
        reason: a chat REQ issued pre-auth may have been rejected too, so it must
        not be remembered as live. A fresh challenge is per-connection (the relay
        mints a new one on every new socket), so all of this runs again from
        scratch on every reconnect.

        ``_resubscribe_attempts`` (the per-subscription ``CLOSED``-recovery budget)
        is reset at exactly those two points, and for the same reason: a pre-auth
        REQ that the relay closed because we had not authenticated yet is recovered
        wholesale by the auth branch, and must not spend the budget that protects the
        authenticated session from a relay that keeps closing a live subscription.

        ``_auth_completed`` is the same boundary expressed as a flag, and it is
        strictly per socket (cleared on entry AND in ``finally``): it is what lets
        ``_handle_closed`` tell the expected bootstrap ``auth-required:`` refusal
        apart from a relay that stops honouring an already-authenticated session.

        It is set ONLY once the relay has ACKNOWLEDGED our AUTH event with a
        matching ``OK ... true`` (``_handle_auth_ok``) -- never merely because we
        sent one. A live relay was observed still processing the AUTH we had
        already sent when it closed the just-reopened control subscriptions with
        this same ``auth-required:`` reason, so a flag set at send-time
        misclassified the tail of the ordinary bootstrap race as a post-auth
        refusal (the operator-facing warning that started this fix). Sending AUTH
        here only records ``_pending_auth_event_id`` so the eventual ``OK`` can be
        matched back to it; a relay that never sends one at all is covered by
        ``_confirm_auth_if_pending``'s fallback (see its docstring). A relay that
        REJECTS the AUTH (``OK ... false``) is a real, actionable problem and is
        logged loudly by ``_handle_auth_ok`` -- without ever setting this flag, so
        the connection is never mistaken for authenticated.
        """
        self._transport = ws
        self._session_started_at = int(time.time())
        self._chat_subscriptions.clear()
        self._resubscribe_attempts.clear()
        self._reset_backlog_state()
        self._auth_completed = False
        self._pending_auth_event_id = None
        try:
            await self._open_control_subscriptions(ws)
            async for raw in ws:
                await self.handle_relay_frame(raw)
                if self._pending_auth_challenge is not None:
                    assert self._keys is not None
                    challenge = self._pending_auth_challenge
                    self._pending_auth_challenge = None
                    auth = buzz_nostr.build_auth_event(self._keys, self._relay_url, challenge, created_at=int(time.time()))
                    self._pending_auth_event_id = auth["id"]
                    await ws.send(json.dumps(["AUTH", auth], separators=(",", ":")))
                    self._chat_subscriptions.clear()
                    self._resubscribe_attempts.clear()
                    self._reset_backlog_state()
                    await self._open_control_subscriptions(ws)
        finally:
            self._transport = None
            self._chat_subscriptions.clear()
            self._resubscribe_attempts.clear()
            self._reset_backlog_state()
            self._auth_completed = False
            self._pending_auth_event_id = None
            self._session_started_at = None

    async def _run_loop(self) -> None:
        """Own the relay connection for the channel's lifetime: connect, run one session, retry forever.

        Runs as the asyncio task ``_spawn_connection`` starts; ``stop()`` cancels it.
        Every sibling connector (wecom.py, discord.py, feishu.py) delegates
        reconnection to its vendor SDK -- Buzz has no SDK, so this loop owns
        reconnect/backoff itself: exponential backoff capped at 60s with jitter
        (so a thundering herd of Buzz-connected agents restarting together does not
        all retry in lockstep), reset to 0 after any connection that actually got
        established (so a long stable run doesn't leave a stale attempt count that
        punishes the next transient blip with a large initial delay).

        A clean stream end -- ``_session`` returning normally because the relay
        closed the socket on us -- is treated the same as a connection error: both
        fall through to the backoff-and-retry below rather than ending the loop,
        because for a relay client "the peer hung up" is exactly the situation
        reconnection exists for.

        ``asyncio.CancelledError`` is re-raised immediately rather than reaching the
        generic ``except Exception`` below -- it isn't an ``Exception`` subclass in
        the supported Python version anyway, but the explicit clause documents the
        contract: this is how the guarded ``stop()`` (Task 3) actually stops this
        otherwise-infinite loop, and it must never be swallowed here.

        Untrusted relay input is guarded one layer down: ``handle_relay_frame``
        already logs-and-drops a non-JSON payload or a malformed ``EVENT`` instead
        of raising, so a single bad frame reaches neither this loop's
        ``except Exception`` (reconnect) nor kills the read loop -- it is simply
        skipped and iteration continues.
        """
        attempt = 0
        while True:
            try:
                if self._connect is not None:
                    ws = await self._connect()
                else:
                    import websockets

                    ws = await websockets.connect(self._relay_url)
                async with ws:
                    attempt = 0  # 仅在连接实际建立后重置
                    await self._session(ws)
                # 清流端(中继关闭在我们身上):也用回放重联。
                attempt += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempt += 1
                logger.warning("[buzz] relay connection error (attempt %d): %s", attempt, exc)
            # 控制计数器本身， 不只是延迟: 2**10 已
            # 经超过60s的上限, 所以夹住这里使开源计算
            # 无限期地便宜而不是增加尝试计数( 和2** 尝
            # 试背后的更深的数学) 而不限制在很长的一段时间
            # outage.
            attempt = min(attempt, 10)
            delay = min(60, 2**attempt) + random.uniform(0, 1)
            await asyncio.sleep(delay)

    # --入-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出-出

    async def handle_relay_frame(self, raw: str) -> None:
        """Route one raw relay WebSocket frame (Task 6 calls this per frame received).

        Relay input is untrusted: a non-JSON payload, an unexpected frame shape, or
        an ``EVENT`` payload whose tags/timestamp are malformed is logged and dropped
        rather than raised, so one bad frame can never crash the read loop.

        Every ``EVENT`` is signature-verified (``buzz_nostr.verify_event``) here,
        at the single entry point, BEFORE either handler runs. The relay operator
        is not necessarily the DeerFlow operator on a team-run Buzz relay, and
        ``ev["pubkey"]`` is just a field in a relay-supplied JSON object -- without
        this check a malicious or compromised relay could name any allowlisted
        author it liked and trigger tool-executing runs, or bind a victim's pubkey
        to an attacker's DeerFlow account through ``/connect``. Both handlers make
        authorization decisions from the event (the chat gate uses ``pubkey`` as
        the principal; kind-39000 metadata can relax the mention requirement), so
        verifying at the choke point rather than inside each one leaves no path
        where an unverified event reaches a decision.

        Chosen over verifying later, behind the cheap self/kind/channel gates, on
        purpose: a Schnorr verify is tens of microseconds against human-rate chat
        traffic, so the throughput saved by gating first is worth less than the
        guarantee that no future edit can reorder a gate ahead of the check.
        """
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[buzz] non-JSON relay frame ignored")
            return
        if not isinstance(frame, list) or not frame:
            return
        kind = frame[0]
        if kind == "AUTH" and len(frame) >= 2:
            self._pending_auth_challenge = str(frame[1])
        elif kind == "OK" and len(frame) >= 3:
            self._handle_auth_ok(str(frame[1]), frame[2] is True, str(frame[3]) if len(frame) >= 4 else "")
        elif kind == "EOSE" and len(frame) >= 2:
            sub_id = str(frame[1])
            if sub_id == DISCOVERY_SUB_ID:
                await self._on_discovery_complete()
            else:
                # 仅一个聊天/回放 EOSE 页面在这里做任何事情。会
                # 员订阅 EOSE (以及任何未识别的)不需要任何行动。
                await self._on_chat_page_complete(sub_id)
        elif kind == "CLOSED" and len(frame) >= 2:
            await self._handle_closed(str(frame[1]), str(frame[2]) if len(frame) >= 3 else "")
        elif kind == "EVENT" and len(frame) >= 3 and isinstance(frame[2], dict):
            ev = frame[2]
            sub_id = str(frame[1])
            if sub_id.startswith(BACKLOG_SUB_PREFIX):
                channel_id = self._page_channel(sub_id)
                if channel_id not in self._chat_subscriptions or sub_id not in self._page_seen:
                    return  # 将已关闭或已替换的积压页面中的帧排入列中
            # BEFORE 任何门(见
            # `_record_page_delivery`),所以一个饱和
            # 的页面被认出，然而它的许多事件都掉入了大门。
            self._record_page_delivery(sub_id, ev)
            if not buzz_nostr.verify_event(ev):
                logger.warning("[buzz] dropped relay event with an invalid id/signature (claimed pubkey=%s kind=%s)", ev.get("pubkey"), ev.get("kind"))
                return
            try:
                ev_kind = ev.get("kind")
                if ev_kind == buzz_nostr.KIND_CHANNEL_META:
                    channel_id = self._handle_meta_event(ev)
                    if channel_id:
                        await self._ensure_chat_subscription(channel_id)
                elif ev_kind == buzz_nostr.KIND_CHAT:
                    await self._handle_chat_event(ev)
                elif ev_kind in (buzz_nostr.KIND_MEMBER_ADDED, buzz_nostr.KIND_MEMBER_REMOVED):
                    await self._handle_membership_event(ev)
            except InboundQueueFullError:
                # 退出至 _run_loop，以便从
                # 最后处理的水位点重新连接。接收端
                # 恢复容量后可从中继历史重试该消息。
                raise
            except Exception:
                # 深度防御原本形状良好的标记/时标 EVENT 框架
                # ( 选项)e.g. 非整数 created_at,或
                # “tags”字段，该字段不是列表的[名，值,.]。
                logger.warning("[buzz] malformed relay event ignored", exc_info=True)
        # 其他 EOSE / NOTICE 框架不需要行动

    def _handle_meta_event(self, ev: dict) -> str | None:
        """Cache kind-39000 channel metadata: ``d`` = channel id, ``t`` = type, ``name``.

        Returns the channel id it cached (or ``None``), because kind-39000 is also
        the channel-DISCOVERY event: the caller turns each one into that channel's
        chat subscription. The two uses share one handler on purpose -- the set of
        channels we hold metadata for is exactly the set we are a member of.

        Trust assumption (authorship, not authenticity): ``handle_relay_frame``
        has already proved this event really was signed by the pubkey it names,
        but this does not check WHICH pubkey that is. In the Buzz protocol,
        kind-39000 channel-discovery events are expected to be published by the
        relay's own keypair, not by ordinary members. So any relay member able to
        publish an event can still legitimately sign one and mark an arbitrary
        channel ``type: "dm"``, which relaxes the mention gate for that channel
        (see ``_is_dm``) — it does NOT bypass the independent pubkey allowlist
        gate in ``_handle_chat_event``. Closing this gap needs a trusted relay
        pubkey to check the author against, and nothing already configured
        identifies one: ``relay_url`` is a network address, not a signing key.
        Deliberately left as a follow-up rather than inventing a new required
        config key (e.g. ``relay_pubkey``) for it here.

        The cache is remote-fed, so it is capped (``MAX_CACHED_CHANNELS``) on a
        first-in-first-out basis: an unbounded map would let any member grow this
        process's memory one forged ``d`` tag at a time. Eviction is safe by
        construction — a channel we hold no metadata for is treated as a non-DM
        (``_is_dm`` fails closed), and the next kind-39000 event for it repopulates
        the entry.
        """
        d_values = buzz_nostr.tag_values(ev, "d")
        if not d_values:
            return None
        names = buzz_nostr.tag_values(ev, "name")
        types = buzz_nostr.tag_values(ev, "t")
        channel_id = d_values[0]
        meta = {"type": types[0] if types else "stream", "name": names[0] if names else ""}
        self._channel_meta[channel_id] = meta
        while len(self._channel_meta) > MAX_CACHED_CHANNELS:
            self._channel_meta.pop(next(iter(self._channel_meta)))
        logger.debug("[buzz] channel metadata cached: %s (%s) type=%s", meta["name"] or "<unnamed>", channel_id, meta["type"])
        return channel_id

    async def _handle_membership_event(self, ev: dict) -> None:
        """React to a relay-signed kind-44100 / kind-44101 membership notification.

        This is what makes a newly added channel work WITHOUT a reconnect: the relay
        publishes one of these (``p`` = the affected member, ``h`` = the channel
        uuid) on the membership subscription opened for every connection, so being
        added to a channel is a live event rather than something we would only
        notice the next time the socket happened to drop.

        The ``#p`` filter on the subscription is the relay's claim, not a proof, so
        the ``p`` tag is re-checked here: another member's membership change must
        never make us subscribe to a channel we do not belong to. (The event's
        signature is already verified at ``handle_relay_frame``; what is trusted, as
        for kind-39000, is that the signer is the relay -- see the class docstring's
        trust model. A member who forges one can at most make us open a subscription
        the relay will refuse or answer with nothing.)

        Removal drops the cached metadata too: the entry would otherwise keep the
        channel in the discovery-EOSE sweep and make every later reconnect
        re-subscribe to a channel we have been thrown out of.
        """
        assert self._keys is not None
        if self._keys.pubkey_hex not in buzz_nostr.tag_values(ev, "p"):
            return  # 别人的会员资格改变
        channel_ids = buzz_nostr.tag_values(ev, "h")
        if not channel_ids:
            return
        channel_id = channel_ids[0]
        if ev.get("kind") == buzz_nostr.KIND_MEMBER_ADDED:
            known = channel_id in self._channel_meta
            logger.info("[buzz] added to channel %s; subscribing", channel_id)
            # 订阅后首先不会丢失信件， 而同时元数据赶上，
            # 然后重跑发现: 新频道的名称和类型( 它驱动
            # DM 提及豁免) 仅由它的类型39000事件。
            await self._ensure_chat_subscription(channel_id)
            if not known:
                # 发现者用自己的订阅代号重新发布了 REQ, 中
                # 继答了每个存储的39000和新鲜 EOSE
                # -- i.e, 一个全新的发现通道。一个频道的
                # 44100, 我们持有的这个频道元数据已经没有
                # 新的消息， 并且它再次运行的发现是如何爆炸的。
                # 会员通知乘以M+1 发现证，每通 ``since``
                # (见 ``_membership_filter``
                # )是最终停止爆炸的站。这是第二站，独立站。
                await self._refresh_channel_discovery()
        else:
            logger.info("[buzz] removed from channel %s; unsubscribing", channel_id)
            await self._close_chat_subscription(channel_id)
            self._channel_meta.pop(channel_id, None)

    async def _refresh_channel_discovery(self) -> None:
        """Re-issue the discovery REQ on its existing subscription id.

        Replaces the subscription in place, so the relay re-sends every kind-39000
        it holds for us: metadata for the new channel arrives, and each event runs
        through ``_ensure_chat_subscription``, which is a no-op for channels already
        subscribed. Cheaper to reason about than a one-off narrowed query, and it
        reconciles anything else that changed while we were connected.
        """
        transport = self._transport
        if transport is None:
            return
        try:
            await transport.send(buzz_nostr.req_frame(DISCOVERY_SUB_ID, self._discovery_filter()))
        except Exception:
            logger.warning("[buzz] failed to refresh channel discovery", exc_info=True)

    def _is_dm(self, channel_id: str) -> bool:
        """True only when metadata was positively cached as ``type == "dm"``.

        Fails closed: a channel we have no kind-39000 metadata for yet is never
        treated as a DM, even though ``dict.get(..., {})`` would otherwise make an
        absent entry look indistinguishable from an unset (non-DM) type.
        """
        return self._channel_meta.get(channel_id, {}).get("type") == "dm"

    def _thread_root(self, ev: dict) -> str | None:
        e_tags = buzz_nostr.tag_values(ev, "e")
        return e_tags[0] if e_tags else None

    def _strip_own_mention(self, text: str) -> str:
        """Strip a single, unambiguous leading ``@mention`` token.

        Nostr chat events carry no verified mapping from the free-text "@Name" a
        client rendered into the message body to the pubkeys in the event's ``p``
        tags — the caller only confirms *some* p-tagged mention exists (see
        ``mentioned`` in ``_handle_chat_event``), never that the specific leading
        token names *us*. When a second ``@token`` immediately follows the first
        (e.g. "@Alice, @DeerFlow help"), guessing that the first one is ours risks
        silently discarding a different member's mention while leaving ours
        untouched, so the conservative choice is to leave the text completely
        alone rather than guess. The common single-mention case ("@DeerFlow
        hello") remains unambiguous and is still stripped.
        """
        stripped = text.lstrip()
        if not stripped.startswith("@"):
            return text.strip()
        _, sep, rest = stripped.partition(" ")
        if not sep:
            return stripped  # "@ DeerFlow " 单是:没有失去整个消息，就没有什么可脱的
        if rest.lstrip().startswith("@"):
            return text.strip()  # 模糊的多点前缀: 不要猜哪个是我们的
        return rest.strip() or stripped

    async def _bind_connection(self, code: str, author: str, channel_id: str) -> None:
        """Consume a ``/connect <code>`` bind code for *author* (a Nostr pubkey hex).

        Always fully handles the request — valid code, invalid/expired/already-used
        code, or a connection-repo error — so the caller (``_handle_chat_event``) can
        unconditionally return right after awaiting this without ever falling through
        to ``_make_inbound``/``_publish``. Mirrors discord.py's / slack.py's
        ``_bind_connection_from_connect_code``.

        Bind success/failure is fully determined and logged by the try/except below
        BEFORE ``_reply_to_connect`` is ever invoked, so a failure to *send* the
        confirmation/error reply can never be attributed back to (or logged as) a
        bind failure — see ``_reply_to_connect``. This ordering is deliberate: an
        earlier review of this method flagged that sending from inside the same
        try/except that decides bind success would let a relay-send hiccup on an
        otherwise-successful bind get reported as "failed to bind".
        """
        if self._connection_repo is None:
            return  # 验证连接码后 _pending_connect_code
        # 已取得 Known，因此响应使用该用户的语言。
        owner_user_id: str | None = None
        try:
            state = await self._connection_repo.consume_oauth_state(provider="buzz", state=code)
            if state is None:
                logger.info("[buzz] /connect code invalid, expired, or already used (pubkey=%s)", author)
                outcome = "invalid_code"
            else:
                owner_user_id = state["owner_user_id"]
                await self._connection_repo.upsert_connection(
                    owner_user_id=state["owner_user_id"],
                    provider="buzz",
                    external_account_id=author,
                    workspace_id=self._workspace_id,
                    metadata={"pubkey": author},
                    status="connected",
                )
                logger.info("[buzz] connected pubkey=%s to owner_user_id=%s", author, state["owner_user_id"])
                outcome = "connected"
        except Exception:
            # 绑定代码的回波/ DB 错误不得被传播:
            # handle_relay_frame 外卫也会抓住它，但抓取这里保留
            # 了绑定失败的特有日志，而不是一般"变质接力事件被忽略".
            logger.exception("[buzz] failed to bind /connect code for pubkey=%s", author)
            outcome = "incomplete"

        # 成功/失败已经完全决定， 并且
        # 在上面记录。 发送答复是另外的,
        await self._reply_to_connect(channel_id, author, await self._connect_reply_text(outcome, owner_user_id=owner_user_id))

    async def _reply_to_connect(self, channel_id: str, author: str, text: str) -> None:
        """Best-effort confirmation/error reply for a ``/connect`` attempt.

        The caller (``_bind_connection``) has already fully decided and logged the
        bind outcome before this runs. A failure here is a relay-send problem, not
        a bind problem: mirroring discord.py's ``_send_connection_reply`` / slack.py's
        ``_post_connection_reply``, it never raises and logs its own,
        distinctly-worded warning, so it can never be mistaken for (or logged as) a
        failed bind. Uses a single attempt (no retry/backoff): this is a courtesy
        notification, not the delivery-critical agent-response path ``send()``
        serves, so a transient relay hiccup here should not add retry latency to
        the inbound relay read loop.
        """
        assert self._keys is not None
        try:
            event = buzz_nostr.build_chat_event(self._keys, channel_id, text, created_at=int(time.time()), mentions=(author,))
            await self._send_with_retry(lambda: self._post_event(event), max_retries=1, operation_name="connect-reply")
        except Exception:
            logger.warning("[buzz] failed to send /connect reply to pubkey=%s", author)

    def _advance_watermark(self, channel_id: str, created_at: int) -> None:
        """Move THIS CHANNEL's resubscribe cursor to *created_at*, refusing future timestamps.

        The cursor is per channel because subscriptions are: a single global
        watermark is the newest event processed in ANY channel, so a busy channel
        would keep dragging it forward and a quiet channel's next REQ would ask for
        events newer than traffic that never belonged to it -- silently skipping
        everything published in the quiet channel while we were disconnected. That
        is the one direction this cursor must never fail in. Per channel costs one
        integer per channel and cannot skip.

        ``created_at`` is chosen by the event's author, and ``_chat_filter`` replays
        it as ``since`` on every reconnect. Accepting it unchecked was a remote
        denial of service: one event stamped year-5138 pinned the cursor there, so
        every subsequent REQ asked for events newer than that and the connector went
        permanently deaf with no log and no recovery short of a process restart.

        The cursor therefore never moves beyond ``now + MAX_FUTURE_SKEW_SECONDS``.
        An out-of-range timestamp is IGNORED rather than clamped down to the
        ceiling: clamping would still hand an attacker a blind window of exactly
        the slack, while ignoring leaves the cursor where the last plausible event
        put it. A legitimately fast-clocked member merely fails to advance the
        cursor, which costs replay (drops we re-apply) and never a miss.

        Channel ids arrive in remote ``h`` tags, so the map is remote-fed and capped
        the same way ``_channel_meta`` is. Eviction is safe by construction: a
        channel with no cursor simply re-subscribes without ``since`` and gets the
        relay's default backlog, i.e. eviction can only ever cost replay.
        """
        if created_at <= 0 or not channel_id:
            return
        ceiling = int(time.time()) + MAX_FUTURE_SKEW_SECONDS
        if created_at > ceiling:
            logger.debug("[buzz] ignoring future-dated created_at=%d for the resubscribe cursor (ceiling=%d)", created_at, ceiling)
            return
        self._seen_created_at[channel_id] = max(self._seen_created_at.get(channel_id, 0), created_at)
        while len(self._seen_created_at) > MAX_CACHED_CHANNELS:
            self._seen_created_at.pop(next(iter(self._seen_created_at)))

    async def _attach_connection_identity(self, inbound: InboundMessage) -> InboundMessage:
        """Resolve a persisted ``/connect`` binding for this pubkey, exactly as every sibling does.

        Without this the bind is write-only: ``connection_id`` / ``owner_user_id``
        stay ``None``, so ``ChannelManager`` runs the turn under a synthetic
        pubkey-derived user with its own memory and file buckets instead of the
        bound DeerFlow account, and revoking the connection has no runtime effect.

        ``fallback_without_workspace`` stays off (unlike discord/dingtalk/wecom,
        whose workspace is legitimately absent for DMs): ``_bind_connection``
        always writes ``workspace_id=<relay host>``, which ``__init__`` guarantees
        is non-empty, so every Buzz row is reachable by the primary lookup. Adding
        the ``None`` candidate could only ever match a row this connector did not
        write, and matching it would resolve a pubkey bound on some other relay —
        the one thing the workspace scoping exists to prevent.
        """
        return await attach_connection_identity(inbound, repo=self._connection_repo, provider="buzz", workspace_id=self._workspace_id)

    async def _handle_chat_event(self, ev: dict) -> None:
        assert self._keys is not None
        author = str(ev.get("pubkey", ""))
        channel_id_values = buzz_nostr.tag_values(ev, "h")
        if not channel_id_values or author == self._keys.pubkey_hex:
            return  # 没有频道标签， 也没有我们自己的事件( 没有自重循环)
        channel_id = channel_id_values[0]
        created_at = int(ev.get("created_at", 0))
        text = str(ev.get("content", ""))
        event_id = str(ev.get("id", ""))

        # 丢弃已完整处理的连接器事件复制件。
        # 重新订阅过滤器会在每次重联(包括 ``since``
        # )上重放水印事件， 在长时间断开或光标删除
        # 后， 中继器的默认积压也会回来。 管理器的输入去
        # dupe只覆盖一个10分钟的处理窗口， 因此没有
        # 这个中继重联将每个频道中最后一个消息重回。 匹配
        # 由 id 的确切事件，所以新事件——不管它的作者-选择
        # created_at ——都永远不会受到影响。
        # /connect 分支之前的座位:重播 /connect 否
        # 则会在每次重联时用虚假的"代码无效或过期"的回覆来重答。
        if await self._seen_events.aseen(channel_id, event_id):
            logger.debug("[buzz] dropped replayed event id=%s in channel %s", event_id, channel_id)
            return

        # /connect <code> must be consulted before the allowlist gate (framework
        # 命令规则——见 Channel._pending_connect_code,
        # 所以一个尚未进入的用户即使还没有被允许列入清单，也可以拖出约束。
        # 与下面其他大门不同， a /connect 消息从未被发布:
        # _bind_connection 完整处理
        # 有效、无效或出错的连接码，随后立即返回。行
        # 为与其他适配器的
        # _bind_connection_from_connect_code
        # 一致，连接码消息不会再发到普通对话流程。
        # 任何小酒鬼只要在“ /connect ”的留言前加上“(
        # 98730)”就可触发真实智能体的运行，巴斯的运行政策套
        # 数 requires_bound_identity =
        # False,因此经理没有独立的限定身份检查来抓住这一点。
        code = self._pending_connect_code(text)
        if code is not None:
            await self._bind_connection(code, author, channel_id)
            # 绑定尝试(有效与否)被完全处理，因此可以推进光
            # 标: 留下它会在每次重联上重放此 /connect
            # 并用虚假的"代码无效或过期"回覆回答每回。
            self._advance_watermark(channel_id, created_at)
            await self._seen_events.arecord(channel_id, event_id)
            return
        if author not in self._allowed_users:
            # 逐一拒绝是故意的(见start () 的空自动列表警告)
            # , 但是当操作员忘记允许某人加入时， 静态的滴滴与中
            # 断的继电器是分不开的。 Debug 级别: 打开的继电
            # 器可以从我们从未打算服务的成员那里携带大量的聊天信息。
            logger.debug("[buzz] dropped chat event from non-allowlisted pubkey=%s in channel %s (%s)", author, self._channel_meta.get(channel_id, {}).get("name") or "<unnamed>", channel_id)
            return

        # 代码总是在这里 None:一个非无代码已经完全处理
        # 完毕，并在上方返回，因此这个门只看到普通的聊天文本。
        thread_root = self._thread_root(ev)
        mentioned = self._keys.pubkey_hex in buzz_nostr.tag_values(ev, "p")
        if mentioned:
            text = self._strip_own_mention(text)

        msg_type = InboundMessageType.COMMAND if is_known_channel_command(text) else InboundMessageType.CHAT
        inbound: InboundMessage = self._make_inbound(chat_id=channel_id, user_id=author, text=text, msg_type=msg_type, thread_ts=thread_root, metadata={"event_id": str(ev.get("id", ""))})
        inbound.topic_id = thread_root
        inbound.workspace_id = self._workspace_id
        # 在提及门前解决，而不是在之后:管理器只将绑定的作
        # 者会话映射在连接寄存器中，所以下面的线程跟随检查
        # 只能通过解析 connection_id 找到。
        inbound = await self._attach_connection_identity(inbound)

        allowed_without_mention = (not self._require_mention) or channel_id in self._mention_free or self._is_dm(channel_id)
        if not mentioned and not allowed_without_mention:
            engaged_thread = bool(thread_root and await lookup_thread_id(inbound, repo=self._connection_repo, store=self.config.get("channel_store")))
            if not engaged_thread:
                # 逻辑上如允许列表上放: “ 机器人在我回复后
                # 停止” 必须可分解为 require_mention
                # 工作对丢失的绑定或缺失的会话映射。
                channel_name = self._channel_meta.get(channel_id, {}).get("name") or "<unnamed>"
                logger.debug("[buzz] dropped unmentioned chat event in channel %s (%s): thread=%s not engaged (bound=%s)", channel_name, channel_id, thread_root, bool(inbound.connection_id))
                return

        self._last_requester[(channel_id, thread_root)] = author
        await self._publish(inbound)
        # 只有完全被接受和公布的事件才能推进光标，并且只有
        # 在发布实际成功之后才能进行。 被丢弃的事件绝不能
        # 移动它(即DoS),而失败的发布必须让它可以重放。
        # 同一规则适用于被一直被看到id的记录:在失败
        # 的发布之前录制会将"可重放"变成"悄悄地跳出".
        self._advance_watermark(channel_id, created_at)
        await self._seen_events.arecord(channel_id, event_id)

    # --出行-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去-相去

    async def _post_event(self, event: dict) -> None:
        """Sign-and-post is already done by the caller; this only delivers the frame.

        Reads ``self._transport`` at call time (never cached): Task 6's relay loop
        sets it to a live WebSocket for the duration of a connection and back to
        ``None`` on disconnect, so a stale reference here would keep "succeeding"
        against a socket that is no longer attached to anything.
        """
        if self._transport is None:
            raise RuntimeError("[buzz] relay connection not established")
        await self._transport.send(buzz_nostr.event_frame(event))

    async def _edit_or_repost(self, msg: OutboundMessage, target: str, content: str, now: int, *, label: str) -> str:
        """Edit *target* in place; if that fails after retries, post a fresh message instead.

        Returns the event id later updates for this slot must target -- ``target``
        itself on success, the replacement's id after a degrade. Degrading rather
        than raising is the "never lose content" rule the placeholder path has
        always had; no mention rides the replacement because the requester was
        already notified by the original post and re-mentioning on every degraded
        edit would spam notifications.
        """
        assert self._keys is not None
        edit = buzz_nostr.build_edit_event(self._keys, msg.chat_id, target, content, created_at=now)
        try:
            await self._send_with_retry(lambda: self._post_event(edit), max_retries=3, operation_name=f"edit{label}")
            return target
        except Exception:
            fresh = buzz_nostr.build_chat_event(self._keys, msg.chat_id, content, created_at=now, reply_to=msg.thread_ts)
            await self._send_with_retry(lambda: self._post_event(fresh), max_retries=3, operation_name=f"post-degraded{label}")
            return fresh["id"]

    async def send(self, msg: OutboundMessage) -> None:
        """Post one placeholder chat message, then stream via in-place edits.

        The first message for a given ``(chat_id, thread_ts)`` is a kind-9 chat
        event (the only place a mention can ride, since kind-40003 edits carry
        only ``h``/``e`` tags — see ``buzz_nostr.build_edit_event``). Every
        subsequent update for the same key edits that placeholder in place via a
        kind-40003 event targeting its id. ``is_final`` clears the tracked target
        so the next run in this conversation starts a fresh placeholder instead of
        editing a stale, already-answered message.

        Oversize text is split by ``_chunk_text`` into <= ``EDIT_MAX_BYTES``-byte
        chunks: the first chunk rides the placeholder/edit, any remaining chunks
        ride follow-up kind-9 messages threaded to the same thread root, tracked
        per conversation in ``_stream_targets`` / ``_stream_tails`` respectively.

        Every chunk index is tracked, not just chunk 0, because the manager
        publishes CUMULATIVE text on each streaming update: an oversize reply
        therefore re-splits into >= 2 chunks on EVERY update, and posting
        ``chunks[1:]`` fresh each time flooded the channel with a near-duplicate
        tail per update (a ~100KB answer at ~1 update/sec produced dozens). A
        follow-up message is now posted only when the chunk count actually GROWS;
        an index we have already posted is edited in place, exactly like chunk 0.

        Raises whatever the underlying send raised (including ``_post_event``'s
        ``RuntimeError`` when ``_transport`` is ``None``) after retries are
        exhausted, so the framework's outer retry/error-logging path in
        ``Channel._on_outbound`` observes the failure instead of a reply being
        silently dropped. The ``is_final`` bookkeeping below runs in a
        ``finally`` block precisely so that a raised exception still propagates
        to the caller *and* still clears the stale target — see the ``finally``
        comment for why both matter.

        DEFENSE IN DEPTH: text carrying one of DeerFlow's hidden model-context
        wrappers is refused outright. The real fix is one layer up
        (``manager._accumulate_stream_text`` now allowlists assistant message
        types instead of denylisting tool ones), but this connector is the one
        where a leak cannot be taken back: every streaming update is an immutable
        public Nostr event, so a corrective edit only changes what clients render
        while the original leaked event stays on the relay. Posting nothing is
        therefore the right failure direction here, and it is deliberately not
        replicated into the sibling connectors, whose channels can be edited or
        deleted. See ``_HIDDEN_CONTEXT_MARKERS`` for why this cannot fire on an
        ordinary reply that merely talks about memory.
        """
        assert self._keys is not None
        key = (msg.chat_id, msg.thread_ts)
        now = int(time.time())
        if marker := _hidden_context_marker(msg.text):
            logger.error("[buzz] REFUSED to publish a reply carrying hidden model context (%s) to channel %s; this is a leak upstream of the connector, not a relay problem", marker, msg.chat_id)
            if msg.is_final:
                self._stream_targets.pop(key, None)
                self._stream_tails.pop(key, None)
            return
        chunks = _chunk_text(msg.text)
        target = self._stream_targets.get(key)

        try:
            if target is None:
                requester = self._last_requester.get(key)
                mentions = (requester,) if requester else ()
                first = buzz_nostr.build_chat_event(self._keys, msg.chat_id, chunks[0], created_at=now, reply_to=msg.thread_ts, mentions=mentions)
                await self._send_with_retry(lambda: self._post_event(first), max_retries=3, operation_name="post")
                self._stream_targets[key] = first["id"]
            else:
                self._stream_targets[key] = await self._edit_or_repost(msg, target, chunks[0], now, label="")

            tails = self._stream_tails.get(key)
            for index, extra in enumerate(chunks[1:]):
                if tails is not None and index < len(tails):
                    tails[index] = await self._edit_or_repost(msg, tails[index], extra, now, label="-overflow")
                    continue
                follow = buzz_nostr.build_chat_event(self._keys, msg.chat_id, extra, created_at=now, reply_to=msg.thread_ts)
                await self._send_with_retry(lambda ev=follow: self._post_event(ev), max_retries=3, operation_name="post-overflow")
                if tails is None:
                    tails = self._stream_tails.setdefault(key, [])
                tails.append(follow["id"])
        finally:
            # 切换到新消息发布的分支和溢出分块循
            # 环，都可能在重试用尽时抛出异常。既
            # 有 send() 路径会提前抛错，未
            # 执行末尾清理，导致
            # _stream_targets[key] 残留。
            # 打电话来过 is_final=True。一旦中继
            # 器恢复，下一次对话的发送()将随后 EDIT 而
            # 不是开始发布新的信息，与这种方法本身的合同相矛盾。
            # `finally` 清除每条道路上的账簿记录
            # -- -- 成败 -- -- 但仍允许例外传播
            # (a) `finally` 块不会压制飞行中的例
            # 外，除非它本身返回/升起),所以
            # `Channel._on_outbound` 仍然完全如前记录故
            # 障。为信件-浮点修正所添加的溢出-尾图完全相同，
            # 所以最后发送永远不能离开下行编辑此跑的尾端消息。
            if msg.is_final:
                self._stream_targets.pop(key, None)
                self._stream_tails.pop(key, None)
