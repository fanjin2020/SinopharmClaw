"""为静态检查定位仓库。无法确认源码目录时立即报错，避免误报零命中。"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT_MARKER = ".git"


def resolve_repo_root(start: Path, *, allow_archive: bool = False) -> Path:
    """完整清单可读取源码归档。按提交计算差异时仍必须使用 Git 检出目录。"""
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        # Git 工作树的标记可以是文件。
        if (candidate / REPO_ROOT_MARKER).exists():
            return candidate
        backend = candidate / "backend"
        if resolved.parent != backend / "tests/support/detectors":
            continue
        # 归档可能解压在另一仓库内，不能误选外层 Git 仓库或跳过缺失的扫描目录。
        if allow_archive and resolved.is_file():
            markers = ("pyproject.toml", "app/gateway/app.py", "packages/harness/sinopharm/__init__.py")
            if all((backend / marker).is_file() for marker in markers) and any((backend / "scripts").glob("*.py")):
                return candidate
        break
    raise RuntimeError(f"无法定位 {resolved} 对应的源码根目录，请检查 .git 标记及源码是否完整")
