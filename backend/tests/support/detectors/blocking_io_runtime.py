"""Strict Blockbuster runtime context scoped to Sinopharm business code.

Creates a `BlockBuster` instance with `scanned_modules=("app", "sinopharm")`
so that test infrastructure (pytest, langchain, importlib, third-party libs)
is out of scope and does not produce false positives. Only loop-blocking
sync IO whose caller stack passes through `app.*` or `sinopharm.*` raises
`BlockingError`.

Used by `backend/tests/blocking_io/conftest.py` to gate the regression suite.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from blockbuster import BlockBuster, BlockBusterFunction, BlockingError

_SCANNED_MODULES: tuple[str, ...] = ("app", "sinopharm")

# 添加 Sinopharm - 本地规则在此仅当 Blockbuster
# 默认规则设定错过了生产代码使用的通用封存原始时。 如
# 果路径由于没有进行测试而隐形， 请添加一个生产路径运行时锚。
_PROJECT_BLOCKING_RULES: tuple[tuple[str, BlockBusterFunction], ...] = (
    # 被块包 socket.socket 的方法，但不包括模块级解析器，而
    # sinopharm.community.url_safety 中 SSRF 的护卫解决了主机名。
    ("socket.getaddrinfo", BlockBusterFunction(None, "socket.getaddrinfo", scanned_modules=list(_SCANNED_MODULES))),
)


def _install_project_rules(bb: BlockBuster) -> None:
    for name, rule in _PROJECT_BLOCKING_RULES:
        bb.functions[name] = rule


@contextmanager
def detect_blocking_io_strict() -> Iterator[BlockBuster]:
    """Activate Blockbuster scoped to app.* and sinopharm.* callers only."""
    bb = BlockBuster(scanned_modules=list(_SCANNED_MODULES))
    _install_project_rules(bb)
    try:
        bb.activate()
        yield bb
    finally:
        bb.deactivate()


__all__ = ["BlockingError", "detect_blocking_io_strict"]
