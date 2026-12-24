"""Restrained colour + symbol palette for the TUI.

A Tokyo-Night-ish palette: calm, readable on dark terminals, with a few accent
hues to distinguish speakers and tool state. Rich-compatible hex colours so the
same constants drive both Rich renderables and Textual CSS variables.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Theme:
    bg: str = "#1a1b26"
    panel: str = "#1f2335"
    border: str = "#2f334d"
    text: str = "#c0caf5"
    dim: str = "#565f89"
    muted: str = "#737aa2"

    primary: str = "#7dcfff"  # 标题/ 应用重音
    user: str = "#7aa2f7"  # 用户扬声器
    assistant: str = "#c0caf5"  # 助理演讲人
    tool: str = "#bb9af7"  # 工具活动
    accent: str = "#9ece6a"  # 成功/ 确定( O)
    warning: str = "#e0af68"  # 运行/ 提醒
    error: str = "#f7768e"  # 错误


THEME = Theme()

SYMBOLS = {
    "user": "›",
    "assistant": "●",
    "tool": "⚙",
    "running": "◐",
    "ok": "✓",
    "error": "✗",
    "system": "·",
    "spinner": ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"],
}
