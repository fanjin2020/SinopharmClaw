"""Regression anchor: WeChat channel filesystem IO must not block the event loop.

Two production paths touch the filesystem, and both must stay off the asyncio
loop:

1. **Construction** — ``ChannelService._start_channel()`` instantiates the
   channel directly on the async path (``channel_cls(...)`` with no thread
   offload), so ``WechatChannel.__init__`` must be IO-free; persisted state is
   loaded later in ``start()`` via ``asyncio.to_thread``. Constructing the
   channel in an async context used to raise ``BlockingError: Blocking call to
   os.stat`` because ``__init__`` called ``_load_state`` synchronously.

2. **Runtime** — ``_handle_update`` stages downloaded inbound files
   (``mkdir`` + ``write_bytes``) and ``_ensure_authenticated`` reads persisted
   auth state (``read_text``); both offload via ``asyncio.to_thread``.

If any of this regresses back onto the event loop, the strict Blockbuster gate
raises ``BlockingError`` and these tests fail.

The constructors below are invoked *directly* on the event loop (no
``asyncio.to_thread`` wrapper) on purpose: that mirrors the production
``_start_channel`` path the gate is meant to protect. Test-only file setup
(writing the auth fixture) is still wrapped in ``asyncio.to_thread`` because
that scaffolding IO would otherwise trip the gate even though it is not the
code under test.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from app.channels.message_bus import MessageBus, cleanup_inbound_files
from app.channels.wechat import WechatChannel, _encrypt_aes_128_ecb

pytestmark = pytest.mark.asyncio


async def test_wechat_constructor_is_io_free_on_async_path(tmp_path: Path) -> None:
    """``__init__`` must not touch the filesystem — ``_start_channel`` constructs inline."""
    bus = MessageBus()
    # 种子一个认证文件， 如果 __ nit_ 读取， WOULD 恢复不同的符。
    auth_path = tmp_path / "wechat-auth.json"
    await asyncio.to_thread(auth_path.write_text, json.dumps({"status": "confirmed", "bot_token": "from-disk"}))

    # 在事件循环上直接构建， 不 asyncio.to_thread 包装器——
    # 这恰恰是生产 _start_channel 路径。如果 __init__
    # 行动倒退 os.stat / read_text (e.g重新添加时
    # _load_state 这里，大门升起 BlockingError 这条线上
    channel = WechatChannel(bus=bus, config={"bot_token": "from-config", "state_dir": str(tmp_path)})
    # Token来自配置，而不是磁盘文件——证明_init_没有读取。
    assert channel._bot_token == "from-config"


async def test_wechat_inbound_file_staging_does_not_block_event_loop(tmp_path: Path) -> None:
    """Staging a downloaded inbound image writes through ``asyncio.to_thread``."""
    bus = MessageBus()
    published = []

    async def capture(msg):
        published.append(msg)

    bus.publish_inbound = capture  # type: ignore[method-assign]

    channel = WechatChannel(bus=bus, config={"bot_token": "test-token", "state_dir": str(tmp_path)})

    plaintext = b"fake-image-bytes"
    aes_key = b"1234567890abcdef"
    encrypted = _encrypt_aes_128_ecb(plaintext, aes_key)

    async def _fake_download(_url: str, *, timeout: float | None = None, max_bytes: int | None = None):
        return encrypted

    channel._download_cdn_bytes = _fake_download  # type: ignore[method-assign]

    await channel._handle_update(
        {
            "message_type": 1,
            "message_id": 101,
            "from_user_id": "wx-1",
            "context_token": "ctx-img",
            "item_list": [
                {
                    "type": 2,
                    "image_item": {"aeskey": aes_key.hex(), "media": {"full_url": "https://cdn.weixin.qq.com/image.bin"}},
                }
            ],
        }
    )

    assert len(published) == 1
    assert len(published[0].files) == 1
    staged = Path(published[0].files[0]["path"])
    staged_exists = await asyncio.to_thread(staged.exists)
    assert staged_exists, "inbound image should be staged under the tmp state dir"
    await cleanup_inbound_files(published[0].files)
    assert not await asyncio.to_thread(staged.parent.exists), "staging cleanup must also stay off-loop"


async def test_wechat_auth_state_load_does_not_block_event_loop(tmp_path: Path) -> None:
    """``_ensure_authenticated`` reads persisted auth state through ``asyncio.to_thread``."""
    bus = MessageBus()
    # bot_token ="出力_ensure_authenticated
    # 倒入_load_auth_state分行(卸下)而未提前返回。
    channel = WechatChannel(bus=bus, config={"bot_token": "", "state_dir": str(tmp_path)})

    auth_path = tmp_path / "wechat-auth.json"
    await asyncio.to_thread(auth_path.write_text, json.dumps({"status": "confirmed", "bot_token": "loaded-token"}))

    result = await channel._ensure_authenticated()

    assert result is True
    assert channel._bot_token == "loaded-token"


async def test_wechat_startup_sweeps_stale_auth_staging_off_loop(tmp_path: Path) -> None:
    orphan = tmp_path / ".wechat-auth.json.sinopharm-orphan.tmp"

    def seed():
        orphan.write_text("stale-credential", encoding="utf-8")
        old = time.time() - 2 * 24 * 60 * 60
        os.utime(orphan, (old, old))
        (tmp_path / "wechat-getupdates.json").write_text(json.dumps({"get_updates_buf": "saved-cursor"}), encoding="utf-8")

    await asyncio.to_thread(seed)
    # 没有符号， 并且没有 QR 登录: 启动负载状态， 然后
    # 在网络设置之前退出。 构建本身必须保持没有文件系统的工作。
    channel = WechatChannel(bus=MessageBus(), config={"state_dir": str(tmp_path), "qrcode_login_enabled": False})

    await channel.start()

    assert not await asyncio.to_thread(orphan.exists)
    assert channel._get_updates_buf == "saved-cursor"
