"""Discord channel integration using discord.py."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.channels.allowed_users import parse_channel_ids
from app.channels.base import Channel
from app.channels.commands import is_known_channel_command
from app.channels.connection_identity import attach_connection_identity
from app.channels.inbound_files import coerce_file_size, safe_inbound_filename
from app.channels.message_bus import (
    INBOUND_FILE_CONTENT_KEY,
    InboundMessage,
    InboundMessageType,
    InboundReservation,
    MessageBus,
    OutboundMessage,
    ResolvedAttachment,
)
from deerflow.utils.file_io import await_drained

logger = logging.getLogger(__name__)

_DISCORD_MAX_MESSAGE_LEN = 2000

# 锁定预定的出局工作到 Discord 客户端的事件环路。
# Discord API 通常在一秒内就呼叫返回。在此之后任
# 何未决的都是一个已死或被楔形的客户端，而不是一个缓慢的反应。
DISCORD_OUTBOUND_TIMEOUT_SECONDS = 30.0

# 文件上传携带了无限制大小请求数据而无每道尺寸上限(与飞舒/泰勒格
# 拉姆 send_file 的限制不同),因此它们得到了自己的，更大
# 的约束:一个50( MB 个产物，超过一个~5Mbps上行链路~
# 80需要推取，一个大429个后回行盘 discord.py 可以进
# 一步扩展。 取消健康的上传中转会报告失败，所以这里的绑定程序是:
# 仅用于将已粘接的客户端转换为登录失败。
DISCORD_UPLOAD_TIMEOUT_SECONDS = 120.0

# Match Discord 默认的非 Nitro 上传天花板，用于输入附件。
DISCORD_MAX_INBOUND_FILE_BYTES = 25 * 1024 * 1024
# 博特授权只为这些 CDN 主机后缀所附加。
DISCORD_CDN_HOST_SUFFIXES = frozenset({"discordapp.net", "discordapp.com", "discord.com"})


class _NotClaimed(Exception):
    """This delivery lost the message's dedupe claim: create no thread, publish nothing."""


def _parse_discord_guild_id(entry: Any) -> int | None:
    """Return a Discord guild (snowflake) ID, or ``None`` if ``entry`` is not one."""
    if isinstance(entry, int) and not isinstance(entry, bool) and entry > 0:
        return entry
    if isinstance(entry, str):
        text = entry.strip()
        if text.isascii() and text.isdigit():
            return int(text) or None
    return None


def _parse_allowed_guilds(allowed_guilds: Any) -> frozenset[int] | None:
    """Parse ``channels.discord.allowed_guilds``; ``None`` means no allowlist.

    A single ID is shorthand for a one-entry list, the form
    ``config.example.yaml`` advertises. Iterating a scalar instead turns
    ``"321"`` into guilds 1, 2 and 3 and raises ``TypeError`` on an unquoted
    YAML int. Entries that are not positive numeric snowflakes are dropped with
    a warning. If none remain, the result is an empty set that denies every
    guild: the operator asked for a restriction, so an unreadable one must not
    open the bot to every server it joined.
    """
    if allowed_guilds is None or (isinstance(allowed_guilds, str) and not allowed_guilds.strip()):
        return None
    entries = list(allowed_guilds) if isinstance(allowed_guilds, list | tuple | set) else [allowed_guilds]
    if not entries:
        return None
    guild_ids: set[int] = set()
    for entry in entries:
        guild_id = _parse_discord_guild_id(entry)
        if guild_id is None:
            logger.warning("[Discord] Ignoring allowed_guilds entry %r: expected a positive numeric guild ID; list several IDs as a YAML list", entry)
        else:
            guild_ids.add(guild_id)
    if not guild_ids:
        logger.error("[Discord] allowed_guilds has no valid numeric guild ID; denying every guild until it is fixed")
    return frozenset(guild_ids)


def _parse_allowed_channels(allowed_channels: Any) -> frozenset[str]:
    """Parse ``channels.discord.allowed_channels``; a single ID is one entry.

    Channel IDs are snowflakes that only ever get compared as strings here, so
    the entries are kept verbatim rather than validated — an unreadable ID just
    never matches, which leaves ``mention_only`` in force (fail-closed).
    """
    return parse_channel_ids(allowed_channels, logger=logger, channel_name="Discord", key_name="allowed_channels")


class DiscordChannel(Channel):
    """Discord bot channel.

    Configuration keys (in ``config.yaml`` under ``channels.discord``):
        - ``bot_token``: Discord Bot token.
        - ``allowed_guilds``: (optional) List of allowed Discord guild IDs, or a
          single ID. Empty = allow all; a non-empty list with no valid ID denies
          every guild.
        - ``mention_only``: (optional) If true, only respond when the bot is mentioned.
        - ``allowed_channels``: (optional) List of channel IDs where messages are always accepted
          (even when mention_only is true), or a single ID. Use for channels where
          you want the bot to respond without mentions. Empty = mention_only applies
          everywhere.
        - ``thread_mode``: (optional) If true, group a channel conversation into a thread.
          Default: same as ``mention_only``.
    """

    def __init__(self, bus: MessageBus, config: dict[str, Any]) -> None:
        super().__init__(name="discord", bus=bus, config=config)
        self._bot_token = str(config.get("bot_token", "")).strip()
        self._allowed_guilds: frozenset[int] | None = _parse_allowed_guilds(config.get("allowed_guilds"))
        self._mention_only: bool = bool(config.get("mention_only", False))
        self._thread_mode: bool = config.get("thread_mode", self._mention_only)
        self._allowed_channels: frozenset[str] = _parse_allowed_channels(config.get("allowed_channels"))

        # 会话跟踪: channel_id - > Discord thread_id (在记忆中，坚持到 JSON.
        # 使用一个专用 JSON 文件，位于频道商店状态相邻，与 ChannelStore
        # 本身相分离，它将 IM 对话图 DeerFlow 会话ID相通。
        self._active_threads: dict[str, str] = {}
        # Dedupe 对尚未承诺使用总线的信息的索赔， 由
        # Discord 消息 id 记录。 每个信息都解决一次:
        # 将信息交给队列( 如果关闭则管理者释放信息), 所
        # 有其他结果都会释放信息， 并停止( ) 释放剩余信息。
        self._unsettled_claims: dict[str, InboundMessage] = {}
        self._unsettled_claims_lock = threading.Lock()
        # O(1)会话 ID 检查(避免O(n)扫描_active_threads.values())的倒置检查。
        self._active_thread_ids: set[str] = set()
        # 使用锁保护 _active_threads 和 JSON 文件，避免并发访问。
        # _run_client 在 Discord 事件循环线程运行，主线程也会读写状态。
        self._thread_store_lock = threading.Lock()
        # _load_active_threads() 执行后才
        # 设置该标志。此时内存映射与文件一致，stop() 可以写
        # 回。若 start() 在加载前因缺少 bot_token
        # 或导入 Discord 失败而退出，则保留 False，
        # 防止停止时用空快照覆盖持久化映射（#2897）。
        self._thread_store_loaded = False
        channels_dir = getattr(config.get("channel_store"), "channels_dir", None)
        if channels_dir is not None:
            self._thread_store_path = Path(channels_dir) / "discord_threads.json"
        else:
            self._thread_store_path = Path.home() / ".deer-flow" / "channels" / "discord_threads.json"

        # 输入指标管理
        self._typing_tasks: dict[str, asyncio.Task] = {}
        # 正在或已经执行的每一份打字任务中的信息。只有在没有其
        # 他信息仍然依赖时，才能停止发送(见
        # ``_acknowledge_after_handoff`` )。
        self._typing_dependents: dict[asyncio.Task, int] = {}

        # 强烈地引用了这个频道的飞行中相克反应任务。
        # 事件环绕只保留了对计划任务的微弱引用，因此一赤
        # ``asyncio.create_task`` 可能是被垃圾收
        # 集的中空并默地放弃承认反应(与被推迟的子智能体清理在#
        # 4928中相同). exact-level, 匹配
        # ``_typing_tasks``:一个通道的关闭必须关闭。
        # 而不是取消另一个实例的飞行反应。
        self._ack_reaction_tasks: set[asyncio.Task[None]] = set()

        self._client = None
        self._thread: threading.Thread | None = None
        self._discord_loop: asyncio.AbstractEventLoop | None = None
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._discord_module = None

    async def start(self) -> None:
        if self._running:
            return

        try:
            import discord
        except ImportError:
            logger.error("discord.py is not installed. The Discord channel needs the 'discord' extra: run `cd backend && uv sync --extra discord`.")
            return

        if not self._bot_token:
            logger.error("Discord channel requires bot_token")
            return

        intents = discord.Intents.default()
        intents.messages = True
        intents.guilds = True
        intents.message_content = True

        client = discord.Client(
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self._client = client
        self._discord_module = discord
        self._main_loop = asyncio.get_event_loop()
        self._open_threadsafe_future_intake()

        @client.event
        async def on_message(message) -> None:
            await self._on_message(message)

        self._running = True
        self.bus.subscribe_outbound(self._on_outbound)

        self._thread = threading.Thread(target=self._run_client, daemon=True)
        self._thread.start()
        await asyncio.to_thread(self._load_active_threads)
        logger.info("Discord channel started")

    def _load_active_threads(self) -> None:
        """Restore Discord thread mappings from the dedicated JSON file on startup."""
        with self._thread_store_lock:
            try:
                if not self._thread_store_path.exists():
                    logger.debug("[Discord] no thread mappings file at %s", self._thread_store_path)
                else:
                    data = json.loads(self._thread_store_path.read_text(encoding="utf-8"))
                    self._active_threads.clear()
                    self._active_thread_ids.clear()
                    for channel_id, thread_id in data.items():
                        self._active_threads[channel_id] = thread_id
                        self._active_thread_ids.add(thread_id)
                    if self._active_threads:
                        logger.info("[Discord] restored %d thread mappings from %s", len(self._active_threads), self._thread_store_path)
            except Exception:
                logger.exception("[Discord] failed to load thread mappings")
                return
            # 内嵌映射图现在是盘上存储的超集(文件缺席时为空),
            # 所以停止()可以安全地冲出。 在此之前——一个
            # 在缺失 bot_token 上弃置的起步()或不相
            # 通的导入错误，然后停止 ChannelService
            # ——映射是空的，并冲出会将文件与QQ相撞。
            self._thread_store_loaded = True

    def _record_thread_mapping(self, channel_id: str, thread_id: str) -> None:
        """Synchronously update the in-memory channel->thread mapping and its reverse-lookup set.

        Runs on the event loop (no IO, no await) so a follow-up message in the
        newly created thread is recognized immediately, before the offloaded
        persistence write completes. Deferring this update into the worker
        thread opened a window where ``_active_thread_ids`` had not yet been
        updated and an inbound message was misclassified as orphaned (see the
        #3927 review). Persistence is handled separately by
        ``_persist_thread_mappings``.
        """
        old_id = self._active_threads.get(channel_id)
        self._active_threads[channel_id] = thread_id
        if old_id:
            self._active_thread_ids.discard(old_id)
        self._active_thread_ids.add(thread_id)

    def _persist_thread_mappings(self) -> None:
        """Flush the current in-memory thread mappings to disk.

        Intended for ``asyncio.to_thread``: this is pure filesystem IO. The
        in-memory state is updated synchronously by ``_record_thread_mapping``,
        so persistence latency never delays visibility of a new mapping to
        inbound-message handling. The mapping is snapshotted under the store
        lock so a concurrent record cannot mutate the dict mid-serialization.
        """
        with self._thread_store_lock:
            try:
                snapshot = dict(self._active_threads)
                self._thread_store_path.parent.mkdir(parents=True, exist_ok=True)
                self._thread_store_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8", newline="")
            except Exception:
                logger.exception("[Discord] failed to persist thread mappings")

    async def _persist_thread_mappings_async(self) -> None:
        """Persist mappings without letting cancellation detach the worker thread."""
        await await_drained(asyncio.to_thread(self._persist_thread_mappings))

    @staticmethod
    def _read_attachment_bytes(path: str) -> bytes:
        """Read an attachment file synchronously (intended for ``asyncio.to_thread``)."""
        with open(path, "rb") as fp:
            return fp.read()

    async def stop(self) -> None:
        self._running = False
        self.bus.unsubscribe_outbound(self._on_outbound)
        await self._close_and_drain_threadsafe_futures()

        # 最佳耐用性: 冲出相模会话映射， 因此最近
        # 的通道- > 会话映射在硬关中幸存( 程序
        # 在会话创建和背景持续写入之间被杀死 )。 每
        # 次新建会话后， 创建路径已经停止了事件循环，
        # 所以这是一个安全网， 不是主写入路径。
        # 用 _thread_store_loaded
        # 控制写回。初次加载前调用 stop() 时内存映
        # 射为空，直接写回会覆盖已有文件（#2897）。
        if self._thread_store_loaded:
            try:
                await self._persist_thread_mappings_async()
            except Exception:
                logger.warning("[Discord] failed to flush thread mappings during shutdown")

        discord_loop = self._discord_loop
        current_loop = asyncio.get_running_loop()
        if discord_loop is None or discord_loop is current_loop:
            await self._cancel_ephemeral_tasks()
        elif discord_loop.is_running():
            # 在所属事件循环中依次清理 _start_typing()
            # 和 _schedule_ack_reaction
            # ()。循环可能在 is_running() 检查后退出，
            # 因此调度与等待都不能阻塞 stop() 的其他操作。
            cleanup_coro = self._cancel_ephemeral_tasks()
            try:
                cleanup_future = asyncio.run_coroutine_threadsafe(cleanup_coro, discord_loop)
            except RuntimeError:
                cleanup_coro.close()
                logger.warning("[Discord] event loop stopped before ephemeral-task cleanup could be scheduled")
            else:
                try:
                    await asyncio.wait_for(asyncio.wrap_future(cleanup_future), timeout=10)
                except TimeoutError:
                    cleanup_future.cancel()
                    logger.warning("[Discord] ephemeral-task cleanup timed out after 10s")
                except Exception:
                    logger.exception("[Discord] error while cleaning up ephemeral tasks")

        if self._client and discord_loop and discord_loop.is_running():
            close_coro = self._client.close()
            try:
                close_future = asyncio.run_coroutine_threadsafe(close_coro, discord_loop)
            except RuntimeError:
                close_coro.close()
                logger.warning("[Discord] event loop stopped before client close could be scheduled")
            else:
                try:
                    await asyncio.wait_for(asyncio.wrap_future(close_future), timeout=10)
                except TimeoutError:
                    close_future.cancel()
                    logger.warning("[Discord] client close timed out after 10s")
                except Exception:
                    logger.exception("[Discord] error while closing client")

        if self._thread:
            # 客户端会话通常在上方关闭后立即出站，但一个超时
            # 关闭或慢 ``_run_client()`` 排
            # 出可以保持整个接合超时的活性。保持那个等回路。
            await asyncio.to_thread(self._thread.join, timeout=10)
            self._thread = None

        # _run_client () 通常会把这些任
        # 务排出最后块。 如果在清理运行前自有循环被外部
        # 停止， 只丢弃这里的已过时引用。 等待这些引
        # 用将会引起交叉循环 RuntimeError。
        if discord_loop and discord_loop is not current_loop and not discord_loop.is_running():
            self._discard_ephemeral_tasks()

        # 声称停止的循环未定:在收货后拒绝释
        # 放，或在其运行前取消交接。 None
        with self._unsettled_claims_lock:
            leftover = list(self._unsettled_claims.values())
            self._unsettled_claims.clear()
        for claim in leftover:
            try:
                await self.bus.release_inbound_claim(claim)
            except Exception:
                logger.warning("[Discord] failed to release the dedupe claim of uncommitted message %s", claim.metadata.get("message_id"), exc_info=True)

        self._client = None
        self._discord_loop = None
        self._discord_module = None
        logger.info("Discord channel stopped")

    @property
    def is_running(self) -> bool:
        """Running means the client thread is still alive, not just started.

        ``_run_client`` exits when discord.py gives up for good (invalidated
        token, unrecoverable close) while ``_running`` stays True, so the base
        flag alone would keep reporting a healthy channel forever. Mirrors
        ``FeishuChannel.is_running`` so ``ChannelService.ensure_channel_ready``
        can restart the channel after its client thread dies.
        """
        if not self._running:
            return False
        return self._thread is not None and self._thread.is_alive()

    async def _run_on_discord_loop(self, coro, *, timeout: float = DISCORD_OUTBOUND_TIMEOUT_SECONDS):
        """Schedule *coro* on the Discord loop and await it with a bound.

        The Discord client runs on a dedicated thread whose loop is stopped but
        not closed when the client dies, so ``call_soon_threadsafe`` keeps
        queueing callbacks that never run and an unbounded ``wrap_future``
        await would hang a ChannelManager worker forever. ``stop()`` already
        bounds its identical cross-loop awaits with ``wait_for``; this extends
        that pattern to the outbound path. Failing fast when the loop is
        missing or not running turns a dead client into a logged send failure
        instead of a wedged worker.
        """
        loop = self._discord_loop
        if loop is None or not loop.is_running():
            coro.close()
            raise RuntimeError("Discord client event loop is not running")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise

    async def send(self, msg: OutboundMessage) -> None:
        # 发送回复后停止输入指示器
        await self._run_on_discord_loop(self._stop_typing(msg.chat_id, msg.thread_ts))

        target = await self._resolve_target(msg)
        if target is None:
            logger.error("[Discord] target not found for chat_id=%s thread_ts=%s", msg.chat_id, msg.thread_ts)
            return

        text = msg.text or ""
        for chunk in self._split_text(text):
            await self._run_on_discord_loop(target.send(chunk))

    async def send_file(self, msg: OutboundMessage, attachment: ResolvedAttachment) -> bool:
        await self._run_on_discord_loop(self._stop_typing(msg.chat_id, msg.thread_ts))

        target = await self._resolve_target(msg)
        if target is None:
            logger.error("[Discord] target not found for file upload chat_id=%s thread_ts=%s", msg.chat_id, msg.thread_ts)
            return False

        if self._discord_module is None:
            return False

        try:
            # 将附件从事件循环中读取( 打开后 + 读取被屏蔽) IO),然后手(手),然后手(手),手(手),然后手(手),手
            # (手),然后手(手),然后手(手),然后手(手),然后手(手),然后手(手),然后手(手),然后手),然后手(手),
            # 然后手(手),然后手),然后手(手),然后手(手),然后手(手),然后手),然后手(手),然后手(手),然后手(手)
            # ,然后手(手) discord.py 内元缓冲器。字节被消耗，同时 ``target.send`` 运行在
            # ``_discord_loop``;一旦未来解决了缓冲，就可以被再取回，这样可以避免在成功和失败路径上泄露一个文件控件。
            data = await asyncio.to_thread(self._read_attachment_bytes, str(attachment.actual_path))
            file = self._discord_module.File(io.BytesIO(data), filename=attachment.filename)
            await self._run_on_discord_loop(target.send(file=file), timeout=DISCORD_UPLOAD_TIMEOUT_SECONDS)
            logger.info("[Discord] file uploaded: %s", attachment.filename)
            return True
        except Exception:
            logger.exception("[Discord] failed to upload file: %s", attachment.filename)
            return False

    async def _start_typing(self, channel, chat_id: str, thread_ts: str | None = None) -> asyncio.Task[None] | None:
        """Starts a loop to send periodic typing indicators.

        Returns the loop's task when this call started it, ``None`` when the
        channel is stopping or the target already shows typing.
        """
        if not self._running:
            return None
        target_id = thread_ts or chat_id
        if target_id in self._typing_tasks:
            return None  # 已经为此目标打入

        async def _typing_loop():
            # 循环的第一个故障日志在 WARNING,因此一个永远无
            # 法工作(失去权限，持续了429s)的指标显示在默认的
            # 级别。后来勾选会下降到 DEBUG,因此回流无法被淹。
            failure_level = logging.WARNING
            try:
                while True:
                    try:
                        # discord.py 2.x被移除 ``trigger_typing()``;
                        # 等待 ``typing()`` 发送一个指示数 ~10s上屏幕。
                        await channel.typing()
                    except Exception:
                        logger.log(failure_level, "[Discord] failed to send typing indicator to %s", target_id, exc_info=True)
                        failure_level = logging.DEBUG
                    await asyncio.sleep(10)
            except asyncio.CancelledError:
                pass

        task = asyncio.create_task(_typing_loop())
        self._typing_tasks[target_id] = task
        task.add_done_callback(lambda done: self._typing_dependents.pop(done, None))
        return task

    async def _cancel_typing_tasks(self) -> None:
        """Cancel and await every typing task on their owning event loop."""
        typing_tasks = list(self._typing_tasks.items())
        for target_id, task in typing_tasks:
            if not task.done():
                task.cancel()
            logger.debug("[Discord] cancelled typing task for target %s", target_id)
        if typing_tasks:
            await asyncio.gather(*(task for _, task in typing_tasks), return_exceptions=True)
        self._typing_tasks.clear()
        self._typing_dependents.clear()

    def _discard_typing_tasks(self) -> None:
        """Forget stale typing tasks after their owning event loop has stopped."""
        for target_id, task in self._typing_tasks.items():
            if not task.done():
                logger.warning(
                    "[Discord] discarding pending typing task for stopped-loop target %s",
                    target_id,
                )
        self._typing_tasks.clear()
        self._typing_dependents.clear()

    async def _cancel_ack_reaction_tasks(self) -> None:
        """Cancel in-flight ack reactions so stop() does not strand them.

        A task interrupted mid-HTTP-call would otherwise stay in the
        retention set forever, pinning this channel instance and the discord
        Message object graph after shutdown.
        """
        pending = [task for task in self._ack_reaction_tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _discard_ack_reaction_tasks(self) -> None:
        """Forget stale ack-reaction tasks after the owning loop stopped."""
        for task in list(self._ack_reaction_tasks):
            if not task.done():
                logger.warning("[Discord] discarding pending ack-reaction task for stopped loop")
        self._ack_reaction_tasks.clear()

    async def _cancel_ephemeral_tasks(self) -> None:
        """Cancel typing indicators and in-flight ack reactions together."""
        await self._cancel_typing_tasks()
        await self._cancel_ack_reaction_tasks()

    def _discard_ephemeral_tasks(self) -> None:
        """Forget stale typing and ack-reaction tasks (stopped-loop fallback)."""
        self._discard_typing_tasks()
        self._discard_ack_reaction_tasks()

    async def _stop_typing(self, chat_id: str, thread_ts: str | None = None) -> None:
        """Stops the typing loop for a specific target."""
        target_id = thread_ts or chat_id
        task = self._typing_tasks.pop(target_id, None)
        if task and not task.done():
            task.cancel()
            logger.debug("[Discord] stopped typing indicator for target %s", target_id)

    async def _add_reaction(self, message) -> None:
        """Add a checkmark reaction to acknowledge the message was received."""
        try:
            await message.add_reaction("✅")
        except Exception:
            logger.debug("[Discord] failed to add reaction to message %s", message.id, exc_info=True)

    def _on_ack_reaction_task_done(self, task: asyncio.Task[None]) -> None:
        self._ack_reaction_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("[Discord] ack reaction task failed: %s", exc)

    def _schedule_ack_reaction(self, message) -> asyncio.Task[None]:
        """Schedule the ack reaction with a strong task reference.

        The delayed HTTP call must survive until completion; see
        ``_ack_reaction_tasks`` for why a bare ``create_task`` is unsafe here.
        """
        task = asyncio.create_task(self._add_reaction(message))
        self._ack_reaction_tasks.add(task)
        task.add_done_callback(self._on_ack_reaction_task_done)
        return task

    def _check_guild(self, guild) -> bool:
        if self._allowed_guilds is None:
            return True
        return guild is not None and guild.id in self._allowed_guilds

    async def _on_message(self, message) -> None:
        if not self._running or not self._client:
            return

        if message.author.bot:
            return

        if self._client.user and message.author.id == self._client.user.id:
            return

        guild = message.guild
        if not self._check_guild(guild):
            return

        text = (message.content or "").strip()
        files = self._extract_inbound_files(message)
        # 仅文件信件有空内容。 当附件存在时仍然承认它们。
        if not text and not files:
            return

        if self._discord_module is None:
            return

        # 确定此信件中是否提及该机器人
        user = self._client.user if self._client else None
        if user:
            bot_mention = user.mention  # <@ID>
            alt_mention = f"<@!{user.id}>"  # ! ID > (平面变种)
            standard_mention = f"<@{user.id}>"
        else:
            bot_mention = None
            alt_mention = None
            standard_mention = ""
        has_mention = (bot_mention and bot_mention in message.content) or (alt_mention and alt_mention in message.content) or (standard_mention and standard_mention in message.content)

        # 从文本中去掉提及处理
        if has_mention:
            text = text.replace(bot_mention or "", "").replace(alt_mention or "", "").replace(standard_mention or "", "").strip()
            # 如果文本为空， 请不要提前返回。 仍处理提及 e.g,
            # 创建会话， 或者一个带@ mention 的无标题附件。

        connect_code = self._pending_connect_code(text)
        if connect_code and await self._bind_connection_from_connect_code(message, connect_code):
            return

        # /connect is a local control-plane command and is consumed above. For
        # 普通信件，在任何 Discord 之前保
        # 留共享的录入槽 API 打电话会话映射写
        # 入， 或连接身份查询。 临时路由字段仅用
        # 于超载记录。 最后信件建于会话线路通车。
        msg_type = InboundMessageType.COMMAND if is_known_channel_command(text) else InboundMessageType.CHAT
        provisional = self._make_inbound(
            chat_id=str(message.channel.id),
            user_id=str(message.author.id),
            text=text,
            msg_type=msg_type,
            files=files,
            metadata={
                "guild_id": str(guild.id) if guild else None,
                "channel_id": str(message.channel.id),
                "message_id": str(message.id),
            },
        )
        reservation = self._reserve_inbound(provisional)
        if reservation is None:
            return

        await self._handle_admitted_message(
            message,
            text=text,
            msg_type=msg_type,
            guild=guild,
            has_mention=bool(has_mention),
            reservation=reservation,
            files=files,
        )

    async def _handle_admitted_message(
        self,
        message,
        *,
        text: str,
        msg_type: InboundMessageType,
        guild,
        has_mention: bool,
        reservation: InboundReservation,
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        """Finish Discord routing while owning one bounded intake slot."""
        reservation_transferred = False
        files = files or []
        # 每个实例的会话都收到每个 MESSAGE_CREATE;
        # 赢得此消息去dupe 的主张的只有创建会话的。
        claim = self._make_inbound(
            chat_id=str(message.channel.id),
            user_id=str(message.author.id),
            text="",
            metadata={"guild_id": str(guild.id) if guild else None, "channel_id": str(message.channel.id), "message_id": str(message.id)},
        )
        try:
            # --- 确定线程/通道路径和打字目标 ---
            thread_id = None
            chat_id = None
            typing_target = None  # 输入的 Discord 对象

            if isinstance(message.channel, self._discord_module.Thread):
                # -- -- 已在 a会话内发文 -- --
                thread_obj = message.channel
                thread_id = str(thread_obj.id)
                chat_id = str(thread_obj.parent_id or thread_obj.id)
                typing_target = thread_obj

                # 如果这是已知的活性会话， 通常处理
                if thread_id in self._active_thread_ids:
                    inbound = self._make_inbound(
                        chat_id=chat_id,
                        user_id=str(message.author.id),
                        text=text,
                        msg_type=msg_type,
                        thread_ts=thread_id,
                        files=files,
                        metadata={
                            "guild_id": str(guild.id) if guild else None,
                            "channel_id": str(message.channel.id),
                            "message_id": str(message.id),
                        },
                    )
                    inbound.topic_id = thread_id
                    handoff = self._publish_reserved(inbound, reservation, guild_id=str(guild.id) if guild else None)
                    if handoff is None:
                        return
                    reservation_transferred = True
                    await self._acknowledge_after_handoff(message, handoff, typing_target=typing_target, chat_id=chat_id, thread_id=thread_id)
                    return

                # 会话没有跟踪(孤儿)——创建新的会话，处理下面的(cleep)
                logger.debug("[Discord] message in orphaned thread %s, will create new thread", thread_id)
                thread_id = None
                typing_target = None

            # 此时我们保证在一条频道，而不是会话(上接了
            # 会话个案件),对所有非线条信息应用
            # mention_only ——不需要特殊的情况。
            channel_id = str(message.channel.id)

            # 检查是否有此频道的运行中会话
            if channel_id in self._active_threads:
                # 尊重 mention_only:如果启用，则只允许
                # 通过(继续)提及bot的处理信件(除非频道在
                # allowed_channels 中)a会话内的信件。
                # 在这个代码点，我们知道消息在一个通道，而不是
                # 一个会话(上面处理的会话，所以总是应用检查。
                if self._mention_only and not has_mention and channel_id not in self._allowed_channels:
                    logger.debug("[Discord] skipping no-@ message in channel %s (not in thread)", channel_id)
                    return
                # mention_only +新鲜@ → 创建新会话，而不是向现有线路
                if self._mention_only and has_mention:
                    thread_obj = await self._create_thread_once_claimed(message, claim)
                    if thread_obj is not None:
                        target_thread_id = str(thread_obj.id)
                        self._record_thread_mapping(channel_id, target_thread_id)
                        await self._persist_thread_mappings_async()
                        thread_id = target_thread_id
                        chat_id = channel_id
                        typing_target = thread_obj
                        logger.info("[Discord] created new thread %s in channel %s on mention (replacing existing thread)", target_thread_id, channel_id)
                    else:
                        logger.info("[Discord] thread creation failed in channel %s, falling back to channel replies", channel_id)
                        thread_id = channel_id
                        chat_id = channel_id
                        typing_target = message.channel
                else:
                    # 现有会话 – 通往现有会话的路线会话
                    target_thread_id = self._active_threads[channel_id]
                    logger.debug("[Discord] routing message in channel %s to existing thread %s", channel_id, target_thread_id)
                    thread_id = target_thread_id
                    chat_id = channel_id
                    typing_target = await self._get_channel_or_thread(target_thread_id)
            elif self._mention_only and not has_mention and channel_id not in self._allowed_channels:
                # 未提及且未在允许的频道中 ~ 跳过
                logger.debug("[Discord] skipping message without mention in channel %s", channel_id)
                return
            elif self._mention_only and has_mention:
                # 第一次在此频道提及 ~ 创建会话
                thread_obj = await self._create_thread_once_claimed(message, claim)
                if thread_obj is not None:
                    target_thread_id = str(thread_obj.id)
                    self._record_thread_mapping(channel_id, target_thread_id)
                    await self._persist_thread_mappings_async()
                    thread_id = target_thread_id
                    chat_id = channel_id
                    typing_target = thread_obj  # 类型入新会话
                    logger.info("[Discord] created thread %s in channel %s for user %s", target_thread_id, channel_id, message.author.display_name)
                else:
                    # 回退: 会话创建失败(残疾/允许),在频道中回复
                    logger.info("[Discord] thread creation failed in channel %s, falling back to channel replies", channel_id)
                    thread_id = channel_id
                    chat_id = channel_id
                    typing_target = message.channel  # 输入频道
            elif self._thread_mode:
                # thread_mode 但是 mention_only 是 False ~ 创建会话无论是对话组
                thread_obj = await self._create_thread_once_claimed(message, claim)
                if thread_obj is None:
                    # 会话创建失败( 残疾/ 允许), 倒回频道回复
                    logger.info("[Discord] thread creation failed in channel %s, falling back to channel replies", channel_id)
                    thread_id = channel_id
                    chat_id = channel_id
                    typing_target = message.channel  # 输入频道
                else:
                    target_thread_id = str(thread_obj.id)
                    self._record_thread_mapping(channel_id, target_thread_id)
                    await self._persist_thread_mappings_async()
                    thread_id = target_thread_id
                    chat_id = channel_id
                    typing_target = thread_obj  # 类型入新会话
            else:
                # 无线程——直接在频道中回复
                thread_id = channel_id
                chat_id = channel_id
                typing_target = message.channel  # 输入频道

            inbound = self._make_inbound(
                chat_id=chat_id,
                user_id=str(message.author.id),
                text=text,
                msg_type=msg_type,
                thread_ts=thread_id,
                files=files,
                metadata={
                    "guild_id": str(guild.id) if guild else None,
                    "channel_id": str(message.channel.id),
                    "message_id": str(message.id),
                },
            )
            inbound.topic_id = thread_id
            inbound.dedupe_claimed = claim.dedupe_claimed

            handoff = self._publish_reserved(inbound, reservation, guild_id=str(guild.id) if guild else None)
            if handoff is None:
                return
            reservation_transferred = True
            await self._acknowledge_after_handoff(message, handoff, typing_target=typing_target, chat_id=chat_id, thread_id=thread_id)
        except _NotClaimed:
            logger.info("[Discord] skipping message %s: another delivery claimed it, or the Gateway loop is stopping", message.id)
        finally:
            if not reservation_transferred:
                reservation.release()
                if claim.dedupe_claimed:
                    # 拒绝一次停止()关闭的交叉径入。停止()然后释放。
                    message_id = claim.metadata["message_id"]
                    self._submit_threadsafe_coroutine(self._release_unsettled_claim(message_id), self._main_loop, name="release_inbound_claim", msg_id=message_id)

    async def _create_thread_once_claimed(self, message, claim: InboundMessage):
        """``_create_thread`` after winning *claim*; raises ``_NotClaimed`` on a duplicate."""
        if not claim.dedupe_claimed and not await self._claim_inbound(claim):
            raise _NotClaimed
        return await self._create_thread(message)

    async def _claim_inbound(self, claim: InboundMessage) -> bool:
        """Run ``MessageBus.claim_inbound`` on the Gateway loop, where the dedupe store's engine lives."""
        future = self._submit_threadsafe_coroutine_future(self._claim_on_gateway_loop(claim), self._main_loop, name="claim_inbound", msg_id=claim.metadata.get("message_id"))
        if future is None:
            return False  # 已经没有了网关环路， 交接也会被拒绝
        try:
            return await asyncio.shield(asyncio.wrap_future(future))
        except asyncio.CancelledError:
            if not future.cancelled():
                raise
            return False  # 以站点排出( )
        except Exception:
            # 失败时允许访问如去德多普商店本身:工人仍被去德多普。
            logger.warning("[Discord] inbound dedupe claim failed for message %s; continuing", claim.metadata.get("message_id"), exc_info=True)
            return True

    async def _claim_on_gateway_loop(self, claim: InboundMessage) -> bool:
        claimed = await self.bus.claim_inbound(claim)
        if claim.dedupe_claimed:
            # 登记在索赔本身，因此以后任何退出路径都不可能失去它。
            with self._unsettled_claims_lock:
                self._unsettled_claims[claim.metadata["message_id"]] = claim
        return claimed

    def _settle_claim(self, message_id: Any) -> InboundMessage | None:
        """Take *message_id*'s unsettled claim, if any: the caller now decides its outcome."""
        with self._unsettled_claims_lock:
            return self._unsettled_claims.pop(str(message_id), None)

    async def _release_unsettled_claim(self, message_id: Any) -> None:
        if (claim := self._settle_claim(message_id)) is not None:
            await self.bus.release_inbound_claim(claim)

    def _publish_reserved(self, inbound: InboundMessage, reservation: InboundReservation, *, guild_id: str | None) -> Future[bool] | None:
        """Transfer an already-reserved message to the Gateway loop.

        Called from discord.py's private event-loop thread. The connection
        identity is resolved on the Gateway loop as well, because the
        repository's SQLAlchemy engine and pool belong to that loop: awaiting
        them from the Discord loop fails under asyncpg ("attached to a
        different loop") and binds the pool's wait queue to the wrong loop
        under aiosqlite, breaking the Gateway's own queries.

        Returns the hand-off's completion future (``True`` once committed), or
        ``None`` when the Gateway loop refused it.
        """
        handoff = self._submit_threadsafe_coroutine_future(
            self._commit_reserved_inbound_with_identity(inbound, reservation, guild_id=guild_id),
            self._main_loop,
            name="commit_reserved_inbound",
            msg_id=inbound.metadata.get("message_id"),
            reservation=reservation,
        )
        if handoff is None:
            logger.info("[Discord] main loop stopped before reserved inbound could be scheduled")
        return handoff

    async def _acknowledge_after_handoff(
        self,
        message,
        handoff: Future[bool],
        *,
        typing_target,
        chat_id: str,
        thread_id: str | None,
    ) -> None:
        """Show progress for a handed-off message, undoing it if the hand-off fails.

        Typing starts before the hand-off resolves, as it did before the
        identity lookup moved to the Gateway loop: ``_start_typing`` registers
        without yielding, so a fast reply's ``_stop_typing`` cannot run first
        and leave an indicator behind. The ack reaction waits for the commit.
        If identity resolution or the commit fails, or ``stop()`` drains the
        hand-off, the message was dropped and gets no ack. Another message to
        the same target may have reused the indicator meanwhile, pending or
        already committed, so a failed hand-off stops it only when this message
        started it and no other message still depends on it.
        """
        target_id = thread_id or chat_id
        started_task = await self._start_typing(typing_target, chat_id, thread_id) if typing_target else None
        typing_task = self._typing_tasks.get(target_id) if typing_target else None
        if typing_task is not None:
            self._typing_dependents[typing_task] = self._typing_dependents.get(typing_task, 0) + 1
        try:
            committed = await asyncio.shield(asyncio.wrap_future(handoff))
        except asyncio.CancelledError:
            if not handoff.cancelled():
                raise
            committed = False  # 以站点排出( )
        except Exception:
            committed = False  # 已登录的提交定稿器
        if committed:
            # 保持这个消息的搁置，直到回复停止指示器。
            self._schedule_ack_reaction(message)
            return
        if typing_task is None:
            return
        remaining = self._typing_dependents.get(typing_task, 1) - 1
        if remaining > 0:
            self._typing_dependents[typing_task] = remaining
            return
        self._typing_dependents.pop(typing_task, None)
        if typing_task is started_task and self._typing_tasks.get(target_id) is typing_task:
            await self._stop_typing(chat_id, thread_id)

    async def _commit_reserved_inbound_with_identity(
        self,
        inbound: InboundMessage,
        reservation: InboundReservation,
        *,
        guild_id: str | None,
    ) -> bool:
        """Attach connection identity and commit the reservation on the Gateway loop.

        A message that was claimed against inbound dedupe but never committed
        gives its claim back, also when stop() cancels this task.
        """
        message_id = inbound.metadata.get("message_id")
        try:
            committed = self._commit_reserved_inbound(reservation, await self._attach_connection_identity(inbound, guild_id=guild_id))
        except BaseException:
            await await_drained(self._release_unsettled_claim(message_id))
            raise
        if committed:
            self._settle_claim(message_id)
        else:
            await self._release_unsettled_claim(message_id)
        return committed

    async def _attach_connection_identity(self, inbound: InboundMessage, guild_id: str | None = None) -> InboundMessage:
        return await attach_connection_identity(
            inbound,
            repo=self._connection_repo,
            provider="discord",
            workspace_id=guild_id,
            fallback_without_workspace=True,
        )

    async def _bind_connection_from_connect_code(self, message, code: str) -> bool:
        """Dispatch the bind flow to the Gateway loop, where the repository's engine lives."""
        if self._connection_repo is None or not code:
            return False

        scheduled = self._submit_threadsafe_coroutine(
            self._bind_connection_from_connect_code_on_main(message, code),
            self._main_loop,
            name="bind_connection",
            msg_id=getattr(message, "id", None),
        )
        if not scheduled:
            logger.warning("[Discord] main loop not running, cannot bind channel connection")
        # 处理任意一种方式，所以绑定尝试从不会作为聊
        # 天转弯到达智能体。不定期绑定会使代码无法
        # 被满足，因此用户可以在网关重启后重新尝试。
        return True

    async def _bind_connection_from_connect_code_on_main(self, message, code: str) -> bool:
        """Run the bind flow on the Gateway loop; replies go back through the Discord loop."""
        state = await self._connection_repo.consume_oauth_state(provider="discord", state=code)
        if state is None:
            text = await self._connect_reply_text("invalid_code")
            await self._run_on_discord_loop(self._send_connection_reply(message, text))
            return True

        guild = getattr(message, "guild", None)
        channel = getattr(message, "channel", None)
        author = getattr(message, "author", None)
        user_id = str(getattr(author, "id", "") or "")
        if not user_id:
            text = await self._connect_reply_text("incomplete", owner_user_id=state["owner_user_id"])
            await self._run_on_discord_loop(self._send_connection_reply(message, text))
            return True

        guild_id = str(getattr(guild, "id", "") or "") or None
        await self._connection_repo.upsert_connection(
            owner_user_id=state["owner_user_id"],
            provider="discord",
            external_account_id=user_id,
            external_account_name=getattr(author, "display_name", None) or getattr(author, "name", None),
            workspace_id=guild_id,
            workspace_name=getattr(guild, "name", None) if guild is not None else None,
            metadata={
                "guild_id": guild_id,
                "channel_id": str(getattr(channel, "id", "") or ""),
            },
            status="connected",
        )
        text = await self._connect_reply_text("connected", owner_user_id=state["owner_user_id"])
        await self._run_on_discord_loop(self._send_connection_reply(message, text))
        return True

    @staticmethod
    async def _send_connection_reply(message, text: str) -> None:
        channel = getattr(message, "channel", None)
        send = getattr(channel, "send", None)
        if send is None:
            return
        try:
            await send(text)
        except Exception:
            logger.exception("[Discord] failed to send connection reply")

    async def receive_file(self, msg: InboundMessage, thread_id: str, *, user_id: str | None = None) -> InboundMessage:
        """Download inbound Discord attachments for the shared upload pipeline.

        Attachment CDN URLs are captured on the message event (they expire).
        Bytes cross to ``ChannelManager`` through ``INBOUND_FILE_CONTENT_KEY``
        (same shape as Slack/Telegram). Prefer a Bot Authorization header when
        the channel has a token — Discord has been rolling authenticated CDN
        access — but signed URLs still download without one.
        """
        del thread_id, user_id
        if not msg.files:
            return msg

        token = self._bot_token or None
        materialized: list[dict[str, Any]] = []
        unavailable: list[str] = []
        size_limit_notice = f"exceeds the {DISCORD_MAX_INBOUND_FILE_BYTES / (1024 * 1024):g} MiB download limit"

        for file_info in msg.files:
            if not isinstance(file_info, dict):
                continue

            filename = self._safe_inbound_filename(file_info.get("filename"), "attachment")
            declared_size = self._file_size(file_info.get("size"))
            if declared_size is not None and declared_size > DISCORD_MAX_INBOUND_FILE_BYTES:
                logger.warning("[Discord] inbound file exceeds download limit, skipping: %s", filename)
                unavailable.append(f"{filename} ({size_limit_notice})")
                continue

            url = file_info.get("url")
            if not isinstance(url, str) or not url.strip():
                logger.error("[Discord] cannot download inbound file without url: %s", filename)
                unavailable.append(f"{filename} (download unavailable)")
                continue

            try:
                content = await self._download_attachment(url.strip(), token)
            except Exception as exc:
                logger.error(
                    "[Discord] failed to download inbound file %s: %s",
                    filename,
                    type(exc).__name__,
                )
                unavailable.append(f"{filename} (download failed)")
                continue

            if content is None:
                # 流因大小而中止。 编码拒绝值上升至以上。
                unavailable.append(f"{filename} ({size_limit_notice})")
                continue

            if len(content) > DISCORD_MAX_INBOUND_FILE_BYTES:
                logger.warning("[Discord] downloaded inbound file exceeds limit, skipping: %s", filename)
                unavailable.append(f"{filename} ({size_limit_notice})")
                continue

            materialized.append(
                {
                    "type": "image" if file_info.get("type") == "image" else "file",
                    "filename": filename,
                    "mime_type": file_info.get("mime_type") if isinstance(file_info.get("mime_type"), str) else "application/octet-stream",
                    "size": len(content),
                    INBOUND_FILE_CONTENT_KEY: content,
                }
            )

        msg.files = materialized
        if unavailable:
            notice = f"[Discord attachment unavailable: {', '.join(unavailable)}]"
            msg.text = f"{msg.text}\n\n{notice}" if msg.text else notice
        return msg

    @classmethod
    def _is_discord_cdn_url(cls, url: str) -> bool:
        """True when *url* targets a Discord CDN host (dot-boundary aware)."""
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            return False
        if not host:
            return False
        return any(host == suffix or host.endswith(f".{suffix}") for suffix in DISCORD_CDN_HOST_SUFFIXES)

    async def _download_attachment(self, url: str, token: str | None) -> bytes | None:
        """Stream a Discord attachment CDN URL; never log the URL.

        Bot Authorization is attached only for Discord CDN hosts so a foreign
        URL on the bus can never carry the bot token off-platform. Returns
        ``None`` only when the streamed body exceeds the per-file cap; a
        non-identity ``Content-Encoding`` raises so callers report
        ``(download failed)`` instead of a misleading size-limit notice.
        """
        headers = {"Accept-Encoding": "identity"}
        if token and self._is_discord_cdn_url(url):
            headers["Authorization"] = f"Bot {token}"
        chunks: list[bytes] = []
        total = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            async with client.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                encoding = (response.headers.get("content-encoding") or "").strip().lower()
                if encoding and encoding != "identity":
                    logger.warning(
                        "[Discord] inbound file response uses Content-Encoding %r, dropping before decode",
                        encoding,
                    )
                    raise RuntimeError(f"unsupported content-encoding: {encoding}")
                async for chunk in response.aiter_raw():
                    total += len(chunk)
                    if total > DISCORD_MAX_INBOUND_FILE_BYTES:
                        logger.warning(
                            "[Discord] inbound file exceeds %d bytes download limit, dropping",
                            DISCORD_MAX_INBOUND_FILE_BYTES,
                        )
                        return None
                    chunks.append(chunk)
        return b"".join(chunks)

    @classmethod
    def _extract_inbound_files(cls, message) -> list[dict[str, Any]]:
        """Build file descriptors from a discord.py Message's attachments."""
        raw_attachments = getattr(message, "attachments", None) or []
        files: list[dict[str, Any]] = []
        for index, raw in enumerate(raw_attachments):
            if isinstance(raw, dict):
                url = raw.get("url")
                filename_raw = raw.get("filename")
                content_type = raw.get("content_type") or raw.get("mime_type")
                size_raw = raw.get("size")
                file_id = raw.get("id") or raw.get("file_id")
            else:
                url = getattr(raw, "url", None)
                filename_raw = getattr(raw, "filename", None)
                content_type = getattr(raw, "content_type", None)
                size_raw = getattr(raw, "size", None)
                file_id = getattr(raw, "id", None)

            if not isinstance(url, str) or not url.strip():
                continue

            if isinstance(file_id, int):
                file_id_str = str(file_id)
            elif isinstance(file_id, str) and file_id:
                file_id_str = file_id
            else:
                file_id_str = str(index)

            mime_type = content_type if isinstance(content_type, str) and content_type else "application/octet-stream"
            fallback = f"discord-file-{file_id_str}.bin"
            filename = cls._safe_inbound_filename(filename_raw, fallback)
            is_image = mime_type.startswith("image/")
            files.append(
                {
                    "type": "image" if is_image else "file",
                    "file_id": file_id_str,
                    "filename": filename,
                    "mime_type": mime_type,
                    "size": cls._file_size(size_raw),
                    # CDN URL 授权仅附于 receive_file 随时可以使用。
                    "url": url.strip(),
                }
            )
        return files

    @staticmethod
    def _safe_inbound_filename(value: Any, fallback: str) -> str:
        return safe_inbound_filename(value, fallback)

    @staticmethod
    def _file_size(value: Any) -> int | None:
        return coerce_file_size(value)

    def _run_client(self) -> None:
        self._discord_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._discord_loop)
        try:
            self._discord_loop.run_until_complete(self._client.start(self._bot_token))
        except Exception:
            if self._running:
                logger.exception("Discord client error")
        finally:
            try:
                self._discord_loop.run_until_complete(self._cancel_ephemeral_tasks())
            except Exception:
                logger.exception("Error while cleaning up Discord ephemeral tasks")
            try:
                if self._client and not self._client.is_closed():
                    self._discord_loop.run_until_complete(self._client.close())
            except Exception:
                logger.exception("Error during Discord shutdown")

    async def _create_thread(self, message):
        try:
            if self._discord_module is None:
                return None

            # 仅 TextChannel (类型0)和 NewsChannel (类型10)支持会话
            channel_type = message.channel.type
            if channel_type not in (
                self._discord_module.ChannelType.text,
                self._discord_module.ChannelType.news,
            ):
                logger.info(
                    "[Discord] channel type %s (%s) does not support threads",
                    channel_type.value,
                    channel_type.name,
                )
                return None

            thread_name = f"deerflow-{message.author.display_name}-{message.id}"[:100]
            return await message.create_thread(name=thread_name)
        except self._discord_module.errors.HTTPException as exc:
            if exc.code == 50024:
                logger.info(
                    "[Discord] cannot create thread in channel %s (error code 50024): %s",
                    message.channel.id,
                    channel_type.name if (channel_type := message.channel.type) else "unknown",
                )
            else:
                logger.exception(
                    "[Discord] failed to create thread for message=%s (HTTPException %s)",
                    message.id,
                    exc.code,
                )
            return None
        except Exception:
            logger.exception("[Discord] failed to create thread for message=%s (threads may be disabled or missing permissions)", message.id)
            return None

    async def _resolve_target(self, msg: OutboundMessage):
        if not self._client or not self._discord_loop:
            return None

        target_ids: list[str] = []
        if msg.thread_ts:
            target_ids.append(msg.thread_ts)
        if msg.chat_id and msg.chat_id not in target_ids:
            target_ids.append(msg.chat_id)

        for raw_id in target_ids:
            target = await self._get_channel_or_thread(raw_id)
            if target is not None:
                return target
        return None

    async def _get_channel_or_thread(self, raw_id: str):
        if not self._client or not self._discord_loop:
            return None

        try:
            target_id = int(raw_id)
        except (TypeError, ValueError):
            return None

        try:
            return await self._run_on_discord_loop(self._fetch_channel(target_id))
        except Exception:
            logger.exception("[Discord] failed to resolve target id=%s", raw_id)
            return None

    async def _fetch_channel(self, target_id: int):
        if not self._client:
            return None

        channel = self._client.get_channel(target_id)
        if channel is not None:
            return channel

        try:
            return await self._client.fetch_channel(target_id)
        except Exception:
            return None

    @staticmethod
    def _split_text(text: str) -> list[str]:
        if not text:
            return [""]

        chunks: list[str] = []
        remaining = text
        while len(remaining) > _DISCORD_MAX_MESSAGE_LEN:
            split_at = remaining.rfind("\n", 0, _DISCORD_MAX_MESSAGE_LEN)
            if split_at <= 0:
                split_at = _DISCORD_MAX_MESSAGE_LEN
            else:
                # 将分隔符保留在这个块的尾部上， 这样连
                # 续的 Discord 信件会重建正文。
                split_at += 1
            chunks.append(remaining[:split_at])
            remaining = remaining[split_at:]

        if remaining:
            chunks.append(remaining)

        return chunks
