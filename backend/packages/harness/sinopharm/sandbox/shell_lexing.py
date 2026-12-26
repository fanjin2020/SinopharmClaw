"""识别 shell 命令中的词、引用、运算符和路径片段。"""

import re
import shlex
import string

# 识别 REST 模板等单标识符占位符，供 shell 路径检查排除文字片段。
_IDENTIFIER_BRACE_BLOCK_PATTERN = re.compile(r"\{([^{}]*)\}")

_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_URL_WITH_SCHEME_PATTERN = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)

_URL_IN_COMMAND_PATTERN = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s\"'`;&|<>()]+", re.IGNORECASE)

_DOTDOT_PATH_SEGMENT_PATTERN = re.compile(r"(?:^|[/\\=])\.\.(?:$|[/\\])")

_LOCAL_BASH_COMMAND_WRAPPERS = {"command", "builtin"}

_LOCAL_BASH_COMMAND_PREFIX_KEYWORDS = {"!", "{", "case", "do", "elif", "else", "for", "if", "select", "then", "time", "until", "while"}

_LOCAL_BASH_COMMAND_END_KEYWORDS = {"}", "done", "esac", "fi"}

_SHELL_COMMAND_SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")"}

_SHELL_REDIRECTION_OPERATORS = {
    "<",
    ">",
    "<<",
    ">>",
    "<<<",
    "<>",
    ">&",
    "<&",
    "&>",
    "&>>",
    ">|",
}


def _is_non_file_url_token(token: str) -> bool:
    """Return True for URL tokens that should not be interpreted as paths."""
    values = [token]
    if "=" in token:
        values.append(token.split("=", 1)[1])

    for value in values:
        match = _URL_WITH_SCHEME_PATTERN.match(value)
        if match and not value.lower().startswith("file://"):
            return True
    return False


def _non_file_url_spans(command: str) -> list[tuple[int, int]]:
    spans = []
    for match in _URL_IN_COMMAND_PATTERN.finditer(command):
        if not match.group().lower().startswith("file://"):
            spans.append(match.span())
    return spans


def _is_in_spans(position: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in spans)


def _has_dotdot_path_segment(token: str) -> bool:
    if _is_non_file_url_token(token):
        return False
    return bool(_DOTDOT_PATH_SEGMENT_PATTERN.search(token))


def _split_shell_tokens(command: str) -> list[str]:
    try:
        normalized = command.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ; ")
        lexer = shlex.shlex(normalized, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        # shell会拒绝后期引用的不正确。 保持验证
        # 的最佳效果， 而不是将语法错误变成安全信息。
        return command.split()


_SHELL_PATH_HARD_TERMINATORS = frozenset("\"'`;&|<>()")

_AWK_COMMAND_NAMES = frozenset({"awk", "gawk", "mawk", "nawk"})
# 值为下个单词的 awk 选项 ``-f`` 被单独处理:
# 这意味着没有内在程序， 因此第一个操作是输入文件。 任何
# 其他选项( gawk's ``--assign``,
# ``-e``,.) 也可能消耗下个单词， 所以它会放弃免责。
_AWK_OPTIONS_WITH_VALUE = frozenset({"-F", "-v"})
# 命令词能使后 ``awk`` 字运行出awk以外的东西，或重读所引用的文字:
# 定义 ``alias``, ``function``, ``name()``,
# 行走所处理， ``eval``,出处 ``hash -p``,
# ``enable -f`` (装入任何名下所建的一门内置)和 ``PATH`` 被重置。
# 命令中的任何一种，都丧失整个命
# 令的豁免。字数在基名后作比较。
_AWK_EXEMPTION_BLOCKING_COMMANDS = frozenset({".", "alias", "autoload", "enable", "eval", "function", "hash", "source"})
# 命令起步 ``name[...]=`` 绝不是awk的环境前缀，而zsh's
# ``functions[awk]=...`` / ``aliases[awk]=...`` 定义了函数或别名。
_SHELL_ARRAY_ASSIGNMENT_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\[")
# awk关键词，之后 ``/`` 会打开正格字元 ``print /re/``,
# 而关闭 ``)`` 的关键词会后有图案
# ``if (x) /re/`` 而不是分解 ``($2+$3)/2``.
_AWK_REGEX_KEYWORDS = frozenset({"case", "delete", "do", "else", "exit", "getline", "in", "print", "printf", "return"})
_AWK_CONDITION_KEYWORDS = frozenset({"for", "if", "while"})
_AWK_WORD_CHARS = frozenset(string.ascii_letters + string.digits + "_")
_SHELL_WORD_OPERATOR_CHARS = frozenset(";&|()<>\n\r")


def _awk_word_before(program: str, position: int) -> str | None:
    """The identifier, number or ``]`` that ends just before *position*, or None.

    Scans backward over spaces and tabs only, so the token must sit on the same
    line. Returns ``"]"`` or ``")"`` for a closing bracket, the word for an
    identifier or number, and None for anything else (operators, punctuation,
    start of line).
    """
    end = position
    while end > 0 and program[end - 1] in " \t":
        end -= 1
    if end == 0:
        return None
    if program[end - 1] in "])":
        return program[end - 1]
    start = end
    while start > 0 and program[start - 1] in _AWK_WORD_CHARS:
        start -= 1
    return program[start:end] or None


def _awk_program_code_spans(program: str, offset: int) -> list[tuple[int, int]] | None:
    """Spans of *program* (shifted by *offset*) that awk reads as code, not string text.

    A ``$NAME/`` in awk code is a field reference; inside a string literal it
    is text that ``system("...")`` or ``getline < "..."`` may hand to a shell,
    so string literals are left out. Rather than lex awk fully, walk the
    program once: a ``"`` toggles a string literal (``\\`` escapes inside),
    ``#`` outside one starts a comment that runs to the end of the line, and
    inside a literal ``/`` and ``#`` are plain text (``split($0, p, "/")``).
    A ``/`` outside a literal must be division, which in awk follows an
    identifier, number, ``]`` or a ``)`` that does not close an ``if``,
    ``while`` or ``for`` condition, all on the same line. Any other ``/``
    (``gsub(/"/, ...)``, ``if (x) /re/``, a ``/`` at the start of a line)
    opens a regex literal whose ``"`` would desynchronise the tracker, so
    return None and the caller grants no exemption.
    """
    spans: list[tuple[int, int]] = []
    in_string = False
    segment_start = 0
    open_parens: list[int] = []
    last_closed_opener: int | None = None
    position = 0
    while position < len(program):
        char = program[position]
        if in_string:
            if char == "\\":
                position += 1
            elif char == '"':
                in_string = False
                segment_start = position + 1
        elif char == '"':
            spans.append((offset + segment_start, offset + position))
            in_string = True
        elif char == "#":
            newline = program.find("\n", position)
            position = len(program) if newline == -1 else newline
            continue
        elif char == "(":
            open_parens.append(position)
        elif char == ")":
            last_closed_opener = open_parens.pop() if open_parens else None
        elif char == "/":
            word = _awk_word_before(program, position)
            if word == ")":
                if last_closed_opener is None or _awk_word_before(program, last_closed_opener) in _AWK_CONDITION_KEYWORDS:
                    return None
            elif word is None or word in _AWK_REGEX_KEYWORDS:
                return None
        position += 1
    if not in_string:
        spans.append((offset + segment_start, offset + len(program)))
    return spans


class _ShellWord:
    """One word of a scanned shell command.

    ``text`` is the word with quotes removed; ``single_quoted`` is the span of
    the word's content in the original command when the whole word is exactly
    one single-quoted string, else None. ``kind`` is ``"word"``, ``"op"`` (a
    command separator, including ``(`` and ``)``) or ``"redir"``.
    """

    __slots__ = ("kind", "single_quoted", "text")

    def __init__(self, kind: str, text: str, single_quoted: tuple[int, int] | None = None) -> None:
        self.kind = kind
        self.text = text
        self.single_quoted = single_quoted


def _scan_shell_words(command: str) -> list[list[_ShellWord]] | None:
    """Split *command* into word lists, one per command context, bash-style.

    The first list is the top-level command; every ``$(...)`` substitution adds
    its own list, since quoting starts afresh inside it and its first word is
    a command. Single quotes, double quotes with ``\\`` escapes, ``\\x``
    escapes, ``#`` comments at the start of a word, ``2>``-style redirections
    and the ``;``, ``&&``, ``||``, ``|``, ``|&``, ``&``, ``(``, ``)`` and
    newline separators follow bash. Returns None, so that no exemption is
    granted, for anything it does not model: a backslash-newline (bash splices
    the lines before parsing, which can spell ``awk`` across lines), backticks,
    ``$'...'`` strings, a heredoc, an unmatched ``)`` and unbalanced quotes.
    """
    if "\\\n" in command or "\\\r" in command:
        return None
    contexts: list[list[_ShellWord]] = []

    def scan(position: int, nested: bool) -> int | None:
        items: list[_ShellWord] = []
        contexts.append(items)
        text: list[str] = []
        quoted_spans: list[tuple[int, int]] = []
        in_word = False
        plain_so_far = True  # 还没有看到这个词中的引用或替代
        depth = 0
        n = len(command)

        def flush() -> None:
            nonlocal text, quoted_spans, in_word, plain_so_far
            if in_word:
                joined = "".join(text)
                span = quoted_spans[0] if len(quoted_spans) == 1 and quoted_spans[0][1] - quoted_spans[0][0] == len(joined) else None
                items.append(_ShellWord("word", joined, span))
            text, quoted_spans, in_word, plain_so_far = [], [], False, True

        while position < n:
            char = command[position]
            if char in " \t":
                flush()
                position += 1
            elif char == "#" and not in_word:
                newline = command.find("\n", position)
                position = n if newline == -1 else newline
            elif char in _SHELL_WORD_OPERATOR_CHARS:
                if char in "<>" and in_word and plain_so_far and "".join(text).isdigit():
                    text, in_word = [], False  # ``2>``:数字属于操作员
                flush()
                if char == ")":
                    if depth == 0:
                        return position + 1 if nested else None
                    depth -= 1
                    items.append(_ShellWord("op", ")"))
                    position += 1
                    continue
                if char == "(":
                    depth += 1
                end = position + 1
                group = "&|" if char in "&|" else "<>&|" if char in "<>" else ""
                while end < n and command[end] in group:
                    end += 1
                operator = command[position:end]
                if operator.startswith("<<") and not operator.startswith("<<<"):
                    return None  # 异端的躯体被外壳重读
                items.append(_ShellWord("redir" if char in "<>" else "op", operator))
                position = end
            elif char == "`":
                return None
            elif char == "'":
                end = command.find("'", position + 1)
                if end == -1:
                    return None
                quoted_spans.append((position + 1, end))
                text.append(command[position + 1 : end])
                in_word, plain_so_far = True, False
                position = end + 1
            elif char == '"':
                position += 1
                while position < n and command[position] != '"':
                    if command[position] == "\\":
                        position += 2
                    elif command[position] == "`":
                        return None
                    elif command.startswith("$(", position):
                        after = scan(position + 2, True)
                        if after is None:
                            return None
                        position = after
                    else:
                        position += 1
                if position >= n:
                    return None
                text.append("\x00")  # 不透明: 内容从来不是一个赤裸裸的 awk 程序
                in_word, plain_so_far = True, False
                position += 1
            elif command.startswith("$'", position):
                return None
            elif command.startswith("$(", position):
                after = scan(position + 2, True)
                if after is None:
                    return None
                text.append("\x00")
                in_word, plain_so_far = True, False
                position = after
            elif char == "\\":
                if position + 1 >= n:
                    return None
                text.append(command[position + 1])
                in_word, plain_so_far = True, False
                position += 2
            else:
                text.append(char)
                in_word = True
                position += 1
        flush()
        if nested or depth:
            return None
        return position

    if scan(0, False) is None:
        return None
    return contexts


def _awk_inline_program_span(items: list[_ShellWord], index: int) -> tuple[tuple[int, int] | None, int]:
    """Return the span of a wholly single-quoted awk program and the next index."""
    while index < len(items):
        item = items[index]
        if item.kind == "op":
            break
        if item.kind == "redir" or item.text in _AWK_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if item.text == "--file" or item.text.startswith(("-f", "--file=")):
            return None, index + 1
        if item.text == "--":
            index += 1
            break
        if not item.text.startswith("-") or item.text == "-":
            break
        if not item.text.startswith(("-F", "-v")):
            return None, index + 1
        index += 1
    if index < len(items) and items[index].kind == "word" and items[index].single_quoted is not None:
        return items[index].single_quoted, index + 1
    return None, index + 1


def _awk_program_field_spans(command: str) -> list[tuple[int, int]]:
    """Spans where ``$NAME/`` is an awk field reference rather than a path.

    Only the single-quoted inline program of an awk-family command qualifies:
    bash performs no expansion inside single quotes and awk reads ``$`` as its
    field operator. The command word is found the way
    ``_validate_local_bash_shell_tokens`` finds it (after separators,
    assignments, prefix keywords and ``command``/``builtin``, reduced to its
    basename), at the top level and inside every ``$(...)``. Text
    re-interpreted by another shell (``sh -c '...'``, ``eval``, double-quoted
    programs) never qualifies, because the command word there is not awk. The
    exemption assumes the word ``awk`` runs the real awk, so a command that
    defines or could redefine commands (``alias``, ``function``, ``name()``,
    ``autoload``, zsh's ``functions[...]=`` / ``aliases[...]=`` arrays,
    ``eval``, ``source``, ``hash``, ``enable``, ``PATH=``) gets no exemption
    at all. That
    list is best-effort, like the rest of this guard. Inside the program, awk string
    literals are left out: ``system("cat $HOME/x")`` hands that text to a
    shell. A program whose ``"`` may sit in a regex literal gets no exemption.
    """
    contexts = _scan_shell_words(command)
    if contexts is None:
        return []

    field_spans: list[tuple[int, int]] = []
    for items in contexts:
        at_command_start = True
        index = 0
        while index < len(items):
            item = items[index]
            if item.text.startswith("PATH=") or (index + 1 < len(items) and items[index + 1].kind == "op" and items[index + 1].text.startswith("(")):
                return []  # PATH 重新组合或 ``name ()`` 函数定义
            if at_command_start and item.kind == "word" and _SHELL_ARRAY_ASSIGNMENT_PATTERN.match(item.text):
                return []  # zsh ``functions[awk]=...`` / ``aliases[awk]=...`` (中文(简体) ).
            if item.kind == "op":
                at_command_start = True
                index += 1
                continue
            if item.kind == "redir":
                index += 1 if item.text.endswith("&") and item.text not in ("&>", "&>>") else 2
                continue
            if not at_command_start:
                index += 1
                continue
            if _is_shell_assignment(item.text):
                index += 1
                continue
            name = item.text.rsplit("/", 1)[-1]
            if name in _LOCAL_BASH_COMMAND_PREFIX_KEYWORDS or name in _LOCAL_BASH_COMMAND_END_KEYWORDS or name in _LOCAL_BASH_COMMAND_WRAPPERS:
                index += 1
                continue
            if name in _AWK_EXEMPTION_BLOCKING_COMMANDS:
                return []
            at_command_start = False
            if name not in _AWK_COMMAND_NAMES:
                index += 1
                continue
            program, index = _awk_inline_program_span(items, index + 1)
            if program is None:
                continue
            start, end = program
            field_spans.extend(_awk_program_code_spans(command[start:end], start) or [])
    return field_spans


def _absolute_path_token_occurrences(command: str, tokens: list[str]) -> list[tuple[int, int, str]]:
    """Locate contiguous occurrences of path-bearing shell tokens in *command*.

    shlex strips quotes, so a quoted path with spaces is one token. Occurrences
    stay tied to their position so a later quoted ``.../CON notes.txt`` cannot
    excuse an earlier real ``/.../CON``. Tokens that are not a contiguous
    substring (newline normalization, escapes) yield no occurrence.
    """
    occurrences: list[tuple[int, int, str]] = []
    for token in tokens:
        if "/" not in token:
            continue
        start = command.find(token)
        while start != -1:
            occurrences.append((start, start + len(token), token))
            start = command.find(token, start + 1)
    return occurrences


def _extend_absolute_path_within_span(command: str, match_start: int, span_end: int) -> str:
    """Continue a regex path through spaces inside one shell word.

    Stop before quotes and shell metacharacters the absolute-path regex already
    treats as boundaries, so a trailing dot is not hidden by a closing quote.
    """
    chars: list[str] = []
    for char in command[match_start:span_end]:
        if char in _SHELL_PATH_HARD_TERMINATORS:
            break
        chars.append(char)
    return "".join(chars)


def _shell_absolute_path_candidate(command: str, occurrences: list[tuple[int, int, str]], match: re.Match[str]) -> str | None:
    """Return the path to validate for one regex match, or None if already covered.

    A match that starts a shell word is validated as that whole word. A later
    match inside that same absolute-path word is skipped. A match embedded in a
    larger word is extended through spaces only up to a hard terminator.
    """
    covering = [item for item in occurrences if item[0] <= match.start() < item[1]]
    if not covering:
        return match.group()
    start, end, token = max(covering, key=lambda item: item[1] - item[0])
    if token.startswith("/") and start == match.start():
        return token
    if token.startswith("/") and start < match.start():
        return None
    extended = _extend_absolute_path_within_span(command, match.start(), end)
    return extended or match.group()


def _is_shell_command_separator(token: str) -> bool:
    return token in _SHELL_COMMAND_SEPARATORS


def _is_shell_redirection_operator(token: str) -> bool:
    return token in _SHELL_REDIRECTION_OPERATORS


def _is_shell_assignment(token: str) -> bool:
    name, separator, _ = token.partition("=")
    if not separator or not name:
        return False
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _braces_are_identifier_placeholders_only(fragment: str) -> bool:
    """Return True only if every ``{...}`` block is a single identifier placeholder.

    Identifier-only blocks (``{id}``, ``{port}``) come from REST templates and
    f-strings and are text. Bash brace expansion (``{passwd,shadow}``, ``{,.bak}``,
    ``{etc,var}``) reconstitutes real host paths at runtime, so it must NOT be
    exempted. Stray, empty, or nested braces are rejected too (each ``{``/``}``
    must belong to one balanced single-placeholder block).

    ``${VAR}`` shell variable expansion (e.g. ``/home/${USER}/.ssh/id_rsa``) also
    expands to a real host path at runtime, so a ``${`` anywhere disqualifies the
    fragment even though the inner name is identifier-shaped.
    """
    if "${" in fragment:
        return False
    blocks = _IDENTIFIER_BRACE_BLOCK_PATTERN.findall(fragment)
    # 每个接头必须属于一个平衡的 ``{...}`` 个)块(没有走失/被取消接头)。
    if fragment.count("{") != len(blocks) or fragment.count("}") != len(blocks):
        return False
    return all(_IDENTIFIER_PATTERN.fullmatch(inner) for inner in blocks)


def _is_non_path_literal_fragment(fragment: str) -> bool:
    """Return True if a ``/segment`` match is almost certainly text, not a path.

    The absolute-path scan runs over the raw command string, so it also matches
    ``/segment`` sequences sitting inside string literals, f-strings, and
    templates (e.g. ``python -c "print(f'/端口{port}')"`` or a REST template
    like ``/devices/{id}/port``). Non-ASCII characters and single identifier-like
    ``{placeholder}`` braces do not appear in real host filesystem paths a command
    would open, so treating such fragments as text removes those false positives.

    Bash brace expansion (``cat /etc/{passwd,shadow}``) is deliberately NOT
    exempted: it expands to plain host paths at runtime, so only braces that are
    single identifier placeholders are treated as text (see
    :func:`_braces_are_identifier_placeholders_only`).

    This guard is best-effort, not a security boundary (see
    :func:`validate_local_bash_command_paths`): plain ASCII host paths such as
    ``/etc/passwd`` contain none of these markers and are still rejected.
    """
    if any(ord(ch) > 127 for ch in fragment):
        return True
    if "{" in fragment or "}" in fragment:
        return _braces_are_identifier_placeholders_only(fragment)
    return False
