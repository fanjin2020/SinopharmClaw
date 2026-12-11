"""Exit markers in the sandbox bash result protocol, without executing commands."""

import re
from typing import Literal

BASH_TOOL_NAMES = frozenset({"bash", "bash_tool"})

# 本地/提供方附加一行终线。无声远程故障使用整个正文。
# 不要将嵌入于普通命令输出中的短语作为退出标记。
_EXIT_CODE_TAIL = re.compile(r"(?:^|\n)(Exit Code: (-?[0-9]+))\s*\Z")
_SILENT_EXIT = re.compile(r"(Command exited with code (-?[0-9]+))")


def bash_exit_status(content: str) -> tuple[Literal["success", "error"], str] | None:
    """Return reported execution status and the exact marker, or no marker.

    This is execution evidence, not task acceptance. A command's own trailing
    text can mimic the protocol, so retain the marker for evidence consumers.
    """
    match = _EXIT_CODE_TAIL.search(content) or _SILENT_EXIT.fullmatch(content.strip())
    if match is None:
        return None
    # 字符串比较还处理签名的零而不通过 int () 转换
    # 未绑定的命令提供数字。 信号和超时 124 是错误。
    status = "error" if match.group(2).lstrip("-0") else "success"
    return status, match.group(1)
