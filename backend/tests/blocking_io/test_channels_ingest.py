"""Regression anchor: ingesting inbound channel files must not block the event loop.

``ChannelManager``'s ``_ingest_inbound_files`` ensures the thread uploads
directory (``mkdir``), enumerates it (``iterdir`` / ``is_file``) to de-duplicate
filenames, and writes each downloaded attachment to disk
(``write_upload_file_no_symlink``) — all blocking filesystem IO. The async
function offloads the directory prep and every per-file write via
``asyncio.to_thread`` while keeping the genuinely async network read
(``file_reader``) on the loop. If any of that regresses back onto the event
loop, the strict Blockbuster gate raises ``BlockingError`` and this test fails.

Imports are kept at module top so any import-time IO runs at collection (outside
the gate); the surface under test runs on the event loop inside the gated test.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.channels import manager as mgr
from app.channels.message_bus import InboundMessage
from sinopharm.uploads.manager import get_uploads_dir

pytestmark = pytest.mark.asyncio


async def test_ingest_inbound_files_does_not_block_event_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path))
    # 重建缓存路径，确保本次上传写到测试的临时目录。
    import sinopharm.config.paths as paths_mod

    monkeypatch.setattr(paths_mod, "_paths", None)

    # 模拟带下载地址的附件，保留客户端初始化和完整写入路径，不发送网络请求。
    url = "https://files.example.test/report.txt"

    async def _fake_reader(f, client):
        assert f["url"] == url
        return b"payload-bytes"

    monkeypatch.setattr(mgr, "_read_http_inbound_file", _fake_reader)

    msg = InboundMessage(
        channel_name="unit-test-channel",  # 未注册专用读取器，使用默认下载流程。
        chat_id="c1",
        user_id="u1",
        text="hi",
        files=[{"type": "file", "filename": "report.txt", "url": url}],
    )

    created = await mgr._ingest_inbound_files("t1", msg)

    assert len(created) == 1
    assert created[0]["filename"] == "report.txt"
    written = await asyncio.to_thread(lambda: (get_uploads_dir("t1") / "report.txt").read_bytes())
    assert written == b"payload-bytes"
