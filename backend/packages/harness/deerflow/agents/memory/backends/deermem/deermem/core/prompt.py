"""Prompt templates for memory update and injection."""

from __future__ import annotations

import html
import logging
import math
import re
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import yaml
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from .relevance import iter_diversify, score_facts

logger = logging.getLogger(__name__)


class PromptConfigurationError(ValueError):
    """A prompt-template configuration error (bad yaml, missing key, invalid
    placeholder). Raised by :func:`load_prompt` and :func:`load_prompt_messages`
    instead of a bare :class:`ValueError` so callers can distinguish permanent
    configuration failures from recoverable runtime errors."""


try:
    import tiktoken

    TIKTOKEN_AVAILABLE = True
except ImportError:
    TIKTOKEN_AVAILABLE = False

# 外部化的即时模板 {}
#
# 四人组记忆提示以 Yaml 文件在下面活化 ``core/prompts/``
# (载:已:`load_prompt`) 这样它们就可以被覆盖，或
# 者从外部目录中被覆盖，而无需更改代码。捆绑的默认值与以前的模块级常数是字
# 节相同的，因此零配置行为不变。模板使用 ``.format`` 语法(
# N)``{var}`` 替换， ``{{``/``}}`` 用于立体架;
# html-逃避留在组装层 ``_escape_memory_for_prompt``
# updater.py / ``format_conversation_for_update``,
# 从不出现在模板字符串内，因此数值不会被双向回避。

_PROMPTS_DEFAULT_DIR = Path(__file__).resolve().parent / "prompts"

# 缓存 load_prompt: 重复使用相同的调用( 名称， 智能
# 体， dir) 返回缓存模板字符串， 而无需重新读取 yaml 文件。
# 下面的shim常数也会在导入时填入此缓存， 用于捆绑的默认值。
_PROMPT_CACHE: dict[tuple[str, str | None, str | None], str] = {}

# 缓存 load_prompt_messages: 存储由 (名称，
# 智能体， dir) 键键所解析的原始模板( {作用， 内容}
# dicts)。 在缓存中， 模板会随调用变量一起提供。 文件只读取一次。
_CHAT_TEMPLATE_CACHE: dict[tuple[str, str | None, str | None], tuple[list[dict[str, str]], str]] = {}


def _render_messages(
    raw_templates: list[dict[str, str]],
    variables: dict[str, Any],
    source_path: str,
) -> list[BaseMessage]:
    """Render cached chat templates with fresh *variables*."""
    messages: list[BaseMessage] = []
    for tmpl in raw_templates:
        content = tmpl["content"]
        try:
            content = content.format(**variables)
        except (KeyError, ValueError) as e:
            raise PromptConfigurationError(f"Invalid placeholder in {source_path!r} (content of role={tmpl['role']!r}): {e}") from e
        if tmpl["role"] == "system":
            messages.append(SystemMessage(content=content))
        else:
            messages.append(HumanMessage(content=content))
    return messages


def load_prompt(
    name: str,
    *,
    agent_name: str | None = None,
    prompts_dir: str | None = None,
) -> str:
    """Load a prompt template by name (agent override > default).

    Reads ``{prompts_dir}/{agent_name}/{name}.yaml`` if present, else
    ``{prompts_dir}/{name}.yaml``. ``prompts_dir`` defaults to the package's
    bundled ``core/prompts/``. Returns the raw ``template`` string (``.format``
    syntax); the caller renders it with ``.format(**vars)``.

    Results are cached per ``(name, agent_name, prompts_dir)`` so the filesystem
    read happens at most once per combination (typically once per process for
    the bundled defaults).
    """
    cache_key = (name, agent_name, prompts_dir)
    cached = _PROMPT_CACHE.get(cache_key)
    if cached is not None:
        return cached

    base = Path(prompts_dir) if prompts_dir else _PROMPTS_DEFAULT_DIR
    candidates: list[Path] = [base / f"{name}.yaml"]
    if agent_name:
        candidates.insert(0, base / agent_name / f"{name}.yaml")
    for path in candidates:
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                raise PromptConfigurationError(f"Invalid YAML in {path}: {e}") from e
            data = data or {}
            fmt = data.get("format", "text")
            if fmt != "text":
                raise PromptConfigurationError(f"Expected format='text' in {path}, got {fmt!r}; use load_prompt_messages() for chat-format templates")
            template = data.get("template")
            if not isinstance(template, str) or not template:
                raise PromptConfigurationError(f"Missing or empty 'template' key in {path}")
            _PROMPT_CACHE[cache_key] = template
            return template
    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"prompt template not found: {name} (searched: {searched})")


def load_prompt_messages(
    name: str,
    variables: dict[str, Any],
    *,
    agent_name: str | None = None,
    prompts_dir: str | None = None,
) -> list[BaseMessage]:
    """Load + render a chat-form prompt template. Returns ``list[BaseMessage]``.

    Reads ``{prompts_dir}/{agent_name}/{name}.chat.yaml`` if present, else
    ``{prompts_dir}/{name}.chat.yaml``. Each message's ``content`` is rendered
    with ``.format(**variables)``. The system content has no variables (only
    literal ``{{ }}`` JSON braces), so it renders byte-identical every call --
    prefix-cache friendly, mirroring the lead agent's static system prompt.

    The raw templates (role + content before substitution) are cached per
    ``(name, agent, prompts_dir)`` so the yaml file is only read once; only
    per-call rendering runs on each invocation.

    For the text form (single string), use :func:`load_prompt` instead.
    """
    cache_key = (name, agent_name, prompts_dir)
    cached_chat = _CHAT_TEMPLATE_CACHE.get(cache_key)
    if cached_chat is not None:
        raw_templates, source_path = cached_chat
        return _render_messages(raw_templates, variables, source_path)

    base = Path(prompts_dir) if prompts_dir else _PROMPTS_DEFAULT_DIR
    candidates: list[Path] = [base / f"{name}.chat.yaml"]
    if agent_name:
        candidates.insert(0, base / agent_name / f"{name}.chat.yaml")
    for path in candidates:
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                raise PromptConfigurationError(f"Invalid YAML in {path}: {e}") from e
            data = data or {}
            fmt = data.get("format", "chat")
            if fmt != "chat":
                raise PromptConfigurationError(f"Expected format='chat' in {path}, got {fmt!r}; use load_prompt() for text-format templates")
            msg_list = data.get("messages")
            if not isinstance(msg_list, list) or not msg_list:
                raise PromptConfigurationError(f"Missing or empty 'messages' key in {path}")
            raw_templates: list[dict[str, str]] = []
            for msg in msg_list:
                role = msg.get("role", "user")
                content = msg.get("content", "")
                if not isinstance(content, str):
                    content = str(content)
                raw_templates.append({"role": role, "content": content})
            _CHAT_TEMPLATE_CACHE[cache_key] = (raw_templates, str(path))
            return _render_messages(raw_templates, variables, str(path))
    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"chat prompt template not found: {name} (searched: {searched})")


# 被注入的文本部分的模块级别名 staleness_review /合并
# / fact_extraction. 每一个模块在导入时都会装入其捆绑
# 的活叶(yaml)模板一次。 ``memory_update`` 是
# NOT - 它通过:func `load_prompt_messages`
# 使用聊天形式(系统/用户分拆，镜像主机智能体的静态系统即时).
STALENESS_REVIEW_PROMPT = load_prompt("staleness_review")
CONSOLIDATION_PROMPT = load_prompt("consolidation")
FACT_EXTRACTION_PROMPT = load_prompt("fact_extraction")


# 模块级 tiktoken 编码缓存。 首次使用时会大量使用;
# 后续的呼叫是dict查询(没有网络 I/O). 启动时预热通过:
# func: `warm_tiktoken_cache` 避免了
# 先阻断(潜在慢)请求 ``get_encoding`` 的呼叫。
#
# * 失败* 负载被缓存为 ``(None, monotonic_timestamp)``
# tuple, 这样网络限制环境不会在每次呼叫中重新尝试
# 被封禁 BPE。 在 ``_TIKTOKEN_RETRY_COOLDOWN_S``
# 之后， 失败将被允许过期， 以至一个瞬态网络断流可以恢复到
# 准确的 tiktoken 计数， 而无需重新启动进程。 已经装入的负载。
# 进程缓存为 ``_TIKTOKEN_ENCODING_LOADING``,
# 所以同时调用者立即倒回，而不是产生更多的阻塞
# ``tiktoken.get_encoding`` 会话。 使用
# ``memory.token_counting: char`` 配置可以完全跳过tiktoken。
_TIKTOKEN_ENCODING_MISSING = object()
_TIKTOKEN_ENCODING_LOADING = object()
# 在 * 失败 * tiktoken 负载被重新尝试之前冷却。
# 这是内部调制常数， 而不是用户化配置: 它只会影响在瞬间网
# 络断接后默认 ``tiktoken`` 模式自我愈合的速度。
# 为了避免tiktoken的网络依赖性而完全设置的部署
# ``memory.token_counting: char``,而不是调和这个值。
_TIKTOKEN_RETRY_COOLDOWN_S = 600.0
_tiktoken_encoding_cache: dict[str, Any] = {}
_tiktoken_encoding_cache_lock = threading.Lock()


def _get_tiktoken_encoding(encoding_name: str = "cl100k_base") -> tiktoken.Encoding | None:
    """Return a cached tiktoken encoding, or ``None`` on failure / unavailability.

    On the very first call for a given *encoding_name*, tiktoken may need to
    download the BPE data from ``openaipublic.blob.core.windows.net``.  In
    network-restricted environments (e.g. deployments behind the GFW) this
    download can block for tens of minutes before the OS TCP timeout kicks in.
    The caller must therefore be prepared for this to block and should run it
    off the event loop (e.g. via ``asyncio.to_thread``).

    A failed load is remembered (with a timestamp) so subsequent calls fall
    back immediately to character-based estimation instead of re-triggering the
    blocking download. The failure expires after ``_TIKTOKEN_RETRY_COOLDOWN_S``
    so a transient outage can self-heal without a restart. A load already in
    progress is also remembered so that a timed-out caller does not leave a
    window where later requests start more blocking ``get_encoding`` calls.
    """
    if not TIKTOKEN_AVAILABLE:
        return None

    with _tiktoken_encoding_cache_lock:
        cached = _tiktoken_encoding_cache.get(encoding_name, _TIKTOKEN_ENCODING_MISSING)
        if cached is _TIKTOKEN_ENCODING_LOADING:
            return None
        if isinstance(cached, tuple):
            # 缓存故障: None, failed_at. 冷却后重试。
            _, failed_at = cached
            if time.monotonic() - failed_at < _TIKTOKEN_RETRY_COOLDOWN_S:
                return None
            cached = _TIKTOKEN_ENCODING_MISSING
        if cached is not _TIKTOKEN_ENCODING_MISSING:
            return cast("tiktoken.Encoding", cached)
        _tiktoken_encoding_cache[encoding_name] = _TIKTOKEN_ENCODING_LOADING

    try:
        encoding = tiktoken.get_encoding(encoding_name)
    except Exception:
        logger.warning("Failed to load tiktoken encoding %r; falling back to char-based estimation", encoding_name, exc_info=True)
        with _tiktoken_encoding_cache_lock:
            _tiktoken_encoding_cache[encoding_name] = (None, time.monotonic())
        return None

    with _tiktoken_encoding_cache_lock:
        _tiktoken_encoding_cache[encoding_name] = encoding
    return encoding


def _char_based_token_estimate(text: str) -> int:
    """Network-free token estimate that accounts for CJK density.

    The plain ``len(text) // 4`` heuristic is reasonable for English/code
    (~4 chars per token) but significantly under-estimates token counts for
    Chinese, Japanese, and Korean text, where the ratio is closer to 1.5-2
    characters per token. Counting CJK characters separately (~2 chars per
    token) avoids over-filling the injection budget for CJK-heavy memory
    content.
    """
    cjk = sum(
        1
        for ch in text
        if "\u4e00" <= ch <= "\u9fff"  # CJK 统一设计
        or "\u3040" <= ch <= "\u30ff"  # 希拉加纳+ 卡塔卡纳
        or "\uac00" <= ch <= "\ud7a3"  # 汉语音节
    )
    return (len(text) - cjk) // 4 + cjk // 2


def _count_tokens(text: str, encoding_name: str = "cl100k_base", *, use_tiktoken: bool = True) -> int:
    """Count tokens in text using tiktoken.

    Args:
        text: The text to count tokens for.
        encoding_name: The encoding to use (default: cl100k_base for GPT-4/3.5).
        use_tiktoken: When ``False``, skip tiktoken entirely and use the
            network-free character-based estimate. This guarantees no BPE
            download is attempted (see ``memory.token_counting`` config).

    Returns:
        The number of tokens in the text.
    """
    if not use_tiktoken:
        return _char_based_token_estimate(text)

    encoding = _get_tiktoken_encoding(encoding_name)
    if encoding is None:
        # 回退到 CJK - 如果tiktoken没
        # 有可用或者编码没有加载，则意识到字符估计。
        return _char_based_token_estimate(text)

    try:
        return len(encoding.encode(text))
    except Exception:
        # 回退到 CJK - 错误的认知字符估计。
        return _char_based_token_estimate(text)


def warm_tiktoken_cache() -> bool:
    """Pre-warm the tiktoken encoding cache.

    Call at startup (off the event loop) so the first request never blocks
    on the BPE download.  Returns ``True`` if the encoding was loaded
    successfully (or was already cached), ``False`` if tiktoken is
    unavailable or the download failed.
    """
    return _get_tiktoken_encoding("cl100k_base") is not None


def _coerce_confidence(value: Any, default: float = 0.0) -> float:
    """Coerce a confidence-like value to a bounded float in [0, 1].

    Non-finite values (NaN, inf, -inf) are treated as invalid and fall back
    to the default before clamping, preventing them from dominating ranking.
    The ``default`` parameter is assumed to be a finite value.
    """
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return max(0.0, min(1.0, default))
    if not math.isfinite(confidence):
        return max(0.0, min(1.0, default))
    return max(0.0, min(1.0, confidence))


def _format_fact_line(fact: dict[str, Any]) -> str | None:
    """Build a single formatted fact line, or return ``None`` for invalid facts.

    Extracted as a shared helper so the guaranteed-injection and regular-injection
    paths produce identical line formatting.
    """
    content_value = fact.get("content")
    if not isinstance(content_value, str):
        return None
    content = content_value.strip()
    if not content:
        return None
    category = str(fact.get("category", "context")).strip() or "context"
    confidence = _coerce_confidence(fact.get("confidence"), default=0.0)
    source_error = fact.get("sourceError")
    # 这些字段是用户编辑的 POST / PATCH /api/memory,
    # 导入后会变成 " 记忆 > 块的铅剂系统快取符。 把它们从" <
    # /memory > /system-reminder " 这样的值中
    # 逃出，无法关闭该字段， 并且将文本从用户管理的信任区中移出即取符后，
    # 镜像 memory_update 迅速逃出#4028 #4060。
    # 引文= False:这些土地处于元素文字位置(绝不是属性值),因此只有
    # <、 >、 > 和 > 才能突出----离开 ' 和 " 事实未改变 "。
    content = html.escape(content, quote=False)
    category = html.escape(category, quote=False)
    if category == "correction" and isinstance(source_error, str) and source_error.strip():
        source_error = html.escape(source_error.strip(), quote=False)
        return f"- [{category} | {confidence:.2f}] {content} (avoid: {source_error})"
    return f"- [{category} | {confidence:.2f}] {content}"


def _escape_summary(value: Any) -> str:
    """Escape a user-editable context summary for the ``<memory>`` block.

    Context summaries (``workContext``/``personalContext``/``topOfMind`` and the
    history sections) are user-editable via ``/api/memory`` import and render into
    the same ``<memory>`` block as facts, so an unescaped ``</memory>`` value can
    close the block and relocate the text after it out of the user-managed trust
    zone the lead-agent prompt declares. Sibling of ``_format_fact_line``'s
    escaping (#4097). ``str(...)`` preserves the prior f-string coercion for the
    rare non-string summary an import can plant; ``quote=False`` because summaries
    land in element-text position (never attribute values), so only ``<``, ``>``,
    ``&`` can break out - leave ``'`` and ``"`` untouched.
    """
    return html.escape(str(value), quote=False)


def _select_fact_lines(
    ranked_facts: Iterable[dict[str, Any]],
    *,
    token_budget: int,
    use_tiktoken: bool,
) -> tuple[list[str], int]:
    """Greedily select formatted fact lines within a *line-only* token budget.

    This function is intentionally **header-agnostic**: it counts only the
    fact lines themselves (including ``\\n`` separators between lines).  The
    caller is responsible for reserving tokens for the ``"Facts:\\n"`` header
    and any inter-section ``"\\n\\n"`` separator *before* calling this
    function, and passing the remaining capacity as *token_budget*.

    Stops at the first fact that would exceed the budget so the caller's
    pre-sorted order (typically confidence-descending) is preserved strictly:
    a shorter lower-ranked fact can never slip ahead of a skipped
    higher-ranked one.

    Args:
        ranked_facts: Facts pre-sorted by the caller's preferred ranking.
        token_budget: Maximum tokens available for fact lines only.
        use_tiktoken: Whether to use tiktoken for counting.

    Returns:
        ``(selected_lines, consumed_tokens)`` — *consumed_tokens* is the
        exact token cost of the returned lines (including inter-line
        ``\\n`` separators, but *not* a leading header).
    """
    lines: list[str] = []
    consumed = 0
    for fact in ranked_facts:
        formatted = _format_fact_line(fact)
        if formatted is None:
            continue
        line_text = ("\n" + formatted) if lines else formatted
        line_tokens = _count_tokens(line_text, use_tiktoken=use_tiktoken)
        if consumed + line_tokens > token_budget:
            break
        lines.append(formatted)
        consumed += line_tokens
    return lines, consumed


def _fallback_format_facts(
    valid_facts: list[dict[str, Any]],
    *,
    preceding_section_cost: int,
    max_tokens: int,
    use_tiktoken: bool,
) -> tuple[str, list[str]] | tuple[None, None]:
    """Confidence-only ranking used when the primary path raises an exception.

    Returns a tuple ``(section_text, fact_lines)`` where ``section_text`` is the
    formatted ``"Facts:\\n..."`` section string (without any leading inter-section
    separator — the caller owns that), and ``fact_lines`` are the individual lines
    that make up the facts block.  Both elements are ``None`` if no facts survive.

    Returning the lines separately lets the caller track them for the
    structure-aware safety truncation so fallback facts enjoy the same
    protected-suffix treatment as facts emitted by the primary path.

    *valid_facts* is the already-filtered fact list built by the primary path so
    the fallback does not redo validation work.  *preceding_section_cost* is the
    tokens already consumed by user-context / history sections (used to derive
    the remaining budget).
    """
    ranked = sorted(valid_facts, key=lambda f: _coerce_confidence(f.get("confidence"), default=0.0), reverse=True)

    header = "Facts:\n"
    overhead = _count_tokens(header, use_tiktoken=use_tiktoken)
    line_budget = max_tokens - preceding_section_cost - overhead
    if line_budget <= 0:
        return None, None

    lines, _ = _select_fact_lines(ranked, token_budget=line_budget, use_tiktoken=use_tiktoken)
    if not lines:
        return None, None
    return header + "\n".join(lines), lines


def format_memory_for_injection(
    memory_data: dict[str, Any],
    max_tokens: int = 2000,
    *,
    use_tiktoken: bool = True,
    guaranteed_categories: list[str] | None = None,
    guaranteed_token_budget: int = 500,
    query: str | None = None,
    relevance_weight: float | None = None,
    diversity_weight: float | None = None,
    idf: dict[str, float] | None = None,
) -> str:
    """Format memory data for injection into system prompt.

    Args:
        memory_data: The memory data dictionary.
        max_tokens: Maximum tokens to use (counted via tiktoken for accuracy).
        use_tiktoken: When ``False``, all token counting uses the network-free
            character-based estimate instead of tiktoken (see
            ``memory.token_counting`` config). Defaults to ``True``.
        guaranteed_categories: Fact categories that must always be injected
            regardless of the regular token budget. These facts draw from a
            separate *guaranteed_token_budget*. When ``None`` or empty, all
            facts compete for the same budget (original behaviour).
        guaranteed_token_budget: Token ceiling for the guaranteed section.
            In the common case the guaranteed lines *displace* regular lines
            within *max_tokens* (the total output stays ≤ ``max_tokens``);
            the budget becomes truly additive only when the guaranteed lines
            alone would push the assembled output past *max_tokens*, at which
            point the safety-truncation ceiling is raised to
            ``max_tokens + guaranteed_actual_usage`` to protect them.
            Ignored when *guaranteed_categories* is ``None`` or empty.
        query: Optional current-turn query. When provided together with
            ``relevance_weight``, facts are first ranked by deterministic
            lexical relevance combined with confidence (issue #4495) before
            the guaranteed/regular partition and budget selection. ``None``
            preserves the legacy confidence-only ordering.
        relevance_weight: Weight of lexical relevance vs confidence for the
            query-aware ranking (0.0 = confidence only). Ignored when
            ``query`` is ``None``.
        diversity_weight: Optional greedy-MMR similarity penalty that demotes
            near-duplicate facts during query-aware ranking. Ignored when
            ``query`` is ``None``.
        idf: Optional scope-wide query-term weights, shared by both budget
            pools. DeerMem supplies the same corpus IDF as unfiltered search;
            direct callers that omit it retain uniform term weights.

    Returns:
        Formatted memory string for system prompt injection.
    """
    if not memory_data:
        return ""

    # 明确拒绝一条赤线: 活取 a ``str`` 产
    # 生单字符， 将默默产生毫无意义的被冻结的字母集
    # 并关闭保证， 而无需任何警告。 配置层的呼叫者会
    # 通过 Pydantic (执行 ``list[str]``
    # ), 因此这只守护公共帮助者表面。
    if isinstance(guaranteed_categories, str):
        raise TypeError("guaranteed_categories must be an iterable of strings, not a bare str")
    effective_guaranteed: frozenset[str] = frozenset(c.strip() for c in guaranteed_categories if isinstance(c, str) and c.strip()) if guaranteed_categories else frozenset()

    sections: list[str] = []

    # 格式用户上下文
    user_data = memory_data.get("user", {})
    if user_data:
        user_sections = []

        work_ctx = user_data.get("workContext", {})
        if work_ctx.get("summary"):
            user_sections.append(f"Work: {_escape_summary(work_ctx['summary'])}")

        personal_ctx = user_data.get("personalContext", {})
        if personal_ctx.get("summary"):
            user_sections.append(f"Personal: {_escape_summary(personal_ctx['summary'])}")

        top_of_mind = user_data.get("topOfMind", {})
        if top_of_mind.get("summary"):
            user_sections.append(f"Current Focus: {_escape_summary(top_of_mind['summary'])}")

        cognitive_style = user_data.get("cognitiveStyle", {})
        if cognitive_style.get("summary"):
            user_sections.append(f"Thinking Style: {_escape_summary(cognitive_style['summary'])}")

        if user_sections:
            sections.append("User Context:\n" + "\n".join(f"- {s}" for s in user_sections))

    # 格式历史
    history_data = memory_data.get("history", {})
    if history_data:
        history_sections = []

        recent = history_data.get("recentMonths", {})
        if recent.get("summary"):
            history_sections.append(f"Recent: {_escape_summary(recent['summary'])}")

        earlier = history_data.get("earlierContext", {})
        if earlier.get("summary"):
            history_sections.append(f"Earlier: {_escape_summary(earlier['summary'])}")

        background = history_data.get("longTermBackground", {})
        if background.get("summary"):
            history_sections.append(f"Background: {_escape_summary(background['summary'])}")

        if history_sections:
            sections.append("History:\n" + "\n".join(f"- {s}" for s in history_sections))

    # 事实
    #
    # 设计说明
    # ~~~~~~~~~~~~
    # • 最多一次发射一个 ``"Facts:\\n"`` 头。
    # • 担保类别的事实首先从其本身中选出*
    #   guaranteed_token_budget* 并
    #   被放在事实区前，因此不能因正常事实而将其逐出。
    #   max_tokens* (保证项目取代经常项
    #   目);预算只有在下列情况下才真正成为添加剂:
    #   仅保证线就将产出推高到* max_tokens,
    #   在这种情况下，安全调试上限相应提高。
    # • 正常事实仅取自 * max_tokens *。
    # · 所有代号记账(标注符，分出符，行)在此由调用符进行。
    #   ``_select_fact_lines`` 助用符为标注-可知。
    # • 当主路径出现例外时，
    #   ``_fallback_format_facts`` 执行单通只信任的排名。
    facts_data = memory_data.get("facts", [])
    guaranteed_line_tokens = 0  # 用于有效切入限制初始化函数范围的事实块标记( 上面
    # ``guaranteed_line_tokens``
    # ), 因此底层的结构感通缩可以参照它们， 即使没
    # 有事实， 下面的块也永远不会运行。 否则， 溢出路径
    # 会上升 ``UnboundLocalError``。
    # 用户有相当大的背景/历史，但列表为空 ``facts``。
    facts_header = "Facts:\n"
    all_fact_lines: list[str] = []
    if isinstance(facts_data, list) and facts_data:
        # 以上所建部分的托肯成本(用户背景，历史).
        base_text = "\n\n".join(sections)
        base_tokens = _count_tokens(base_text, use_tiktoken=use_tiktoken) if base_text else 0

        # 预过滤有效事实 * 在* 进入尝试之前，这
        # 样除了路径之外，可以直接将同一列表传递到回
        # 退，而不在热快注入路径上重新进行验证工作。
        valid_facts = [f for f in facts_data if isinstance(f, dict) and isinstance(f.get("content"), str) and f.get("content", "").strip()]

        try:
            # 一次得分，然后懒散地分散每个预算池。 在象征
            # 性预算消费者阻止之前，不要运行全方位 MMR。
            relevance_ordered = bool(query and query.strip() and relevance_weight is not None)
            scores = {}
            if relevance_ordered:
                scores = {id(fact): score for score, fact in score_facts(valid_facts, query, relevance_weight=relevance_weight, idf=idf)}

            def _rank_pool(pool: list[dict[str, Any]]) -> Iterable[dict[str, Any]]:
                if not relevance_ordered:
                    return sorted(pool, key=_confidence_key, reverse=True)
                scored = sorted(((scores[id(fact)], fact) for fact in pool), key=lambda pair: pair[0], reverse=True)
                return iter_diversify(scored, similarity_weight=diversity_weight or 0.0)

            # 将有效事实分割成受保障的普通群体。
            # 使用 *raw* 类字段( 否 ``or "context"``
            # 默认), 因此一个无类的遗留事实永远不会
            # 默默地被提升到一个有保证的池中， 其操作员配置了
            # ``guaranteed_categories=["context"]``。
            # 缺少类字段的事实总是会落入正轨。
            def _confidence_key(fact: dict[str, Any]) -> float:
                return _coerce_confidence(fact.get("confidence"), default=0.0)

            if effective_guaranteed:

                def _category_match(fact: dict[str, Any]) -> bool:
                    raw = fact.get("category")
                    if not isinstance(raw, str):
                        return False
                    cat = raw.strip()
                    return bool(cat) and cat in effective_guaranteed

                guaranteed_pool = [f for f in valid_facts if _category_match(f)]
                regular_pool = [f for f in valid_facts if not _category_match(f)]
                guaranteed, regular = _rank_pool(guaranteed_pool), _rank_pool(regular_pool)
            else:
                guaranteed = []
                regular = _rank_pool(valid_facts)

            # ── 第一阶段选取有预算保证的行 ──
            header_cost = _count_tokens(facts_header, use_tiktoken=use_tiktoken)

            guaranteed_lines: list[str] = []
            if guaranteed:
                guaranteed_line_budget = guaranteed_token_budget
                guaranteed_lines, guaranteed_line_tokens = _select_fact_lines(
                    guaranteed,
                    token_budget=guaranteed_line_budget,
                    use_tiktoken=use_tiktoken,
                )

            # ── 第二阶段选取常规行 ── 常规事实
            # 共享 max_tokens 指定的主预算。
            # 减去所有已说明的情况:
            #   基节+相分分符+相分符
            #   + 保证行+将正行块与保证行块相接的组
            #   间 ``\n`` (两者均在时)。
            regular_lines: list[str] = []
            if regular:
                inter_group_newline_tokens = _count_tokens("\n", use_tiktoken=use_tiktoken) if guaranteed_lines else 0
                used_before_regular = base_tokens + header_cost + guaranteed_line_tokens + inter_group_newline_tokens
                regular_line_budget = max_tokens - used_before_regular
                if regular_line_budget > 0:
                    regular_lines, _ = _select_fact_lines(
                        regular,
                        token_budget=regular_line_budget,
                        use_tiktoken=use_tiktoken,
                    )

            # QQ 释放出一个单"事实:" 一节 QQ
            # 引分节分隔符是 NOT 嵌入到这里。 最终
            # ``"\n\n".join(sections)``
            # 用于区间间距的单一真理源，防止
            # 前作的双向``\n\n`` 虫子，你这混蛋
            all_fact_lines = guaranteed_lines + regular_lines
            if all_fact_lines:
                section_text = facts_header + "\n".join(all_fact_lines)
                sections.append(section_text)

        except Exception:
            # QQ 回退: 仅信任排名， 单一预算
            # QQ 分区/保证路径中的任何出乎意料的错
            # 误都不可完全阻止记忆注射。 回回原单行
            # 道信任排名重用预过滤 ``valid_facts``,
            # 所以我们不重做验证工作
            # 热回退道上。
            logger.warning(
                "Memory injection: guaranteed-category path failed, falling back to confidence-only ranking",
                exc_info=True,
            )
            fallback, fallback_lines = _fallback_format_facts(
                valid_facts,
                preceding_section_cost=base_tokens,
                max_tokens=max_tokens,
                use_tiktoken=use_tiktoken,
            )
            if fallback:
                sections.append(fallback)
                # 表面显示回退行到 ``all_fact_lines``
                # 行，所以下面的结构感知截断也把回
                # 退事实当作受保护后缀。没有这个，一个大用户-
                # 文字前缀可以通过原始内容静默地剪接回退事实。
                # prefix-cut.
                all_fact_lines = fallback_lines

    if not sections:
        return ""

    result = "\n\n".join(sections)

    token_count = _count_tokens(result, use_tiktoken=use_tiktoken)
    effective_limit = max_tokens + guaranteed_line_tokens
    if token_count > effective_limit:
        # 结构意识分流: ``Facts:\n...``
        # 块被作为“保护后缀*”如此有保障类别的事实
        # ——即存在以保存的事实 PR ——绝不能被溢
        # 出物的前缀被默地丢弃。 只有前面的(用户-语句
        # /历史)部分有资格被分流。如果它们单独超过。
        # 保留事实块后， 预算会从尾部被剪接。 当 *
        # guaranteed_line_tokens * 为零(
        # 没有配置的保证类别或没有幸存的事实) 时， 等式会
        # 倒塌到原来的前缀- runcation 而不是
        # ``max_tokens``, 因此后置兼容性会保留。
        facts_block = (facts_header + "\n".join(all_fact_lines)) if all_fact_lines else ""
        facts_block_tokens = _count_tokens(facts_block, use_tiktoken=use_tiktoken)
        separator_tokens = _count_tokens("\n\n", use_tiktoken=use_tiktoken)
        budget_for_non_facts = max(
            0,
            effective_limit - facts_block_tokens - (separator_tokens if facts_block else 0),
        )

        # 将前(非事实)部分从*个
        # 分块中划出，不包括后方块。
        preceding_sections = sections[:-1] if all_fact_lines else sections
        preceding = "\n\n".join(preceding_sections)

        if preceding:
            preceding_tokens = _count_tokens(preceding, use_tiktoken=use_tiktoken)
            if preceding_tokens > budget_for_non_facts:
                char_per_token = len(preceding) / max(preceding_tokens, 1)
                target_chars = int(budget_for_non_facts * char_per_token * 0.95)
                preceding = preceding[:target_chars].rstrip() + "\n..."
            result = (preceding + "\n\n" + facts_block) if facts_block else preceding
        else:
            result = facts_block

    return result


def format_conversation_for_update(messages: list[Any]) -> str:
    """Format conversation messages for memory update prompt.

    Args:
        messages: List of conversation messages.

    Returns:
        Formatted conversation string.
    """
    lines = []
    for msg in messages:
        role = getattr(msg, "type", "unknown")
        content = getattr(msg, "content", str(msg))

        # 处理可能为列表的内容(多式联运)
        if isinstance(content, list):
            text_parts = []
            for p in content:
                if isinstance(p, str):
                    text_parts.append(p)
                elif isinstance(p, dict):
                    text_val = p.get("text")
                    if isinstance(text_val, str):
                        text_parts.append(text_val)
            content = " ".join(text_parts) if text_parts else str(content)

        # 从人类信件中去掉上传的文本标记， 以避免持续地
        # 将 ephemeral 文件路径信息变成长期记忆。
        # 当脱出后( 仅装入消息), 完全跳过转弯。
        if role == "human":
            content = re.sub(r"<current_uploads>[\s\S]*?</current_uploads>\n*", "", str(content)).strip()
            if not content:
                continue

        # 截断非常长的信息:保留头(主题/开口)和
        # 尾(结语/"记住X"指令),将中间放下。
        # 仅头砍会丢失尾巴的指示。 头+尾分叉会保留两者。 分
        # 隔符是平地 ASCII ( 不设 < > &), 因
        # 此下面的 html.escape 保留它完整， 并告诉
        # LLM 文本被剪切的地方。 脱逃发生在断接后， 因
        # 此边界永远不会分割一个实体( 实体只在逃出后存在)。
        if len(str(content)) > 1000:
            s = str(content)
            content = s[:500] + "\n...[truncated]...\n" + s[-500:]

        # 跳出 < > & 在嵌入到 memory_update 的 “
        # 对话” 块之前。 此原始用户转弯是迅速中最受攻击者影响的输入，
        # 因此， 如 " < /conversation >
        # current_memory > ", 无法跳出值会关闭块并铸造 <
        # current_memory > 权威部分用于提取 LLM。
        # 突围防御 #4044 适用于 current_memory 此精
        # 确模板的插槽， 以及兄妹 _escape_summary/_format_fact_line
        # 逃离 <记忆> 块( E)#4097)
        # 。在切换后逃出，所以一个后缀“...”不能分割一个实体。引文=
        # False 因为内容在元素 - 文本位置( 绝不是一个属性值)。
        content = html.escape(str(content), quote=False)

        if role == "human":
            lines.append(f"User: {content}")
        elif role == "ai":
            lines.append(f"Assistant: {content}")

    return "\n\n".join(lines)
