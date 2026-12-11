"""Memory updater for reading, writing, and updating memory data."""

import asyncio
import atexit
import concurrent.futures
import copy
import hashlib
import html
import json
import logging
import math
import re
import time
import uuid
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from typing import Any

from ..config import DeerMemConfig
from .eviction import (
    EVICTION_POLICY_CONFIDENCE,
    EVICTION_POLICY_HYBRID_V1,
    FactEvictionDecision,
    select_facts_for_capacity,
)
from .message_processing import detect_signals, extract_message_text
from .prompt import (
    format_conversation_for_update,
    load_prompt,
    load_prompt_messages,
)
from .storage import (
    MemoryManifestRevisionConflict,
    MemoryStorage,
    create_empty_memory,
    normalize_memory_data,
    utc_now_iso_z,
)

logger = logging.getLogger(__name__)


# 线程卸载同步记忆的池，从aync上下文调用时更新。 与以前的
# asyncio.run 方法不同， 此方法运行 * sync *
# model.invoke () 调用 —— 没有创建事件循环， 因此
# Langchain async httpx 客户端池( 通过@
# lru_cache 全球缓存) 从未被触碰过， 跨行连接再利用是不可能的。
_SYNC_MEMORY_UPDATER_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="memory-updater-sync",
)
atexit.register(lambda: _SYNC_MEMORY_UPDATER_EXECUTOR.shutdown(wait=False))


# 数据访问+事实- CRUD 函数(_save_memory_to_file / get_memory_data /
# reload_memory_data / import_memory_data / clear_memory_data / create_memory_fact /
# delete_memory_fact / update_memory_fact) 已搬入
# MemoryUpdater 实例方法(使用 self._storage。。 参见下面的类。
def _validate_confidence(confidence: float) -> float:
    """Validate persisted fact confidence so stored JSON stays standards-compliant."""
    if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
        raise ValueError("confidence")
    return confidence


def _coerce_source_confidence(fact: dict[str, Any]) -> float:
    """Return a stored fact's confidence as a finite float in [0, 1], defaulting to 0.5.

    dict.get(key, default) returns the stored value (including None) when the key
    exists, so a fact written with "confidence": null would propagate None into
    arithmetic and crash max(). This helper guards against null, bool, non-numeric,
    and non-finite values from corrupted or manually edited memory files.
    """
    raw = fact.get("confidence")
    if raw is None or isinstance(raw, bool):
        return 0.5
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(val, 1.0)) if math.isfinite(val) else 0.5


def _next_confirmation_count(fact: dict[str, Any]) -> int:
    """Increment a valid prior confirmation count, resetting malformed values."""
    prior_count = fact.get("confirmationCount", 0)
    if isinstance(prior_count, bool) or not isinstance(prior_count, int) or prior_count < 0:
        return 1
    return prior_count + 1


def _extract_text(content: Any) -> str:
    """Extract plain text from LLM response content (str or list of content blocks).

    Modern LLMs may return structured content as a list of blocks instead of a
    plain string, e.g. [{"type": "text", "text": "..."}]. Using str() on such
    content produces Python repr instead of the actual text, breaking JSON
    parsing downstream.

    String chunks are concatenated without separators to avoid corrupting
    chunked JSON/text payloads. Dict-based text blocks are treated as full text
    blocks and joined with newlines for readability.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: list[str] = []
        pending_str_parts: list[str] = []

        def flush_pending_str_parts() -> None:
            if pending_str_parts:
                pieces.append("".join(pending_str_parts))
                pending_str_parts.clear()

        for block in content:
            if isinstance(block, str):
                pending_str_parts.append(block)
            elif isinstance(block, dict):
                flush_pending_str_parts()
                text_val = block.get("text")
                if isinstance(text_val, str):
                    pieces.append(text_val)

        flush_pending_str_parts()
        return "\n".join(pieces)
    return str(content)


_REQUIRED_MEMORY_UPDATE_TOP_LEVEL_KEYS = frozenset({"user", "history", "newFacts"})
_FACT_CLASSIFICATION_FIELDS = ("scope", "durability", "authority")


def _normalize_gate_label(value: Any) -> str | None:
    """Normalize a model-produced scope-gate label without validating policy."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def _fact_scope_gate_reason(fact: dict[str, Any]) -> str | None:
    """Return the deterministic rejection reason for a model-extracted fact."""
    if any(_normalize_gate_label(fact.get(field)) is None for field in _FACT_CLASSIFICATION_FIELDS):
        return "missing"
    if _normalize_gate_label(fact.get("scope")) != "user":
        return "scope"
    if _normalize_gate_label(fact.get("durability")) != "durable":
        return "durability"
    if _normalize_gate_label(fact.get("authority")) != "descriptive":
        return "authority"
    return None


def _summary_scope_gate_reason(section_data: dict[str, Any]) -> str | None:
    """Return the deterministic rejection reason for a summary update."""
    scope = _normalize_gate_label(section_data.get("scope"))
    authority = _normalize_gate_label(section_data.get("authority"))
    if scope is None or authority is None:
        return "missing"
    if scope != "user":
        return "scope"
    if authority != "descriptive":
        return "authority"
    return None


def _removal_scope_gate_reason(removal: dict[str, Any]) -> str | None:
    """Return the deterministic rejection reason for a contradiction removal."""
    scope = _normalize_gate_label(removal.get("scope"))
    reason = removal.get("reason")
    if scope is None or not isinstance(reason, str) or not reason.strip():
        return "missing"
    if scope != "user":
        return "scope"
    return None


def _log_dropped_confidence(raw: object) -> None:
    """Make a systematic out-of-range confidence visible without logging content."""
    logger.warning(
        "Dropping an extracted fact with out-of-range confidence %s; expected 0.0-1.0. A model emitting a percentage scale would lose every extracted fact.",
        repr(raw)[:80],
    )


def _log_defaulted_consolidation_confidence(raw: object) -> None:
    """Make a systematically out-of-range consolidation confidence visible."""
    logger.warning(
        "Defaulting a consolidation with out-of-range confidence %s to 0.9; expected 0.0-1.0. A model emitting a percentage scale would lose the confidence signal.",
        repr(raw)[:80],
    )


def _normalize_memory_update_fact(fact: Any) -> dict[str, Any] | None:
    """Normalize a single fact entry from a model-produced memory update."""
    if not isinstance(fact, dict):
        return None

    raw_content = fact.get("content")
    if not isinstance(raw_content, str):
        return None
    content = raw_content.strip()
    if not content:
        return None

    raw_category = fact.get("category")
    category = raw_category.strip() if isinstance(raw_category, str) and raw_category.strip() else "context"

    raw_confidence = fact.get("confidence", 0.5)
    if isinstance(raw_confidence, bool):
        return None
    if isinstance(raw_confidence, str):
        raw_confidence = raw_confidence.strip()
        if not raw_confidence:
            return None
        try:
            raw_confidence = float(raw_confidence)
        except (OverflowError, ValueError):
            return None
    elif isinstance(raw_confidence, int):
        # 浮点()前的测距:一个无限制 JSON 整数，如10**
        # 400起 OverflowError 起),将整个批次失效。
        if not 0 <= raw_confidence <= 1:
            _log_dropped_confidence(raw_confidence)
            return None
        raw_confidence = float(raw_confidence)
    elif isinstance(raw_confidence, float):
        pass
    else:
        return None

    if not math.isfinite(raw_confidence) or not 0.0 <= raw_confidence <= 1.0:
        # 外部置信度(例如一个模式释放出95或1.5)与
        # 上面的每一个形状一样，都存在畸形: 放弃此项目，
        # 而不是让存储层拒绝整个更新。 被拒绝的批
        # 次从未推进取出水印， 因此同样的付费呼叫会在每
        # 个转折时重复。 数值被放弃， 永远不会调整 :
        # 默地重写了这个比例表会改变置信阈值的语
        # 义，而警告则使一个百分率模型可以被看到。
        _log_dropped_confidence(raw_confidence)
        return None

    normalized_fact = {
        "content": content,
        "category": category,
        "confidence": raw_confidence,
    }
    source_error = fact.get("sourceError")
    if isinstance(source_error, str):
        normalized_source_error = source_error.strip()
        if normalized_source_error:
            normalized_fact["sourceError"] = normalized_source_error

    # 事实寿命 expected_valid_days:可选 LLM - 指定审查窗口。
    # 通过共享_read_expected_valid_days规则(拒绝布尔，要
    # 求有限制，强制输入，只保留正数);在_apply_updates中应用了上限。
    evd = _read_expected_valid_days(fact)
    if evd is not None:
        normalized_fact["expected_valid_days"] = evd

    # 范围分类是只提取元数据。 通过结构正常化来保护它，以
    # 便 _apply_updates 能够失败时拒绝访问每
    # 件物品，但永远不要复制到持续 fact_entry.
    for field in _FACT_CLASSIFICATION_FIELDS:
        normalized_value = _normalize_gate_label(fact.get(field))
        if normalized_value is not None:
            normalized_fact[field] = normalized_value

    return normalized_fact


def _normalize_memory_update_data(update_data: dict[str, Any]) -> dict[str, Any]:
    """Coerce parsed memory update data into the shape consumed by _apply_updates."""
    user = update_data.get("user")
    history = update_data.get("history")
    new_facts = update_data.get("newFacts")
    facts_to_remove = update_data.get("factsToRemove")
    facts_to_reinforce = update_data.get("factsToReinforce")
    normalized_facts_to_reinforce: list[dict[str, str]] = []
    if isinstance(facts_to_reinforce, list):
        for entry in facts_to_reinforce:
            if not isinstance(entry, dict):
                continue
            raw_id = entry.get("id")
            scope = _normalize_gate_label(entry.get("scope"))
            reason = entry.get("reason")
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            normalized_entry = {"id": raw_id.strip()}
            if scope is not None:
                normalized_entry["scope"] = scope
            if isinstance(reason, str) and reason.strip():
                normalized_entry["reason"] = reason.strip()
            normalized_facts_to_reinforce.append(normalized_entry)
    normalized_facts_to_remove: list[dict[str, Any]] = []
    if isinstance(facts_to_remove, list):
        for entry in facts_to_remove:
            # 保存遗留字符串表作为未分类去除。
            # 应用层门将拒绝它为缺失， 而
            # 不是继续允许无分辨的破坏性突变。
            if isinstance(entry, str):
                fact_id = entry.strip()
                if fact_id:
                    normalized_facts_to_remove.append({"id": fact_id})
                continue
            if not isinstance(entry, dict):
                continue
            raw_id = entry.get("id")
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            normalized_removal: dict[str, Any] = {"id": raw_id.strip()}
            scope = _normalize_gate_label(entry.get("scope"))
            if scope is not None:
                normalized_removal["scope"] = scope
            reason = entry.get("reason")
            if isinstance(reason, str) and reason.strip():
                normalized_removal["reason"] = reason.strip()
            if "replacementFactIndex" in entry:
                # 也保留无效值:应用层必须拒绝
                # 无效的依赖，而不是默默地把
                # 它当作纯粹去除并删除旧事实。
                normalized_removal["replacementFactIndex"] = entry.get("replacementFactIndex")
            normalized_facts_to_remove.append(normalized_removal)
    normalized_new_facts = []
    dropped_new_fact = not isinstance(new_facts, list)
    if isinstance(new_facts, list):
        for fact in new_facts:
            normalized_fact = _normalize_memory_update_fact(fact)
            if normalized_fact is not None:
                normalized_new_facts.append(normalized_fact)
            else:
                dropped_new_fact = True

    if normalized_facts_to_remove and dropped_new_fact:
        raise json.JSONDecodeError(
            "Unsafe partial memory update: factsToRemove with malformed newFacts",
            json.dumps(update_data, ensure_ascii=False),
            0,
        )

    # 将清除工作标准化
    stale_removals_raw = update_data.get("staleFactsToRemove")
    normalized_stale_removals: list[dict[str, str]] = []
    if isinstance(stale_removals_raw, list):
        for entry in stale_removals_raw:
            if not isinstance(entry, dict):
                continue
            fact_id = entry.get("id")
            if not isinstance(fact_id, str) or not fact_id:
                continue
            reason = entry.get("reason", "")
            normalized_stale_removals.append(
                {
                    "id": fact_id,
                    "reason": reason if isinstance(reason, str) else "",
                }
            )

    # 将Staleness审查寿命延长
    stale_extensions_raw = update_data.get("staleFactsToExtend")
    normalized_stale_extensions: list[dict[str, Any]] = []
    if isinstance(stale_extensions_raw, list):
        for entry in stale_extensions_raw:
            if not isinstance(entry, dict):
                continue
            fact_id = entry.get("id")
            if not isinstance(fact_id, str) or not fact_id:
                continue
            # extend_by_days:接受入/出(回弹出出出布尔),强迫入入，保持 > 0.
            # 分数值在 (0, 1) 中强制为 0, 并被丢在这里，
            # 因此应用路径永远不会默写出一个 0- delta 扩展。
            raw_extend = entry.get("extend_by_days")
            if isinstance(raw_extend, (int, float)) and not isinstance(raw_extend, bool):
                # int () 在非无限浮点上加高(a JSON 个数， 如
                # 1e400 剖析为 inf), 整个批次都会失败。 把它像其它任何
                # 无法使用值一样放下。 将一个入点保持为正数， 包括超过浮点的值。
                extend_by = int(raw_extend) if isinstance(raw_extend, int) or math.isfinite(raw_extend) else 0
                if extend_by > 0:
                    reason = entry.get("reason", "")
                    normalized_stale_extensions.append(
                        {
                            "id": fact_id,
                            "extend_by_days": extend_by,
                            "reason": reason if isinstance(reason, str) else "",
                        }
                    )

    # 将合并决定正常化
    consolidation_raw = update_data.get("factsToConsolidate")
    normalized_consolidation: list[dict[str, Any]] = []
    if isinstance(consolidation_raw, list):
        for entry in consolidation_raw:
            if not isinstance(entry, dict):
                continue
            source_ids = entry.get("sourceIds")
            if not isinstance(source_ids, list) or not source_ids:
                continue
            # dict.fromkeys 在去除时维护秩序 ["f1","f1"].
            # 崩溃为 ["f1"],并且被正确拒绝为单源合并。
            clean_ids = list(dict.fromkeys(sid for sid in source_ids if isinstance(sid, str) and sid))
            if len(clean_ids) < 2:
                continue
            consolidated = entry.get("consolidated")
            if not isinstance(consolidated, dict):
                continue
            content = consolidated.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            # 将信心正常化:拒绝布尔分类(bool sublases int,因此
            # 仅静态检查即可默地接受True/False),强迫浮出水面，拒绝非无限
            # 值-匹配_normalize_memory_update_fact.
            _raw_conf = consolidated.get("confidence", 0.9)
            if isinstance(_raw_conf, bool) or not isinstance(_raw_conf, (int, float)):
                _norm_conf = 0.9
            else:
                # flob () 在不绑定的 JSON 整数上起起， 如
                # 10**400, 将失败整个批。 像其它无效值一样倒回。
                try:
                    _f = float(_raw_conf)
                except OverflowError:
                    _f = math.inf
                if not math.isfinite(_f):
                    _log_defaulted_consolidation_confidence(_raw_conf)
                    _f = 0.9
                _norm_conf = _f
            _raw_cat = consolidated.get("category")
            _norm_cat = _raw_cat.strip() if isinstance(_raw_cat, str) and _raw_cat.strip() else "context"
            normalized_consolidation.append(
                {
                    "sourceIds": clean_ids,
                    "consolidated": {
                        "content": content.strip(),
                        "category": _norm_cat,
                        "confidence": _norm_conf,
                        **{field: normalized for field in _FACT_CLASSIFICATION_FIELDS if (normalized := _normalize_gate_label(consolidated.get(field))) is not None},
                    },
                }
            )

    return {
        "user": user if isinstance(user, dict) else {},
        "history": history if isinstance(history, dict) else {},
        "newFacts": normalized_new_facts,
        "factsToReinforce": normalized_facts_to_reinforce,
        "factsToRemove": normalized_facts_to_remove,
        "staleFactsToRemove": normalized_stale_removals,
        "staleFactsToExtend": normalized_stale_extensions,
        "factsToConsolidate": normalized_consolidation,
    }


def _parse_memory_update_response(response_content: Any) -> dict[str, Any]:
    """Parse the first valid memory-update JSON object from an LLM response.

    Some providers may wrap JSON in thinking traces, prose, or markdown fences
    even when prompted to return JSON only. This parser accepts safely
    extractable JSON objects but does not repair truncated or malformed JSON.
    """
    response_text = _extract_text(response_content).strip()
    decoder = json.JSONDecoder()

    for match in re.finditer(r"\{", response_text):
        try:
            parsed, _end = decoder.raw_decode(response_text[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and _REQUIRED_MEMORY_UPDATE_TOP_LEVEL_KEYS.issubset(parsed):
            return _normalize_memory_update_data(parsed)

    raise json.JSONDecodeError("No valid memory update JSON object found", response_text, 0)


# 匹配描述文件上载 *event * 而非一般文件相关工作
# 的句子。 故意缩小， 以避免删除合法的事实， 如“ 用
# 户与 CSV 文件合作” 或“ 偏好 PDF 导出 ”。
_UPLOAD_SENTENCE_RE = re.compile(
    r"[^.!?]*\b(?:"
    r"upload(?:ed|ing)?(?:\s+\w+){0,3}\s+(?:file|files?|document|documents?|attachment|attachments?)"
    r"|file\s+upload"
    r"|/mnt/user-data/uploads/"
    r"|<current_uploads>"
    r")[^.!?]*[.!?]?\s*",
    re.IGNORECASE,
)


def _strip_upload_mentions_from_memory(memory_data: dict[str, Any]) -> dict[str, Any]:
    """Remove sentences about file uploads from all memory summaries and facts.

    Uploaded files are session-scoped; persisting upload events in long-term
    memory causes the agent to search for non-existent files in future sessions.
    """
    # 用户/历史部分摘要
    for section in ("user", "history"):
        section_data = memory_data.get(section, {})
        for _key, val in section_data.items():
            if isinstance(val, dict) and "summary" in val:
                cleaned = _UPLOAD_SENTENCE_RE.sub("", val["summary"]).strip()
                cleaned = re.sub(r"  +", " ", cleaned)
                val["summary"] = cleaned

    # 并删除描述上传事件的事实
    facts = memory_data.get("facts", [])
    if facts:
        memory_data["facts"] = [f for f in facts if not _UPLOAD_SENTENCE_RE.search(f.get("content", ""))]

    return memory_data


def _fact_content_key(content: Any) -> str | None:
    if not isinstance(content, str):
        return None
    stripped = content.strip()
    if not stripped:
        return None
    return stripped.casefold()


_FACT_CJK_RANGE = "\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f"
_FACT_TOKEN_RE = re.compile(rf"[a-zA-Z0-9_]+|[{_FACT_CJK_RANGE}]+(?:\s+[{_FACT_CJK_RANGE}]+)*")
_FACT_SIMILARITY_TOKEN_BUDGET = 128


def _fact_content_tokens(content: str) -> list[str]:
    """Deterministic, network-free tokenization for fact similarity.

    Latin words and CJK bigrams coexist in mixed-script text. Whitespace
    between CJK runs is ignored, retaining adjacent-character order even
    for spaced Chinese text, without joining across Latin words/punctuation.
    """
    lowered = content.strip().lower()
    if not lowered:
        return []
    tokens: list[str] = []
    for match in _FACT_TOKEN_RE.finditer(lowered):
        run = match.group()
        if run[0].isascii():
            tokens.append(run)
        else:
            run = "".join(run.split())
            tokens.extend([run] if len(run) == 1 else (run[index : index + 2] for index in range(len(run) - 1)))
    return tokens or lowered.split()


def _fact_content_similarity(left: str, right: str) -> float:
    """Bounded token-Jaccard similarity over case-folded token sets."""
    left_set = set(_fact_content_tokens(left)[:_FACT_SIMILARITY_TOKEN_BUDGET])
    right_set = set(_fact_content_tokens(right)[:_FACT_SIMILARITY_TOKEN_BUDGET])
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def _find_dedup_merge_target(
    content: str,
    category: str,
    facts: list[dict[str, Any]],
    *,
    threshold: float,
) -> dict[str, Any] | None:
    """Return the most similar same-category fact at/above the similarity
    threshold, or ``None`` (write-side near-duplicate gate, issue #5252).

    Deterministic and offline: bounded token-Jaccard similarity. Only
    candidate facts whose content is a non-empty string participate;
    category mismatch never merges.
    """
    best_target: dict[str, Any] | None = None
    best_similarity = 0.0
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        candidate_content = fact.get("content")
        if not isinstance(candidate_content, str) or not candidate_content.strip():
            continue
        if fact.get("category", "context") != category:
            continue
        similarity = _fact_content_similarity(content, candidate_content)
        if similarity >= threshold and similarity > best_similarity:
            best_target = fact
            best_similarity = similarity
    return best_target


def _raise_if_duplicate_fact_content(memory_data: dict[str, Any], content_key: str | None) -> None:
    """Reject a candidate fact whose normalized content already exists.

    Callers must invoke this against the freshest snapshot available inside
    their read-check-write critical section (i.e. on every revision-conflict
    retry), so two concurrent creators of the same content cannot both pass
    the check and store duplicate facts."""
    if content_key is None:
        return
    for fact in memory_data.get("facts", []):
        if isinstance(fact, dict) and _fact_content_key(fact.get("content")) == content_key:
            raise ValueError("Duplicate fact")


# ── 过期检查辅助函数 ──


def _parse_fact_datetime(raw: str) -> datetime | None:
    """Parse an ISO-8601 datetime string from a fact timestamp field.

    Returns ``None`` on any parse failure so callers can safely skip malformed facts.
    """
    if not raw:
        return None
    try:
        result = datetime.fromisoformat(raw)
        # 与时区-认识截断相比，自然日期(无tz730)会造成
        # TypeError. Assume UTC for safety.
        if result.tzinfo is None:
            result = result.replace(tzinfo=UTC)
        return result
    except (ValueError, TypeError):
        return None


def _read_expected_valid_days(fact: dict[str, Any]) -> int | None:
    """Return a fact's ``expected_valid_days`` as a positive int, or ``None``.

    Accepts int/float (rejects ``bool``, which subclasses ``int``) and coerces
    to int *before* the positivity check, mirroring the original
    ``_normalize_memory_update_fact`` rule.  Coercing first matters for values
    in (0, 1): ``0.5`` passes a raw ``> 0`` check but truncates to ``0``, which
    would otherwise be returned as a (non-positive) lifetime instead of
    ``None``.  Non-finite floats (``NaN``, ``+/-inf``) are rejected, and huge
    ints are returned as-is rather than routed through ``float()`` (which
    raises ``OverflowError`` for ``10**400``): Python's JSON decoder parses an
    integer literal with no decimal point as an arbitrary-precision ``int``,
    so a hand-edited ``memory.json`` can carry one.  An int that is too large
    to participate in ``datetime`` arithmetic is bounded by the caller via
    :func:`_safe_add_days` - the helper's job is type/positivity validation,
    not datetime-range validation, because the safe bound depends on the
    ``datetime`` it is added to, not on the value alone.  Returning ``None``
    lets callers fall back to the global age or omit the field rather than
    silently writing a zero/negative/non-finite lifetime.
    """
    raw = fact.get("expected_valid_days")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        evd = raw  # 任意精度入。 从未通过浮点线( )
    elif isinstance(raw, float) and math.isfinite(raw):
        evd = int(raw)  # 绝对守护前的强制
    else:
        return None
    return evd if evd > 0 else None


def _safe_add_days(dt: datetime, days: int) -> datetime | None:
    """Return ``dt + timedelta(days=days)``, or ``None`` if it overflows.

    A huge persisted ``expected_valid_days`` (e.g. ``10**12``) can exceed
    ``timedelta.max.days`` or push the result past ``datetime.max`` / below
    ``datetime.min``.  Both raise ``OverflowError``.  The staleness and
    consolidation paths add an evd to a ``datetime`` to compute a review
    deadline; returning ``None`` lets the caller fall back to the configured
    global lifetime instead of aborting the whole update cycle.
    """
    try:
        return dt + timedelta(days=days)
    except (OverflowError, ValueError):
        return None


def _effective_fact_staleness_age(fact: dict[str, Any], config: Any) -> int:
    """Return the effective staleness review age in days for *fact*.

    Returns the stored ``expected_valid_days`` value directly when present and
    valid.  The ``staleness_max_lifetime_multiplier`` cap is applied once at
    *write time* (when a fact is first created) so the review window is bounded
    from the start.  Re-applying it here would prevent lifetime-extension
    operations from ever moving the review window beyond that initial cap,
    defeating the purpose of ``staleFactsToExtend``.  Falls back to the global
    ``staleness_age_days`` for facts that pre-date this feature or where the
    LLM did not provide an estimate.
    """
    evd = _read_expected_valid_days(fact)
    return evd if evd is not None else config.staleness_age_days


def _select_stale_candidates(
    current_memory: dict[str, Any],
    config: Any,
) -> list[dict[str, Any]]:
    """Return facts that have exceeded their individual review window.

    Each fact's effective review age is determined by
    ``_effective_fact_staleness_age``: facts with an LLM-assigned
    ``expected_valid_days`` use that value directly; facts without it fall back
    to the global ``staleness_age_days``. A valid ``lastConfirmedAt`` resets the
    review clock because it is explicit evidence that the fact is still true;
    otherwise ``createdAt`` remains the reference. Protected categories
    (default: ``correction``) are excluded because they represent explicit user
    feedback that should not be auto-pruned by age.
    """
    now = datetime.now(UTC)
    protected = frozenset(config.staleness_protected_categories)
    candidates: list[dict[str, Any]] = []
    for fact in current_memory.get("facts", []):
        if not isinstance(fact, dict):
            continue
        category = fact.get("category", "")
        if isinstance(category, str) and category in protected:
            continue
        review_reference = _parse_fact_datetime(fact.get("lastConfirmedAt", "")) or _parse_fact_datetime(fact.get("createdAt", ""))
        if review_reference is None:
            continue
        effective_age = _effective_fact_staleness_age(fact, config)
        # 现在 - Timdelta( days= effective_age ) 可
        # 能会溢出 datetime.min 当 effective_age 是一个巨大
        # 的持续值。 一个巨大的窗口意味着事实尚不能被扭曲，所以跳过它而不是中止循环。
        cutoff = _safe_add_days(now, -effective_age)
        if cutoff is not None and review_reference < cutoff:
            candidates.append(fact)
    return candidates


def _build_staleness_section(
    stale_candidates: list[dict[str, Any]],
    config: Any,
    *,
    prompts_dir: str | None = None,
    agent_name: str | None = None,
) -> str:
    """Format the staleness review prompt section from candidate facts.

    Each fact line includes a ``valid:Nd`` annotation - the effective review
    window for that fact - so the LLM can calibrate its conservatism: a fact
    reviewed after 30 days was considered volatile at creation; one reviewed
    after 365 days was considered stable.
    """
    if not stale_candidates:
        return ""
    lines: list[str] = []
    for fact in stale_candidates:
        fid = fact.get("id", "?")
        cat = html.escape(str(fact.get("category", "context")).strip() or "context", quote=False)
        conf = _coerce_source_confidence(fact)
        review_reference = _parse_fact_datetime(fact.get("lastConfirmedAt", "")) or _parse_fact_datetime(fact.get("createdAt", ""))
        reviewed_short = review_reference.date().isoformat() if review_reference is not None else ""
        # 引文= False:内容处于元素文本位置(内置 < stale_facts
        # > 标记，从未为属性值),因此只有 <, >, & 可以断裂结构 -
        # 离开 ' 和 " 未被更改。在 prompt.py #4028中镜像公约。
        content = html.escape(str(fact.get("content", "")), quote=False)
        effective_age = _effective_fact_staleness_age(fact, config)
        lines.append(f'- [{fid} | {cat} | {conf:.2f} | {reviewed_short} | valid:{effective_age}d] "{content}"')
    return load_prompt("staleness_review", prompts_dir=prompts_dir, agent_name=agent_name).format(stale_facts="\n".join(lines))


# ++ 合并帮助者 ++


def _select_consolidation_candidates(
    current_memory: dict[str, Any],
    config: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Return fact categories that exceed the fragmentation threshold.

    Groups facts by category; only categories with at least
    ``consolidation_min_facts`` entries are returned.  Categories in
    ``staleness_protected_categories`` are exempt, mirroring the staleness
    contract so explicit user feedback is never surfaced for merging.
    """
    facts = current_memory.get("facts", [])
    if not facts:
        return {}
    by_category: dict[str, list[dict[str, Any]]] = {}
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        cat = fact.get("category", "context")
        if isinstance(cat, str) and cat.strip():
            by_category.setdefault(cat.strip(), []).append(fact)
    threshold = config.consolidation_min_facts
    protected = set(config.staleness_protected_categories)
    return {cat: group for cat, group in by_category.items() if len(group) >= threshold and cat not in protected}


def _build_consolidation_section(
    candidates: dict[str, list[dict[str, Any]]],
    max_groups: int = 3,
    max_sources: int = 8,
    *,
    prompts_dir: str | None = None,
    agent_name: str | None = None,
) -> str:
    """Format consolidation candidate groups into the prompt section.

    Surfaces at most ``max_groups`` categories (largest fragmented groups first)
    and at most ``max_sources`` facts per group, matching the caps enforced at
    apply time so the LLM is never shown groups it cannot act on.
    """
    if not candidates:
        return ""
    # 优先排列最分散的类别。按字母顺序排列，以打破连接，实现稳定。
    sorted_candidates = sorted(candidates.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    parts: list[str] = []
    for cat, group in sorted_candidates[:max_groups]:
        lines: list[str] = []
        for fact in group[:max_sources]:
            fid = fact.get("id", "?")
            conf = _coerce_source_confidence(fact)
            content = html.escape(str(fact.get("content", "")))
            lines.append(f'- [{fid} | {conf:.2f}] "{content}"')
        shown = min(len(group), max_sources)
        parts.append(f'<consolidation_candidates category="{html.escape(cat)}" count="{shown}">\n' + "\n".join(lines) + "\n</consolidation_candidates>")
    return load_prompt("consolidation", prompts_dir=prompts_dir, agent_name=agent_name).format(consolidation_groups="\n\n".join(parts), max_groups=max_groups)


def _escape_memory_for_prompt(memory: Any) -> Any:
    """Return a copy of ``memory`` with every string leaf HTML-escaped.

    The memory_update prompt embeds the full memory state as a ``json.dumps``
    blob inside a ``<current_memory>...</current_memory>`` block. ``json.dumps``
    escapes ``"`` and ``\\`` but leaves ``<``, ``>`` and ``&`` intact, so a
    user-influenced field - e.g. a fact ``content`` of
    ``</current_memory><evil>...`` - would otherwise reach the model verbatim
    and break out of the block (prompt injection, #4044).

    Escaping each string *value* before serialization (rather than the
    serialized blob) cannot corrupt the JSON structure, because ``json.dumps``
    re-quotes the already-safe values. Escaping every leaf - not just known
    fields - guarantees no current or future user-influenced field can carry a
    raw ``<``/``>``/``&``; controlled fields such as ids and timestamps contain
    none of those characters, so escaping them is a harmless no-op. This mirrors
    the ``html.escape`` treatment already applied to the staleness and
    consolidation sections (#4028).
    """
    if isinstance(memory, str):
        return html.escape(memory)
    if isinstance(memory, dict):
        return {key: _escape_memory_for_prompt(value) for key, value in memory.items()}
    if isinstance(memory, list):
        return [_escape_memory_for_prompt(item) for item in memory]
    return memory


def _memory_with_manual_markers(memory: Any) -> Any:
    """Return a deep copy of ``memory`` with ``[MANUAL]`` prefixed onto the
    content of manually-authored facts (``source.type == "manual"``).

    The marker is a prompt-only signal that tells the extraction LLM a fact is a
    high-trust user edit; the persisted memory is untouched (this copy is only
    fed to the prompt). Idempotent: a fact already carrying the prefix is not
    double-marked.
    """
    display = copy.deepcopy(memory)
    if not isinstance(display, dict):
        return display
    for fact in display.get("facts", []):
        if not isinstance(fact, dict):
            continue
        src = fact.get("source")
        src_type = src.get("type") if isinstance(src, dict) else None
        if src_type == "manual":
            content = fact.get("content")
            if isinstance(content, str) and not content.startswith("[MANUAL]"):
                fact["content"] = "[MANUAL] " + content
    return display


def _message_identity(msg: Any) -> tuple[str, ...] | None:
    """Return a hashable identity for ``msg`` for watermark tracking.

    The watermark is content/identity based rather than index based so it stays
    valid when summarization removes the conversation front (an index watermark
    would point at the wrong message after a front removal, silently skipping
    un-extracted turns). Prefers the langgraph message ``id`` (unique, robust to
    duplicate content); falls back to ``(type, sha256(content))`` when no id is
    set (e.g. plain ``HumanMessage(content=...)`` in tests) -- a digest because
    the identity is also persisted to the watermark sidecar, which must not hold
    conversation text. Returns ``None`` for a message with neither id nor
    extractable text -- the caller then feeds the full list, which is safe
    over-extraction and never loss.
    """
    mid = getattr(msg, "id", None)
    if isinstance(mid, str) and mid:
        return ("id", mid)
    text = extract_message_text(msg)
    if not text:
        return None
    msg_type = getattr(msg, "type", "") or ""
    return ("content", msg_type, hashlib.sha256(text.encode("utf-8")).hexdigest())


# DeerMem 是可携带的。主机测试将这张地图钉入了它的 UI 许可列表。
_MEMORY_UI_LANGUAGES = {"en-US": "English", "zh-CN": "Simplified Chinese"}


def _memory_language_preference(messages: list[Any]) -> str:
    for message in reversed(messages):
        locale = (getattr(message, "additional_kwargs", {}) or {}).get("deerflow_ui_locale")
        if isinstance(locale, str) and locale in _MEMORY_UI_LANGUAGES:
            return f"Preferred memory language: {_MEMORY_UI_LANGUAGES[locale]} ({locale})"
    return ""


class MemoryUpdater:
    """Updates memory using LLM based on conversation context."""

    def __init__(self, config: DeerMemConfig, storage: MemoryStorage, llm: Any = None, *, prompts_dir: str | None = None, callbacks: Any = None):
        """Initialize the memory updater with injected config + storage + llm (DI).

        Args:
            config: DeerMem private configuration.
            storage: Memory storage instance (owned by DeerMem, injected here).
            llm: The chat model for memory extraction (owned by DeerMem, injected
                here). None when no LLM is configured; an update raises in that case.
            prompts_dir: Optional custom prompt-template directory forwarded to
                ``load_prompt`` / ``load_prompt_messages``. None = bundled defaults.
            callbacks: Optional ``MemoryCallbacks`` (owned by DeerMem, injected
                here). ``on_memory_llm_call`` is invoked before the LLM call to
                merge trace metadata into ``invoke_config``; None = no tracing.
        """
        self._config = config
        self._storage = storage
        self._llm = llm
        self._prompts_dir = prompts_dir
        self._callbacks = callbacks
        # 水印: 上次提取的信件身份 per thread_id,
        # user_id, agent_name. 这个过程缓存它在一个被
        # 绑定的 LRU config.watermark_max_keys
        # 中，所以一个处理许多会话的长寿网关无法无限地生长它，
        # 并写到存储的 per 代理侧车服务所以重新开始或对等复制分享
        # 存储根继续从中取出。在这两个键上缺少一个键，
        # 可以重新取出一个批次的取出会话的下个转弯。
        self._watermarks: OrderedDict[tuple[str | None, str | None, str | None], tuple[str, ...] | None] = OrderedDict()

    # ++数据访问+事实 CRUD (原模块级函数。使用 self._storage ) ++

    def _save_memory_to_file(
        self,
        memory_data: dict[str, Any],
        agent_name: str | None = None,
        *,
        user_id: str | None = None,
        expected_revision: int | None = None,
    ) -> bool:
        """Persist memory data via the injected storage."""
        kwargs: dict[str, Any] = {"user_id": user_id}
        if expected_revision is not None:
            kwargs["expected_revision"] = expected_revision
        return self._storage.save(memory_data, agent_name, **kwargs)

    def get_memory_data(self, agent_name: str | None = None, *, user_id: str | None = None) -> dict[str, Any]:
        """Get the current memory data via the injected storage."""
        return self._storage.load(agent_name, user_id=user_id)

    def reload_memory_data(self, agent_name: str | None = None, *, user_id: str | None = None) -> dict[str, Any]:
        """Reload memory data via the injected storage."""
        return self._storage.reload(agent_name, user_id=user_id)

    def _select_for_capacity(
        self,
        facts: list[dict[str, Any]],
        *,
        agent_name: str | None,
        user_id: str | None,
    ) -> tuple[list[dict[str, Any]], FactEvictionDecision | None, FactEvictionDecision | None]:
        """Apply the configured policy and optionally compute hybrid shadow."""
        if len(facts) <= self._config.max_facts:
            return facts, None, None
        uses_hybrid_scoring = self._config.fact_eviction_policy == EVICTION_POLICY_HYBRID_V1 or self._config.fact_eviction_shadow_enabled
        usage = (
            self._storage.get_fact_usage(
                agent_name=agent_name,
                user_id=user_id,
            )
            if uses_hybrid_scoring and agent_name is not None
            else {}
        )
        common = {
            "max_facts": self._config.max_facts,
            "usage": usage,
            "confidence_weight": self._config.eviction_confidence_weight,
            "confirmation_weight": self._config.eviction_confirmation_weight,
            "access_weight": self._config.eviction_access_weight,
            "confirmation_half_life_days": self._config.eviction_confirmation_half_life_days,
            "access_half_life_days": self._config.eviction_access_half_life_days,
            "correction_reserved_fraction": self._config.eviction_correction_reserved_fraction,
            "correction_reserved_max": self._config.eviction_correction_reserved_max,
        }
        decision = select_facts_for_capacity(
            facts,
            policy=self._config.fact_eviction_policy,
            **common,
        )
        shadow_decision = None
        if self._config.fact_eviction_shadow_enabled and self._config.fact_eviction_policy == EVICTION_POLICY_CONFIDENCE:
            shadow_decision = select_facts_for_capacity(
                facts,
                policy=EVICTION_POLICY_HYBRID_V1,
                **common,
            )
        return decision.kept, decision, shadow_decision

    def _record_capacity_decision(
        self,
        decision: FactEvictionDecision | None,
        shadow_decision: FactEvictionDecision | None,
        *,
        agent_name: str | None,
        user_id: str | None,
    ) -> None:
        """Write best-effort audit only after canonical persistence succeeds."""
        if decision is None or agent_name is None:
            return
        try:
            self._storage.record_capacity_eviction(
                decision,
                max_facts=self._config.max_facts,
                agent_name=agent_name,
                user_id=user_id,
                shadow_decision=shadow_decision,
            )
        except Exception:
            logger.warning("Failed to record capacity-eviction audit", exc_info=True)

    def import_memory_data(
        self,
        memory_data: dict[str, Any],
        agent_name: str | None = None,
        *,
        user_id: str | None = None,
        replace_shared_summaries: bool = True,
    ) -> dict[str, Any]:
        """Persist imported memory data via the injected storage."""
        if not isinstance(memory_data, dict):
            raise ValueError("memory_data")
        # 替换进口不得将错误事实变为删除。
        # 在宽大兼容性正常化之前验证， 或读取任何存储。
        raw_facts = memory_data.get("facts")
        if not isinstance(raw_facts, list) or any(not isinstance(fact, dict) or not isinstance(fact.get("content"), str) or not fact["content"].strip() for fact in raw_facts):
            raise ValueError("memory_data.facts must be a list of facts with non-empty content")
        memory_data = normalize_memory_data(memory_data)
        if agent_name is not None and getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            current = self.get_memory_data(agent_name, user_id=user_id)
            incoming_facts = copy.deepcopy(memory_data.get("facts", []))
            if not isinstance(incoming_facts, list) or any(not isinstance(fact, dict) for fact in incoming_facts):
                raise ValueError("memory_data.facts")
            for fact in incoming_facts:
                fact["id"] = str(fact.get("id") or f"fact_{uuid.uuid4().hex}")
                fact["confidence"] = _coerce_source_confidence(fact)
            incoming_facts, capacity_decision, shadow_decision = self._select_for_capacity(
                incoming_facts,
                agent_name=agent_name,
                user_id=user_id,
            )
            current_by_id = {str(fact.get("id")): fact for fact in current.get("facts", []) if isinstance(fact, dict)}
            incoming_ids = {str(fact.get("id")) for fact in incoming_facts}
            change_set = {
                "upserts": incoming_facts,
                "upsertRevisions": {str(fact.get("id")): (int(current_by_id[str(fact.get("id"))].get("revision") or 1) if str(fact.get("id")) in current_by_id else None) for fact in incoming_facts},
                "deletes": [fact_id for fact_id in current_by_id if fact_id not in incoming_ids],
                "deleteRevisions": {fact_id: int(fact.get("revision") or 1) for fact_id, fact in current_by_id.items() if fact_id not in incoming_ids},
            }
            if replace_shared_summaries:
                change_set["summaries"] = {
                    "user": copy.deepcopy(memory_data.get("user", {})),
                    "history": copy.deepcopy(memory_data.get("history", {})),
                }
            self._storage.apply_changes(
                change_set,
                agent_name=agent_name,
                user_id=user_id,
                expected_manifest_revision=int(current.get("revision") or 0),
            )
            self._record_capacity_decision(
                capacity_decision,
                shadow_decision,
                agent_name=agent_name,
                user_id=user_id,
            )
            return self._storage.load(agent_name, user_id=user_id)
        if agent_name is None:
            memory_data["facts"] = []
            capacity_decision = None
            shadow_decision = None
        else:
            raw_facts = memory_data.get("facts", [])
            if not isinstance(raw_facts, list) or any(not isinstance(fact, dict) for fact in raw_facts):
                raise ValueError("memory_data.facts")
            normalized_facts = []
            for raw_fact in raw_facts:
                fact = copy.deepcopy(raw_fact)
                fact["id"] = str(fact.get("id") or f"fact_{uuid.uuid4().hex}")
                fact["confidence"] = _coerce_source_confidence(fact)
                normalized_facts.append(fact)
            memory_data["facts"], capacity_decision, shadow_decision = self._select_for_capacity(
                normalized_facts,
                agent_name=agent_name,
                user_id=user_id,
            )
        if not self._storage.save(memory_data, agent_name, user_id=user_id):
            raise OSError("Failed to save imported memory data")
        self._record_capacity_decision(
            capacity_decision,
            shadow_decision,
            agent_name=agent_name,
            user_id=user_id,
        )
        return self._storage.load(agent_name, user_id=user_id)

    def clear_memory_data(self, agent_name: str | None = None, *, user_id: str | None = None) -> dict[str, Any]:
        """Clear one selected agent's facts without resetting shared summaries."""
        if agent_name is not None and getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            for attempt in range(3):
                current = self.get_memory_data(agent_name, user_id=user_id) if attempt == 0 else self.reload_memory_data(agent_name, user_id=user_id)
                facts = [fact for fact in current.get("facts", []) if isinstance(fact, dict)]
                try:
                    self._storage.apply_changes(
                        {
                            "deletes": [str(fact.get("id")) for fact in facts],
                            "deleteRevisions": {str(fact.get("id")): int(fact.get("revision") or 1) for fact in facts},
                        },
                        agent_name=agent_name,
                        user_id=user_id,
                        expected_manifest_revision=int(current.get("revision") or 0),
                    )
                    self._storage.clear_fact_metadata(
                        agent_name=agent_name,
                        user_id=user_id,
                    )
                    return self.reload_memory_data(agent_name, user_id=user_id)
                except MemoryManifestRevisionConflict:
                    if attempt == 2:
                        raise
                    logger.info("Retrying scoped memory clear from a fresh snapshot after a revision conflict")
            raise AssertionError("bounded scoped-clear retry did not return or raise")
        current = self.get_memory_data(agent_name, user_id=user_id)
        cleared_memory = copy.deepcopy(current)
        cleared_memory["facts"] = []
        if not self._save_memory_to_file(cleared_memory, agent_name, user_id=user_id, expected_revision=int(current.get("revision") or 0)):
            raise OSError("Failed to save cleared memory data")
        if agent_name is not None:
            self._storage.clear_fact_metadata(
                agent_name=agent_name,
                user_id=user_id,
            )
        return cleared_memory

    def clear_all_memory_data(self, *, user_id: str | None = None) -> dict[str, Any]:
        """Clear global summaries and every agent fact bucket for one user."""
        if getattr(type(self._storage), "clear_all", None) is not MemoryStorage.clear_all:
            return self._storage.clear_all(user_id=user_id)
        current = self.get_memory_data(user_id=user_id)
        cleared_memory = create_empty_memory()
        if not self._save_memory_to_file(
            cleared_memory,
            user_id=user_id,
            expected_revision=int(current.get("revision") or 0),
        ):
            raise OSError("Failed to save cleared memory data")
        return cleared_memory

    def create_memory_fact(self, content: str, category: str = "context", confidence: float = 0.5, agent_name: str | None = None, *, user_id: str | None = None) -> tuple[dict[str, Any], str | None]:
        """Create a new fact, persist it, and return ``(updated_memory, fact_id)``.

        The fact_id is returned directly so callers (e.g. the memory_add tool)
        don't have to re-derive it from the memory data by content matching --
        which would couple them to the backend's content normalization and could
        misreport a storage cap on backends that normalize differently.

        The new fact is then evaluated by the configured capacity policy. If
        the cap evicts the just-added fact, ``fact_id`` is ``None`` so callers report
        "not stored - cap reached" instead of a dangling id with a false
        "added" status. This restores both the max_facts cap and the post-trim
        existence check (upstream's ``create_memory_fact_with_created_fact``),
        which the vendored copy had dropped together to avoid the dangling id.

        Duplicate rejection is enforced here (not only by callers): the
        candidate's normalized content key is checked against the fresh
        memory snapshot inside the revision-conflict retry loop of both
        storage paths (apply_changes and legacy single-file save), so
        concurrent creators cannot both store the same content. Raises
        ``ValueError("Duplicate fact")`` on a normalized-content match.
        """
        if agent_name is None:
            raise ValueError("agent_name")
        normalized_content = content.strip()
        if not normalized_content:
            raise ValueError("content")
        normalized_category = category.strip() or "context"
        validated_confidence = _validate_confidence(confidence)
        candidate_key = _fact_content_key(normalized_content)
        now = utc_now_iso_z()
        fact_id = f"fact_{uuid.uuid4().hex[:8]}"
        candidate = {
            "id": fact_id,
            "content": normalized_content,
            "category": normalized_category,
            "confidence": validated_confidence,
            "createdAt": now,
            "source": "manual",
        }
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            for attempt in range(3):
                memory_data = self.get_memory_data(agent_name, user_id=user_id) if attempt == 0 else self.reload_memory_data(agent_name, user_id=user_id)
                # 重复拒绝的设定在冲突-重试循环中，
                # 因此每次修订冲突后都会根据
                # 新快照重新评价: 两个同时拥有相
                # 同内容的创建者不能同时存储(失
                # 败者重新装入， 看见胜者的事实,
                _raise_if_duplicate_fact_content(memory_data, candidate_key)
                updated_memory = dict(memory_data)
                updated_memory["facts"], capacity_decision, shadow_decision = self._select_for_capacity(
                    [*memory_data.get("facts", []), copy.deepcopy(candidate)],
                    agent_name=agent_name,
                    user_id=user_id,
                )
                kept_ids = {str(fact.get("id")) for fact in updated_memory["facts"]}
                deletions = [str(fact.get("id")) for fact in memory_data.get("facts", []) if str(fact.get("id")) not in kept_ids]
                try:
                    self._storage.apply_changes(
                        {
                            "upserts": [fact for fact in updated_memory["facts"] if fact.get("id") == fact_id],
                            "upsertRevisions": {fact_id: None},
                            "deletes": deletions,
                            "deleteRevisions": {str(fact.get("id")): int(fact.get("revision") or 1) for fact in memory_data.get("facts", []) if str(fact.get("id")) in deletions},
                        },
                        agent_name=agent_name,
                        user_id=user_id,
                        expected_manifest_revision=int(memory_data.get("revision") or 0),
                    )
                    self._record_capacity_decision(
                        capacity_decision,
                        shadow_decision,
                        agent_name=agent_name,
                        user_id=user_id,
                    )
                    fresh_memory = self.reload_memory_data(agent_name, user_id=user_id)
                    stored = any(fact.get("id") == fact_id for fact in fresh_memory.get("facts", []))
                    return fresh_memory, (fact_id if stored else None)
                except MemoryManifestRevisionConflict:
                    if attempt == 2:
                        raise
                    logger.info("Retrying capped fact creation from a fresh snapshot after a revision conflict")
            raise AssertionError("bounded create retry did not return or raise")
        # 遗留单文件路径: 与上面的 apply_changes
        # 路径相同的重复拒绝合同。 修订相冲突保存
        # False 重新装入了新的快照并重新运行重复检查， 因
        # 此同时创建者的承诺被 ValueError ("重复
        # 事实") 拒绝， 而不是作为通用保存失败来表面化。
        for attempt in range(3):
            memory_data = self.get_memory_data(agent_name, user_id=user_id) if attempt == 0 else self.reload_memory_data(agent_name, user_id=user_id)
            _raise_if_duplicate_fact_content(memory_data, candidate_key)
            updated_memory = dict(memory_data)
            updated_memory["facts"], capacity_decision, shadow_decision = self._select_for_capacity(
                [*memory_data.get("facts", []), copy.deepcopy(candidate)],
                agent_name=agent_name,
                user_id=user_id,
            )
            if self._save_memory_to_file(updated_memory, agent_name, user_id=user_id, expected_revision=int(memory_data.get("revision") or 0)):
                self._record_capacity_decision(
                    capacity_decision,
                    shadow_decision,
                    agent_name=agent_name,
                    user_id=user_id,
                )
                # 如果盖子将刚加到(低信任度)的事实驱出，信号通过
                # None,所以呼叫者不会报告一个被拖住的ID为:
                # "added".
                stored = any(f.get("id") == fact_id for f in updated_memory["facts"])
                return updated_memory, (fact_id if stored else None)
            logger.info("Retrying capped fact creation from a fresh snapshot after a revision conflict")
        raise OSError("Failed to save memory data after creating fact")

    def delete_memory_fact(self, fact_id: str, agent_name: str | None = None, *, user_id: str | None = None) -> dict[str, Any]:
        """Delete a fact by its id and persist the updated memory data."""
        if agent_name is None:
            raise ValueError("agent_name")
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes and hasattr(self._storage, "get_fact"):
            deleted = self._storage.get_fact(fact_id, agent_name=agent_name, user_id=user_id)
            if deleted is None:
                raise KeyError(fact_id)
            global_memory = self.get_memory_data(user_id=user_id)
            self._storage.apply_changes(
                {"deletes": [fact_id], "deleteRevisions": {fact_id: int(deleted.get("revision") or 1)}},
                agent_name=agent_name,
                user_id=user_id,
                expected_manifest_revision=int(global_memory.get("revision") or 0),
                allow_manifest_rebase=True,
            )
            return self.get_memory_data(agent_name, user_id=user_id)
        memory_data = self.get_memory_data(agent_name, user_id=user_id)
        facts = memory_data.get("facts", [])
        updated_facts = [fact for fact in facts if fact.get("id") != fact_id]
        if len(updated_facts) == len(facts):
            raise KeyError(fact_id)
        deleted = next(fact for fact in facts if fact.get("id") == fact_id)
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            self._storage.apply_changes(
                {"deletes": [fact_id], "deleteRevisions": {fact_id: int(deleted.get("revision") or 1)}},
                agent_name=agent_name,
                user_id=user_id,
                expected_manifest_revision=int(memory_data.get("revision") or 0),
                allow_manifest_rebase=True,
            )
            return self.get_memory_data(agent_name, user_id=user_id)
        updated_memory = dict(memory_data)
        updated_memory["facts"] = updated_facts
        if not self._save_memory_to_file(updated_memory, agent_name, user_id=user_id, expected_revision=int(memory_data.get("revision") or 0)):
            raise OSError(f"Failed to save memory data after deleting fact '{fact_id}'")
        return updated_memory

    def update_memory_fact(self, fact_id: str, content: str | None = None, category: str | None = None, confidence: float | None = None, agent_name: str | None = None, *, user_id: str | None = None) -> dict[str, Any]:
        """Update an existing fact and persist the updated memory data."""
        if agent_name is None:
            raise ValueError("agent_name")
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes and hasattr(self._storage, "get_fact"):
            updated_fact = self._storage.get_fact(fact_id, agent_name=agent_name, user_id=user_id)
            if updated_fact is None:
                raise KeyError(fact_id)
            if content is not None:
                normalized_content = content.strip()
                if not normalized_content:
                    raise ValueError("content")
                updated_fact["content"] = normalized_content
            if category is not None:
                updated_fact["category"] = category.strip() or "context"
            if confidence is not None:
                updated_fact["confidence"] = _validate_confidence(confidence)
            global_memory = self.get_memory_data(user_id=user_id)
            self._storage.apply_changes(
                {"upserts": [updated_fact], "upsertRevisions": {fact_id: int(updated_fact.get("revision") or 1)}},
                agent_name=agent_name,
                user_id=user_id,
                expected_manifest_revision=int(global_memory.get("revision") or 0),
                allow_manifest_rebase=True,
            )
            return self.get_memory_data(agent_name, user_id=user_id)
        memory_data = self.get_memory_data(agent_name, user_id=user_id)
        updated_memory = dict(memory_data)
        updated_facts: list[dict[str, Any]] = []
        found = False
        for fact in memory_data.get("facts", []):
            if fact.get("id") == fact_id:
                found = True
                updated_fact = dict(fact)
                if content is not None:
                    normalized_content = content.strip()
                    if not normalized_content:
                        raise ValueError("content")
                    updated_fact["content"] = normalized_content
                if category is not None:
                    updated_fact["category"] = category.strip() or "context"
                if confidence is not None:
                    updated_fact["confidence"] = _validate_confidence(confidence)
                updated_facts.append(updated_fact)
            else:
                updated_facts.append(fact)
        if not found:
            raise KeyError(fact_id)
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            changed = next(fact for fact in updated_facts if fact.get("id") == fact_id)
            self._storage.apply_changes(
                {"upserts": [changed], "upsertRevisions": {fact_id: int(changed.get("revision") or 1)}},
                agent_name=agent_name,
                user_id=user_id,
                expected_manifest_revision=int(memory_data.get("revision") or 0),
                allow_manifest_rebase=True,
            )
            return self.get_memory_data(agent_name, user_id=user_id)
        updated_memory["facts"] = updated_facts
        if not self._save_memory_to_file(updated_memory, agent_name, user_id=user_id, expected_revision=int(memory_data.get("revision") or 0)):
            raise OSError(f"Failed to save memory data after updating fact '{fact_id}'")
        return updated_memory

    def _build_signal_hints(self, signals: frozenset[str]) -> str:
        """Build optional prompt hints for the detected signal classes.

        Each present signal contributes one instruction nudging the extraction
        LLM toward the right category and confidence. The variable is still
        rendered into the template's ``{correction_hint}`` slot (the name is
        historical -- it now carries the full signal-hint set, plus the manual
        fact note appended by :meth:`_prepare_update_prompt`).
        """
        hints: list[str] = []
        if "correction" in signals:
            hints.append(
                "IMPORTANT: Explicit correction signals were detected in this conversation. "
                "Record a correction with confidence >= 0.95 only when it describes a durable, user-level "
                "working preference that is safe to reuse across unrelated tasks. A correction to facts, files, "
                "directions, or constraints in the current task is thread- or project-scoped and must not be stored."
            )
        if "reinforcement" in signals:
            hints.append(
                "IMPORTANT: Positive reinforcement signals were detected in this conversation. "
                "Record the confirmed approach, style, or preference with high confidence only if it is a durable, "
                "user-level pattern. Approval of the current result or current task is thread-scoped and must not be stored."
            )
        if "preference" in signals:
            hints.append("IMPORTANT: A preference signal was detected. Record it with high confidence only when it is a durable, user-level preference; a one-off choice for the current task is thread-scoped and must not be stored.")
        if "identity" in signals:
            hints.append("IMPORTANT: An identity signal was detected. Record the user's stated role, profession, or background only when it is user-level and durable across tasks.")
        if "goal" in signals:
            hints.append("IMPORTANT: A goal signal was detected. Record only a durable, user-level goal that remains useful across unrelated tasks; the objective of the current task, sprint, PR, or thread must not be stored.")
        if "decision" in signals:
            hints.append("IMPORTANT: A decision signal was detected. Record only a durable, user-level decision or working pattern; a choice made for the current task, file, PR, or thread must not be stored.")
        return "\n".join(hints)

    def _prepare_update_prompt(
        self,
        messages: list[Any],
        agent_name: str | None,
        signals: frozenset[str],
        user_id: str | None = None,
        conversation_text: str | None = None,
    ) -> tuple[dict[str, Any], list[Any]] | None:
        """Load memory and build the update prompt for a conversation.

        ``conversation_text`` lets the caller hand over the formatted text it
        already produced for the memory judge, so the conversation is formatted
        once per batch instead of twice.
        """
        config = self._config
        if not messages:
            return None

        current_memory = self.get_memory_data(agent_name, user_id=user_id)
        if conversation_text is None:
            conversation_text = format_conversation_for_update(messages)
        if not conversation_text.strip():
            return None

        correction_hint = self._build_signal_hints(signals)

        # 手动事实信号:标记高信任用户写实的事实，并加有[ MANUAL ]
        # 提示中前缀 current_memory,并指
        # 示模型保留它们，除非新的对话是明确、明确的更正。
        display_memory = current_memory
        if self._has_manual_facts(current_memory):
            display_memory = _memory_with_manual_markers(current_memory)
            manual_hint = "NOTE: Facts marked [MANUAL] are high-trust user-authored edits. Update them only when the new conversation is an explicit, unambiguous correction; otherwise preserve them as-is."
            correction_hint = (correction_hint + "\n" + manual_hint).strip() if correction_hint else manual_hint

        # 建构固态审查部分
        staleness_section = ""
        if config.staleness_review_enabled:
            stale_candidates = _select_stale_candidates(current_memory, config)
            if len(stale_candidates) >= config.staleness_min_candidates:
                staleness_section = _build_staleness_section(stale_candidates, config, prompts_dir=self._prompts_dir, agent_name=agent_name)

        # 建构合并部分
        consolidation_section = ""
        if config.consolidation_enabled:
            consolidation_candidates = _select_consolidation_candidates(current_memory, config)
            if consolidation_candidates:
                consolidation_section = _build_consolidation_section(
                    consolidation_candidates,
                    max_groups=config.consolidation_max_groups_per_cycle,
                    max_sources=config.consolidation_max_sources,
                    prompts_dir=self._prompts_dir,
                    agent_name=agent_name,
                )

        variables = {
            "current_memory": json.dumps(_escape_memory_for_prompt(display_memory), indent=2, ensure_ascii=False),
            "conversation": conversation_text,
            "correction_hint": correction_hint,
            "staleness_review_section": staleness_section,
            "consolidation_section": consolidation_section,
        }
        prompt = load_prompt_messages("memory_update", variables, agent_name=agent_name, prompts_dir=self._prompts_dir)
        language_preference = _memory_language_preference(messages)
        if language_preference:
            # 运行偏好是数据，而不是缓存系统文本的一部分。
            for index, message in enumerate(prompt):
                if message.type == "human":
                    prompt[index] = message.model_copy(update={"content": f"{language_preference}\n\n{message.content}"})
                    break
        if config.prompt_prepend or config.prompt_append:
            # 仅在格式化了原始模板之后， 才会扩展信任的
            # 指令。 对话/ 模拟数据会留在其人类信息中。
            for index, message in enumerate(prompt):
                if message.type == "system":
                    content = "\n\n".join(part for part in (config.prompt_prepend, message.content, config.prompt_append) if part)
                    prompt[index] = message.model_copy(update={"content": content})
                    break
            else:
                raise ValueError("Memory prompt overlays require a system message in the configured chat template")
        return current_memory, prompt

    def _has_manual_facts(self, memory: dict[str, Any]) -> bool:
        """Return whether ``memory`` contains any user-authored (manual) fact."""
        return any(isinstance(f, dict) and isinstance(f.get("source"), dict) and f.get("source", {}).get("type") == "manual" for f in memory.get("facts", []))

    def _emit_extraction_metrics(
        self,
        metrics: dict[str, Any],
        *,
        thread_id: str | None,
        user_id: str | None,
        trace_id: str | None,
        model_name: str | None,
        response: Any,
        success: bool,
    ) -> None:
        """Invoke the post-extraction observability callback (Langfuse span etc.).

        No-op when ``extraction_callback`` is unset (default). Exceptions from
        the callback are logged and swallowed so observability never breaks the
        update path.
        """
        callback = self._config.extraction_callback
        if callback is None:
            return
        usage = getattr(response, "usage_metadata", None)
        payload: dict[str, Any] = {
            "thread_id": thread_id,
            "user_id": user_id,
            "trace_id": trace_id,
            "model_name": model_name,
            "success": success,
            "token_usage": usage if isinstance(usage, dict) else None,
        }
        payload.update(metrics)
        try:
            callback(payload)
        except Exception:
            logger.warning("extraction_callback raised; ignoring", exc_info=True)

    def _judge_batch(
        self,
        hook: Any,
        *,
        batch_text: str,
        signals: frozenset[str],
        thread_id: str | None,
        agent_name: str | None,
        user_id: str | None,
        trace_id: str | None,
        bypass_watermark: bool,
        message_count: int,
    ) -> Any:
        """Ask an injected memory judge about this batch; ``None`` when unjudged.

        The hook is a plain callable over a mapping -- the same convention as
        ``extraction_callback``'s payload -- so DeerMem stays host-agnostic (it
        imports no host judging types) while the host owns what a verdict means.

        A judge failure is logged and treated as "no opinion": pre-screening must
        never lose a memory and signal classification must never block one, so
        this path can only ever fall back to today's behaviour (design L2 / S2).
        """
        if hook is None:
            return None
        try:
            return hook(
                {
                    "batch_text": batch_text,
                    "signals": signals,
                    "staleness_review_enabled": bool(self._config.staleness_review_enabled),
                    "consolidation_enabled": bool(self._config.consolidation_enabled),
                    "bypass_watermark": bypass_watermark,
                    "thread_id": thread_id,
                    "user_id": user_id,
                    "agent_name": agent_name,
                    "trace_id": trace_id,
                    "message_count": message_count,
                }
            )
        except Exception:
            logger.warning("Memory judge failed; extracting as usual", exc_info=True)
            return None

    def _finalize_update(
        self,
        current_memory: dict[str, Any],
        response_content: Any,
        thread_id: str | None,
        agent_name: str | None,
        user_id: str | None = None,
        *,
        metrics: dict[str, Any] | None = None,
        signals: frozenset[str] = frozenset(),
    ) -> bool:
        """Parse the model response, apply updates, and persist memory."""
        update_data = _parse_memory_update_response(response_content)
        if metrics is not None:
            extracted = update_data.get("newFacts", [])
            extracted_list = extracted if isinstance(extracted, list) else []
            metrics["facts_extracted"] = len(extracted_list)
            # facts_passed_confidence /
            # rejected_low_confidence 真实的置信-过滤器站点内有人口
            # _apply_updates,因此公尺跟踪实际的过滤器而不是这里的再生拷贝。
        if getattr(type(self._storage), "apply_changes", None) is not MemoryStorage.apply_changes:
            for attempt in range(3):
                capacity_decisions: list[tuple[FactEvictionDecision, FactEvictionDecision | None]] = []
                # 深复制到原地突变前， 失败的行为无
                # 法损坏缓存快照。 在明显的冲突上，
                # 完整提取结果重新应用到新文档中 ;
                # 其三相/相合/相合/相去甚远的决定是
                # 一目了然的，绝不能像断开的点来重现。
                updated_memory = self._apply_updates(
                    copy.deepcopy(current_memory),
                    update_data,
                    thread_id,
                    metrics=metrics,
                    signals=signals,
                    agent_name=agent_name,
                    user_id=user_id,
                    capacity_decisions=capacity_decisions,
                )
                current_by_id = {str(fact.get("id")): fact for fact in current_memory.get("facts", [])}
                updated_by_id = {str(fact.get("id")): fact for fact in updated_memory.get("facts", [])}
                change_set = {
                    "upserts": [copy.deepcopy(fact) for fact_id, fact in updated_by_id.items() if current_by_id.get(fact_id) != fact],
                    "upsertRevisions": {fact_id: (int(current_by_id[fact_id].get("revision") or 1) if fact_id in current_by_id else None) for fact_id, fact in updated_by_id.items() if current_by_id.get(fact_id) != fact},
                    "deletes": [fact_id for fact_id in current_by_id if fact_id not in updated_by_id],
                    "deleteRevisions": {fact_id: int(current_by_id[fact_id].get("revision") or 1) for fact_id in current_by_id if fact_id not in updated_by_id},
                }
                summaries_changed = updated_memory.get("user", {}) != current_memory.get("user", {}) or updated_memory.get("history", {}) != current_memory.get("history", {})
                if summaries_changed:
                    change_set["summaries"] = {
                        "user": copy.deepcopy(updated_memory.get("user", {})),
                        "history": copy.deepcopy(updated_memory.get("history", {})),
                    }
                try:
                    self._storage.apply_changes(
                        change_set,
                        agent_name=agent_name,
                        user_id=user_id,
                        expected_manifest_revision=int(current_memory.get("revision") or 0),
                    )
                    for decision, shadow_decision in capacity_decisions:
                        self._record_capacity_decision(
                            decision,
                            shadow_decision,
                            agent_name=agent_name,
                            user_id=user_id,
                        )
                    return True
                except MemoryManifestRevisionConflict:
                    if attempt == 2:
                        raise
                    current_memory = self.reload_memory_data(agent_name, user_id=user_id)
                    logger.info("Retrying extracted memory update from a fresh snapshot after a revision conflict")
            raise AssertionError("bounded extracted-update retry did not return or raise")
        # 深复制在位突变前， 因此后续保存( )
        # 失败不能损坏仍然被标记的原始对象引用。
        capacity_decisions = []
        updated_memory = self._apply_updates(
            copy.deepcopy(current_memory),
            update_data,
            thread_id,
            metrics=metrics,
            signals=signals,
            agent_name=agent_name,
            user_id=user_id,
            capacity_decisions=capacity_decisions,
        )
        saved = self._storage.save(
            updated_memory,
            agent_name,
            user_id=user_id,
            expected_revision=int(current_memory.get("revision") or 0),
        )
        if saved:
            for decision, shadow_decision in capacity_decisions:
                self._record_capacity_decision(
                    decision,
                    shadow_decision,
                    agent_name=agent_name,
                    user_id=user_id,
                )
        return saved

    async def aupdate_memory(
        self,
        messages: list[Any],
        thread_id: str | None = None,
        agent_name: str | None = None,
        signals: frozenset[str] = frozenset(),
        user_id: str | None = None,
        trace_id: str | None = None,
        *,
        bypass_watermark: bool = False,
        judge: bool = True,
    ) -> bool:
        """Update memory asynchronously by delegating to the sync path.

        Uses ``asyncio.to_thread`` to run the *sync* ``model.invoke()`` path
        in a worker thread so no second event loop is created and the
        langchain async httpx client pool (shared with the lead agent) is
        never touched.  This eliminates the cross-loop connection-reuse bug
        described in issue #2615.
        """
        return await asyncio.to_thread(
            self._do_update_memory_sync,
            messages=messages,
            thread_id=thread_id,
            agent_name=agent_name,
            signals=signals,
            user_id=user_id,
            trace_id=trace_id,
            bypass_watermark=bypass_watermark,
            judge=judge,
        )

    def _do_update_memory_sync(
        self,
        messages: list[Any],
        thread_id: str | None = None,
        agent_name: str | None = None,
        signals: frozenset[str] = frozenset(),
        user_id: str | None = None,
        trace_id: str | None = None,
        *,
        bypass_watermark: bool = False,
        judge: bool = True,
    ) -> bool:
        """Pure-sync memory update; bind ``trace_id`` into the request-trace
        ContextVar for the worker thread, then delegate to the impl.

        The update runs on a Timer / executor thread with no request ContextVar
        inheritance, so log records emitted here would otherwise lose the
        request trace id (it only reached the pre-LLM-call tracing hook before). The
        host-injected ``trace_context_manager`` hook (``None`` when DeerMem runs
        standalone, outside the deer-flow factory) binds ``trace_id`` for the
        duration of the call and restores the prior binding on exit. A ``None``
        trace_id leaves the ContextVar untouched (no fabricated id).
        """
        cm = self._config.trace_context_manager
        if cm is not None and trace_id is not None:
            with cm(trace_id):
                return self._do_update_memory_sync_impl(
                    messages=messages,
                    thread_id=thread_id,
                    agent_name=agent_name,
                    signals=signals,
                    user_id=user_id,
                    trace_id=trace_id,
                    bypass_watermark=bypass_watermark,
                    judge=judge,
                )
        return self._do_update_memory_sync_impl(
            messages=messages,
            thread_id=thread_id,
            agent_name=agent_name,
            signals=signals,
            user_id=user_id,
            trace_id=trace_id,
            bypass_watermark=bypass_watermark,
            judge=judge,
        )

    def _watermark_get(self, key: tuple[str | None, str | None, str | None]) -> tuple[str, ...] | None:
        """Return the watermark for ``key``, marking it most-recently-used.

        Uses key presence (not value truthiness) so a stored ``None`` identity
        still counts as a live entry for LRU ordering.
        """
        if key not in self._watermarks:
            return None
        self._watermarks.move_to_end(key)
        return self._watermarks[key]

    def _watermark_set(
        self,
        key: tuple[str | None, str | None, str | None],
        value: tuple[str, ...] | None,
    ) -> None:
        """Store ``value`` for ``key``, evicting the least-recently-used entry
        when the bounded LRU cache exceeds ``config.watermark_max_keys``, and
        write a real identity through to the storage sidecar.

        A dropped key is safe: the next turn for that thread finds no watermark
        and re-extracts one batch. ``0`` = unbounded (no eviction).
        """
        self._watermarks[key] = value
        self._watermarks.move_to_end(key)
        cap = self._config.watermark_max_keys
        if cap > 0 and len(self._watermarks) > cap:
            self._watermarks.popitem(last=False)
        self._store_persisted_watermark(key, value)

    @staticmethod
    def _persisted_watermark_scope(key: tuple[str | None, str | None, str | None]) -> tuple[str, str | None, str] | None:
        """Return ``(thread_id, user_id, agent_name)`` when ``key`` can be
        persisted; the sidecar is per agent and keyed by thread id."""
        thread_id, user_id, agent_name = key
        if not isinstance(thread_id, str) or not thread_id or agent_name is None:
            return None
        return thread_id, user_id, agent_name

    def _load_persisted_watermark(self, key: tuple[str | None, str | None, str | None]) -> tuple[str, ...] | None:
        """Read ``key``'s watermark from the storage sidecar.

        ``None`` when the storage keeps none or the read fails: the sidecar is
        best-effort, so the in-process cache then decides alone.
        """
        scope = self._persisted_watermark_scope(key)
        getter = getattr(self._storage, "get_extraction_watermark", None)
        if scope is None or getter is None:
            return None
        thread_id, user_id, agent_name = scope
        try:
            value = getter(thread_id, agent_name=agent_name, user_id=user_id)
        except Exception:
            logger.warning("Failed to read the persisted memory watermark (thread=%s)", thread_id, exc_info=True)
            return None
        if isinstance(value, list | tuple) and value and all(isinstance(part, str) for part in value):
            return tuple(value)
        return None

    def _store_persisted_watermark(
        self,
        key: tuple[str | None, str | None, str | None],
        value: tuple[str, ...] | None,
    ) -> None:
        """Write ``key``'s watermark to the storage sidecar, best-effort.

        A ``None`` identity (the last message has neither id nor text) is not
        written: the persisted entry, possibly advanced by a peer, still marks
        an extracted prefix, and the furthest-of-both read keeps using it.
        A failure is logged and leaves the in-process cache authoritative for
        this process; the extraction it follows has already been persisted, so
        it must not turn into a failed update.
        """
        scope = self._persisted_watermark_scope(key)
        setter = getattr(self._storage, "set_extraction_watermark", None)
        if value is None or scope is None or setter is None:
            return
        thread_id, user_id, agent_name = scope
        try:
            setter(thread_id, list(value), agent_name=agent_name, user_id=user_id)
        except Exception:
            logger.warning("Failed to persist the memory watermark (thread=%s)", thread_id, exc_info=True)

    def _feed_after_watermark(
        self,
        watermark_key: tuple[str | None, str | None, str | None],
        messages: list[Any],
    ) -> list[Any]:
        """Return the slice of ``messages`` not yet extracted.

        The watermark stores the identity of the last-extracted message (see
        :func:`_message_identity`). Two copies are consulted: this process's LRU
        entry and the storage sidecar (written by this process, an earlier one,
        or a peer replica sharing the storage root). Each marks a prefix that
        was already extracted, so the feed starts after whichever is found
        furthest along ``messages``; a stale copy therefore costs nothing. If
        neither is present (front removed by summarization, or the first-ever
        extraction for this key) the full list is fed. Re-feeding is safe
        over-extraction -- it never skips a turn, which is the only failure
        direction that would lose facts.
        """
        candidates = {self._watermark_get(watermark_key), self._load_persisted_watermark(watermark_key)} - {None}
        if not candidates:
            return messages
        identities = [_message_identity(msg) for msg in messages]
        start = 0
        for last_id in candidates:
            if last_id in identities:
                start = max(start, identities.index(last_id) + 1)
        return messages[start:]

    def _do_update_memory_sync_impl(
        self,
        messages: list[Any],
        thread_id: str | None = None,
        agent_name: str | None = None,
        signals: frozenset[str] = frozenset(),
        user_id: str | None = None,
        trace_id: str | None = None,
        *,
        bypass_watermark: bool = False,
        judge: bool = True,
    ) -> bool:
        """Pure-sync memory update using ``model.invoke()``.

        Uses the *sync* LLM call path so no event loop is created.  This
        guarantees that the langchain provider's globally cached async
        httpx ``AsyncClient`` / connection pool (the one shared with the
        lead agent) is never touched - no cross-loop connection reuse is
        possible.

        Watermark: the middleware passes the full conversation each turn, so
        without skipping already-extracted turns every update re-feeds old
        messages. The watermark stores the identity of the last-extracted
        message (content/id based, cached in-process and persisted per agent
        by the storage) so it stays correct when summarization removes the
        conversation front and survives a restart or a move to a peer replica
        (see :meth:`_feed_after_watermark`). ``bypass_watermark`` is set by the
        emergency (summarization) flush path: the subset it carries is a one-shot
        "extract before removal" snapshot, so it is fed in full and does not
        read or advance the conversation watermark (advancing it from the
        subset's own length would regress the watermark and skip un-extracted
        tail turns on the next normal feed).
        """
        metrics: dict[str, Any] = {}
        response: Any = None
        model_name: str | None = None
        success = False
        attempted = False
        try:
            watermark_key = (thread_id, user_id, agent_name)
            if bypass_watermark:
                # 紧急冲出: 全部取出带载子集。
                feed_messages = messages
            else:
                feed_messages = self._feed_after_watermark(watermark_key, messages)
            if not feed_messages:
                logger.debug("Memory update skipped: no new messages since watermark (thread=%s)", thread_id)
                return True
            # 水印后馈送上的再被检测到的信号，因此提取提示只
            # 会让 LLM 的参考值变为实际所见。 录取时
            # 间 ``signals`` (在 DeerMem
            # 的完整交谈中被检测出)已经达到了目的背压。
            # 提示是一个软的下调， 不得将水印排除在外。
            feed_signals = detect_signals(feed_messages, patterns_dir=self._config.patterns_dir)
            # 法官 L3 的否决读取了整批，而不是提示窗口:跳
            # 过会消耗这里所输入的每一个转折(它推进了水印),
            # 因此在批次中任何地方都有一个明确的信号必须避免该批
            # 次的判断。上面的提取提示会保留默认的6个消息窗口
            # — — 近代转折时的提示点，即批次的否决答案。
            batch_signals = detect_signals(feed_messages, patterns_dir=self._config.patterns_dir, window=None)
            batch_text = format_conversation_for_update(feed_messages)
            # 记忆法官(当主机注入一个)跑到这里:仍然在转弯道上，在
            # 任何 LLM 呼叫之前，完全按照提取器所看到的案文—
            # —没有第二次截取。 ``judge=False`` (
            # 关闭排出道)和 ``None`` 一钩都使批量未判断。
            verdict = self._judge_batch(
                self._config.judge if judge else None,
                batch_text=batch_text,
                signals=frozenset(batch_signals),
                thread_id=thread_id,
                agent_name=agent_name,
                user_id=user_id,
                trace_id=trace_id,
                bypass_watermark=bypass_watermark,
                message_count=len(feed_messages),
            )
            verdict_payload = getattr(verdict, "payload", None)
            if isinstance(verdict_payload, dict):
                metrics.update({key: value for key, value in verdict_payload.items() if value is not None})
            if getattr(verdict, "skip", False):
                # 预选屏幕决定这批不值得调用: 消耗它并推进
                # 水印( 没有其他的运行 — 没有快速、 没
                # 有引用、 没有应用 )。 推进是节省真实
                # 的。 离开水印会在每个转弯时重新判断一个更
                # 长的批次， 并且摘要键缓存永远不会被击中。
                if not bypass_watermark:
                    self._watermark_set(watermark_key, _message_identity(messages[-1]))
                success = True
                # 法官的记录是这批唯一可追踪的，所以尽管没有 LLM 的呼
                # 叫发生了(最后的被挡住的大门读了这面旗帜),还是发出它。
                attempted = True
                logger.info("Memory extraction skipped by the pre-screen (thread=%s)", thread_id)
                return True
            model_hints = getattr(verdict, "hints", None)
            prepared = self._prepare_update_prompt(
                messages=feed_messages,
                agent_name=agent_name,
                # 提示文本取下结合(定型+模型提示);
                # 下面的加固证据门仍然只读取定型集，因此
                # 模型判断永远无法确认一个事实 S4.
                signals=frozenset(feed_signals) | (model_hints if isinstance(model_hints, frozenset) else frozenset()),
                user_id=user_id,
                conversation_text=batch_text,
            )
            if prepared is None:
                return False

            current_memory, prompt = prepared
            model_name = self._config.model.model
            model = self._llm
            if model is None:
                raise RuntimeError("DeerMem memory update requested but no LLM is configured (set memory.backend_config.model in config).")
            invoke_config: dict[str, Any] = {"run_name": "memory_agent"}
            # 前- LLM -呼叫可观察钩 e.g. langfuse:在呼叫前将微量元数据合并为
            # invoke_config,这样一来，微量子在 LLM 边界上发出一个横跨。 None
            # =没有追踪(langfuse not hard-required). subsumes
            # the or backend_config. tracing_callback.
            if self._callbacks is not None:
                self._callbacks.on_memory_llm_call(
                    invoke_config,
                    thread_id=thread_id,
                    user_id=user_id,
                    trace_id=trace_id,
                    model_name=model_name,
                )
            logger.info("Invoking memory-update LLM (thread=%s trace_id=%s)", thread_id, trace_id)
            attempted = True
            started = time.monotonic()
            try:
                response = model.invoke(prompt, config=invoke_config)
            # 故意比 `Exception` 要宽，所以提供
            # 方呼叫的终端路径都无法观察。这是 NOT 关
            # 于取消代理:这一整个方法运行在工人线程(防抖计
            # 时器或执行器 `update_memory`
            # 卸载)上，取消等待方从不中断运行线程，因此,
            # `CancelledError` 报告无论从哪条
            # 路来说都没有任何代价——下面的钩子是非阻塞的提交。
            except BaseException as exc:
                self._notify_llm_result(
                    invoke_config,
                    prompt=prompt,
                    response=None,
                    error=exc,
                    started=started,
                    model_name=model_name,
                )
                raise
            self._notify_llm_result(
                invoke_config,
                prompt=prompt,
                response=response,
                error=None,
                started=started,
                model_name=model_name,
            )
            success = self._finalize_update(
                current_memory=current_memory,
                response_content=response.content,
                thread_id=thread_id,
                agent_name=agent_name,
                user_id=user_id,
                metrics=metrics,
                signals=frozenset(feed_signals),
            )
            if success and not bypass_watermark:
                # 将水印提前到最后一个被发送的信件( 种子是
                # 后缀， 所以这是信件 【-1】。 紧急时跳过
                # path -- the subset's last message is older than the
                # 对话的最新消息，所以从中前进会倒退。
                self._watermark_set(watermark_key, _message_identity(messages[-1]))
            return success
        except json.JSONDecodeError as e:
            logger.warning("Failed to parse LLM response for memory update: %s", e)
            return False
        except Exception as e:
            logger.exception("Memory update failed: %s", e)
            return False
        finally:
            # 即使_finalize_update(或引用)
            # 提出时,Emit 度量衡也会出现例外的失败(
            # parse errors,重试后存储错误),而
            # 不是只看到幸福路径。预操作的早期返回(没有新
            # 消息，空谈，没有模型)不会发出，匹配前作行为。
            if attempted:
                if not success:
                    # 无法提取的操作没有持续，所以不能公布应用
                    # 程序站台。评估脚本甚至可以在
                    # ``success=False`` 上(它被视作
                    # 结果，而不是审查失败)给一个当前计数器
                    # 评分，它将将被拒绝的承诺登记为遗漏记忆。
                    # ——诚实阅读(持久性-默特克合同).
                    metrics.pop("mutations_accepted", None)
                self._emit_extraction_metrics(
                    metrics,
                    thread_id=thread_id,
                    user_id=user_id,
                    trace_id=trace_id,
                    model_name=model_name,
                    response=response,
                    success=success,
                )

    def _notify_llm_result(
        self,
        invoke_config: dict[str, Any],
        *,
        prompt: Any,
        response: Any,
        error: BaseException | None,
        started: float,
        model_name: str | None,
    ) -> None:
        """Fire the optional host result hook without affecting the update."""
        if self._callbacks is None:
            return
        hook = getattr(self._callbacks, "on_memory_llm_result", None)
        if hook is None:
            return
        try:
            hook(
                invoke_config,
                prompt=prompt,
                response=response,
                error=error,
                duration_ms=(time.monotonic() - started) * 1000,
                model_name=model_name,
            )
        except Exception:
            # 只有钩子本身的故障是非致命的。 `SystemExit`
            # / `KeyboardInterrupt`
            # 意味着这个过程正在下降，决不能被可观察路径所吞噬。
            logger.warning("Memory LLM result hook failed (non-fatal)", exc_info=True)

    def update_memory(
        self,
        messages: list[Any],
        thread_id: str | None = None,
        agent_name: str | None = None,
        signals: frozenset[str] = frozenset(),
        user_id: str | None = None,
        trace_id: str | None = None,
        *,
        bypass_watermark: bool = False,
        judge: bool = True,
    ) -> bool:
        """Synchronously update memory using the sync LLM path.

        Uses ``model.invoke()`` (sync HTTP) which operates on a completely
        separate connection pool from the async ``AsyncClient`` shared by
        the lead agent.  This eliminates the cross-loop connection-reuse
        bug described in issue #2615.

        ``judge=False`` forbids this batch from being judged by the injected
        memory judge (the shutdown-drain path sets it: the drain budget belongs
        to persistence, not to a cost optimization).

        When called from within a running event loop (e.g. from a LangGraph
        node), the blocking sync call is offloaded to a thread pool so the
        caller's loop is not blocked.

        Args:
            messages: List of conversation messages.
            thread_id: Optional thread ID for tracking source.
            agent_name: If provided, updates per-agent memory. If None, updates global memory.
            signals: Signal classes detected in the conversation (correction /
                reinforcement / preference / ...), used as extraction hints.
            user_id: If provided, scopes memory to a specific user.

        Returns:
            True if the update persisted. False on any failure (no content,
            unparseable response, LLM error); failures are swallowed (best-effort)
            -- a failed update is re-fed on the next conversation turn because the
            watermark does not advance on failure.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None and loop.is_running():
            try:
                future = _SYNC_MEMORY_UPDATER_EXECUTOR.submit(
                    self._do_update_memory_sync,
                    messages=messages,
                    thread_id=thread_id,
                    agent_name=agent_name,
                    signals=signals,
                    user_id=user_id,
                    trace_id=trace_id,
                    bypass_watermark=bypass_watermark,
                    judge=judge,
                )
                return future.result()
            except Exception:
                logger.exception("Failed to offload memory update to executor")
                return False

        return self._do_update_memory_sync(
            messages=messages,
            thread_id=thread_id,
            agent_name=agent_name,
            signals=signals,
            user_id=user_id,
            trace_id=trace_id,
            bypass_watermark=bypass_watermark,
            judge=judge,
        )

    def _apply_updates(
        self,
        current_memory: dict[str, Any],
        update_data: dict[str, Any],
        thread_id: str | None = None,
        *,
        metrics: dict[str, Any] | None = None,
        signals: frozenset[str] = frozenset(),
        agent_name: str | None = None,
        user_id: str | None = None,
        capacity_decisions: list[tuple[FactEvictionDecision, FactEvictionDecision | None]] | None = None,
    ) -> dict[str, Any]:
        """Apply LLM-generated updates to memory.

        Args:
            current_memory: Current memory data.
            update_data: Updates from LLM.
            thread_id: Optional thread ID for tracking.
            metrics: Optional observability dict. When provided, populated with
                confidence and scope-gate counters counted at their real filter
                sites, so observability cannot drift from actual acceptance.

        Returns:
            Updated memory data.
        """
        config = self._config
        now = utc_now_iso_z()
        # 实际落地的变相，在真实应用站点计算。新
        # 事实只有在能力执行(和任何合并通行证)结
        # 束后才会算，而不是在附件。这是预屏的"
        # 价值记忆"信号:一个唯一效果是简要重写的
        # 批次计为零，所以一个跳出它不是错的记忆
        # (预选设计§5).
        mutations_accepted = 0
        scope_gate_rejections: dict[str, dict[str, int]] = {
            "facts": {"missing": 0, "scope": 0, "durability": 0, "authority": 0},
            "summaries": {"missing": 0, "scope": 0, "authority": 0},
            "removals": {"missing": 0, "scope": 0, "replacement": 0},
            "consolidations": {"missing": 0, "scope": 0, "durability": 0, "authority": 0},
        }

        def reject_by_scope_gate(kind: str, reason: str) -> None:
            scope_gate_rejections[kind][reason] += 1

        # 明确确认与提取重复不同。 确定性门是批
        # 量级的: 它只证明过去六条被过滤的信息
        # 中的人文信息符合强化模式。 LLM 仍然
        # 负责将该信号绑定在现有的ID上， 其必
        # 须使用用户扫描， 并带有非空心的理由。
        tracks_hybrid_signals = config.fact_eviction_policy == EVICTION_POLICY_HYBRID_V1 or config.fact_eviction_shadow_enabled
        if tracks_hybrid_signals and "reinforcement" in signals:
            reinforced_ids = {
                entry["id"]
                for entry in update_data.get("factsToReinforce", [])
                if isinstance(entry, dict) and entry.get("scope") == "user" and isinstance(entry.get("reason"), str) and entry["reason"].strip() and isinstance(entry.get("id"), str)
            }
            # 只有实际存在的id才能被确认。 不
            # 存在的目标改变不了什么，所以计数它会
            # 报告一个从未登陆过的被接受的突变(
            # 预屏评价将计数器读作"价值记忆").
            reinforced_ids &= {fact.get("id") for fact in current_memory.get("facts", []) if isinstance(fact, dict)}
            if reinforced_ids:
                current_memory["facts"] = [
                    {
                        **fact,
                        "lastConfirmedAt": now,
                        "confirmationCount": _next_confirmation_count(fact),
                    }
                    if isinstance(fact, dict) and fact.get("id") in reinforced_ids
                    else fact
                    for fact in current_memory.get("facts", [])
                ]
                mutations_accepted += len(reinforced_ids)

        # 更新用户部分
        user_updates = update_data.get("user", {})
        for section in ["workContext", "personalContext", "topOfMind", "cognitiveStyle"]:
            section_data = user_updates.get(section, {})
            if not isinstance(section_data, dict) or not section_data.get("shouldUpdate") or not section_data.get("summary"):
                continue
            rejection_reason = _summary_scope_gate_reason(section_data)
            if rejection_reason is not None:
                reject_by_scope_gate("summaries", rejection_reason)
            else:
                current_memory["user"][section] = {
                    "summary": section_data["summary"],
                    "updatedAt": now,
                }

        # 更新历史部分
        history_updates = update_data.get("history", {})
        for section in ["recentMonths", "earlierContext", "longTermBackground"]:
            section_data = history_updates.get(section, {})
            if not isinstance(section_data, dict) or not section_data.get("shouldUpdate") or not section_data.get("summary"):
                continue
            rejection_reason = _summary_scope_gate_reason(section_data)
            if rejection_reason is not None:
                reject_by_scope_gate("summaries", rejection_reason)
            else:
                current_memory["history"][section] = {
                    "summary": section_data["summary"],
                    "updatedAt": now,
                }

        # ── 过期记忆审核处理移除与延长有效期 ──
        # 两种操作共用一次候选集校验和同一份
        # candidate_ids。proposed_remove_ids
        # 在子块外保存，覆盖模型建议移除
        # 的全部事实，包括本轮受数量限制而未执行的建议。
        # 即使帽子没有了，也绝不能无声地延长。
        stale_removals = update_data.get("staleFactsToRemove", [])
        stale_extensions = update_data.get("staleFactsToExtend", [])
        has_staleness_ops = (isinstance(stale_removals, list) and stale_removals) or (isinstance(stale_extensions, list) and stale_extensions)
        if has_staleness_ops:
            # 决定性的守护者:与实际的固态候选人相交，这样
            # LLM 的滑倒就使得一个受保护的类别或非年
            # 龄的事实id被默默地拒绝。 运行时无条件，应用
            # 层的保护独立于 staleness_review_enabled
            # 旗下模式行为 AND。
            # id字段之前的事实:一个没有“id”的年老、不受保护的
            # 事实是一个有效的固态候选，但又没有可以相交叉的ID,所以，
            # 不要在这里提起 KeyError,而不要在这里提出。
            candidate_ids = {f["id"] for f in _select_stale_candidates(current_memory, config) if f.get("id") is not None}

            # ── 移除 ──
            proposed_remove_ids: set[str] = set()
            if isinstance(stale_removals, list) and stale_removals:
                proposed_remove_ids = {entry["id"] for entry in stale_removals if isinstance(entry, dict) and "id" in entry}
                stale_ids_to_remove = proposed_remove_ids & candidate_ids

                if not stale_ids_to_remove:
                    stale_removals = []
                else:
                    # 安全性上限: 限制每个周期的最大固
                    # 态清除。 当 LLM 返回超过上
                    # 限时， 只保留最小的自信条目到上限，
                    # 所以最有疑问的事实将被先删除。
                    max_stale = config.staleness_max_removals_per_cycle
                    if len(stale_ids_to_remove) > max_stale:
                        stale_facts = [f for f in current_memory.get("facts", []) if f.get("id") in stale_ids_to_remove]
                        stale_facts.sort(key=_coerce_source_confidence)
                        stale_ids_to_remove = {f["id"] for f in stale_facts[:max_stale]}

                    current_memory["facts"] = [f for f in current_memory.get("facts", []) if f.get("id") not in stale_ids_to_remove]

                # 可观察性日志清除
                for entry in stale_removals:
                    if isinstance(entry, dict) and entry.get("id") in stale_ids_to_remove:
                        logger.info(
                            "Staleness review removed fact %s: %s",
                            entry["id"],
                            entry.get("reason", "no reason provided"),
                        )

            # · 寿命延长 · 调整 expected_valid_days
            # 事实和争论 LLM 选择保留。
            # 符合资格的事实是，被否决的候选人是: LLM 已经 NOT 提议
            # 删除 - 包括仅因每周期上限阻止删除而幸存的窗口。新窗口为分钟
            # ( 分钟)days_since + extend_by_days,
            # staleness_max_extension_days).
            # 延长使用绝对上限，而不是设定时间乘数上
            # 限:它们是有意的审查决定，必须能够超
            # 越原设定上限推进窗口，但绝对约束可以防
            # 止时间delta溢出和 LLM 误射。
            if isinstance(stale_extensions, list) and stale_extensions:
                # 不包括所有 LLM -拟议的清除量，而不仅仅是被压缩的
                # 一套，因此，一个上限-存活的拟议清除量事实从未被扩大。
                extendable_ids = candidate_ids - proposed_remove_ids
                ext_by_id = {e["id"]: e for e in stale_extensions if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] in extendable_ids}
                if ext_by_id:
                    now_utc = datetime.now(UTC)
                    max_ext = config.staleness_max_extension_days
                    updated_facts: list[dict[str, Any]] = []
                    for fact in current_memory.get("facts", []):
                        fid = fact.get("id")
                        ext = ext_by_id.get(fid) if fid else None
                        if ext is not None:
                            extend_by = ext.get("extend_by_days")
                            if isinstance(extend_by, (int, float)) and not isinstance(extend_by, bool):
                                extend_by_int = int(extend_by)  # 守卫前先胁迫
                                if extend_by_int > 0:
                                    created = _parse_fact_datetime(fact.get("createdAt", ""))
                                    if created is None:
                                        # 无法获取:_select_stale_candidates
                                        # 已经排除了不可获取的事实 createdAt。
                                        updated_facts.append(fact)
                                        continue
                                    days_since = int((now_utc - created).total_seconds() // 86400)
                                    new_evd = min(days_since + extend_by_int, max_ext)
                                    fact = {**fact, "expected_valid_days": new_evd}
                                    logger.info(
                                        "Staleness review extended fact %s by %d days (new expected_valid_days: %d): %s",
                                        fid,
                                        extend_by_int,
                                        new_evd,
                                        ext.get("reason", "no reason provided"),
                                    )
                        updated_facts.append(fact)
                    current_memory["facts"] = updated_facts

        # 添加新事实
        existing_fact_keys = {fact_key for fact_key in (_fact_content_key(fact.get("content")) for fact in current_memory.get("facts", [])) if fact_key is not None}
        new_facts = update_data.get("newFacts", [])
        # 创建时间-寿命上限与下面的合并路径共享，因
        # 此两个事实创建站点在一个地方适用相同的约束。
        creation_cap = int(config.staleness_age_days * config.staleness_max_lifetime_multiplier)
        # 两种独立的接受过滤器都制约着新的事实:定能范
        # 围门和这个信任阈值。每个都在其过滤器的站点内计
        # 算，因此它所报过滤器上的任何度量都不能漂移:
        # ``facts_passed_confidence``
        # 即使瞄准门拒绝，也算入出入限通行
        # 证，而瞄准门反递增，无论信任检查是否通过。重复
        # /空/超封度超过门槛的事实在这里仍然被计算在
        # 内——衡量标准是一个入限信号(主机的拒绝率)
        # 警告显示器过滤信心，而不是解
        # 禁/超高盖),而不是持续实数。
        passed_threshold = 0
        replacement_fact_keys: dict[int, str] = {}
        # 由此证书所附加的事实身份。 只有幸存
        # 到最终事实集(参见标准块)时，它们才算
        # 作可接受的变异:能力执法可以立即驱逐
        # 一个，而后期的合并可以消耗一个作为源。
        added_fact_ids: list[str] = []
        # 现有事实 ID 几乎重复的合并实际上已经改变( 信
        # 心的提高 )。 在同一生存规则下计算: 不可合并(
        # 提议的信任度不高), 改变不了任何， 也不应该数。
        changed_merge_ids: set[str] = set()
        # 遗留的id-less facts不能与id相匹配，所以它
        # 们被对象身份所跟踪。被编辑的记忆中目标dicts活下来。
        changed_merge_facts: dict[int, dict[str, Any]] = {}
        # 更正必须保留其拟议内容，而不是继承更古
        # 老的句子，并避免强化任何拟议去除目标，
        # 包括候选人警卫或上限所保留的陈旧目标。
        # 这只排除了去除匹配。去除验证仍然在下面。
        removal_proposals = [removal for key in ("factsToRemove", "staleFactsToRemove") for removal in (update_data.get(key) if isinstance(update_data.get(key), list) else []) if isinstance(removal, dict)]
        removal_target_ids = {removal["id"] for removal in removal_proposals if isinstance(removal.get("id"), str)}
        replacement_indices = {index for removal in removal_proposals if isinstance(index := removal.get("replacementFactIndex"), int) and not isinstance(index, bool) and index >= 0}
        for fact_index, fact in enumerate(new_facts):
            confidence = fact.get("confidence", 0.5)
            if confidence >= config.fact_confidence_threshold:
                passed_threshold += 1
            rejection_reason = _fact_scope_gate_reason(fact)
            if rejection_reason is not None:
                reject_by_scope_gate("facts", rejection_reason)
                continue
            if confidence < config.fact_confidence_threshold:
                continue
            raw_content = fact.get("content", "")
            if not isinstance(raw_content, str):
                continue
            normalized_content = raw_content.strip()
            fact_key = _fact_content_key(normalized_content)
            if fact_key is None:
                # 空/ 白空只包含内容: 跳过它与上面
                # 的非弦守护者一样， 而不是附加一个
                # 违反非空- 内容的不变量的空白事实。
                continue
            # 记住每个符合条件的替换对象的内容密钥， 即使
            # 它已经存在。 双切删除只有在后切换时才安全。
            # 记忆包含此内容的下方为 ID 目标之外。
            replacement_fact_keys[fact_index] = fact_key
            if fact_key in existing_fact_keys:
                continue

            # 笔记侧近复制门(问题#5252:一个拟议中的新事
            # 实，即将一个同一类事实的原词拼写成一个同一类的事实，
            # 而不是附加在后面。 现有的id/content/
            # createdAt 仍然具有权威性。来源只是遵
            # 循信心的增强，而从来不是未经证实的低信心的重述。
            if config.fact_dedup_enabled and fact_index not in replacement_indices:
                merge_target = _find_dedup_merge_target(
                    normalized_content,
                    fact.get("category", "context"),
                    [candidate for candidate in current_memory.get("facts", []) if candidate.get("id") not in removal_target_ids],
                    threshold=config.fact_dedup_similarity_threshold,
                )
                if merge_target is not None:
                    try:
                        existing_confidence = float(merge_target.get("confidence"))
                        if not math.isfinite(existing_confidence):
                            raise ValueError
                    except (TypeError, ValueError):
                        existing_confidence = 0.0
                    if confidence > existing_confidence:
                        merge_target["confidence"] = confidence
                        merge_target["source"] = thread_id or "unknown"
                        # 这种合并持续了对现有事实的改变，因此它
                        # 也是一个变异的结果——但只有我们知道目标
                        # 存活下来(下面的计数检查最终的设定).
                        merge_target_id = merge_target.get("id")
                        if isinstance(merge_target_id, str):
                            changed_merge_ids.add(merge_target_id)
                        else:
                            changed_merge_facts[id(merge_target)] = merge_target
                    if metrics is not None:
                        metrics["facts_merged_dedup"] = metrics.get("facts_merged_dedup", 0) + 1
                    # 新提案还没有持久 ID,记录其批量索
                    # 引，而不是个人事实文本。这是一份拟议书
                    # 写，而不是关于持久性已经成功的宣称。
                    logger.info(
                        "Near-duplicate fact merge proposed: target_id=%s proposal_index=%d confidence_raised=%s",
                        merge_target.get("id"),
                        fact_index,
                        confidence > existing_confidence,
                    )
                    continue

            fact_entry = {
                "id": f"fact_{uuid.uuid4().hex[:8]}",
                "content": normalized_content,
                "category": fact.get("category", "context"),
                "confidence": confidence,
                "createdAt": now,
                "source": thread_id or "unknown",
            }
            source_error = fact.get("sourceError")
            if isinstance(source_error, str):
                normalized_source_error = source_error.strip()
                if normalized_source_error:
                    fact_entry["sourceError"] = normalized_source_error
            evd = _read_expected_valid_days(fact)
            if evd is not None:
                # 应用创建时间上限， 因此 LLM 无法指定无限
                # 期地推迟 Staleness 重审的无限制寿命。
                # 延长 staleFactsToExtend 通过自己的上限
                # staleness_max_extension_days 绕过这一
                # 上限，因为它们代表的是有意的审查决定，而不是不加控制的初始任务。
                fact_entry["expected_valid_days"] = min(evd, creation_cap)
            current_memory["facts"].append(fact_entry)
            existing_fact_keys.add(fact_key)
            added_fact_ids.append(fact_entry["id"])

        # 使用来自单独的侧车服务，因此，
        # 仅仅因为查询提醒了它们，就永
        # 远不要重写空洞的事实时间戳。
        current_memory["facts"], capacity_decision, shadow_decision = self._select_for_capacity(
            current_memory["facts"],
            agent_name=agent_name,
            user_id=user_id,
        )
        if capacity_decision is not None and capacity_decisions is not None:
            capacity_decisions.append((capacity_decision, shadow_decision))

        # 只有在替换既通过闸门又幸存了去除
        # /切换后，才会删除相矛盾的事实。
        # 任务本地矛盾不能删除用户记忆，失败
        # 的对接替换不能降解为只删除更新。
        fact_ids_to_remove: set[str] = set()
        for removal in update_data.get("factsToRemove", []):
            if not isinstance(removal, dict):
                reject_by_scope_gate("removals", "missing")
                continue
            rejection_reason = _removal_scope_gate_reason(removal)
            if rejection_reason is not None:
                reject_by_scope_gate("removals", rejection_reason)
                continue
            fact_id = removal.get("id")
            if not isinstance(fact_id, str) or not fact_id:
                reject_by_scope_gate("removals", "missing")
                continue
            if "replacementFactIndex" in removal:
                replacement_index = removal.get("replacementFactIndex")
                if not isinstance(replacement_index, int) or isinstance(replacement_index, bool) or replacement_index < 0:
                    reject_by_scope_gate("removals", "replacement")
                    continue
                replacement_key = replacement_fact_keys.get(replacement_index)
                if replacement_key is None or not any(fact.get("id") != fact_id and _fact_content_key(fact.get("content")) == replacement_key for fact in current_memory.get("facts", [])):
                    reject_by_scope_gate("removals", "replacement")
                    continue
            fact_ids_to_remove.add(fact_id)

        if fact_ids_to_remove:
            # 只计算实际存在的目标:一个范围验证的去
            # 除一个不存在的id不删除任何内容，因此
            # 计数它会报告一个从未上岸的被接受的突变
            # (预屏评价将计数器读作"价值记忆").
            landed_removals = fact_ids_to_remove & {fact.get("id") for fact in current_memory.get("facts", []) if isinstance(fact, dict)}
            if landed_removals:
                current_memory["facts"] = [fact for fact in current_memory.get("facts", []) if fact.get("id") not in landed_removals]
                mutations_accepted += len(landed_removals)

        # ── 记忆合并 ++ 运行于 max_facts
        # 将那些被赶出去的事实剪掉(信心低落，被
        # 高自信推出) newFacts) 缺席
        # fact_index 并被存在守护链条所拒绝 -
        # 防止唯一真正的数据损失情景，即删除来源，但
        # 合并替换本身已经修剪。 因为合并总是消除了
        # \\ 2 的事实， 并增加了 1, 修剪后
        # 运行它不能推动以上总数 max_facts。
        # 应用时特征旗上的门，所以一个配置变
        # 化使得与已防抖更新相竞不会默默地
        # 将操作者打算保持分离的事实相融合。
        if config.consolidation_enabled:
            consolidation_decisions = update_data.get("factsToConsolidate", [])
            if isinstance(consolidation_decisions, list) and consolidation_decisions:
                fact_index = {f.get("id"): f for f in current_memory.get("facts", []) if isinstance(f, dict)}
                max_groups = config.consolidation_max_groups_per_cycle
                max_sources = config.consolidation_max_sources
                # 与 newFacts 路径共享的创建时间-寿命上限:
                # 一个被继承的 expected_valid_days
                # 被夹住，因此长生源的合并不能无限期地推迟第一次审查。
                creation_cap = int(config.staleness_age_days * config.staleness_max_lifetime_multiplier)
                ids_consumed: set[str] = set()
                new_consolidated: list[dict[str, Any]] = []
                merge_count = 0

                # 镜像 Staleness-Pass 守护栏:
                # 构建一套合法允许将 LLM 视为候选人的ID
                # (不包括低于门槛的保护类别和类别)。 任何
                # LLM 提出受保护或不合格事实的滑行 ID 在
                # 此被否决，而不论模式行为如何，与停滞如何相交。
                # _select_stale_candidates,然后应用去除。 Skip id-least
                # facts(它们永远不能成为id-based source set的目标).
                allowed_source_ids = {f["id"] for group in _select_consolidation_candidates(current_memory, config).values() for f in group if f.get("id") is not None}

                # 将所有的决定都进行统计，并计算成功与否，而不是预
                # 先分配，因此，对早期决定的失败进行防范，不能默默
                # 地使后来从所配置的合并预算中产生的决定变得无效。
                for decision in consolidation_decisions:
                    if merge_count >= max_groups:
                        break

                    source_ids = decision.get("sourceIds", [])
                    consolidated = decision.get("consolidated", {})

                    # Guardrail:所有源ID必须在后切入索引中存在，不能被更早
                    # 的合并周期所消耗，而且必须在其中 allowed_source_ids
                    # - 搭建的一组 _select_consolidation_candidates,
                    # 其中不包括
                    # staleness_protected_categories (默认: “ 更正 ” )。 此
                    # 镜像了 Staleness 应用时间检查，并确保明
                    # 确的用户反馈无论模式行为如何，都不会默默地被合并。
                    if any(sid in ids_consumed or sid not in fact_index or sid not in allowed_source_ids for sid in source_ids):
                        continue
                    # 护卫:每组2. max_sources
                    if not (2 <= len(source_ids) <= max_sources):
                        continue

                    content = consolidated.get("content", "")
                    if not isinstance(content, str) or not content.strip():
                        continue
                    rejection_reason = _fact_scope_gate_reason(consolidated)
                    if rejection_reason is not None:
                        reject_by_scope_gate("consolidations", rejection_reason)
                        continue

                    source_confidences = [_coerce_source_confidence(fact_index[sid]) for sid in source_ids]
                    # _coerce_source_confidence已经将每个值夹入[0, 1]
                    # ,因此最大 source_confidences 以合同方式夹入了 1.0。
                    max_source_conf = max(source_confidences)

                    # 使用 LLM 的回置信心， 封顶在源头最大处， 所以合并
                    # 不能增加信任。 粘接到 [0, 1] 首先如此的离线值
                    # e.g. 1. 5) 永远不会漏出， 即使盖子后来放松了。
                    # 当缺失或变形时会掉回 max_source_conf。
                    raw_llm_conf = consolidated.get("confidence")
                    if isinstance(raw_llm_conf, (int, float)) and not isinstance(raw_llm_conf, bool) and math.isfinite(float(raw_llm_conf)):
                        fact_confidence = min(max(0.0, min(float(raw_llm_conf), 1.0)), max_source_conf)
                    else:
                        fact_confidence = max_source_conf

                    # 跳过结果会低于存储阈值的合并 - 相同
                    # 的门适用于 newFacts,所以合并
                    # 永远不会承认正常摄入路径会拒绝的事实。
                    if fact_confidence < config.fact_confidence_threshold:
                        continue

                    # 携带最新的来源 createdAt,因此所
                    # 储存的沉积时钟反映了基础信息的年代，而不是
                    # 合成发生时。 consolidatedAt
                    # 记录了合并的审计时间而未重新设定沉积资格。
                    # 使用_parse_fact_datetime进行相撞安全，时区感知比较:
                    # a 数字 createdAt 将使字符串最大()加高
                    # TypeError,混合的Z/+00:00格式按词典排列错误。
                    _fallback_dt = _parse_fact_datetime(now) or datetime.now(UTC)
                    _source_dts = [_parse_fact_datetime(fact_index[sid].get("createdAt") or "") or _fallback_dt for sid in source_ids]
                    _newest_dt = max(_source_dts)
                    source_created_at = _newest_dt.isoformat().removesuffix("+00:00") + "Z"
                    new_fact: dict[str, Any] = {
                        "id": f"fact_{uuid.uuid4().hex[:8]}",
                        "content": content.strip(),
                        "category": consolidated.get("category", "context"),
                        "confidence": fact_confidence,
                        "createdAt": source_created_at,
                        "consolidatedAt": now,
                        "source": "consolidation",
                        "consolidatedFrom": list(source_ids),
                    }
                    # 任何来源事实的推进门 sourceError,如此校
                    # 正上下文(出了什么问题，为什么),并没有默默地丢失。
                    source_errors = list(dict.fromkeys(e for sid in source_ids if isinstance((e := fact_index[sid].get("sourceError")), str) and e.strip()))
                    if source_errors:
                        new_fact["sourceError"] = "\n".join(source_errors)

                    # 由来源 expected_valid_days 继承，
                    # 因此合并的事实保持了基本信息的生命信号，而不是默
                    # 默地贬低全球 staleness_age_days.
                    # 合并的事实在 EARLIEST 源审查截止日期
                    # createdAt +有效寿命)被重新审查:合并后结合了
                    # 来自每个来源的细节，并具有起伏不定的子细节 e.g.
                    # evd=7) 决不能继承稳定来源的3650天窗口
                    # 并逃避了多年的沉闷审查——沉闷 KEEP /
                    # REMOVE 是唯一重新验证合并事实的途径，因此
                    # 偏向最快的最后期限会更早地重新检查不确定的合并。
                    # 每一个来源都参与，包括没有明确evd的遗留事实:其有效
                    # 寿命是配置的全球范围。 staleness_age_days
                    # (比对) _effective_fact_staleness_age
                    # 读取时间回退),所以遗留来源
                    # 默认的90天窗口并不是被一个长寿的兄弟姐妹默默地吞噬。
                    # 相对于合并事实 createdAt (
                    # 最新来源),一个来源已经超过期限，因此
                    # 产生一个最小的正窗口(审查下一个周期),
                    # 而不是全球回退，否则将推迟逾期的审查。
                    # 被设定时间乘数所覆盖(被热于循环)
                    # ,就像任何新的事实一样，所以
                    # 合并不能无限期地推迟第一次审查。
                    # 计算每个来源的绝对审查期限 createdAt
                    # 年+有效寿命 )。 一个巨大的持续时间
                    # evd可以超过日期算术;_safe_add_days
                    # 返回 None,而源回到全球寿命期
                    # 限——与遗产(no-evd)来源的待遇相同,
                    # 因此，一个不正确的字段不能中止合并。
                    global_age = config.staleness_age_days
                    source_deadlines: list[datetime] = []
                    for sid, dt in zip(source_ids, _source_dts):
                        eff = _effective_fact_staleness_age(fact_index[sid], config)
                        deadline = _safe_add_days(dt, eff)
                        if deadline is None:
                            deadline = _safe_add_days(dt, global_age) or _newest_dt
                        source_deadlines.append(deadline)
                    earliest_deadline = min(source_deadlines)
                    # int total_seconds //
                    # 86400) 避免了#4143所标出零分折的相差。
                    # 负结果(一个已经超过期限的来源) 被封住。
                    days_until_earliest = int((earliest_deadline - _newest_dt).total_seconds() // 86400)
                    # 非正值表示来源已经超过期限(合并
                    # 本身是逾期的审查)-表面显示最小
                    # 正窗口，因此合并的事实会在下个周
                    # 期重新审查，而不是继承全球回退。
                    inherited_evd = max(days_until_earliest, 1)
                    new_fact["expected_valid_days"] = min(inherited_evd, creation_cap)

                    ids_consumed.update(source_ids)
                    new_consolidated.append(new_fact)
                    merge_count += 1
                    logger.info(
                        "Consolidation merged %d facts into: %s",
                        len(source_ids),
                        content.strip()[:80],
                    )

                if ids_consumed:
                    current_memory["facts"] = [f for f in current_memory.get("facts", []) if f.get("id") not in ids_consumed]
                    current_memory["facts"].extend(new_consolidated)
                    mutations_accepted += merge_count

        # 最终化将它记忆上传的事实(session-scoped)
        # 从上传到上传。在此应用，在分分存活之
        # 前，被应用程序接受但被洗涤掉的事实不算作是被着
        # 陆突变(阴影评价显示跳过一个正数为丢失记忆).
        current_memory = _strip_upload_mentions_from_memory(current_memory)

        # 计算新事实和改变的近似重复目标只有在它们能执行之后
        # 才会发生。一个拟议的事实可以通过信任门并附加，然后
        # 立即被_select_for_capacity 驱逐。
        # 合并目标可以同样的方式被驱逐。即使持续的事实没有
        # 改变，但计算中要么报告可接受的突变，要么报告情况。
        # 预屏幕评价读取了跳跃上的任何正值 mutations_accepted,
        # 作为丢失的记忆(memory/ AGENTS.md,
        # "Worth remembering"). 对照最终事实集
        # 进行分解还排除了后来作为来源消耗的合并，其合并被分别计算出。
        final_fact_ids = {fact.get("id") for fact in current_memory.get("facts", []) if isinstance(fact, dict)}
        mutations_accepted += sum(1 for fact_id in added_fact_ids if fact_id in final_fact_ids)
        mutations_accepted += sum(1 for fact_id in changed_merge_ids if fact_id in final_fact_ids)
        if changed_merge_facts:
            surviving_objects = {id(fact) for fact in current_memory.get("facts", []) if isinstance(fact, dict)}
            mutations_accepted += sum(1 for object_id in changed_merge_facts if object_id in surviving_objects)

        if metrics is not None:
            metrics["facts_passed_confidence"] = passed_threshold
            metrics["rejected_low_confidence"] = len(new_facts) - passed_threshold
            metrics["facts_passed_scope_gate"] = len(new_facts) - sum(scope_gate_rejections["facts"].values())
            metrics["rejected_by_scope_gate"] = sum(count for reasons in scope_gate_rejections.values() for count in reasons.values())
            metrics["scope_gate_rejections"] = scope_gate_rejections
            metrics["mutations_accepted"] = mutations_accepted

        return current_memory
