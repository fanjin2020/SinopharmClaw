"""Bounded captured-source forwarding for ordinary and durable subagent results."""

import json
import re
from collections.abc import Mapping
from typing import Any


def _clean_citation_fragments(summary: str) -> str:
    """Keep complete shared links; remove orphaned or truncated destinations."""
    return re.sub(
        r"(\[(?:\\.|[^\[\]\\\n])*\]\(#(?:user-content-)?knowledge-source-[a-f0-9]{32}\))"
        r"|#(?:user-content-)?knowledge-[\w-]*",
        lambda match: match[1] or "",
        summary,
    )


def budget_source_artifact(content: str, artifact: object, max_chars: int, *, summary: str = "") -> tuple[str, dict[str, Any] | None] | None:
    """Keep whole evidence records and their links together within a tool budget.

    Never shorten an excerpt under its existing source ID: those IDs also occur
    in persisted child messages. Oversized records are omitted atomically, and
    unrelated artifact fields survive. A task result can retain a short synopsis
    before the evidence; its old knowledge links are replaced by retained ones.
    """
    if not isinstance(artifact, dict) or max_chars <= 0:
        return None
    payload = artifact.get("knowledge_sources")
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("sources"), list):
        return None
    sources = []
    seen = set()
    for source in payload["sources"][:100]:
        if not isinstance(source, dict):
            continue
        source_id = source.get("id")
        if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{32}-[1-9][0-9]{0,2}", source_id):
            continue
        if source_id in seen or f"](#knowledge-{source_id})" not in content:
            continue
        if source.get("provider") != "ragflow" or not all(isinstance(source.get(field), str) for field in ("text", "dataset_name", "document_name")):
            continue
        seen.add(source_id)
        sources.append(source)
    if not sources:
        return None

    notice = "Knowledge sources omitted to fit output budget; request smaller excerpts."
    # 在缩短报告之前去掉旧的目的地，包括通用概要/truncation
    # 变换留下的任何链接片段。 范接原生
    # ``#knowledge-<id>`` 名域:统一
    # ``#knowledge-source-<id>`` 合同是不同的名域，
    # ``prune_sources`` 调和下游，所以在此平整它会
    # 剥去一个合法的引用这个预算员永远不会重建。
    summary = re.sub(r"\[([^\]\n]*)\]\(#(?:user-content-)?knowledge-(?!source-)[^)\s]*\)", r"\1", summary)
    summary = _clean_citation_fragments(summary)
    summary_limit = min(1000, max_chars // 4) if max_chars >= 160 else 0
    if not summary_limit:
        summary = ""
    elif len(summary) > summary_limit:
        # 也保留概要尾:它可以包含
        # read_file 全外化任务报告的参考。
        head = (summary_limit - 3) // 2
        summary = summary[:head] + "\n…\n" + summary[-(summary_limit - head - 3) :]
    # 头/尾分拆可以切出一个之前完整的共享链接。
    summary = _clean_citation_fragments(summary).rstrip()
    entries = [summary] if summary else []
    used = len(summary)
    retained = []
    for source in sources:
        entry = f"[citation:{len(retained) + 1}](#knowledge-{source['id']}) {source['dataset_name']} / {source['document_name']}\n{source['text']}"
        cost = len(entry) + (2 if entries else 0)
        # 保留完全省略通知。永远不要发出部分源链接。
        if used + cost + len(notice) + 2 > max_chars:
            continue
        entries.append(entry)
        used += cost
        retained.append(source)
    if len(retained) != len(sources):
        entries.append(notice[:max_chars])
    updated = dict(artifact)
    if retained:
        updated["knowledge_sources"] = {**payload, "sources": retained}
    else:
        updated.pop("knowledge_sources", None)
    return "\n\n".join(entries), updated or None


def cited_source_artifact(messages: list[dict[str, Any]], content: str, *, include_omissions: bool = False) -> dict[str, Any] | None:
    """Carry only actual captured sources cited in the child's final result."""
    sources: dict[str, dict[str, Any]] = {}
    omitted_ids: set[str] = set()
    # 完成目的地的遗漏元数据，按本报告的篇幅而定;
    # 永远不要向外转发任意输入ID或推断出未知链接中的证据。
    referenced_ids = set(re.findall(r"\]\(#knowledge-([a-f0-9]{32}-[1-9][0-9]{0,2})\)", content)) if include_omissions else set()
    remaining = 1_000_000
    for message in messages:
        if message.get("type") != "tool" or message.get("name") not in {"knowledge_search", "task"}:
            continue
        artifact = message.get("artifact")
        payload = artifact.get("knowledge_sources") if isinstance(artifact, Mapping) else None
        if not isinstance(payload, Mapping) or payload.get("version") != 1:
            continue
        raw_sources = payload.get("sources")
        if not isinstance(raw_sources, list):
            continue
        inherited_ids = payload.get("omitted_source_ids")
        if include_omissions and isinstance(inherited_ids, list):
            omitted_ids.update(source_id for source_id in inherited_ids if isinstance(source_id, str) and source_id in referenced_ids)
        for source in raw_sources[:100]:
            if not isinstance(source, dict):
                continue
            source_id = source.get("id")
            text = source.get("text")
            if not isinstance(source_id, str) or not isinstance(text, str) or f"](#knowledge-{source_id})" not in content:
                continue
            if source_id in sources:
                continue
            if len(sources) >= 100 or len(text) > remaining:
                if include_omissions and source_id in referenced_ids:
                    omitted_ids.add(source_id)
                continue
            sources[source_id] = dict(source)
            remaining -= len(text)
    # 另一记录结果可能带有儿童先前遗漏的来源。
    omitted_ids.difference_update(sources)
    if include_omissions and (sources or omitted_ids):
        return {"knowledge_sources": {"version": 1, "sources": list(sources.values()), "omitted_source_ids": sorted(omitted_ids), "omitted_count": len(omitted_ids)}}
    return {"knowledge_sources": {"version": 1, "sources": list(sources.values())}} if sources else None


def durable_source_artifact(messages: list[dict[str, Any]], content: str, *, max_chars: int) -> dict[str, Any] | None:
    """Project cited evidence into a bounded, self-contained batch export.

    The report may already be truncated. Only complete references in that
    stored report select sources. Excerpts are never shortened under their IDs;
    records exceeding the separate JSON character budget are explicitly omitted.
    This does not persist arbitrary child artifacts or fetch provider data.
    """
    artifact = cited_source_artifact(messages, content, include_omissions=True)
    if artifact is None:
        return None
    candidates = artifact["knowledge_sources"]["sources"]
    payload = {"version": 1, "sources": [], "omitted_count": len(candidates) + artifact["knowledge_sources"]["omitted_count"]}
    # 保留最大的漏取计数器和完整的 JSON 信封。
    remaining = max_chars - len(json.dumps({"knowledge_sources": payload}, ensure_ascii=False))
    if remaining < 0:
        return None
    fields = ("id", "provider", "dataset_id", "document_id", "chunk_id", "dataset_name", "document_name", "text")
    for source in candidates:
        if not all(isinstance(source.get(field), str) for field in fields):
            continue
        if source["provider"] != "ragflow" or not re.fullmatch(r"[a-f0-9]{32}-[1-9][0-9]{0,2}", source["id"]):
            continue
        if not all(0 < len(source[field]) <= 256 for field in ("dataset_id", "document_id", "chunk_id")):
            continue
        if any(len(source[field]) > 512 for field in ("dataset_name", "document_name")):
            continue
        record = {field: source[field] for field in fields}
        pages = source.get("pages")
        record["pages"] = sorted({page for page in pages[:100] if isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= 1_000_000}) if isinstance(pages, list) else []
        record["truncated"] = source.get("truncated") is True
        cost = len(json.dumps(record, ensure_ascii=False)) + (2 if payload["sources"] else 0)
        if cost > remaining:
            continue
        payload["sources"].append(record)
        remaining -= cost
        payload["omitted_count"] -= 1
    return {"knowledge_sources": payload}
