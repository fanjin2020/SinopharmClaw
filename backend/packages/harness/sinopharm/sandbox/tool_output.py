"""工具输出的格式化、截断和敏感值遮蔽。"""

import re

from sinopharm.sandbox.read_file_contract import (
    READ_FILE_TRUNCATION_PREFIX,
)
from sinopharm.sandbox.search import GrepMatch


def _format_glob_results(root_path: str, matches: list[str], truncated: bool) -> str:
    if not matches:
        # 远程搜索可以在任何路径存活之前击中其输出封顶
        # Python-side filters; that is not evidence that nothing matches.
        if truncated:
            return f"Search under {root_path} stopped at its result limit with no files matched in the part it covered; results are incomplete. Narrow the path or pattern."
        return f"No files matched under {root_path}"

    lines = [f"Found {len(matches)} paths under {root_path}"]
    if truncated:
        lines[0] += f" (showing first {len(matches)})"
    lines.extend(f"{index}. {path}" for index, path in enumerate(matches, start=1))
    if truncated:
        lines.append("Results truncated. Narrow the path or pattern to see fewer matches.")
    return "\n".join(lines)


def _format_grep_results(root_path: str, matches: list[GrepMatch], truncated: bool) -> str:
    if not matches:
        if truncated:
            return f"Search under {root_path} stopped at its result limit with no matches in the part it covered; results are incomplete. Narrow the path or add a glob filter."
        return f"No matches found under {root_path}"

    lines = [f"Found {len(matches)} matches under {root_path}"]
    if truncated:
        lines[0] += f" (showing first {len(matches)})"
    lines.extend(f"{match.path}:{match.line_number}: {match.line}" for match in matches)
    if truncated:
        lines.append("Results truncated. Narrow the path or add a glob filter.")
    return "\n".join(lines)


def _truncate_write_file_error_detail(detail: str, max_chars: int) -> str:
    """Middle-truncate write_file error details, preserving the head and tail."""
    if max_chars == 0:
        return detail
    if len(detail) <= max_chars:
        return detail
    total = len(detail)
    marker_max_len = len(f"\n... [write_file error truncated: {total} chars skipped] ...\n")
    kept = max(0, max_chars - marker_max_len)
    if kept == 0:
        return detail[:max_chars]
    head_len = kept // 2
    tail_len = kept - head_len
    skipped = total - kept
    marker = f"\n... [write_file error truncated: {skipped} chars skipped] ...\n"
    return f"{detail[:head_len]}{marker}{detail[-tail_len:] if tail_len > 0 else ''}"


_SECRET_REDACTION = "[redacted]"

# 数值比此短， 并不从shash 输出中被编辑。 一个短密值
# ( 一个 2- char 区域代码， 一个数字 id,
# a PIN ) 否则会撕碎无关的工具输出字节 — 退出代码、
# 时间戳、 大小、 路径 — 损坏模型读取的结果。 如
# 此短的值的编辑比真正的漏出保护更可能是噪音。 秘密仍然是。
# 注入到子进程，只有输出掩码跳过。
_MIN_MASK_LENGTH = 8


def mask_secret_values(output: str, injected_env: dict[str, str] | None) -> str:
    """Redact injected secret values from bash output before it re-enters context.

    Skill scripts receive request-scoped secrets as env vars (#3861). If a script
    echoes one (debugging, ``set -x``, an error dump), the value would otherwise
    flow into the tool result — and thus into the prompt and the trace. This is
    the skill-specific fifth leak surface (the bash tool returns subprocess stdout,
    unlike MCP tools). Replace each non-empty secret value with a redaction marker.
    Longest values first so a value that is a substring of another is not partially
    revealed. Values shorter than ``_MIN_MASK_LENGTH`` are skipped — a redacted
    3-char token is more likely to corrupt unrelated output than to protect a
    real secret.
    """
    if not injected_env or not output:
        return output
    for value in sorted((v for v in injected_env.values() if v and len(v) >= _MIN_MASK_LENGTH), key=len, reverse=True):
        output = output.replace(value, _SECRET_REDACTION)
    return output


#: 提供方附加外壳权威退出标记， 其最端为: 输出失败( 本
# 地 ``Exit Code: N`` ), 包括超时 124;
# 远程: ``Command exited with code N``
# 当输出为空时。 截断必须: 永远不要切开它 ——
# 证据消费者( 接受清单) 解析出: 标记以恢复实际外壳状态。
_BASH_EXIT_MARKER_TAIL_RE = re.compile(r"(?:\nExit Code: -?\d+|\n?Command exited with code -?\d+)\s*$")

#: shash 输出限制的下限: 最长的出站标记为
# ``Command exited with code -128``
# 为 30 个字符， 因此任何配置较小的字符: 上限
# 被提高以保持一个失败命令的标记可保全。 配置: 接受任何
# 非负值。 下限调值将破坏: 它存在的用于测量的失败证据。
_BASH_OUTPUT_MIN_LIMIT_CHARS = 32


def _truncate_bash_output(output: str, max_chars: int) -> str:
    """Middle-truncate bash output, preserving head and tail (50/50 split).

    bash output may have errors at either end (stderr/stdout ordering is
    non-deterministic), so both ends are preserved equally. A trailing
    shell exit marker is always preserved (see
    ``_BASH_EXIT_MARKER_TAIL_RE``): its budget comes out of the tail, not
    out of the status evidence.

    The returned string (including the truncation marker) is no longer than
    the EFFECTIVE limit, ``max(max_chars, _BASH_OUTPUT_MIN_LIMIT_CHARS)`` —
    the 32-char floor is applied before anything else (even when the output
    carries no exit marker) so a trailing marker always stays preservable,
    meaning a configured limit in 1..31 yields up to 32 chars. Pass
    max_chars=0 to disable truncation and return the full output unchanged.
    """
    if max_chars == 0:
        return output
    # 将有效限制粘贴到标记保存层(参见
    # ``_BASH_OUTPUT_MIN_LIMIT_CHARS``:
    # 一个比出站标记小的配置限制会默地丢弃失败状态。
    max_chars = max(max_chars, _BASH_OUTPUT_MIN_LIMIT_CHARS)
    if len(output) <= max_chars:
        return output
    preserved = ""
    marker_match = _BASH_EXIT_MARKER_TAIL_RE.search(output)
    if marker_match is not None and len(marker_match.group(0)) < max_chars:
        preserved = marker_match.group(0)
        output = output[: marker_match.start()]
        max_chars -= len(preserved)
        if len(output) <= max_chars:
            return output + preserved
    total_len = len(output)
    # 计算精确的最坏情况标记长度:跳过字符最多
    # total_len,所以这是一个紧凑的上行界限。
    marker_max_len = len(f"\n... [middle truncated: {total_len} chars skipped] ...\n")
    kept = max(0, max_chars - marker_max_len)
    if kept == 0:
        return output[:max_chars] + preserved
    head_len = kept // 2
    tail_len = kept - head_len
    skipped = total_len - kept
    marker = f"\n... [middle truncated: {skipped} chars skipped] ...\n"
    return f"{output[:head_len]}{marker}{output[-tail_len:] if tail_len > 0 else ''}" + preserved


# A read_file 切会更喜欢在限制前的最后一行边
# 界，因此模型从未看到一条读取完整的部分线，而标记可以指
# 定下一条准确的 ``start_line``. 当切的局
# 部线比这个更长时，丢掉它会丢掉大部分预算(微小的来源，
# 一行 JSON ),所以切会停留在字符限制和标记名上。
# 倒在了里面的线条。
_READ_FILE_LINE_CUT_SLACK = 4096


def _read_file_truncation_marker(*, line_offset: int, shown_lines: int, total_lines: int, kept: int, total: int, inside_line: int | None, continuation: str, ends_at_eof: bool = True) -> str:
    """Marker appended to a truncated read_file result.

    Line numbers are file line numbers: ``line_offset`` is the number of file
    lines before the first line of ``output`` (``start_line - 1`` for a ranged
    read), so a continuation named here can be passed straight back to
    ``read_file``. ``inside_line`` is None when the kept text ends on a line
    boundary; otherwise it is the 1-based line of ``output`` the cut fell in
    and ``continuation`` says how to go on from there ("next", "whole_line" or
    "bash"). ``ends_at_eof`` is False when ``output`` is a bounded slice that
    may stop before the end of the file, so a line after its last line can
    still be named. The continuation is stated in lines because that is what
    ``start_line`` and ``end_line`` take; character counts are kept for
    reference.
    """
    first = line_offset + 1
    span = f"of {total_lines}" if line_offset == 0 else f"of {first}-{line_offset + total_lines}"
    if inside_line is None:
        shown = f"first {shown_lines}" if line_offset == 0 else f"lines {first}-{line_offset + shown_lines}"
        return f"{READ_FILE_TRUNCATION_PREFIX} showing {shown} {span} lines ({kept} of {total} chars). Continue with start_line={line_offset + shown_lines + 1}, or use start_line/end_line to read a specific range] ..."
    line = line_offset + inside_line
    head = f"\n{READ_FILE_TRUNCATION_PREFIX} showing first {kept} of {total} chars, cut inside line {line} {span} lines"
    if continuation == "next":
        return f"{head}. Continue with start_line={line}, or use start_line/end_line to read a specific range] ..."
    if continuation == "whole_line":
        # 该行比读取也须携带标记的读取长，但单
        # 读取该行的读取就完整地返回了。 读取
        # 到达文件结尾的读取最后一行之后，没
        # 有名字。有边框的切片可能停止中页，读
        # 取过结尾的读取的答案只有该行不存在。
        after = f", then continue with start_line={line + 1}" if inside_line < total_lines or not ends_at_eof else ""
        return f"{head}. Read that line whole with start_line={line}, end_line={line}{after}] ..."
    return f"{head}; that line is longer than a read can return. Use bash (for example cut -c) to read the rest of that line, or start_line/end_line for other lines] ..."


# 数字在估计标记时假设一个已读的后继会携带。
# 后续文件可能比当前读取的文件要长， 因
# 此它的计数在这里是未知的。 由几个字符过度
# 保留只会使“ 适合新读” 的决定更加谨慎。
_READ_FILE_PESSIMISTIC_COUNT = 999_999_999


def _read_file_marker_reserve(*, line_offset: int, total_lines: int, total: int) -> int:
    """Longest marker any form can produce for these bounds (every field at its maximum)."""
    forms = [
        dict(shown_lines=total_lines, inside_line=None, continuation="next"),
        dict(shown_lines=0, inside_line=total_lines, continuation="next"),
        dict(shown_lines=0, inside_line=total_lines, continuation="whole_line"),
        dict(shown_lines=0, inside_line=total_lines, continuation="bash"),
    ]
    return max(len(_read_file_truncation_marker(line_offset=line_offset, total_lines=total_lines, kept=total, total=total, **form)) for form in forms)


# 当预算甚至无法持有标记时，即被发送:模型必
# 须仍然学习被削减的产出以及如何被片面地读取。
_READ_FILE_TINY_BUDGET_MARKER = READ_FILE_TRUNCATION_PREFIX + " {total} chars exceed the {max_chars}-char read limit; use start_line/end_line to read a smaller range] ..."


def _truncate_read_file_output(output: str, max_chars: int, *, line_offset: int = 0, joined_lines: bool = False, ends_at_eof: bool = True) -> str:
    """Head-truncate read_file output, preserving the beginning of the file.

    Source code and documents are read top-to-bottom; the head contains the
    most context (imports, class definitions, function signatures).

    The cut lands on the last line boundary the budget allows, so the kept
    text ends with a complete line and the marker names the next
    ``start_line`` in file line numbers (``line_offset`` is the number of file
    lines before ``output``, i.e. ``start_line - 1`` of a ranged read;
    ``joined_lines`` says the output is a provider slice of lines joined with
    newlines, where a trailing newline is an empty last line rather than a
    line terminator; ``ends_at_eof`` is False for a slice bounded by an
    ``end_line`` that may stop before the end of the file). Only when the
    line at the cut is longer than
    ``_READ_FILE_LINE_CUT_SLACK`` does
    the cut stay at the character limit; the marker then names the line it
    fell inside and a continuation that is guaranteed to make progress: a
    read from that line when the whole line fits such a read, a single-line
    read when only the line alone fits, and bash when even that cannot return
    it.

    The returned string (including the truncation marker) is guaranteed to be
    no longer than max_chars characters. Pass max_chars=0 to disable truncation
    and return the full output unchanged.
    """
    if max_chars == 0:
        return output
    if len(output) <= max_chars:
        return output
    total = len(output)
    total_lines = output.count("\n") + (1 if joined_lines or not output.endswith("\n") else 0)
    # 保留最长的标记外加一个字符，所以一行正
    # 中预算的新线仍然可以保留为完整的一行。
    kept = max(0, max_chars - _read_file_marker_reserve(line_offset=line_offset, total_lines=total_lines, total=total) - 1)
    if kept == 0:
        # 预算太小， 用于任何文本加标记: 说吧，
        # 而不是返回一个读作整个文件的赤色前缀。
        return _READ_FILE_TINY_BUDGET_MARKER.format(total=total, max_chars=max_chars)[:max_chars]
    boundary = output.rfind("\n", 0, kept + 1)
    if boundary != -1 and kept - (boundary + 1) <= _READ_FILE_LINE_CUT_SLACK:
        kept = boundary + 1
        marker = _read_file_truncation_marker(line_offset=line_offset, shown_lines=output[:kept].count("\n"), total_lines=total_lines, kept=kept, total=total, inside_line=None, continuation="next")
        return f"{output[:kept]}{marker}"
    line_start = boundary + 1
    line_end = output.find("\n", kept)
    line_len = (total if line_end == -1 else line_end) - line_start
    inside_line = output[:kept].count("\n") + 1
    # 从这一行开始读，估计会悲观地保留:
    # 其标记可能包含比此读数更大的数。
    next_kept = max_chars - _read_file_marker_reserve(line_offset=line_offset + inside_line - 1, total_lines=_READ_FILE_PESSIMISTIC_COUNT, total=_READ_FILE_PESSIMISTIC_COUNT) - 1
    if line_len <= next_kept:
        continuation = "next"
    elif line_len <= max_chars:
        continuation = "whole_line"
    else:
        continuation = "bash"
    marker = _read_file_truncation_marker(line_offset=line_offset, shown_lines=0, total_lines=total_lines, kept=kept, total=total, inside_line=inside_line, continuation=continuation, ends_at_eof=ends_at_eof)
    return f"{output[:kept]}{marker}"


def _truncate_ls_output(output: str, max_chars: int) -> str:
    """Head-truncate ls output, preserving the beginning of the listing.

    Directory listings are read top-to-bottom; the head shows the most
    relevant structure.

    The returned string (including the truncation marker) is guaranteed to be
    no longer than max_chars characters. Pass max_chars=0 to disable truncation
    and return the full output unchanged.
    """
    if max_chars == 0:
        return output
    if len(output) <= max_chars:
        return output
    total = len(output)
    marker_max_len = len(f"\n... [truncated: showing first {total} of {total} chars. Use a more specific path to see fewer results] ...")
    kept = max(0, max_chars - marker_max_len)
    if kept == 0:
        return output[:max_chars]
    marker = f"\n... [truncated: showing first {kept} of {total} chars. Use a more specific path to see fewer results] ..."
    return f"{output[:kept]}{marker}"
