"""Deterministic package resource graph checks."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Set as AbstractSet
from pathlib import PurePosixPath
from typing import Any

from sinopharm.skills.package_paths import is_eval_fixture_path
from sinopharm.skills.review.models import make_finding, normalize_relative_path

_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_PATH_TOKEN_RE = re.compile(r"(?<![\w./-])(?:references|scripts|templates|assets|evals)/[A-Za-z0-9._~/%+#-]+")
_RESOURCE_DIRS = {"references", "scripts", "templates", "assets", "evals"}


def build_resource_graph(snapshot: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    files = {str(entry["path"]): entry for entry in snapshot.get("files", [])}
    nodes = [{"path": path, "kind": files[path].get("kind", "unknown")} for path in sorted(files)]
    edges: set[tuple[str, str]] = set()
    missing: set[tuple[str, str]] = set()
    escaping: set[tuple[str, str]] = set()

    for path, entry in files.items():
        if is_eval_fixture_path(path):
            continue
        if entry.get("kind") != "text":
            continue
        content = str(entry.get("content") or "")
        for raw_ref in _extract_references(content):
            resolved = _resolve_reference(path, raw_ref, files.keys())
            if resolved is None:
                continue
            if resolved == "__ESCAPES__":
                escaping.add((path, raw_ref))
            elif resolved in files:
                edges.add((path, resolved))
            else:
                missing.add((path, resolved))

    referenced = {target for _, target in edges}
    resource_paths = {path for path in files if PurePosixPath(path).parts and PurePosixPath(path).parts[0] in _RESOURCE_DIRS}
    orphans = sorted(resource_paths - referenced - {"evals/evals.json", "evals/trigger_eval_set.json"})
    orphans = [path for path in orphans if not is_eval_fixture_path(path)]

    findings: list[dict[str, Any]] = []
    for source, target in sorted(missing):
        findings.append(
            make_finding(
                "resource.missing",
                severity="warning",
                path=source,
                message=f"Referenced resource does not exist: {target}",
                remediation="Add the referenced file, correct the path, or remove the stale reference.",
                evidence=target,
            )
        )
    for source, raw_ref in sorted(escaping):
        findings.append(
            make_finding(
                "resource.escaping-link",
                severity="warning",
                path=source,
                message=f"Reference escapes the package boundary: {raw_ref}",
                remediation="Keep skill references package-relative and inside the skill directory.",
                evidence=raw_ref,
            )
        )
    for orphan in orphans:
        findings.append(
            make_finding(
                "resource.unreferenced",
                severity="warning",
                path=orphan,
                message="Resource is not reachable from SKILL.md or another referenced resource.",
                remediation="Reference the file with read-when guidance or remove it from the package.",
            )
        )

    graph = {
        "nodes": nodes,
        "edges": [{"source": source, "target": target} for source, target in sorted(edges)],
        "orphans": orphans,
    }
    return graph, findings


# 将句子戳出一条资源路径，在道词(""""""""""""!"""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
# """"""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
# path. "." in particular is also a valid path character, so it must only be
# 被剥去的，从最后... e.g。“参考/setup.md“ ->“参考/
# ”setup.md",而 " 参考/config.yaml" 继续延长。
_TRAILING_SENTENCE_PUNCTUATION = ".?!"


def _quoted_title_end(content: str, terminator: int) -> int:
    """Return the index just past a ``](target "title")`` closing paren, or -1.

    The optional markdown title is ``\\s+"[^"]*"``: whitespace, a quoted string
    (possibly empty), then the closing paren.
    """
    length = len(content)
    quote = terminator
    while quote < length and content[quote].isspace():
        quote += 1
    if quote >= length or content[quote] != '"':
        return -1
    closing = content.find('"', quote + 1)
    if closing < 0 or closing + 1 >= length or content[closing + 1] != ")":
        return -1
    return closing + 2


def _extract_references(content: str) -> set[str]:
    refs: set[str] = set()
    # 马克下链接语法将碎片语义修饰:链接目标中"#"后文本
    # 为 ALWAYS a URL,从不包含文件名的片段
    # ——一个与一个字面名称为" faq.md #定价"的
    # 文件的链接，必须用百分率编码。所以链接总是将片段剥
    # 去，其完整的构造从剩余文本中空白出:代码-span和
    # 光通路下方是字面-通路上下文，其中"#"可能是真
    # 实文件名的一部分，它们绝不能看到链接-内部文本。
    # 拖曳的句子被扣在这里#5739.
    #
    # 链接扫描采用开口驱动，而不是正则扫描: `finditer` 重扫描 `!?\\[[^\\]]*]\\(([^)\\s]+)(?:\\s+"[^"]*")?\\)`
    # 从每个候选开口器中重复扫描出相同的目标，在内容密集度上为"(")"(""""
    # """)的更近处，其跑道永远不完成("#5714"):"[a](")"+"(")"("*""")""""""""""""
    # """""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
    # + "b y"取了11 s.. 以下扫描完全复制了
    # `finditer` ——regex引擎自己
    # 的起动位置扫描——同时跳过可证明不匹配的区域整
    # 体，因此每个字符都经常被访问，扫描保持线性:.
    # - `[^\\]]*` 不能横跨"],所以开口者唯一可
    #   行的""是后一。没有回溯追踪可以营救失败的"()".
    # - 每个打开者共享第一个"]"失败的目标运行完
    #   全相同，因此一个失败的运行被跳出整个而不是
    #   在内部重新试。只有打开者通过最后一个"]",
    #   最后结束者可能仍然匹配，并且单独重新试。
    length = len(content)
    spans: list[tuple[int, int]] = []
    position = 0
    while True:
        # 相配只能从"["(或"!"的"!")开始:这是
        # regex引擎的起动位置扫描，一次一个候选人。
        opener = content.find("[", position)
        if opener < 0:
            break
        start = opener - 1 if opener > 0 and content[opener - 1] == "!" else opener
        closer = content.find("]", opener + 1)
        if closer < 0:
            # 以后任何地方都不许"":此一款的开口者，此一款的开口者，此一款相配也。
            break
        if closer + 1 >= length or content[closer + 1] != "(":
            # 区间 [opener, closer) 内的每个 “[
            # ” 都会先遇到同一个 “]”，并同样无法通过 “(” 检
            # 查。一起跳过这些字符，可在线性时间内处理大量连续括号。
            position = closer + 1
            continue
        # 目标为"非-" /non-whitespace 字符的最大跑道。
        target = closer + 2
        terminator = target
        while terminator < length and content[terminator] != ")" and not content[terminator].isspace():
            terminator += 1
        if terminator == target:
            # "[] ()" /"[] (x)":目标至少需要一个字符。 2.
            # 每一个"["在[开口，更近]中，都以同样的方式失败。
            position = target
            continue
        if terminator < length and content[terminator] == ")":
            end = terminator + 1
        else:
            end = _quoted_title_end(content, terminator)
            if end < 0:
                # 失败的目标运行。 终止者共享此失败之前的最
                # 后一个“ ] (其目标运行结束于同一终止者，
                # 标题裁决相同), 但结束于“ ]” 之
                # 后的打开者可能仍然匹配 —— 它的目标运行
                # 开始于终止者之后， 因此只有可证明的失败。
                # 前缀被跳过。
                position = content.rfind("]", closer, terminator) + 1
                continue
        refs.add(content[target:terminator].split("#", 1)[0].rstrip(_TRAILING_SENTENCE_PUNCTUATION))
        spans.append((start, end))
        position = end
    # 空白匹配的跨度按位置，而不是文本: `str.replace`
    # 空白同一文本一旦跨出， 就会与所消耗的文
    # 本相重叠， 它会重新扫描每对匹配的全部剩余值( 链接中
    # 为 O( n* m ) )。 Spans 不重叠，
    # 并且命令， 所以一次通过它们， 一次就完全空白一次。
    parts: list[str] = []
    cursor = 0
    for span_start, span_end in spans:
        parts.append(content[cursor:span_start])
        parts.append(" " * (span_end - span_start))
        cursor = span_end
    parts.append(content[cursor:])
    residual = "".join(parts)
    for match in _CODE_SPAN_RE.finditer(residual):
        token = match.group(1).strip()
        if "/" in token:
            refs.add(token.rstrip(_TRAILING_SENTENCE_PUNCTUATION))
    for match in _PATH_TOKEN_RE.finditer(residual):
        refs.add(match.group(0).rstrip(_TRAILING_SENTENCE_PUNCTUATION))
    return refs


def _resolve_reference(
    source_path: str,
    raw_ref: str,
    files: AbstractSet[str] | None = None,
) -> str | None:
    ref = raw_ref.strip().strip("\"'")
    if not ref or ref.startswith("#") or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", ref):
        return None
    try:
        if ref.startswith("/"):
            return "__ESCAPES__"
        base = PurePosixPath(source_path).parent
        if "://" in ref:
            return None
        if "#" in ref:
            pre_hash, fragment = ref.split("#", 1)
            # 后'#'文本中的'.'部分绝不必须参与正常化:它会
            # 崩溃散列部分并重定向边缘(" faq.md #
            # /../other.md "必须决心去 faq.md.
            # ) 任何其他部分首先获得机会:整个符号可能
            # 命名一个真正的包文件——'#'是合法文件 AND.
            # 目录名称 ("引用/C#.md","引用/C
            # # /readme.md "),来自巢来源(.
            # /C #.md)"). 只有当被封条化的整
            # 个符号匹配无文件时后缀才会成为被剥去的片段。
            if "/.." in f"/{fragment}" or fragment.startswith(".."):
                ref = pre_hash
            elif files is not None and posixpath.normpath((base / ref).as_posix()) in files:
                return normalize_relative_path((base / ref).as_posix())
            else:
                ref = pre_hash
        return normalize_relative_path((base / ref).as_posix())
    except ValueError:
        return "__ESCAPES__"
