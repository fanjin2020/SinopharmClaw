"""Remote ``list_dir`` find command and stdout contract.

Remote providers list with ``find ... | head`` under ``sh -lc``. POSIX ``sh``
does not enable ``pipefail``, so the pipeline's exit code is ``head``'s, not
``find``'s. A missing ``find`` binary (127) then looks like an empty listing
and becomes ``FileNotFoundError``.

The command checks root existence before running ``find`` and writes its own
status after the bounded listing, distinguishing missing paths from traversal
failures even when no entries were printed. ``head`` closing the
pipe can kill ``find`` with SIGPIPE (141); that is a successful truncation,
not an error.
"""

from __future__ import annotations

import os
import shlex

from deerflow.sandbox.search import IGNORE_PATTERNS, should_ignore_path

_STATUS_PREFIX = "__DF_FIND_STATUS__:"
_MISSING_ROOT = "missing"
_LIST_LIMIT = 500
# 0=OK,141= SIGPIPE 头部截取出一大笔上市。
# 缺失根有自己的标记。状态一总是表示曲折失败。
_FIND_OK = (0, 141)


def remote_list_dir_command(path: str, max_depth: int, *, limit: int = _LIST_LIMIT) -> str:
    """Return a POSIX ``sh -lc`` script that lists ``path`` and records find status."""
    quoted = shlex.quote(path)
    depth = int(max_depth)
    n = int(limit)
    # 匹配 parser 的 host- platform 案例政策。
    # Prune 在头之前忽略了后代， 因此他们无法消耗可见列表的产出预算。
    name_test = "-iname" if os.path.normcase("A") == "a" else "-name"
    # IGNORE_PATTERNS 必须包含基名模式(不是"/");-name/ -iname不匹配路径。
    ignored = " -o ".join(f"{name_test} {shlex.quote(pattern)}" for pattern in IGNORE_PATTERNS)
    prune = f"\\( {ignored} \\) -prune -o " if ignored else ""
    # 状态文件由管子的查找方写出，然后打印出 AFTER 头，所以
    # 500行列表不能截取标记。 ``set +e`` 取消了登录
    # ``set -e``, 所以失败的查找仍然记录$? 结束于
    # ``exit`` 该状态(如果文件缺失，则记录为126):
    # 否则最后一个命令是 ``rm``, 而其0/1 找不到状态。
    # ``set +e`` 保持最外端(由现有测试支撑);其余运行在
    # 一个(.)子壳中:一个被隐含的持久性会话中的光 ``exit``
    # 会杀死会话的外壳过程和 AIO 服务器对该请求的响应路径会
    # 永远挂起(已验证:赤 ``exit 0`` 总是楔。一个子壳
    # ``exit`` 只会杀死会话，会话存活了，退出代码是"活".
    # 并保持原有的产量。
    return (
        f"set +e; ( if [ ! -e {quoted} ]; then printf '%s\\n' {_STATUS_PREFIX}{_MISSING_ROOT}; exit 1; fi; "
        f"_st=/tmp/df_find_$$; "
        # 单独打印显根，只过滤其后人。
        # 与-path根豁免不同，这处理根中的光子
        # 元特征，并且仍然允许列出被忽略的根本身。
        f"{{ printf '%s\\n' {quoted}; "
        f"find -H {quoted} -mindepth 1 -maxdepth {depth} {prune}\\( -type f -o -type d \\) -print 2>/dev/null; "
        f'echo $? > "$_st"; }} | head -n {n}; '
        f'st=$(cat "$_st" 2>/dev/null); '
        f"printf '\\n%s\\n' {_STATUS_PREFIX}$st; "
        f'rm -f "$_st"; exit "${{st:-126}}" )'
    )


def parse_remote_list_dir_output(
    stdout: str | None,
    resolved: str,
    *,
    pipeline_exit_code: int | None = None,
) -> list[str]:
    """Parse listing stdout, preferring the find-status marker over pipeline status.

    Entries under ignored directories (``IGNORE_PATTERNS``) are dropped, matching
    the local ``list_dir`` and the remote ``glob``/``grep`` implementations, which
    already skip those paths. Patterns apply to the path relative to the listing
    root, so an ignored name only hides that directory's *descendants*: explicitly
    listing ``build`` — or a path below an ignored ancestor — still returns its
    contents, as the local walk does. Filtering happens after the empty-output
    check, so a directory whose entries are all ignored returns an empty list
    rather than a missing-path error.

    Raises:
        OSError: Command/client failure or an incomplete traversal.
        FileNotFoundError: The root is missing or ``find`` produced no output.
    """
    # 查找只用“\n”来分隔记录。 分行( ) 也会在\v、\ f、
    # x1c- x1e 和\ x85 上分割， 这些都是Linux 文件
    # 名中的合法内容。 不要剥去条目: 跟踪白空格可以成为名称的一部分。
    lines = (stdout or "").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    find_status: int | None = None
    if lines and lines[-1].startswith(_STATUS_PREFIX):
        raw = lines.pop()[len(_STATUS_PREFIX) :]
        if raw == _MISSING_ROOT:
            raise FileNotFoundError(resolved)
        try:
            find_status = int(raw)
        except ValueError:
            find_status = None
        if lines and lines[-1] == "":
            lines.pop()

    if find_status is None:
        # 不要将缺失的标记视为成功。 进程状态为
        # ``rm`` (0 1), 将丢失的127 重新
        # 分类为 FileNotFoundError。
        if pipeline_exit_code is not None and pipeline_exit_code not in (*_FIND_OK, 1):
            raise OSError(f"Failed to list_dir {resolved}: command exited with code {pipeline_exit_code}")
        raise OSError(f"Failed to list_dir {resolved}: find status marker missing")

    entries = [line for line in lines if line]
    if find_status == 1:
        raise OSError(f"Failed to list_dir {resolved}: find exited with code 1, usually because some files or directories could not be read; results would be incomplete, so list a narrower path")
    if find_status not in _FIND_OK:
        raise OSError(f"Failed to list_dir {resolved}: command exited with code {find_status}")

    if not entries:
        raise FileNotFoundError(resolved)
    root = resolved.rstrip("/") or "/"
    prefix = "/" if root == "/" else f"{root}/"
    kept: list[str] = []
    for entry in entries:
        if entry.rstrip("/") == root:
            # 请求的根是呼叫者要求的。即使它自己
            # 的名字符合被忽略的模式，也要保留它。
            kept.append(entry)
        elif entry.startswith(prefix):
            if not should_ignore_path(entry[len(prefix) :]):
                kept.append(entry)
        else:
            # 对请求前缀外出意料的条目进行防御回退
            # :root-relative unit 匹配无法将其分类。
            kept.append(entry)
    return kept
