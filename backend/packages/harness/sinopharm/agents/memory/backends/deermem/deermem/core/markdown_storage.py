"""Opt-in Markdown-aware summary storage for DeerMem.

The default :class:`FileMemoryStorage` persists the user-memory *summary* as a
single JSON document. Reasoning/thinking models occasionally emit malformed
JSON, and a partially written summary historically raised
``MemoryStorageCorruption`` and took down the whole agent.

``MarkdownMemoryStorage`` keeps the same on-disk JSON as the default for full
backward compatibility, but its loader is *tolerant*:

* a corrupt or partially written summary no longer crashes the agent;
* a Markdown summary is accepted only through its fenced ```` ```memory-json ````
  block, which is parsed losslessly;
* invalid UTF-8 bytes, or text that is neither valid JSON nor a Markdown
  summary with a usable fenced block, trigger best-effort quarantine as
  ``memory.json.corrupt-<timestamp>`` before the loader returns ``None``.
  Quarantining keeps the content recoverable: returning ``None`` alone would
  make the next :meth:`save` rebuild the manifest from scratch (revision
  reset, no journal backup) and silently erase the unreadable state;
* file-access and I/O read failures raise ``MemoryStorageCorruption``, matching
  the default storage error contract. The original file stays in place, and
  reads and writes can be retried after access recovers.

Writes still persist JSON (the write path is untouched). Hand-edited
Markdown files are therefore a *read-time* convenience: the next write
rewrites ``memory.json`` as JSON, so the Markdown rendering is temporary
until a Markdown write path lands.

The tolerant decoding policy is scoped to this opt-in loader. Summary I/O
failures use the same storage error contract as the default backend.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .markdown_format import _parse_markdown_memory
from .storage import FileMemoryStorage, MemoryStorageCorruption, logger


class MarkdownMemoryStorage(FileMemoryStorage):
    """File-backed storage whose summary loader tolerates corrupt/Markdown.

    Fully opt-in. Enable via ``memory.backend_config.storage_class: markdown`` (or the full
    import path ``sinopharm.agents.memory.backends.deermem.deermem.core.
    markdown_storage.MarkdownMemoryStorage``). The default JSON summary
    format is unchanged, so the existing JSON UI and all other backends keep
    working.
    """

    def _load_memory_file(self, path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            # utf-8-sig,匹配了基载: a BOM
            # 不会使摘要无法被读取，因此它不能触发隔离路径。
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeError as exc:
            logger.warning("Cannot decode memory summary %s as UTF-8: %s", path, exc)
            # 无效的文本与下面的不可分解摘要有相同
            # 的隔离合同:在允许重建之前保留其字节。
            self._quarantine_unreadable(path)
            return None
        except OSError as exc:
            # 失败的读取不能确定字节是否腐败。
            # 匹配默认存储出错合同， 保存
            # 文件并阻止写入重建过瞬态失败。
            raise MemoryStorageCorruption(f"Failed to read memory summary {path}: {exc}") from exc

        parsed: dict[str, Any] | None = None
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            parsed = value
        else:
            # 不是一个 JSON 对象: 选择入住的Markdown
            # 汇总只能通过无损的被围起来的QQMemory-json
            # 块来接受。 没有结构化回退 -- -- 一个最优
            # 的分区不能复制它声称容忍的文件上的显示的图案(对象形状
            # 的用户/历史)和先前被撞倒的负载 /save ()。
            parsed = _parse_markdown_memory(raw)

        if parsed is not None:
            return parsed

        logger.warning(
            "Memory summary %s is unreadable (neither valid JSON nor a Markdown summary with a usable ```memory-json block); quarantining the file so its content stays recoverable instead of being silently overwritten by the next save.",
            path,
        )
        self._quarantine_unreadable(path)
        return None

    @staticmethod
    def _quarantine_unreadable(path: Path) -> None:
        """Move an unreadable summary aside; the next save rebuilds from scratch.

        Without this, returning ``None`` would let ``_commit_changes_locked``
        rebuild the manifest from ``create_empty_memory()`` and skip its
        recovery backup (which only runs when a current memory exists),
        silently destroying the previous state.
        """
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = path.with_name(f"{path.name}.corrupt-{stamp}")
        try:
            path.replace(target)
            logger.warning("Quarantined unreadable memory summary as %s", target)
        except OSError as exc:
            # 出入境检疫最优表现:坚持宽容阅读保障。
            logger.error("Could not quarantine unreadable memory summary %s: %s", path, exc)
