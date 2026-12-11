import errno
import fnmatch
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

IGNORE_PATTERNS = [
    ".git",
    ".svn",
    ".hg",
    ".bzr",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".env",
    "env",
    ".tox",
    ".nox",
    ".eggs",
    "*.egg-info",
    "site-packages",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".output",
    ".turbo",
    "target",
    "out",
    ".idea",
    ".vscode",
    "*.swp",
    "*.swo",
    "*~",
    ".project",
    ".classpath",
    ".settings",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    "*.lnk",
    "*.log",
    "*.tmp",
    "*.temp",
    ".upload-*.part",
    "*.bak",
    "*.cache",
    ".cache",
    "logs",
    ".coverage",
    "coverage",
    ".nyc_output",
    "htmlcov",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
]

DEFAULT_MAX_FILE_SIZE_BYTES = 1_000_000
DEFAULT_LINE_SUMMARY_LENGTH = 200
_GREP_RACE_ERRNOS = {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EISDIR, getattr(errno, "ESTALE", errno.ENOENT)}


@dataclass(frozen=True)
class GrepMatch:
    path: str
    line_number: int
    line: str


# ``should_ignore_name`` 在 glob/ grep 树行走时，
# 每个目录条目运行一次， 所以我们避免 ~50 ``fnmatch``。大多数
# 被忽略的图案是字面名称(O(1)在规范大小写后设置查找);少数的光子图案被预先翻
# 译成一个合并的正则ex。 ``os.path.normcase`` 保持同样的案
# 件行为 ``fnmatch`` 应用( 对大小写有敏感认识的 POSIX,折叠在
# Windows).
_EXACT_IGNORE_NAMES = frozenset(os.path.normcase(p) for p in IGNORE_PATTERNS if not any(c in p for c in "*?["))
_GLOB_IGNORE_PATTERNS = [p for p in IGNORE_PATTERNS if any(c in p for c in "*?[")]
_GLOB_IGNORE_RE = re.compile("|".join(fnmatch.translate(os.path.normcase(p)) for p in _GLOB_IGNORE_PATTERNS)) if _GLOB_IGNORE_PATTERNS else None


def should_ignore_name(name: str) -> bool:
    normalized = os.path.normcase(name)
    if normalized in _EXACT_IGNORE_NAMES:
        return True
    return _GLOB_IGNORE_RE is not None and _GLOB_IGNORE_RE.match(normalized) is not None


def should_ignore_path(path: str) -> bool:
    return any(should_ignore_name(segment) for segment in path.replace("\\", "/").split("/") if segment)


def _match_segments(pattern_parts: tuple[str, ...], path_parts: tuple[str, ...]) -> bool:
    # 消耗了每个图案部分后， ``path_parts`` 的姿势即可到达;
    # ``**`` 横跨零或更完整的段， 任何其他部分完全是一个。
    reachable = {0}
    for part in pattern_parts:
        if part == "**":
            reachable = set(range(min(reachable), len(path_parts) + 1))
        else:
            reachable = {i + 1 for i in reachable if i < len(path_parts) and fnmatch.fnmatchcase(path_parts[i], part)}
        if not reachable:
            return False
    return len(path_parts) in reachable


def should_ignore_path_under_root(path: str, root: str) -> bool:
    """Apply :func:`should_ignore_path` to ``path`` as seen from ``root``.

    Ignore patterns are scoped to the search root, the way ``list_dir`` already
    applies them: an ignored name hides its own descendants, so searching
    ``build`` -- or any path below an ignored ancestor -- still returns its
    contents. Testing the absolute path instead silently hides every result as
    soon as the search root, or one of its ancestors, is itself an ignored
    name, so ``glob``/``grep`` reported "no matches" for a directory the local
    walk lists without any trouble.
    """
    root_clean = root.rstrip("/")
    if not root_clean:
        root_clean = "/"
    if path == root_clean:
        # 呼叫者要求这个精确路径。 与测试无关， 被忽略
        # 的名字不能隐藏明确要求的内容( 每个匹配上有
        # 一个单文件 ``grep`` 点击此选项 )。
        return False
    prefix = "/" if root_clean == "/" else f"{root_clean}/"
    if path.startswith(prefix):
        return should_ignore_path(path[len(prefix) :])
    return should_ignore_path(path)


def path_matches(pattern: str, rel_path: str) -> bool:
    """Match ``rel_path`` (relative to the search root) against a glob pattern.

    A pattern without ``/`` matches the basename at any depth (``*.py``). Any
    other pattern is anchored at the search root, and ``**`` matches zero or
    more directories (``src/**/*.py`` includes ``src/top.py``).
    ``PurePosixPath.match`` is not used for these: it matches from the right
    and treats ``**`` as a single-segment ``*``.
    """
    if "/" not in pattern:
        return PurePosixPath(rel_path).match(pattern)
    return _match_segments(PurePosixPath(pattern).parts, PurePosixPath(rel_path).parts)


def truncate_line(line: str, max_chars: int = DEFAULT_LINE_SUMMARY_LENGTH) -> str:
    line = line.rstrip("\n\r")
    if len(line) <= max_chars:
        return line
    return line[: max_chars - 3] + "..."


def is_binary_file(path: Path, sample_size: int = 8192) -> bool:
    with path.open("rb") as handle:
        return b"\0" in handle.read(sample_size)


def find_glob_matches(root: Path, pattern: str, *, include_dirs: bool = False, max_results: int = 200, relative_prefix: str = "") -> tuple[list[str], bool]:
    matches: list[str] = []
    truncated = False
    root = root.resolve()

    if not root.exists():
        raise FileNotFoundError(root)
    if not root.is_dir():
        raise NotADirectoryError(root)

    def handle_walk_error(error: OSError) -> None:
        # 条目在引用时可能消失或更改类型。其
        # 他错误，如权限失败，必须到达呼叫者，
        # 而不是作为不完整的成功搜索报告。
        if error.errno not in _GREP_RACE_ERRNOS:
            raise error

    for current_root, dirs, files in os.walk(root, onerror=handle_walk_error):
        dirs[:] = [name for name in dirs if not should_ignore_name(name)]
        # 根已解决。 os.walk 通过加入根下来构建 current_root,因此
        # relative_to ()每个目录没有额外stat() /resolve ()的工作。
        rel_dir = Path(current_root).relative_to(root)

        if include_dirs:
            for name in dirs:
                rel_path = (rel_dir / name).as_posix()
                if relative_prefix:
                    rel_path = f"{relative_prefix}/{rel_path}"
                if path_matches(pattern, rel_path):
                    matches.append(str(Path(current_root) / name))
                    if len(matches) >= max_results:
                        truncated = True
                        return matches, truncated

        for name in files:
            if should_ignore_name(name):
                continue
            rel_path = (rel_dir / name).as_posix()
            if relative_prefix:
                rel_path = f"{relative_prefix}/{rel_path}"
            if path_matches(pattern, rel_path):
                matches.append(str(Path(current_root) / name))
                if len(matches) >= max_results:
                    truncated = True
                    return matches, truncated

    return matches, truncated


def _make_literal_matcher(pattern: str, *, case_sensitive: bool) -> Callable[[str], bool]:
    if case_sensitive:
        return lambda line: pattern in line
    if not pattern:
        return lambda _line: True

    # KMP 通过图案+文本长度来约束比较。每次匹配一个字符会保留
    # re.IGNORECASE 的Unicode等同，而不重新扫描一
    # 个被忽略了的长前缀。全字符串大小写会改变像 ß 这样的大小写。
    by_character = {character: re.compile(re.escape(character), re.IGNORECASE).fullmatch for character in set(pattern)}
    character_matches = [by_character[character] for character in pattern]
    failure = [0] * len(pattern)
    prefix_length = 0
    for index in range(1, len(pattern)):
        while prefix_length and not character_matches[prefix_length](pattern[index]):
            prefix_length = failure[prefix_length - 1]
        if character_matches[prefix_length](pattern[index]):
            prefix_length += 1
        failure[index] = prefix_length

    def matches_line(line: str) -> bool:
        matched = 0
        for character in line:
            while matched and not character_matches[matched](character):
                matched = failure[matched - 1]
            if character_matches[matched](character):
                matched += 1
                if matched == len(pattern):
                    return True
        return False

    return matches_line


def find_grep_matches(
    root: Path,
    pattern: str,
    *,
    glob_pattern: str | None = None,
    literal: bool = False,
    case_sensitive: bool = False,
    max_results: int = 100,
    max_file_size: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    line_summary_length: int = DEFAULT_LINE_SUMMARY_LENGTH,
    relative_prefix: str = "",
) -> tuple[list[GrepMatch], bool]:
    matches: list[GrepMatch] = []
    truncated = False
    root = root.resolve()

    if not root.exists():
        raise FileNotFoundError(root)
    root_is_file = root.is_file()
    if not root_is_file and not root.is_dir():
        raise NotADirectoryError(root)

    if literal:
        matches_line = _make_literal_matcher(pattern, case_sensitive=case_sensitive)
    else:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        matches_line = regex.search

    # 只有regex搜索需要长线工作后卫。 literal
    # 匹配可以避免重复前缀重整，包括不敏感大小写搜索。
    _max_line_chars = line_summary_length * 10

    def handle_search_error(error: OSError) -> None:
        # 条目可能在计数或读取时消失或改变类型。
        if error.errno not in _GREP_RACE_ERRNOS:
            raise error

    def candidate_files():
        if root_is_file:
            yield root, root.name
            return

        for current_root, dirs, files in os.walk(root, onerror=handle_search_error):
            dirs[:] = [name for name in dirs if not should_ignore_name(name)]
            rel_dir = Path(current_root).relative_to(root)
            for name in files:
                if should_ignore_name(name):
                    continue
                yield Path(current_root) / name, (rel_dir / name).as_posix()

    for candidate_path, rel_path in candidate_files():
        if relative_prefix:
            rel_path = f"{relative_prefix}/{rel_path}"
        if glob_pattern is not None and not path_matches(glob_pattern, rel_path):
            continue

        try:
            if not root_is_file and candidate_path.is_symlink():
                continue
            file_path = candidate_path.resolve()
            if not root_is_file and not file_path.is_relative_to(root):
                continue
            file_stat = file_path.stat()
            if not stat.S_ISREG(file_stat.st_mode):
                continue
            if file_stat.st_size > max_file_size or is_binary_file(file_path):
                continue
            # 新行="\n"结尾行为 LocalSandbox.
            # read_file,所以一发命中 line_number 是回读
            # 的 start_line;一发光"\r"仍然保留内容。 A
            # CRLF 终结者仍然读作"\n",所以$的锚与以前一致。
            with file_path.open(encoding="utf-8", errors="replace", newline="\n") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if line.endswith("\r\n"):
                        line = line[:-2] + "\n"
                    if not literal and len(line) > _max_line_chars:
                        continue
                    if matches_line(line):
                        matches.append(
                            GrepMatch(
                                path=str(file_path),
                                line_number=line_number,
                                line=truncate_line(line, line_summary_length),
                            )
                        )
                        if len(matches) >= max_results:
                            truncated = True
                            return matches, truncated
        except OSError as exc:
            handle_search_error(exc)

    return matches, truncated
