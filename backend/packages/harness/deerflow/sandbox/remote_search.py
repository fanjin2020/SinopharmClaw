"""Remote ``grep`` / ``glob`` command wrapper and stdout contract.

Remote providers search with ``grep ... | head`` or ``find ... | head`` under
``sh -lc``. POSIX ``sh`` has no ``pipefail`` and the search's stderr is
discarded, so the pipeline status is ``head``'s: a missing search root, a
missing ``grep``/``find`` binary (127) or an unreadable tree all printed
nothing and exited 0, exactly like a genuine "no matches" (#5376).

:func:`remote_search_command` checks the root first and records the search
command's own status after the bounded output, the same technique as
:mod:`deerflow.sandbox.remote_list_dir`. The script always exits 0 so SDKs that
raise on a non-zero exit still return the marker; the marker alone decides.

Callers filter the bounded lines in Python (ignored directories, glob scope),
so returning fewer than ``max_results`` does not prove the search was complete.
The command lets one line past ``limit`` through, and the parser reports
whether it arrived; exactly ``limit`` lines is a complete result.
"""

from __future__ import annotations

import shlex
from typing import Literal, NamedTuple

SearchTool = Literal["grep", "find"]

_STATUS_PREFIX = "__SC_SEARCH_STATUS__:"
_MISSING_ROOT = "missing"
# 限制后头关闭管子会以 SIGPIPE
# 杀死搜索:成功切换，而不是出错。
_SIGPIPE = 141
# 完整搜索状态。 grep: 0=匹配， 1=无匹
# 配， 其他所有失败， 即使打印结果之后也是如此。
_OK_STATUSES: dict[str, tuple[int, ...]] = {"grep": (0, 1, _SIGPIPE), "find": (0, _SIGPIPE)}
# grep 2 / find 1 通常指一个无法读取的
# 文件或子目录。 打印的结果随后是不完整的， 呼叫者没有
# 部分结果的通道， 因此错误告诉智能体来缩小搜索范围。
_READ_ERROR_STATUS: dict[str, int] = {"grep": 2, "find": 1}


class RemoteSearchOutput(NamedTuple):
    """Search output lines, and whether the search produced more than ``limit``."""

    text: str
    truncated: bool


def remote_search_command(search: str, root: str, *, limit: int) -> str:
    """Wrap a ``grep``/``find`` command so its outcome survives ``| head``.

    ``search`` must write only results to stdout; callers keep ``2>/dev/null``.
    Pass the same ``limit`` to :func:`parse_remote_search_output`.
    """
    quoted = shlex.quote(root)
    # 一条额外的行是调速信号。解析器将其丢出。
    n = int(limit) + 1
    # ``set +e`` 保持最外端(由已存在的测试支撑);
    # 其余运行在一个(.)子壳中:一个被隐含的持久性会话中的光
    # ``exit`` 会杀死会话的外壳过程并 AIO 服务
    # 器的响应路径会永远地被悬挂。一个子壳 ``exit``
    # 只会杀死子壳，所以会话存活了下来，退出代码传播没有改变。
    return (
        f"set +e; ( if [ ! -e {quoted} ]; then printf '%s\\n' {_STATUS_PREFIX}{_MISSING_ROOT}; exit 0; fi; "
        f'_st=/tmp/sc_search_$$; {{ {search}; echo $? > "$_st"; }} | head -n {n}; '
        f'st=$(cat "$_st" 2>/dev/null); rm -f "$_st"; '
        f"printf '\\n%s\\n' {_STATUS_PREFIX}\"$st\"; exit 0 )"
    )


def parse_remote_search_output(stdout: str | None, root: str, *, tool: SearchTool, limit: int) -> RemoteSearchOutput:
    """Return at most ``limit`` output lines without the status marker.

    ``truncated`` is true when the search printed more than ``limit`` lines, so
    results filtered from ``text`` may be incomplete.

    Raises:
        FileNotFoundError: The search root does not exist.
        OSError: The search did not complete (missing binary, unreadable
            root or subtree, invalid invocation) or its status was lost.
    """
    # 仅在"\n"上拆分: 拆分线( ) 也会在 Linux
    # 文件名中合法字符上拆分。 呼叫者会保留自己的每行处理。
    lines = (stdout or "").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or not lines[-1].startswith(_STATUS_PREFIX):
        raise OSError(f"Failed to {tool} under {root}: search status marker missing")
    raw = lines.pop()[len(_STATUS_PREFIX) :]
    if raw == _MISSING_ROOT:
        raise FileNotFoundError(root)
    if lines and lines[-1] == "":
        lines.pop()
    try:
        status = int(raw)
    except ValueError:
        raise OSError(f"Failed to {tool} under {root}: search status unavailable") from None
    if status in _OK_STATUSES[tool]:
        return RemoteSearchOutput("\n".join(lines[:limit]), len(lines) > limit)
    if status == _READ_ERROR_STATUS[tool]:
        raise OSError(f"Failed to {tool} under {root}: {tool} exited with code {status}, usually because some files or directories could not be read; results would be incomplete, so search a narrower path")
    raise OSError(f"Failed to {tool} under {root}: command exited with code {status}")
