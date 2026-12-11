"""File conversion utilities.

Converts document files (PDF, PPT, Excel, Word) to Markdown.

PDF conversion strategy (auto mode):
  1. Try pymupdf4llm if installed — better heading detection, faster on most files.
  2. If output is suspiciously short (< _MIN_CHARS_PER_PAGE chars/page, or < 200 chars
     total when page count is unavailable), treat as image-based and fall back to MarkItDown.
  3. If pymupdf4llm is not installed, use MarkItDown directly (existing behaviour).

All document parsing runs in a thread pool via asyncio.to_thread() so compressed
Office files and small PDFs cannot block the serving event loop. Source byte
size does not bound parsing time.

No FastAPI or HTTP dependencies — pure utility functions.
"""

import asyncio
import logging
from pathlib import Path

from deerflow.config.app_config import get_app_config
from deerflow.utils.file_io import await_drained, run_file_io

# 后相相再出——提纲提取移到 file_outline.py.
from deerflow.utils.file_outline import (  # noqa: F401
    MAX_OUTLINE_ENTRIES,
    extract_outline,
)

logger = logging.getLogger(__name__)

# 转换为下标的文件扩展名
CONVERTIBLE_EXTENSIONS = {
    ".pdf",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
    ".doc",
    ".docx",
}

# 如果pymupdf4llm生成的字符*每页*比这个阈值要少，那么
# PDF 很可能是以图像为基础的或加密的——倒回 MarkItDown.
# 理由:普通文本 PDF 输出出200-2000个字符/页。以图像
# 为基础的 PDF 输出出近0.50个字符/页，具有很宽的安全余地。
# 无法计分时， 返回到绝对的 200 小时检查。
_MIN_CHARS_PER_PAGE = 50


def _pymupdf_output_too_sparse(text: str, file_path: Path) -> bool:
    """Return True if pymupdf4llm output is suspiciously short (image-based PDF).

    Uses chars-per-page rather than an absolute threshold so that both short
    documents (few pages, few chars) and long documents (many pages, many chars)
    are handled correctly.
    """
    chars = len(text.strip())
    doc = None
    pages: int | None = None
    try:
        import pymupdf

        doc = pymupdf.open(str(file_path))
        pages = len(doc)
    except Exception:
        pass
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
    if pages is not None and pages > 0:
        return (chars / pages) < _MIN_CHARS_PER_PAGE
    # 回退: 无法计算页数时的绝对阈值
    return chars < 200


def _convert_pdf_with_pymupdf4llm(file_path: Path) -> str | None:
    """Attempt PDF conversion with pymupdf4llm.

    Returns the markdown text, or None if pymupdf4llm is not installed or
    if conversion fails (e.g. encrypted/corrupt PDF).
    """
    try:
        import pymupdf4llm
    except ImportError:
        return None

    try:
        return pymupdf4llm.to_markdown(str(file_path))
    except Exception:
        logger.exception("pymupdf4llm failed to convert %s; falling back to MarkItDown", file_path.name)
        return None


def _convert_with_markitdown(file_path: Path) -> str:
    """Convert any supported file to markdown text using MarkItDown."""
    from markitdown import MarkItDown

    md = MarkItDown()
    return md.convert(str(file_path)).text_content


def _do_convert(file_path: Path, pdf_converter: str) -> str:
    """Synchronous conversion — run outside the calling event loop.

    Args:
        file_path: Path to the file.
        pdf_converter: "auto" | "pymupdf4llm" | "markitdown"
    """
    is_pdf = file_path.suffix.lower() == ".pdf"

    if is_pdf and pdf_converter != "markitdown":
        # 先尝试 pymupdf4llm( 自动或明确)
        pymupdf_text = _convert_pdf_with_pymupdf4llm(file_path)

        if pymupdf_text is not None:
            # pymupdf4llm 已安装
            if pdf_converter == "pymupdf4llm":
                # 明确——不论输出长度，均作为现用。
                return pymupdf_text
            # 自动模式: 如果输出看起来像失败的剖析， 则向后退。
            # 使用字符- 每页区分基于图像的
            # PDF(接近0) 与合法短文档。
            if not _pymupdf_output_too_sparse(pymupdf_text, file_path):
                return pymupdf_text
            logger.warning(
                "pymupdf4llm produced only %d chars for %s (likely image-based PDF); falling back to MarkItDown",
                len(pymupdf_text.strip()),
                file_path.name,
            )
        # 未安装或回退触发 - 使用 MarkItDown

    return _convert_with_markitdown(file_path)


async def convert_file_to_markdown(file_path: Path, output_path: Path | None = None) -> Path | None:
    """Convert a supported document file to Markdown.

    PDF files are handled with a two-converter strategy (see module docstring).
    Parsing is offloaded for every source size: a small compressed document
    can still require seconds of synchronous work.

    Args:
        file_path: Path to the file to convert.
        output_path: Optional destination for the generated ``.md`` file.
            When omitted, writes to ``file_path`` with a ``.md`` suffix.
            Callers that track per-request filename uniqueness should pass a
            pre-claimed path so companion markdown cannot clobber other uploads.

    Returns:
        Path to the generated .md file, or None if conversion failed.
    """
    try:
        pdf_converter = _get_pdf_converter()
        # 压缩大小无法预测解析成本 e.g. 一个小
        # XLSX 可以包含许多单元格。总是卸载，并排出整个取
        # 消，所以呼叫者保留其源头直到转换器完成阅读为止。
        text = await await_drained(asyncio.to_thread(_do_convert, file_path, pdf_converter))

        md_path = output_path if output_path is not None else file_path.with_suffix(".md")
        # 将回写排出到呼叫者取消: run_file_io 等
        # 待 run_in_executor,因此在工人仍在写
        # 作时，平地等待会松动，将部分输出留到呼叫者的范围去
        # 绊倒。 await_drained 只有在工人完成后
        # 才能送出取消，所以下面的清理会看到一个已解决的文件。
        try:
            await await_drained(run_file_io(md_path.write_text, text, encoding="utf-8"))
        except asyncio.CancelledError:
            try:
                await await_drained(run_file_io(md_path.unlink, missing_ok=True))
            except Exception:
                # 清除不能遮蔽取消: 脱钩失败
                # 逃离这个处理器被下面的宽处理
                # 器吞噬为普通转换失败， 将呼叫
                # 器的取消和中转文件都留下了。
                logger.exception("Failed to remove partial conversion output %s after cancellation", md_path)
            raise

        logger.info("Converted %s to markdown: %s (%d chars)", file_path.name, md_path.name, len(text))
        return md_path
    except Exception as e:
        logger.error("Failed to convert %s to markdown: %s", file_path.name, e)
        return None


# 用于显示类似节标题的只显示粗体的行的正则。
# 目标 SEC 提交 pymupdf4llm 制作的结构标题
# 为 ** bold** 而不是 # Markdown 标题(
# 因为它们使用与正文相同的字体大小，仅用粗体+盖格式区分).
#
# 模式要求 ALL:
#   1. 全线为单******块(没有周围的通俗字).
#   2. 以识别的结构关键字开始 :
#      - ITEM / PART / SECTION (在之后有可选编号/字母)
#      - SCHEDULE, EXHIBIT, APPENDIX, ANNEX, CHAPTER

_ALLOWED_PDF_CONVERTERS = {"auto", "pymupdf4llm", "markitdown"}


def _get_uploads_config_value(key: str, default: object) -> object:
    """Read a value from the uploads config, supporting dict and attribute access."""
    cfg = get_app_config()
    uploads_cfg = getattr(cfg, "uploads", None)
    if isinstance(uploads_cfg, dict):
        return uploads_cfg.get(key, default)
    return getattr(uploads_cfg, key, default)


def _get_pdf_converter() -> str:
    """Read pdf_converter setting from app config, defaulting to 'auto'.

    Normalizes the value to lowercase and validates it against the allowed set
    so that values like 'AUTO' or 'MarkItDown' from config.yaml don't silently
    fall through to unexpected behaviour.
    """
    try:
        raw = str(_get_uploads_config_value("pdf_converter", "auto")).strip().lower()
        if raw not in _ALLOWED_PDF_CONVERTERS:
            logger.warning("Invalid pdf_converter value %r; falling back to 'auto'", raw)
            return "auto"
        return raw
    except Exception:
        pass
    return "auto"
