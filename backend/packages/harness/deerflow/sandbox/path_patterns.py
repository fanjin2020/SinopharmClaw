"""Shared host→virtual output-path matching rules.

The boundary and tail are deliberately private. Callers use either
``build_output_mask_pattern`` for low-cardinality stable roots or
``replace_output_path_matches`` for high-cardinality dynamic roots, so a third
site cannot hand-roll a variant that drifts from the other two.

Two independent call sites rewrite host paths back to their virtual form in
text that flows to the model: ``LocalSandbox`` and ``sandbox.tools``. They must
agree on where a host base is allowed to end, because both feed the same
downstream contract — a match that stops short of a real segment boundary is
rewritten to a container path that forward resolution then refuses to map back.

Keeping one copy of that rule per file is what let it drift: #4035 added the
segment boundary to the reverse patterns and missed the masking patterns, and
#4053 had to add the same boundary to the other copy. This module holds the
rule once so a third copy cannot silently disagree.

Both sites match separator-agnostically: ``sandbox.tools`` derives its bases
from ``_path_variants``, and ``LocalSandbox``'s forward resolution spells
resolved paths with forward slashes in commands and file content, so the
reverse direction has to accept both spellings of the same host path — see
``separator_agnostic``.
"""

from __future__ import annotations

import re
from collections.abc import Callable

# 只有在主机基部结束于真实路径分界时才匹配，因此挂载根在仅与
# 前缀 ``.../skills`` 在
# ``.../skills-extra`` 内部共享的同位兄弟内部并不匹配。
#
# 类以文字为导向，而并非以外壳为导向(contrast
# ``LocalSandbox._command_pattern`` ):两个
# 呼叫者都运行于任意命令输出或文件列表，其中根可以合法地被 ``,``
# ``:`` 或 ``\`` )跟踪，所有面向外壳的类都会拒绝。
#
# ``$`` 是负载的:输出完全以挂载根为结束，
# 否则会使取景头失败并被作为原始主机路径出出。
_SEGMENT_BOUNDARY = r"(?=/|$|[^\w./-])"

# 左侧的镜像规则:一个基要开始一条路径，而不是继续一条。
# 没有它 ``/mnt/user-data``,产物内部的火柴 URL
# ``.../artifacts/mnt/user-data/outputs/x.html`` 或亲属
# ``backup/mnt/user-data``,以及内部的一座山 ``/data`` ``/var/data``.
# ``/`` 被故意允许这样 ``file:///mnt/user-data``
# 仍然使用地图。 ``.`` 和 ``~`` 拒绝 ``./`` 和 ``~/``
# 相对拼写。 前向解析图案(收发器 – 主机) 在 ``LocalSandbox``
# 和 ``sandbox.tools`` 中都认同这个规则，所以它是公开的。
#
# 已知 false 负:直接附在短选项上的一个值
# ``curl -o/data/x``, ``ssh -i/data/key``,
# ``gcc -I/data/inc``,随后是字母，所以它被留作虚
# 拟而不是被翻译。 拼写那些有空间 ``-o /data/x``
# 或 ``=``. 拒绝嵌入根更重要:替代重写不相关的路径和URL.
#
# 扫描仪和正则外观来自一个字符类，因此 ``replace_output_path_matches``
# 和 ``build_output_mask_pattern`` 不能漂移。
_PATH_START_BLOCKERS = re.compile(r"[\w.~-]")
PATH_START_BOUNDARY = rf"(?<!{_PATH_START_BLOCKERS.pattern})"

# 路径尾随后基。 ``[/\\]`` 保持了
# Windows分隔路径相匹配。被否定的类会停留在白空和外
# 壳相接处，因此嵌入到更宽线的路径不会被过度消耗。
#
# ``:`` 也结束了尾巴。 扫描在一次比赛后恢复了，所以一个尾巴在经过一
# 个 ``:`` -joined列表 $PATH, $PYTHONPATH
# 之后每一次在同一个基座下携带到模型上解面的后入， ``;``,
# Windows列表分隔符已经结束了。 A ``:`` 在一个路径 ``grep -n``
# 内输出，一个文件名)只缩短了比赛。其余部分通过逐字记录复制。
_PATH_TAIL = r"(?:[/\\][^\s\"';&|<>():]*)?"

_SEGMENT_BOUNDARY_CHAR = re.compile(r"[^\w./-]")
_PATH_TAIL_TERMINATORS = frozenset("\"';&|<>():")


def normalize_mask_tail(tail: str) -> str:
    """Normalize a matched output tail for splicing onto a virtual prefix.

    Virtual paths are always POSIX-style, so drop leading separators and
    convert any remaining backslashes (Windows-spelled output) to forward
    slashes. Shared by the static-pattern closure in ``sandbox.tools`` and
    the direct scanner here so the splicing rule exists in exactly one copy
    and the two sites can only drift in their *matching* logic.
    """
    return tail.lstrip("/\\").replace("\\", "/")


def build_output_mask_pattern(base: str, *, separator_agnostic: bool = False) -> re.Pattern[str]:
    """Compile the matcher for one host ``base`` in model-visible output.

    Args:
        base: Host path root to match (already resolved by the caller).
        separator_agnostic: Accept either separator *inside* the base, so a
            base captured with ``\\`` still matches output that spells the same
            path with ``/``. Both call sites need this: ``sandbox.tools``
            derives its bases from ``_path_variants`` (which yields
            Windows-style spellings) and matches them against output whose
            separators it does not control, and ``LocalSandbox``'s forward
            resolution emits forward-slash spellings on Windows even though its
            bases are resolved with native separators.

    Returns:
        A compiled pattern matching ``base`` where it starts a path and ends
        at a segment boundary, plus an optional path tail.
    """
    escaped = re.escape(base)
    if separator_agnostic:
        escaped = escaped.replace(r"\\", r"[/\\]")
    return re.compile(PATH_START_BOUNDARY + escaped + _SEGMENT_BOUNDARY + _PATH_TAIL)


def replace_output_path_matches(
    output: str,
    base: str,
    replacement: str | Callable[[str], str],
    *,
    separator_agnostic: bool = False,
) -> str:
    """Replace ``base`` path matches without compiling a path-specific regex.

    Dynamic thread roots are high-cardinality. Compiling one regex per root
    leaves those roots in Python's global ``re`` caches after DeerFlow evicts
    the owning sandbox. This scanner preserves the same boundary and path-tail
    contract while keeping no process-level reference to ``base``.
    """
    if not output or not base:
        return output

    searchable_output = output.replace("\\", "/") if separator_agnostic and "\\" in output else output
    searchable_base = base.replace("\\", "/") if separator_agnostic and "\\" in base else base
    chunks: list[str] = []
    copied_until = 0
    search_from = 0

    while True:
        match_start = searchable_output.find(searchable_base, search_from)
        if match_start < 0:
            break
        if match_start > 0 and _PATH_START_BLOCKERS.fullmatch(searchable_output[match_start - 1]):
            search_from = match_start + 1
            continue

        base_end = match_start + len(searchable_base)
        match_end = base_end
        if base_end < len(searchable_output):
            next_char = searchable_output[base_end]
            if next_char in "/\\":
                match_end += 1
                while match_end < len(output):
                    char = output[match_end]
                    if char.isspace() or char in _PATH_TAIL_TERMINATORS:
                        break
                    match_end += 1
            elif _SEGMENT_BOUNDARY_CHAR.fullmatch(next_char) is None:
                search_from = match_start + 1
                continue

        matched_path = output[match_start:match_end]
        if callable(replacement):
            replaced_path = replacement(matched_path)
        else:
            relative = normalize_mask_tail(matched_path[len(base) :])
            replaced_path = f"{replacement}/{relative}" if relative else replacement

        chunks.append(output[copied_until:match_start])
        chunks.append(replaced_path)
        copied_until = match_end
        search_from = match_end

    if not chunks:
        return output
    chunks.append(output[copied_until:])
    return "".join(chunks)
