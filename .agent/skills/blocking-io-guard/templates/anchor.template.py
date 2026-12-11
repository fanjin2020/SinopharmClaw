"""Template: a tests/blocking_io/ runtime anchor.

Copy into backend/tests/blocking_io/test_<area>.py and adapt. The suite's
conftest already wraps every test here in the strict Blockbuster gate, so you do
NOT import or activate the detector — just drive the real async entry point.

Teeth check before you commit (see references/good-anchor-rules.md):
  1. reintroduce the block  -> `cd backend && make test-blocking-io` must FAIL
  2. restore the fix        -> it must PASS
"""

from __future__ import annotations

from pathlib import Path

import pytest

# 从app.<模块>导入 < real_async_entry_point >

pytestmark = pytest.mark.asyncio


async def test_<entry_point>_offloads_blocking_io_on_<branch>(tmp_path: Path) -> None:
    # 排列:边界上 FS - > tmp_path 上编码块的实际输入;
    #   HTTP /子进程 - > 站出外服务)
    #   模拟 ONLY 外接边界，从未被测试下卸。

    # Act + Assert: 调用 REAL 生产
    # 合成入口， 并驱动您所守护的特定分支 e.g。
    # 如果该入口在环路上执行阻塞 IO, 闸门失效。
    #   await <real_async_entry_point>(...)
    raise NotImplementedError("Replace with the real async entry point call.")
