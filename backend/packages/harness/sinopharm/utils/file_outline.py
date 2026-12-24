"""Shared document outline extraction.

Extracted from ``file_conversion.py`` and ``uploads_middleware.py`` so both
the middleware and the ``list_uploaded_files`` tool can use the same code.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from sinopharm.uploads.companions import resolve_companion

logger = logging.getLogger(__name__)

# pymupdf4llm 生成的粗体结构标题的正则ex, 当它不能将粗
# 体文本推广到 Markdown # 标题(常见于 SEC 备案) 时。
#
# 中文标题 (-----) 已经被 pymupdf4llm
# 收录为标准#标题，所以它们不需要这种模式。
_BOLD_HEADING_RE = re.compile(r"^\*\*((ITEM|PART|SECTION|SCHEDULE|EXHIBIT|APPENDIX|ANNEX|CHAPTER)\b[A-Z0-9 .,\-]*)\*\*\s*$")

# 由 pymupdf4llm 生成的分粗标题的正则x, 当标题
# 跨多文本跨度在 PDF e.g. 节号与标题是相隔的跨度时。
# 匹配线条，如:**1******引言**或**3.2******多头注意**
# Requirements:
#   1. 全线仅由**...**个由白空相隔的块(无出名)所组成。
#   2. 第一组为区号(数字和点数， e.g. " 1""3.2""A. 1").
#   3. 区号后每个区块必须包含多于数字，平分符号或货币符
#      号——不包括财务表列，同时允许标题如**1**
#      QQ或重音单词(负取景头来代替[A-Za-z]).
#   4. 将正则线性并避免使用 [QQ] + (没有 * 在内)
#      的一到三个标题块( 共四个) ReDoS 攻击者控制的内容
_SPLIT_BOLD_HEADING_RE = re.compile(r"^\*\*[\dA-Z][\d\.]*\*\*(?:\s+\*\*(?![\d\s.,+\-–—/:()%$€£¥]+\*\*)[^*]+\*\*){1,3}\s*$")

# 注入上下文的大纲条目最大数智能体。
# 保持快速大小， 即使对很长的文档。
MAX_OUTLINE_ENTRIES = 50

_OUTLINE_PREVIEW_LINES = 5
_OUTLINE_TITLE_MAX_CHARS = 200
_OUTLINE_PREVIEW_MAX_CHARS = 2000
_TRUNCATION_MARKER = "… (truncated)"

# 根级的Markdown栅栏最多允许有3个前置空格，其余
# 行是打开时的信息字符串，或者只有关闭时才允许有白空格。
_CODE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

# HTML 第1行的评论块结尾有 -- >.
_HTML_COMMENT_START_RE = re.compile(r"^ {0,3}<!--")

# ATX 标题需要1-6个散列和空间/分位分隔符(或行尾).
# 匹配原始缩进， 这样缩入代码不能成为标题。
_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(.*))?$")

# 根级缩进代码从四个列开始，包括最多三个
# 空格后的一个标签。不要将其剥去为标题。
_INDENTED_CODE_RE = re.compile(r"^( {4}| {0,3}\t)")


def _strip_atx_closing_hashes(raw: str) -> str:
    """Remove a whitespace-separated terminal hash run in linear time."""
    trimmed = raw.rstrip(" \t")
    prefix = trimmed.rstrip("#")
    if len(prefix) < len(trimmed) and (not prefix or prefix[-1] in " \t"):
        return prefix.rstrip(" \t")
    return trimmed


def _clean_bold_title(raw: str) -> str:
    """Normalise a title string that may contain pymupdf4llm bold artefacts.

    pymupdf4llm sometimes emits adjacent bold spans as ``**A** **B**`` instead
    of a single ``**A B**`` block.  This helper merges those fragments and then
    strips a whole-title ``**...**`` wrapper. Mixed bold/plain text keeps its
    delimiters rather than losing the ends of separate spans.

    Examples::

        "**Overview**"                       → "Overview"
        "**UNITED STATES** **SECURITIES**"   → "UNITED STATES SECURITIES"
        "plain text"                         → "plain text"  (unchanged)
    """
    # 将相邻粗体相接: "** **" − "
    merged = re.sub(r"\*\*\s*\*\*", " ", raw).strip()
    # 脱去一个整片标题的包装，而不是分开的粗体的末端。
    if m := re.fullmatch(r"\*\*(.+?)\*\*", merged, re.DOTALL):
        if "**" not in m.group(1):
            return m.group(1).strip()
    return merged


def _truncate_outline_text(text: str, max_chars: int) -> str:
    """Keep the omission marker inside the summary's character budget."""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_TRUNCATION_MARKER):
        return "…"[:max_chars]
    return text[: max_chars - len(_TRUNCATION_MARKER)].rstrip() + _TRUNCATION_MARKER


def extract_outline(md_path: Path) -> list[dict]:
    """Extract document outline (headings) from a Markdown file.

    Recognises three heading styles produced by pymupdf4llm:

    1. Standard ATX headings: up to three spaces, then 1-6 '#' characters
       followed by a space/tab or end of line. Optional closing hashes are removed.
       Inline ``**...**`` wrappers and adjacent bold spans (``** **``) are
       cleaned so the title is plain text.

    2. Bold-only structural headings: ``**ITEM 1. BUSINESS**``, ``**PART II**``,
       etc.  SEC filings use bold+caps for section headings with the same font
       size as body text, so pymupdf4llm cannot promote them to # headings.

    3. Split-bold headings: ``**1** **Introduction**``, ``**3.2** **Attention**``.
       pymupdf4llm emits these when the section number and title text are
       separate spans in the underlying PDF (common in academic papers).

    Args:
        md_path: Path to the .md file.

    Returns:
        List of dicts with keys: title (str, at most 200 characters), line (int, 1-based).
        When the outline is truncated at MAX_OUTLINE_ENTRIES, a sentinel entry
        ``{"truncated": True}`` is appended as the last element so callers can
        render a "showing first N headings" hint without re-scanning the file.
        Returns an empty list if the file cannot be read or has no headings.
    """
    outline: list[dict] = []
    fence_char = ""
    fence_length = 0
    in_html_comment = False
    try:
        with md_path.open(encoding="utf-8-sig") as f:
            for lineno, line in enumerate(f, 1):
                if in_html_comment:
                    in_html_comment = "-->" not in line
                    continue

                fence = _CODE_FENCE_RE.match(line.rstrip("\r\n"))
                if fence_char:
                    if fence:
                        marker, suffix = fence.groups()
                        if marker[0] == fence_char and len(marker) >= fence_length and not suffix.strip(" \t"):
                            fence_char = ""
                    continue
                if _HTML_COMMENT_START_RE.match(line):
                    in_html_comment = "-->" not in line
                    continue
                if fence:
                    marker, info = fence.groups()
                    # 回击信息字符串不能包含回击;
                    # tilde信息字符串没有这样的限制。
                    if marker[0] == "~" or "`" not in info:
                        fence_char = marker[0]
                        fence_length = len(marker)
                        continue

                if _INDENTED_CODE_RE.match(line):
                    continue

                stripped = line.strip()
                if not stripped:
                    continue

                # 样式1:标准马克下行方向
                if m := _ATX_HEADING_RE.fullmatch(line.rstrip("\r\n")):
                    title = _clean_bold_title(_strip_atx_closing_hashes(m.group(1) or "").strip())
                    if title:
                        outline.append({"title": _truncate_outline_text(title, _OUTLINE_TITLE_MAX_CHARS), "line": lineno})

                # 样式2: 带有 SEC 结构关键字的单粗块
                elif m := _BOLD_HEADING_RE.match(stripped):
                    title = m.group(1).strip()
                    if title:
                        outline.append({"title": _truncate_outline_text(title, _OUTLINE_TITLE_MAX_CHARS), "line": lineno})

                # 第三种格式把编号和标题分别加粗，即 **<num>** **<
                # title>**。正则最多接受 4 个分块，编号后不能是数字列。
                elif _SPLIT_BOLD_HEADING_RE.match(stripped):
                    title = " ".join(re.findall(r"\*\*([^*]+)\*\*", stripped))
                    if title:
                        outline.append({"title": _truncate_outline_text(title, _OUTLINE_TITLE_MAX_CHARS), "line": lineno})

                if len(outline) > MAX_OUTLINE_ENTRIES:
                    outline.pop()
                    outline.append({"truncated": True})
                    break
    except Exception:
        return []

    return outline


def extract_outline_for_file(file_path: Path) -> tuple[list[dict], list[str]]:
    """Return the document outline and fallback preview for *file_path*.

    Uses a server-owned conversion record for non-Markdown uploads.

    Returns:
        (outline, preview) where:
        - outline: list of ``{title, line}`` dicts (plus optional sentinel).
          Empty when no headings are found or no .md exists.
        - preview: first few non-empty lines of the .md, used as a content
          anchor when outline is empty, capped at 2000 characters across all lines.
          Empty when outline is non-empty (no fallback needed).
    """
    md_path = file_path if file_path.suffix.lower() == ".md" else resolve_companion(file_path)
    if md_path is None or not md_path.is_file():
        return [], []

    outline = extract_outline(md_path)
    if outline:
        logger.debug("Extracted %d outline entries from %s", len(outline), file_path.name)
        return outline, []

    # 大纲为空- 读取第一批非空行作为内容预览
    preview: list[str] = []
    remaining_chars = _OUTLINE_PREVIEW_MAX_CHARS
    try:
        with md_path.open(encoding="utf-8-sig") as f:
            for line in f:
                stripped = line.strip()
                if stripped:
                    text = _truncate_outline_text(stripped, remaining_chars)
                    preview.append(text)
                    remaining_chars -= len(text)
                    if len(stripped) > len(text):
                        break
                if len(preview) >= _OUTLINE_PREVIEW_LINES or remaining_chars == 0:
                    break
    except Exception:
        logger.debug("Failed to read preview lines from %s", md_path, exc_info=True)
    return [], preview
