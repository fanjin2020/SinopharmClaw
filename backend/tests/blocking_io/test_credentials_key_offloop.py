"""Regression anchor: the Gateway loads the credentials key off the event loop.

``app.gateway.app._load_credentials_cipher`` runs inside the lifespan. Without
``SINOPHARM_CREDENTIALS_KEY`` it creates ``{base_dir}/.credentials_key`` (mkdir,
exclusive create, fsync, read-back), all of which must go through
``asyncio.to_thread``; the strict Blockbuster gate fails this test otherwise.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

# 收取时间被导入:导入网关app读取
# 包元数据，这不是测试中的启动路径。
from app.gateway.app import _load_credentials_cipher
from sinopharm.config.credentials_key import CREDENTIALS_KEY_ENV_VAR, CREDENTIALS_KEY_FILENAME, reset_credentials_cipher
from sinopharm.config.paths import Paths

pytestmark = pytest.mark.asyncio


async def test_credentials_key_generation_does_not_block_the_event_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "missing" / "home"
    monkeypatch.delenv(CREDENTIALS_KEY_ENV_VAR, raising=False)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=home))
    reset_credentials_cipher()
    try:
        cipher = await _load_credentials_cipher(SimpleNamespace(channel_connections=SimpleNamespace(enabled=True)))
    finally:
        reset_credentials_cipher()

    assert cipher is not None
    assert (home / CREDENTIALS_KEY_FILENAME).exists()
