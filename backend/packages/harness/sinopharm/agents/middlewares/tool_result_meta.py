"""Unified tool result semantics for structured signal production.

Every tool result that passes through ToolErrorHandlingMiddleware gets a
``deerflow_tool_meta`` entry in additional_kwargs. Downstream consumers
(ToolProgressMiddleware, etc.) read this key instead of parsing text.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal, get_args

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from sinopharm.utils.bash_exit import BASH_TOOL_NAMES, bash_exit_status

TOOL_META_KEY = "deerflow_tool_meta"
PROGRESS_GUARD_ERROR_TYPE = "blocked_by_progress_guard"

ToolResultStatus = Literal["success", "error", "partial_success"]
RecommendedNextAction = Literal["continue", "rewrite_query", "try_alternative", "summarize", "stop"]
TOOL_RESULT_STATUSES = frozenset(get_args(ToolResultStatus)) | {"unknown"}
TOOL_RESULT_NEXT_ACTIONS = frozenset(get_args(RecommendedNextAction)) | {"unknown"}

_ERROR_PREFIX = "Error:"
_PARTIAL_MARKERS = (
    "partial results",
    "limited results",
    "truncated",
    "results may be incomplete",
    # 返回状态="成功"且有无结果正文(而不是状态="错误")的
    # 工具，仍须被停滞检测所抓住，所以该模型被激励尝试不同的查询。
    "no results found",
    "no content found",
    "no images found",
)


@dataclass(frozen=True, slots=True)
class ToolResultMeta:
    status: ToolResultStatus
    error_type: str | None
    recoverable_by_model: bool
    recommended_next_action: RecommendedNextAction
    source: Literal["exception", "tool_return", "content_analysis", "progress_middleware"]


_ERROR_RULES: list[tuple[list[str], dict[str, object]]] = [
    (
        ["401", "403", "unauthorized", "authentication", "invalid api key"],
        {"error_type": "auth", "recoverable_by_model": False, "recommended_next_action": "stop"},
    ),
    (
        ["rate limit", "rate limited", "rate_limit"],
        {"error_type": "rate_limited", "recoverable_by_model": False, "recommended_next_action": "summarize"},
    ),
    (
        ["timeout", "timed out", "connection", "network error", "temporarily unavailable"],
        {"error_type": "transient", "recoverable_by_model": False, "recommended_next_action": "try_alternative"},
    ),
    (
        ["not configured", "not installed", "missing required", "disabled", "no api key"],
        {"error_type": "config", "recoverable_by_model": False, "recommended_next_action": "stop"},
    ),
    (
        ["permission denied", "access denied", "path traversal", "forbidden"],
        {"error_type": "permission", "recoverable_by_model": True, "recommended_next_action": "try_alternative"},
    ),
    (
        ["no results found", "no content found", "no images found", "no results"],
        {"error_type": "no_results", "recoverable_by_model": True, "recommended_next_action": "rewrite_query"},
    ),
    (
        ["not found", "no such file", "does not exist", "404"],
        {"error_type": "not_found", "recoverable_by_model": True, "recommended_next_action": "rewrite_query"},
    ),
    (
        ["unexpected error", "internal error", "500"],
        {"error_type": "internal", "recoverable_by_model": False, "recommended_next_action": "stop"},
    ),
]

_UNKNOWN_ERROR: dict[str, object] = {
    "error_type": "unknown",
    "recoverable_by_model": True,
    "recommended_next_action": "try_alternative",
}

# 工具名称，其结果内容为 * 已递交远程页面* 而不是工具自己的消息。 Name
# ToolResultSanitizationMiddleware's
# _REMOTE_CONTENT_TOOL_NAMES: 第一当事方获取提供方全部常态化为
# ``web_fetch`` (见社区/*)/tools.py),所以大门保持提供者-不可知论。
# 需要这个出入口是因为 normalize_tool_message ()
# 为 *every *工具运行——一条短"未找到"行是其中很多的正当输出。
# ``web_capture`` 是故意的缺失:它的结果是一个关于一件产物的
# 工具信息("Captured frashshot: <path > (
# warning:.)"),而不是一个已渲染的页面，因此标题规则不能适用。 死目
# 标捕获仍然产生产物外加可被模型识别的警告。盖上它属于提供方边界#4239.
_PAGE_CONTENT_TOOL_NAMES: frozenset[str] = frozenset({"web_fetch"})

# 按错误- shell 路径重复使用的分类属性， 由 error_type
# _ERROR_RULES 的索引所显示。 衍生而不是复制， 这样
# 一个 shell 就永远不能从自己类别的可回收/下一步操作合同中漂移。
_ATTRS_BY_ERROR_TYPE: dict[str, dict[str, object]] = {str(attrs["error_type"]): attrs for _keywords, attrs in _ERROR_RULES}
TOOL_RESULT_ERROR_TYPES = frozenset(_ATTRS_BY_ERROR_TYPE) | {"unknown", PROGRESS_GUARD_ERROR_TYPE}

# 理由短语(RFC 9110 第15节加上真实服务器船的措辞) error_type
# 他们已经进入了 _ERROR_RULES。将获取限制在状态下，实
# 际上以已渲染的页面形式登陆。5xx分镜 _ERROR_RULES'自有 :
# 500/501坐以"500"/"内部出错"关键词(内部-站以),而
# 502/503/504坐以"出时"/"暂时不可用"关键词(短暂- try_alternative
# )—— a 网关错误是尝试-a-different-source的
# 例，同名词在此的分类不得与通过_classify_error_text作不同。
_ERROR_SHELL_PHRASES: dict[str, str] = {
    "unauthorized": "auth",
    "proxy authentication required": "auth",
    "forbidden": "permission",
    "access denied": "permission",
    "permission denied": "permission",
    "not found": "not_found",
    "too many requests": "rate_limited",
    "internal server error": "internal",
    "not implemented": "internal",
    "bad gateway": "transient",
    "service unavailable": "transient",
    "service temporarily unavailable": "transient",
    "gateway timeout": "transient",
}

# 通用主题名词可以预先在正因词上添加(“找不到页”, IIS
# '404 - 文件或目录未找到'。 仅从 *front
# * 中剥去， 因此短语后留下的任何单词都仍然拒绝标题。
_STATUS_TITLE_FILLER: frozenset[str] = frozenset({"http", "error", "page", "the", "file", "or", "directory", "url", "resource"})


# 在自 _ERROR_RULES 的模块负载中预编译出。安打赤子数码(401, 403, 404),
# 500) 以字段边界来防止像“took 500ms”这样的不相关数字的下弦点击。
# 在此计算(在_ERROR_RULES之后),所以集
# 具有权威性和线性安全性——在热分类路径上不写作懒惰。
_NUMERIC_KW_RE: dict[str, re.Pattern[str]] = {kw: re.compile(rf"\b{kw}\b") for rule_keywords, _ in _ERROR_RULES for kw in rule_keywords if kw.isdigit()}

_SEMANTIC_ZERO_ERROR_STRINGS: frozenset[str] = frozenset({"none", "null", "false", "no", "ok", "success", "n/a", ""})


def _extract_json_error_text(content: str) -> str | None:
    """Return the error string from a JSON-wrapped error like {"error": "...", "query": "..."}.

    Returns None when the ``error`` field is falsy (JSON null / 0 / false / empty
    string) or is a sentinel string that conventionally means "no error" (e.g.
    ``"none"``, ``"null"``, ``"false"``).  This prevents tools that return
    ``{"error": "none", "results": [...]}`` on success from being misclassified
    as errors.
    """
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, ValueError):
        return None
    error = data.get("error") if isinstance(data, dict) else None
    if not error:
        return None
    if isinstance(error, str) and error.lower().strip() in _SEMANTIC_ZERO_ERROR_STRINGS:
        return None
    # 将非字符串值序列化为 JSON,因此_classify_error_text看到一种可预测
    # 的格式 e.g. {"error":404}-"404",{"error":[...]}
    # -"[...]",而不是 Python repr,后者可以假象"需要"那样匹配关键词规则。
    return error if isinstance(error, str) else json.dumps(error)


def _match_keyword(kw: str, lower: str) -> bool:
    """Match a keyword against lowercased text, using word boundaries for numeric codes."""
    if kw.isdigit():
        return bool(_NUMERIC_KW_RE[kw].search(lower))
    return kw in lower


def _classify_error_text(text: str) -> dict[str, object]:
    lower = text.lower()
    for keywords, attrs in _ERROR_RULES:
        if any(_match_keyword(kw, lower) for kw in keywords):
            return {**attrs}
    return {**_UNKNOWN_ERROR}


def _classify_error_shell(msg: ToolMessage, content: str) -> dict[str, object] | None:
    """Return category attributes when a fetched page is an HTTP error page.

    A fetch of a missing URL succeeds at the transport layer, so none of the branches
    above apply and the server's error page reaches the model stamped
    ``status="success"`` — counted as evidence it never contained (issue #4273).

    The signal is the *extracted title*: error pages from nginx / Apache / IIS /
    Cloudflare all render with the status line as their heading and only server
    boilerplate as the body ("# 404 Not Found" over "nginx/1.24.0"). Matching is by
    equality after normalization, never substring, so a document merely *about* a
    status keeps its title's other words and is rejected: "404 Ways to Cook Rice" and
    "Not Found: a short history of the 404" both survive as successes.

    Content length deliberately plays no part — measured against real error pages it
    does not separate (an IIS 404 renders to 193 chars, a genuine article to 202).

    This is the provider-agnostic fallback only. The authoritative signal is the
    provider's own status code, which stays at the web_fetch boundary (Browserless
    surfaces ``X-Response-Code`` per #4239); a page whose title is not a status line
    remains that layer's job.
    """
    if msg.name not in _PAGE_CONTENT_TOOL_NAMES:
        return None
    title = next((line for line in content.splitlines() if line.strip()), "")
    phrase = _as_status_line(title.lstrip("#").strip())
    error_type = _ERROR_SHELL_PHRASES.get(phrase) if phrase else None
    return {**_ATTRS_BY_ERROR_TYPE[error_type]} if error_type else None


def _as_status_line(title: str) -> str | None:
    """Reduce a page title to its bare reason phrase, or None if it carries content.

    "404 Not Found" -> "not found"; "404 - File or directory not found." -> "not found";
    "404 Ways to Cook Rice" -> "ways to cook rice" (words survive, so it is a document).
    """
    words = re.sub(r"[^0-9a-z]+", " ", title.lower()).split()
    # 将领先状态代码和通用名词按任一顺序脱去——服务器同时写入"
    # 404-文件或目录未找到"和" HTTP 错误404-未找到".
    while words and (words[0] in _STATUS_TITLE_FILLER or (len(words[0]) == 3 and words[0].isdigit() and 400 <= int(words[0]) <= 599)):
        words = words[1:]
    return " ".join(words) or None


def _make_meta(*, status: str, source: str, error_type: str | None = None, recoverable_by_model: bool = True, recommended_next_action: str = "continue") -> dict[str, object]:
    return {
        "status": status,
        "error_type": error_type,
        "recoverable_by_model": recoverable_by_model,
        "recommended_next_action": recommended_next_action,
        "source": source,
    }


def stamp_exception_meta(msg: ToolMessage, exc_info: str) -> ToolMessage:
    """Stamp deerflow_tool_meta with source='exception' onto an exception-derived ToolMessage.

    Unlike normalize_tool_message (which preserves existing stamps), this function always
    overwrites any pre-existing TOOL_META_KEY entry.  Exception-derived classification is
    more authoritative than a tool's own return-time stamp.
    """
    attrs = _classify_error_text(exc_info)
    updated_kwargs = dict(msg.additional_kwargs or {})
    updated_kwargs[TOOL_META_KEY] = _make_meta(status="error", source="exception", **attrs)
    msg.additional_kwargs = updated_kwargs
    return msg


# 结构化任务/增殖剂故障(见副剂/status_contract.py。这些
# 生产者将权威地位置于 additional_kwargs["
# subagent_status" ] 离开时 ToolMessage状态 LangChain
# '默认的"成功",并且使用不从"错误:"开始的显示文本——所以内容
# 修饰单是错误地将它们贴上成功标签。 任何内容分析之前，都尊重结构化的字段。
_SUBAGENT_FAILURE_STATUSES = frozenset({"failed", "cancelled", "timed_out", "polling_timed_out"})


def normalize_tool_message(msg: ToolMessage) -> ToolMessage:
    """Attach tool status, correcting legacy bash analysis that missed an exit."""
    content = msg.content if isinstance(msg.content, str) else ""
    bash_status = bash_exit_status(content) if msg.name in BASH_TOOL_NAMES else None
    failed_bash = bash_status is not None and bash_status[0] == "error"
    existing = (msg.additional_kwargs or {}).get(TOOL_META_KEY)
    if existing is not None:
        # 明确制作邮票仍然具有权威性。旧的检查点可以
        # 包含一个提供者报告失败退出的通用分析成功。
        if not (failed_bash and isinstance(existing, dict) and existing.get("source") == "content_analysis" and existing.get("status") == "success"):
            return msg

    kwargs = msg.additional_kwargs or {}
    subagent_status = kwargs.get("subagent_status")
    if subagent_status in _SUBAGENT_FAILURE_STATUSES:
        error_text = kwargs.get("subagent_error")
        if not isinstance(error_text, str) or not error_text:
            error_text = msg.content if isinstance(msg.content, str) else ""
        attrs = _classify_error_text(str(error_text))
        meta = _make_meta(status="error", source="tool_return", **attrs)
        updated_kwargs = dict(kwargs)
        updated_kwargs[TOOL_META_KEY] = meta
        msg.additional_kwargs = updated_kwargs
        return msg

    # 预计算一次。由下方的部分-成功标记检查再用，以避免每_PARTIAL_MARKERS
    # 输入生成器内一次调用 content.lower ().
    content_lower = content.lower()

    # 非标准错误:工具返回状态="error",没有"Error:"前缀会。
    # ToolErrorHandlingMiddleware 的实际例外由
    # stamp_exception_meta 预先加印出，并提前退出——它们从未到达这
    # 个分支。 ) Try JSON 提取首先所以分类只使用"error"字段值，而
    # 不是偶然出现在其他 JSON 字段( e.g. "query")中的关键词。
    if msg.status == "error" and not content.startswith(_ERROR_PREFIX):
        json_error = _extract_json_error_text(content)
        if json_error is not None:
            attrs = _classify_error_text(json_error)
        else:
            # 确定内容是否为一个 JSON 对象， 它只是没有“ error” 密钥。
            # 如果是这样，则从生 JSON 字符串中进行 NOT 分类——附带字
            # 段值 e.g. {" user_id ":401}"会假象地匹配关键
            # 词规则并硬地阻塞工具。 只有当内容无效时才将生文本分类 JSON.
            try:
                is_json_dict = isinstance(json.loads(content), dict)
            except (json.JSONDecodeError, ValueError):
                is_json_dict = False
            attrs = {**_UNKNOWN_ERROR} if is_json_dict else _classify_error_text(content)
        meta = _make_meta(status="error", source="tool_return", **attrs)
    elif content.startswith(_ERROR_PREFIX):
        attrs = _classify_error_text(content[len(_ERROR_PREFIX) :])
        meta = _make_meta(status="error", source="tool_return", **attrs)
    elif (json_error := _extract_json_error_text(content)) is not None:
        if msg.name == "read_file":
            # 原生读取回文文件文本，而不是工具出错信封。
            # 以上明显失误仍优先于文件内容。
            meta = _make_meta(status="success", source="content_analysis")
        else:
            attrs = _classify_error_text(json_error)
            meta = _make_meta(status="error", source="tool_return", **attrs)
    elif failed_bash:
        # 非零壳出厂不会引起 Python 例外。 保持可回收
        # 性:grep/diff和诊断探针可以合法地使用 1.
        # 不从任意 stdout 数字中得出认证/停止分类。
        meta = _make_meta(status="error", source="content_analysis", **_UNKNOWN_ERROR)
    elif (shell_attrs := _classify_error_shell(msg, content)) is not None:
        meta = _make_meta(status="error", source="content_analysis", **shell_attrs)
    elif any(m in content_lower for m in _PARTIAL_MARKERS):
        meta = _make_meta(
            status="partial_success",
            source="content_analysis",
            recommended_next_action="rewrite_query",
        )
    else:
        meta = _make_meta(status="success", source="content_analysis")

    updated_kwargs = dict(msg.additional_kwargs or {})
    updated_kwargs[TOOL_META_KEY] = meta
    msg.additional_kwargs = updated_kwargs
    return msg


def _command_messages(result: Command) -> list | tuple | None:
    update = result.update
    if not isinstance(update, dict):
        return None
    messages = update.get("messages")
    if isinstance(messages, ToolMessage):
        return [messages]
    if isinstance(messages, (list, tuple)):
        return messages
    return None


def normalize_tool_result(result: ToolMessage | Command, *, tool_call_id: str = "") -> ToolMessage | Command:
    """Normalize a tool result, handling Command wrappers transparently.

    When ``tool_call_id`` is provided, only the matching ``ToolMessage`` inside a
    Command is stamped. Other Command fields and unrelated messages are left intact.
    Producer-supplied ``deerflow_tool_meta`` is preserved by ``normalize_tool_message``.
    """
    if isinstance(result, ToolMessage):
        return normalize_tool_message(result)
    messages = _command_messages(result)
    if messages is None:
        return result
    for message in messages:
        if not isinstance(message, ToolMessage):
            continue
        if tool_call_id and str(message.tool_call_id) != tool_call_id:
            continue
        normalize_tool_message(message)
    return result
