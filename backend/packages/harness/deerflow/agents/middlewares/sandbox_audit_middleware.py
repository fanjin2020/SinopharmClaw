"""SandboxAuditMiddleware - bash command security auditing."""

import json
import logging
import re
import shlex
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from deerflow.agents.thread_state import ThreadState

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 命令分类规则
# ---------------------------------------------------------------------------

# 输出对 * 执行* 有危险的可执行文件。 使用下面的命令替换规则。
# ``\b`` 防止匹配仅从其中之一开始的无关名称 ``shellcheck``,
# ``shasum``, ``pythonic-tool``。
_RISKY_SUBSTITUTION_EXECUTABLES = r"(?:curl|wget|bash|sh|python[\d.]*|ruby|perl|base64)\b"

# 在其拼写中，一个替代的打开其中的可执行文件:
# ``$(cmd``, ``<(cmd``,或者背反式，没有括
# 号。共享一个打开器就是保存 ``eval `卷曲 u 调取
# ` `` 避免通过只为 ``eval $(curl u)``.
_RISKY_SUBSTITUTION = rf"(?:[$<]\(\s*|`\s*){_RISKY_SUBSTITUTION_EXECUTABLES}"

# 执行 * 代码字符串* 的翻译员们交给他们作为参数， 以及接收它的旗帜 :
# ``-c`` (贝壳，蟒蛇), ``-e`` (perl/ruby/节
# 点), ``-p`` (perl/node 打印回路), ``-r`` (
# php) 无论旗子收到什么，都会被执行，所以也执行一个危险的替代——与
# ``eval``/``source``,用一面旗帜来拼写。``<<<``)
# 到达同一个地方，通过 stdin.
#
# 这些是立场盲: ``bash -c`` 是一个执行
# 上下文， 包括作为对其它事物的论据
# ``xargs sh -c "$(curl url)"``。
# 头旗重复被限制， 因此交替不能在长输入上倒行逆行。
_CODE_STRING_INTERPRETERS = r"(?:(?:ba|da|k|z)?sh|python[\d.]*|perl|ruby|node|php)"
_LEADING_FLAGS = r"(?:-\w+\s+){0,4}"
# a stdin 重定向或程序操作前的旗帜还包括光 `-` ("从
# stdin 读出程序")和长形式。 以它的值为下个单词 `-o pipefail`,
# `--rcfile f` 的旗帜可以隐藏出两种形式。其价值与
# 这个heuristic(一个有文献记载的空白)的脚本参数是无法区分的。
_STDIN_SCRIPT_FLAGS = r"(?:--?[-\w]*\s+){0,4}"

# 命令位置并不总是第一个字符: POSIX shell允许引导可变任务，执
# 行包装员在命令位置保留所遵循的内容 ``FOO=1 $(curl url)``,
# ``env FOO=1 $(curl url)``,
# ``nohup $(curl url)``. 指派分支不能匹配 ``x=$(curl url)``,
# 因为它需要在任务和替换之间有白空间，所以允许保留值位置。
# 重复的被限制在长输入上，避免回溯回溯。
_COMMAND_POSITION_PREFIX = r"(?:(?:env|command|builtin|exec|nohup|time|sudo|doas)\s+|\w+=\S*\s+){0,8}"

# 每一种图案在导入时都会编译一次。
_HIGH_RISK_PATTERNS: list[re.Pattern[str]] = [
    # -- -- 原规则(保留) -- --
    re.compile(r"rm\s+-[^\s]*r[^\s]*\s+(/\*?|~/?\*?|/home\b|/root\b)\s*$"),
    re.compile(r"dd\s+if="),
    re.compile(r"mkfs"),
    re.compile(r"cat\s+/etc/shadow"),
    re.compile(r">+\s*/etc/"),
    # -- -- -- 管子到sh/bash(一般化，取代旧的卷曲----)
    re.compile(r"\|\s*(ba)?sh\b"),
    # --- eval/ source 执行一个替代， 不管它的位置如何。 拼写
    # `.` 是故意的 * not * 这里: 作为路径参数 `du -sh. $(curl u)`,
    # 一个点是值位置， 所以它只在命令位置上匹配， 如下。 --
    re.compile(rf"\b(?:eval|source)\s+[\"']?{_RISKY_SUBSTITUTION}"),
    # `eval. $(curl u)` 执行相同的取出的内容， 移除一个步骤:
    # eval 重分出所建的点， 从而源取替代的输出。
    # `_COMMAND_POSITION_PREFIX` 仍然承认包装 `eval env. $(curl u)`.
    re.compile(rf"\b(?:eval|source)\s+{_COMMAND_POSITION_PREFIX}\.\s+[\"']?{_RISKY_SUBSTITUTION}"),
    # - 翻译的代码字符串旗也是执行语境 -
    re.compile(rf"\b{_CODE_STRING_INTERPRETERS}\s+{_LEADING_FLAGS}-[cepr]\s+[\"']?{_RISKY_SUBSTITUTION}"),
    re.compile(rf"\b{_CODE_STRING_INTERPRETERS}\s+{_LEADING_FLAGS}<<<\s*[\"']?{_RISKY_SUBSTITUTION}"),
    # - 基数64 解码管执行 --
    re.compile(r"base64\s+.*-d.*\|"),
    # -- -- 覆盖系统二进制 -- --
    re.compile(r">+\s*(/usr/bin/|/bin/|/sbin/)"),
    # -- -- 覆盖 shell 启动文件 -- --
    re.compile(r">+\s*~/?\.(bashrc|profile|zshrc|bash_profile)"),
    # -- -- 处理环境泄漏 -- --
    re.compile(r"/proc/[^/]+/environ"),
    # - 动态连线劫持(一步升级) -
    re.compile(r"\b(LD_PRELOAD|LD_LIBRARY_PATH)\s*="),
    # -- -- -- 击打内置网络( 旁接工具允许列表) -- --
    re.compile(r"/dev/tcp/"),
    # --- 进程递归派生检测规则。与 skills/skillscan/orchestrator.py
    # 中的 _FORK_BOMB_PATTERN 保持字节一致。 ---
    re.compile(r"(?P<fn>[^\s(){};|&]{1,64})\(\)\s*\{[^{}]{0,2048}\|\s*[^{}\s&]{0,64}(?P=fn)\s*&"),  # :(){ :|:& };:
    re.compile(r"while\s+true.*&\s*done"),  # 和 true; 击打和完成
]

# *command 位置* 中的命令替换: 替换结
# 果成为运行的命令， 因此获取或解释的内容被执行。
#
# 这些都与一个子命令相匹配， 绝不与整个复合
# 字符串相匹配， 因为位置是区分两种形状的:
#
#   $( curl url) 执行下载的内容 $ (cul)
#   $ (curl url) 将输出捕获成可变
#   $ (curl url) 将输出传递为参数 → 通过
#
# 先前的无忧无虑的规则无法将他们分开，
# 拒绝日常产出捕获(问题#4611.
_HIGH_RISK_COMMAND_POSITION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(rf"^{_COMMAND_POSITION_PREFIX}[\"']?\$\(\s*{_RISKY_SUBSTITUTION_EXECUTABLES}"),
    re.compile(rf"^{_COMMAND_POSITION_PREFIX}[\"']?`\s*{_RISKY_SUBSTITUTION_EXECUTABLES}"),
    # `.` 是那个 POSIX 拼写 `source` 并执行
    # 它所交接的替换。安乔林保持它处于命令位置:一个点，即普通路
    # 径参数(`du -sh . $(curl u)`保持值位。
    re.compile(rf"^{_COMMAND_POSITION_PREFIX}\.\s+[\"']?{_RISKY_SUBSTITUTION}"),
]

# `cmd < <(curl u)` 只是当* nothing * 其它提供程
# 序时执行: 脚本操作 `bash < <(curl u) consumer.sh`
# 或无执行旗 `bash -n < <(curl u)` 将取取来字节作
# 为数据保存， `.` / `source` 需要文件名， 因此他们根本不读取
# stdin 的程序。 这不只是一个固定模式可以表达， 所以它从符号中决定了。
# 列表中选择。
_STDIN_SUBSTITUTION_RE = re.compile(rf"<\s*<\s*\(\s*{_RISKY_SUBSTITUTION_EXECUTABLES}[^)]*\)")
_STDIN_TRAILING_OPERATOR_RE = re.compile(r"^\s*(?:$|[|;&<>)(])")
_SHELL_NOEXEC_RE = re.compile(r"(?:^|\s)(?:-n|--noexec)(?=\s|$)")
_SHELL_INTERPRETER_RE = re.compile(r"^(?:ba|da|k|z)?sh$")
_STDIN_INTERPRETER_HEAD_RE = re.compile(rf"^{_COMMAND_POSITION_PREFIX}({_CODE_STRING_INTERPRETERS})\s+({_STDIN_SCRIPT_FLAGS})(?=<\s*<\s*\()")

# 翻译者将进程替换作为它的 *operand * `bash <(curl u)`
# 运行取取的字节作为程序。 替换是文件名，而不是重定向。 前面的脚本操作
# `bash script.sh <(curl u)` 保留它为普通的参数， 并且一个
# noexect shell `bash -n <(curl u)` 仅将其解析。
_PROCESS_SUBSTITUTION_RE = re.compile(rf"<\s*\(\s*{_RISKY_SUBSTITUTION_EXECUTABLES}[^)]*\)")
_PROCESS_SUBSTITUTION_PROGRAM_RE = re.compile(rf"^{_COMMAND_POSITION_PREFIX}({_CODE_STRING_INTERPRETERS})\s+({_STDIN_SCRIPT_FLAGS})(?=<\s*\()")


def _stdin_program_substitution(command: str) -> bool:
    """Return True when *command* feeds a fetched program to an interpreter on stdin.

    The interpreter must be in command position, the process substitution must be
    its stdin redirect, there must be no script operand after the redirect, and a
    shell must not be in noexec mode.
    """
    head = _STDIN_INTERPRETER_HEAD_RE.match(command)
    if head is None:
        return False
    interpreter, flags = head.group(1), head.group(2)
    if _SHELL_INTERPRETER_RE.match(interpreter) and _SHELL_NOEXEC_RE.search(flags):
        return False
    rest = command[head.end() :]
    substitution = _STDIN_SUBSTITUTION_RE.match(rest)
    if substitution is None:
        return False
    return bool(_STDIN_TRAILING_OPERATOR_RE.match(rest[substitution.end() :]))


def _process_substitution_program(command: str) -> bool:
    """Return True when *command* hands a fetched process substitution to an interpreter as its program.

    The interpreter must be in command position and the substitution its first
    operand: a script operand in front keeps it an argument, and a shell in
    noexec mode only parses it.
    """
    head = _PROCESS_SUBSTITUTION_PROGRAM_RE.match(command)
    if head is None:
        return False
    if _SHELL_INTERPRETER_RE.match(head.group(1)) and _SHELL_NOEXEC_RE.search(head.group(2)):
        return False
    return bool(_PROCESS_SUBSTITUTION_RE.match(command[head.end() :]))


_MEDIUM_RISK_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"chmod\s+777"),
    re.compile(r"pip3?\s+install"),
    re.compile(r"apt(-get)?\s+install"),
    # sudo/su: no-op under Docker root; warn so LLM is aware
    re.compile(r"\b(sudo|su)\b"),
    # PATH 修改:长攻击链，警告而不是封锁
    re.compile(r"\bPATH\s*="),
]

# 输出端的外壳出站标记(镜像 ``sandbox.tools._BASH_EXIT_MARKER_TAIL_RE``,
# 外加一赤色 ``Exit Code: N`` ):
# 本地 ``Exit Code: N`` 和远程
# ``Command exited with code N``. 远程提供方将后者作为整个
# 输出输出。它与其他输出相匹配，因此警告在两种形式之后都永远不会降落。
_EXIT_MARKER_TAIL_RE = re.compile(r"(?:(?:^|\n)Exit Code: -?\d+|\n?Command exited with code -?\d+)\s*$")
_SILENT_EXIT_MARKER_RE = re.compile(r"Command exited with code -?\d+")


# 异端文件头及其分界符: ``<<EOF``, ``<< EOF``,
# ``<<-EOF``, ``<<\EOF``, ``<<'EOF'``,
# ``<<"EOF"``需要两个警卫来保持 ``<<<`` (此处一弦，无相体) 从开口:
# 望头人第一次拒绝它 ``<``后方的外观停止了它的后行 ``<<`` 从后
# 面匹配一个字符， 在哪里 ``<<< "text"`` 否则，将读作一个异端
# 与分隔符 ``text`` 相通。
_HEREDOC_HEADER = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(?:\\?([A-Za-z_][\w.-]*)|'([^'\n]*)'|\"([^\"\n]*)\")")


def _consume_heredoc_bodies(command: str, pos: int, delimiters: list[str]) -> int:
    """Return the index just past the bodies of the *delimiters* opened so far.

    Bodies are consumed in the order their headers appeared, each running until a
    line whose stripped content equals its delimiter (``<<-`` strips leading tabs,
    which ``strip()`` covers). An unterminated body consumes the rest of the
    string: everything after the header genuinely is body, and there is no later
    statement to find.
    """
    for delimiter in delimiters:
        while pos < len(command):
            newline = command.find("\n", pos)
            if newline == -1:
                return len(command)
            line = command[pos:newline]
            pos = newline + 1
            if line.strip() == delimiter:
                break
        else:
            return len(command)
    return pos


def _split_compound_command(command: str, *, split_pipes: bool = False) -> list[str]:
    """Split a compound command into sub-commands (quote-aware).

    Scans the raw command string so unquoted shell control operators are
    recognised even when they are not surrounded by whitespace
    (e.g. ``safe;rm -rf /`` or ``rm -rf /&&echo ok``). Operators inside
    quotes are ignored. If the command ends with an unclosed quote or a
    dangling escape, return the whole command unchanged (fail-closed —
    safer to classify the unsplit string than silently drop parts).

    Sequencing operators (``&&``, ``||``, ``;``) split, and so does an unquoted
    newline — it separates statements exactly like ``;``, so leaving it joined let
    ``echo hi\\n$(curl url)`` evade the anchored command-position rules that
    ``echo hi; $(curl url)`` triggers, despite identical shell semantics.

    A heredoc body is data, not statements: its newlines and operators are file
    content. Headers (``<<EOF``, ``<<-EOF``, ``<<'EOF'``) are therefore recorded
    as they are read and their bodies consumed verbatim at the newline that
    starts them, so a body line beginning with ``$(curl url)`` is not promoted to
    command position. ``<<<`` is a here-string, not a heredoc, and does not open
    one; neither does a ``<<`` inside ``$(( ... ))`` or ``(( ... ))``, where it is
    a bit shift whose right operand would otherwise read as a delimiter that never
    appears — swallowing the rest of the command. This is a heuristic, not shell
    parsing — the goal is only to avoid manufacturing command positions that the
    shell would never create, and to avoid destroying real ones.

    Pipes do not split by default, because a pipeline is one logical command.
    Pass ``split_pipes=True`` to also split on ``|``, which is what
    command-position detection needs — the word after a pipe starts a new
    command. Rules that span a pipe (``| sh``, ``base64 -d | ...``) are matched by
    the whole-command scan in :func:`_classify_command`, so they are unaffected by
    the extra split.
    """
    parts: list[str] = []
    current: list[str] = []
    pending_heredocs: list[str] = []
    in_single_quote = False
    in_double_quote = False
    arithmetic_depth = 0
    escaping = False
    index = 0

    while index < len(command):
        char = command[index]

        if escaping:
            current.append(char)
            escaping = False
            index += 1
            continue

        if char == "\\" and not in_single_quote:
            current.append(char)
            escaping = True
            index += 1
            continue

        if char == "'" and not in_double_quote:
            in_single_quote = not in_single_quote
            current.append(char)
            index += 1
            continue

        if char == '"' and not in_single_quote:
            in_double_quote = not in_double_quote
            current.append(char)
            index += 1
            continue

        if not in_single_quote and not in_double_quote:
            # 算术内部 ``<<`` 是有点偏移，而不是偏移，一
            # 个从未出现过分界线的幽灵头头会吞噬其余命令。两者
            # ``$((... ))`` 和赤算指令
            # ``((... ))`` 都被跟踪。未关闭的 ``((``
            # 留下了深度正向，它只禁用异端语检测——新行保留
            # 分头行动，所以失败方向是看
            # 到更多的指挥位置而不是更少。
            if char == "(" and command.startswith("((", index):
                arithmetic_depth += 1
                current.append("((")
                index += 2
                continue
            if arithmetic_depth and char == ")" and command.startswith("))", index):
                arithmetic_depth -= 1
                current.append("))")
                index += 2
                continue
            # 头头只能从 ``<`` 开始。 检查后， 才
            # 会让 regex 远离长命令中的其他每个字符。
            if char == "<" and not arithmetic_depth:
                heredoc = _HEREDOC_HEADER.match(command, index)
                if heredoc:
                    pending_heredocs.append(next(group for group in heredoc.groups() if group is not None))
                    current.append(heredoc.group(0))
                    index = heredoc.end()
                    continue
            if char == "\n":
                # 遵循异端语头的新行是语句分隔
                # 符，其正文属于被关闭的语句。
                if pending_heredocs:
                    body_end = _consume_heredoc_bodies(command, index + 1, pending_heredocs)
                    pending_heredocs = []
                    current.append(command[index:body_end])
                    index = body_end
                else:
                    index += 1
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                continue
            if command.startswith("&&", index) or command.startswith("||", index):
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                index += 2
                continue
            # 检查后"QQ",所以一个"QQ"不能偷那个操作员。
            if split_pipes and char == "|":
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                index += 1
                continue
            if char == ";":
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                index += 1
                continue

        current.append(char)
        index += 1

    # 解密引用或拖放 ~ 已关闭， 返回全部命令 ~
    if in_single_quote or in_double_quote or escaping:
        return [command]

    part = "".join(current).strip()
    if part:
        parts.append(part)
    return parts if parts else [command]


def _matches_high_risk(candidate: str) -> bool:
    """Return True if *candidate* (one sub-command) matches any high-risk rule."""
    if any(pattern.search(candidate) for pattern in _HIGH_RISK_PATTERNS):
        return True
    # 安克:只对单个子命令有意义，而不是复合串。
    return any(pattern.match(candidate) for pattern in _HIGH_RISK_COMMAND_POSITION_PATTERNS)


def _classify_single_command(command: str) -> str:
    """Classify a single (non-compound) command. Return 'block', 'warn', or 'pass'."""
    normalized = " ".join(command.split())

    if _matches_high_risk(normalized):
        return "block"

    if _stdin_program_substitution(normalized):
        return "block"

    if _process_substitution_program(normalized):
        return "block"

    # 也试试用分解的符号来检测高风险
    try:
        tokens = shlex.split(command)
        joined = " ".join(tokens)
        if _matches_high_risk(joined):
            return "block"
    except ValueError:
        # Heredocs 和其他多行 shell 窗体可能有效但
        # 无法被 slex 解析。 Raw 高风险模式已经检查过。
        pass

    for pattern in _MEDIUM_RISK_PATTERNS:
        if pattern.search(normalized):
            return "warn"

    return "pass"


def _classify_command(command: str) -> str:
    """Return 'block', 'warn', or 'pass'.

    Strategy:
    1. First scan the *whole* raw command against high-risk patterns. This
       catches structural attacks like ``while true; do bash & done`` or
       ``:(){ :|:& };:`` that span multiple shell statements — splitting them
       on ``;`` would destroy the pattern context.
    2. Then split compound commands (e.g. ``cmd1 && cmd2 ; cmd3``) and
       classify each sub-command independently. The most severe verdict wins.
    """
    # 传出1:全能指令高危险扫描(捕获多声明模式)
    normalized = " ".join(command.split())
    for pattern in _HIGH_RISK_PATTERNS:
        if pattern.search(normalized):
            return "block"

    # 传出2: 每一个子命令分类。 管道在此分割， 因为管道后这个词开始
    # 一个新的命令位置 ``echo hi | $(curl...)``。
    sub_commands = _split_compound_command(command, split_pipes=True)
    worst = "pass"
    for sub in sub_commands:
        verdict = _classify_single_command(sub)
        if verdict == "block":
            return "block"  # 短路:不会变坏
        if verdict == "warn":
            worst = "warn"
    return worst


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class SandboxAuditMiddleware(AgentMiddleware[ThreadState]):
    """Bash command security auditing middleware.

    For every ``bash`` tool call:
    1. **Command classification**: regex + shlex analysis grades commands as
       high-risk (block), medium-risk (warn), or safe (pass).
    2. **Audit log**: every bash call is recorded as a structured JSON entry
       via the standard logger (visible in gateway.log).

    High-risk commands (e.g. ``rm -rf /``, ``curl url | bash``) are blocked:
    the handler is not called and an error ``ToolMessage`` is returned so the
    agent loop can continue gracefully.

    Medium-risk commands (e.g. ``pip install``, ``chmod 777``) are executed
    normally; a warning is appended to the tool result so the LLM is aware.
    """

    state_schema = ThreadState

    # ------------------------------------------------------------------
    # 辅助函数
    # ------------------------------------------------------------------

    def _get_thread_id(self, request: ToolCallRequest) -> str | None:
        runtime = request.runtime  # ToolRuntime;在测试中可能与无异
        if runtime is None:
            return None
        ctx = getattr(runtime, "context", None) or {}
        thread_id = ctx.get("thread_id") if isinstance(ctx, dict) else None
        if thread_id is None:
            cfg = getattr(runtime, "config", None) or {}
            thread_id = cfg.get("configurable", {}).get("thread_id")
        return thread_id

    _AUDIT_COMMAND_LIMIT = 200

    def _write_audit(self, thread_id: str | None, command: str, verdict: str, *, truncate: bool = False) -> None:
        audited_command = command
        if truncate and len(command) > self._AUDIT_COMMAND_LIMIT:
            audited_command = f"{command[: self._AUDIT_COMMAND_LIMIT]}... ({len(command)} chars)"
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "thread_id": thread_id or "unknown",
            "command": audited_command,
            "verdict": verdict,
        }
        logger.info("[SandboxAudit] %s", json.dumps(record, ensure_ascii=False))

    def _build_block_message(self, request: ToolCallRequest, reason: str) -> ToolMessage:
        tool_call_id = str(request.tool_call.get("id") or "missing_id")
        return ToolMessage(
            content=f"Command blocked: {reason}. Please use a safer alternative approach.",
            tool_call_id=tool_call_id,
            name="bash",
            status="error",
        )

    def _append_warn_to_result(self, result: ToolMessage | Command, command: str) -> ToolMessage | Command:
        """Append a warning note to the tool result for medium-risk commands."""
        if not isinstance(result, ToolMessage):
            return result
        warning = f"\n\n⚠️ Warning: `{command}` is a medium-risk command that may modify the runtime environment."
        if isinstance(result.content, list):
            new_content = list(result.content) + [{"type": "text", "text": warning}]
        else:
            content = str(result.content)
            if _SILENT_EXIT_MARKER_RE.fullmatch(content.strip()):
                # 整个输出 IS 出站标记。证据消费者完
                # 全匹配，所以任何添加的文本都会去除故障。
                return result
            # 保留一个末端的出站标记: 证明消费者锁定在上以
            # 恢复真实的外壳状态(见沙盒/ tools.py.
            marker = _EXIT_MARKER_TAIL_RE.search(content)
            cut = marker.start() if marker else len(content)
            new_content = content[:cut] + warning + content[cut:]
        # model_copy 保存 additional_kwargs deerflow_tool_meta,产物和代号。
        return result.model_copy(update={"content": new_content})

    # ------------------------------------------------------------------
    # 输入消毒
    # ------------------------------------------------------------------

    # 正常的bash命令很少超过几百个字符。 10,000个字远远高于任
    # 何合法使用大小写， 却只有Linux ARG_MAX 的一小部分。
    # 任何更长的都是几乎肯定的请求数据
    # 注射或基码64-被编码的攻击弦。
    _MAX_COMMAND_LENGTH = 10_000

    def _validate_input(self, command: str) -> str | None:
        """Return ``None`` if *command* is acceptable, else a rejection reason."""
        if not command.strip():
            return "empty command"
        if len(command) > self._MAX_COMMAND_LENGTH:
            return "command too long"
        if "\x00" in command:
            return "null byte detected"
        return None

    # ------------------------------------------------------------------
    # 核心逻辑( 同步路径和同步路径共享)
    # ------------------------------------------------------------------

    def _pre_process(self, request: ToolCallRequest) -> tuple[str, str | None, str, str | None]:
        """
        Returns (command, thread_id, verdict, reject_reason).
        verdict is 'block', 'warn', or 'pass'.
        reject_reason is non-None only for input sanitisation rejections.
        """
        args = request.tool_call.get("args", {})
        raw_command = args.get("command")
        command = raw_command if isinstance(raw_command, str) else ""
        thread_id = self._get_thread_id(request)

        # 1个输入消毒——在正则ex分析前拒绝错误输入
        reject_reason = self._validate_input(command)
        if reject_reason:
            self._write_audit(thread_id, command, "block", truncate=True)
            logger.warning("[SandboxAudit] INVALID INPUT thread=%s reason=%s", thread_id, reject_reason)
            return command, thread_id, "block", reject_reason

        # 2个分类命令
        verdict = _classify_command(command)

        # 3个审计日志
        self._write_audit(thread_id, command, verdict)

        if verdict == "block":
            logger.warning("[SandboxAudit] BLOCKED thread=%s cmd=%r", thread_id, command)
        elif verdict == "warn":
            logger.warning("[SandboxAudit] WARN (medium-risk) thread=%s cmd=%r", thread_id, command)

        return command, thread_id, verdict, None

    # ------------------------------------------------------------------
    # wrap_tool_call hooks
    # ------------------------------------------------------------------

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        if request.tool_call.get("name") != "bash":
            return handler(request)

        command, _, verdict, reject_reason = self._pre_process(request)
        if verdict == "block":
            reason = reject_reason or "security violation detected"
            return self._build_block_message(request, reason)
        result = handler(request)
        if verdict == "warn":
            result = self._append_warn_to_result(result, command)
        return result

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        if request.tool_call.get("name") != "bash":
            return await handler(request)

        command, _, verdict, reject_reason = self._pre_process(request)
        if verdict == "block":
            reason = reject_reason or "security violation detected"
            return self._build_block_message(request, reason)
        result = await handler(request)
        if verdict == "warn":
            result = self._append_warn_to_result(result, command)
        return result
