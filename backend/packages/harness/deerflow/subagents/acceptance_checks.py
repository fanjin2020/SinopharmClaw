"""Deterministic acceptance-criteria checks (RFC #4651 PR4).

Layer 2 of the verification stack: the lead attaches ``acceptance_criteria``
to a ``task`` delegation (PR3 wired the parameter and the prompt contract);
this module checks the decidable criteria *in code* once the subagent
completes, so a self-report can never silently pass an objectively checkable
requirement.

Leaf families:

- ``file:<path> csv-columns:["id","name"]`` — UTF-8 CSV header only, optional BOM,
  exact required columns. Bounded prefix; no data-row or schema validation.

- ``file:<path> json-valid`` — explicit UTF-8 JSON syntax check, capped at 50,000 bytes.
  Read up to the cap plus one byte and verify completeness; oversize, truncated reads
  and parser resource limits remain UNVERIFIED. Reject NaN/Infinity; no schema or semantic validation.
- ``file:<path> exists`` / ``file:<path> non-empty`` — read through
  ``read_current_file_content`` (the ``ReadBeforeWriteMiddleware``
  precedent), **scoped to the shared thread workspace**: the path must
  resolve under the thread's ``workspace_path``/``outputs_path`` (virtual
  ``/mnt/user-data/...`` prefixes and workspace-relative spellings are
  normalized first). The read itself uses the sandbox-native **virtual**
  form — the local read path validator accepts ``/mnt/user-data/...``
  paths, not host paths. Paths outside the shared domain return
  ``checked=False`` (UNVERIFIED) rather than assuming cross-sandbox
  reachability — if a future isolated-sandbox provider breaks sharing,
  leaves degrade to UNVERIFIED instead of misjudging. Reads are
  byte-bounded: the size is established first (``os.stat`` on the local
  host path; a metadata-only ``stat``/``realpath`` probe in a fresh
  ``env -i`` shell on remote providers — absolute-path utilities a
  poisoned persistent session cannot steer, no content opens so a FIFO
  cannot block, regular-file type required, containment canonicalized
  against the canonical mount root, matching what the provider's own
  read path resolves); above ``_FILE_CONTENT_READ_CAP_BYTES``
  the leaf answers from the size alone, at or below it the full read
  runs, and when the size cannot be established the leaf degrades to
  UNVERIFIED — never an unbounded read.
- ``file_written:<path>`` — typed claim binding: existence + read-back
  through the same workspace-scoped read.
- ``tests_passed:<command>`` — typed claim binding: the criterion must
  anchor to a *specific recorded execution* — a matching bash execution
  (harvested by the executor from the same stamped ``ToolMessage``s the
  receipt layer reads) with ``status=success`` and a test-summary shape in
  its recorded output (classified before tail truncation) — not merely to
  some successful call. Matching accounts
  for shell command structure (operator-separated segments, executables,
  arguments), so an unrelated command that merely mentions the criterion
  string (e.g. inside an ``echo`` argument or a comment) cannot anchor the
  leaf. Full parent-side re-execution stays deferred to the read-only
  verifier (RFC §6).
- Anything else is undecidable in code: ``checked=False``, rendered
  ``UNVERIFIED``, never silently passed.

Vocabulary layering: the leaf booleans are ``checked``/``holds`` — never
``satisfied``/``verified``/``passed``. Strong-positive words stay exclusive
to the runtime hard gate so the model never conflates deterministic
execution evidence with task acceptance.

All functions are pure (sandbox IO only through the injected reader/prober);
the async caller offloads the whole check with ``asyncio.to_thread``.
"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import ntpath
import os
import posixpath
import re
import shlex
import stat
import time
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any, Literal, TypedDict

from deerflow.config.paths import VIRTUAL_PATH_PREFIX
from deerflow.subagents.report_contract import MAX_ACCEPTANCE_CRITERIA, normalize_acceptance_criteria

CHECK_SOURCE = "acceptance_checklist"
CHECK_REQUIREMENT = "delegation_acceptance_criteria"

#: Anti-automation-bias: 模式可见
#判决文本总是说明其边界: (引用层所制成的同同一固定线).
_LIMITATION = "execution evidence only, does not validate claim correctness"

#: 为不可信证据文本所设置的界限折叠成叶子细节。
_DETAIL_MAX_CHARS = 160

#远程提供方 (E2B/OpenSandbox/BoxLite/天基/ 时间AIO
#返回一个: ``"Error: ..."`` 字符串从 ``read_file``
#而不是提出——相同的:前缀公约 ``tool_result_meta`` 用
#于对工具错误进行分类。 A: 返回错误字符串为 NOT 文件内容: 将它作为文件
#处理 : 报告缺失的文件为已存在( 和不空， 和 read- back-ok)。
_PROVIDER_ERROR_PREFIX = "Error:"

_FILE_LEAF_RE = re.compile(r"^file:(?P<path>.+?)\s+(?P<mode>exists|non-empty)$", re.IGNORECASE)
_JSON_FILE_LEAF_RE = re.compile(r"^file:(?P<path>.+?)\s+json-valid$", re.IGNORECASE)
_CSV_FILE_LEAF_RE = re.compile(r"^file:(?P<path>.+?)\s+csv-columns:(?P<columns>.+)$", re.IGNORECASE)
_FILE_WRITTEN_RE = re.compile(r"^file_written:(?P<path>.+)$", re.IGNORECASE)
_TESTS_PASSED_RE = re.compile(r"^tests_passed:(?P<command>.+)$", re.IGNORECASE)

#: 后面读取的内容的字节预算 ``file:`` 留下——同比例:
#在比例上 ``read_file_output_max_chars``
#将读取工具的输出封上。 A:较大的可交付性由大小探测器单独
#证明，而不用: 加载~2×其大小(已解码文本加上用于:字节计数的
#utf-8重编码)到工人上线程，一次为每 ``file:`` 标准。
_FILE_CONTENT_READ_CAP_BYTES = 50_000

#: 测试运行器摘要形状在被记录的出击后尾部中识别出来。
#: 传出形状需要明确的成功摘要。 失败形状需要: 明确
#失败或错误记录。 输出中既无证据: way
#UNVERIFIED, 失败形状在两种都出现时都会胜过传出形状。
_TEST_PASS_SHAPE_RE = re.compile(
    r"\b[1-9]\d*\s+passed\b"  # pytest / jest: "5 passed" (zero is not a pass)
    r"|\ball tests passed\b",
    re.IGNORECASE | re.MULTILINE,
)

# Go的小写，同行前缀不得消耗Unitest
# 的大写 OK 注解(或后行上的一个包名).
_GO_TEST_PASS_SHAPE_RE = re.compile(r"^ok[ \t]+\S", re.MULTILINE)
_UNITTEST_RESULT_LINE_RE = re.compile(r"^OK(?:[ \t]+\([^\r\n]*\))?[ \t]*\r?$", re.MULTILINE)
_UNITTEST_SUCCESS_SUMMARY_RE = re.compile(
    r"^Ran (?P<total>0|[1-9][0-9]{0,8}) tests? in [0-9]+(?:\.[0-9]+)?s\r?\n\r?\n"
    r"OK(?: \((?P<counts>[^\r\n()]*)\))?[ \t]*\r?$",
    re.MULTILINE,
)


def _unittest_test_summary_holds(text: str) -> bool:
    """Require at least one ordinary pass in a complete unittest summary."""
    for match in _UNITTEST_SUCCESS_SUMMARY_RE.finditer(text):
        counts: dict[str, int] = {}
        for field in match["counts"].split(", ") if match["counts"] is not None else []:
            counter = re.fullmatch(r"(skipped|expected failures)=(0|[1-9][0-9]{0,8})", field)
            if counter is None or counter[1] in counts:
                break
            counts[counter[1]] = int(counter[2])
        else:
            if int(match["total"]) > sum(counts.values()):
                return True
    return False


# 节点 TAP / spec reporters共享相同的定点
# 计数器。 个人 TAP 分数(包括跳出/去取测试)并不是一个
# 完整的跑出汇总，不能被误认为Go的包级 `ok` 以上记录。
_NODE_TEST_POINT_RE = re.compile(r"^[ \t]*(?:\#[ \t]+Subtest:[^\r\n]*|(?:not )?ok[ \t]+[0-9]+(?:[ \t]+[-#][^\r\n]*|[ \t]*)|[✔✖﹣▶⚠][ \t]+[^\r\n]*)\r?$", re.MULTILINE)
_ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;:]*m")
_NODE_TEST_SUMMARY_RE = re.compile(
    r"^(?P<prefix>\#|ℹ)[ \t]+tests (?P<total>[0-9]{1,9})\r?\n"
    r"(?P=prefix)[ \t]+suites [0-9]{1,9}\r?\n"
    r"(?P=prefix)[ \t]+pass (?P<passed>[0-9]{1,9})\r?\n"
    r"(?P=prefix)[ \t]+fail (?P<failed>[0-9]{1,9})\r?\n"
    r"(?P=prefix)[ \t]+cancelled (?P<cancelled>[0-9]{1,9})\r?\n"
    r"(?P=prefix)[ \t]+skipped (?P<skipped>[0-9]{1,9})\r?\n"
    r"(?P=prefix)[ \t]+todo (?P<todo>[0-9]{1,9})[ \t]*\r?$",
    re.MULTILINE,
)


def _node_test_summary_outcome(text: str) -> Literal["passed", "failed", "unverified"] | None:
    """Use complete, consistent counts; failures/cancellations win."""
    positive = False
    complete = False
    for match in _NODE_TEST_SUMMARY_RE.finditer(text):
        total, passed, failed, cancelled, skipped, todo = (int(match[key]) for key in ("total", "passed", "failed", "cancelled", "skipped", "todo"))
        if total != passed + failed + cancelled + skipped + todo:
            continue
        complete = True
        if failed or cancelled:
            return "failed"
        positive = positive or passed > 0
    return "passed" if positive else "unverified" if complete else None


#:零测试证据否决了通过塑造了有计数的选项 :不能看到:
#"0通过",去"无测"标记，单位测试"Ran 0测试".
_TEST_ZERO_SHAPE_RE = re.compile(r"\b0\s+passed\b|\[no test files\]|\[no tests to run\]|\bRan 0 tests\b", re.IGNORECASE)

_GO_ZERO_TEST_LINE_RE = re.compile(r"^(?:ok|\?)[ \t]+\S+[^\r\n]*\[(?:no test files|no tests to run)\][ \t]*\r?$", re.MULTILINE)

# ``go test -v`` 是记录一个包裹内实际发生情况的唯一形
# 状:每件一行 ``--- PASS|FAIL|SKIP:`` 行).
_GO_TEST_RESULT_LINE_RE = re.compile(r"^[ \t]*--- (PASS|FAIL|SKIP):", re.MULTILINE)


def _go_package_summary_is_evidence(text: str) -> bool:
    """Whether a Go ``ok`` package line can carry positive test evidence.

    A package whose cases are all skipped still exits 0 and prints the same
    ``ok`` banner a passing package does, so under ``-v`` the per-case lines are
    the only evidence separating an executed test from a declined one — the bar
    unittest's ``OK (skipped=N)`` (#6916) and Cargo's ignored-only targets (#6891)
    already enforce. Records without per-case lines (plain ``go test``) stay
    judged by the banner alone: Go's non-verbose output for an all-skipped
    package is byte-identical to a passing one, so nothing in the record can
    separate them and inventing a veto there would fail real passes.
    """
    results = _GO_TEST_RESULT_LINE_RE.findall(text)
    return not results or "PASS" in results


# 货物单独发布单元、集成和文献目标摘要。只
# 有完整的成功记录才能使兄弟兄弟有资格空出;
# 光是成功的标语或被剪接的计数器无法抹去零测试证据。
_CARGO_SUCCESS_SUMMARY_RE = re.compile(
    r"^[ \t]*test result: ok\.[ \t]+(?P<passed>0|[1-9][0-9]{0,8}) passed;[ \t]+0 failed;"
    r"[ \t]+[0-9]{1,9} ignored;[ \t]+[0-9]{1,9} measured;[ \t]+[0-9]{1,9} filtered out;"
    r"[ \t]+finished in [0-9]+(?:\.[0-9]+)?s[ \t]*\r?$",
    re.IGNORECASE | re.MULTILINE,
)


def _without_empty_cargo_targets(text: str) -> str:
    """Keep zero records unless a complete sibling proves tests executed."""
    if not any(match["passed"] != "0" for match in _CARGO_SUCCESS_SUMMARY_RE.finditer(text)):
        return text
    return _CARGO_SUCCESS_SUMMARY_RE.sub(lambda match: "" if match["passed"] == "0" else match[0], text)


# 一个成功的构建可以跳过每次测试。 需要跑者计数， 而不是接
# 受 Maven/ Gradle 的构建横幅作为正测试证据。
_MAVEN_TEST_SUMMARY_RE = re.compile(
    r"^[ \t]*(?:\[(?:INFO|WARNING|ERROR)\][ \t]*)?Tests run:[ \t]*(?P<total>[0-9]+),[ \t]*"
    r"Failures:[ \t]*(?P<failed>[0-9]+),[ \t]*Errors:[ \t]*(?P<errors>[0-9]+),[ \t]*"
    r"Skipped:[ \t]*(?P<skipped>[0-9]+)(?:,[ \t]*Time elapsed:[^\r\n]*)?[ \t]*\r?$",
    re.MULTILINE,
)
_GRADLE_TEST_SUMMARY_RE = re.compile(
    r"^[ \t]*(?P<total>[0-9]+) tests? completed(?:,[ \t]*(?P<failed>[0-9]+) failed)?"
    r"(?:,[ \t]*(?P<skipped>[0-9]+) skipped)?[ \t]*\r?$",
    re.MULTILINE,
)
# 保留命令-归属的守护以建立字符串，尽
# 管这些字符串已经不足以作为正测试证据。
_BUILD_SUCCESS_RE = re.compile(r"\bBUILD SUCCESS(?:FUL)?\b", re.IGNORECASE)


def _build_test_summary_holds(text: str) -> bool | None:
    """Return count-based JVM evidence; ``None`` means no executed-test proof.

    Empty/all-skipped modules cannot supply positive evidence, but do not
    veto other tested modules. Failures in any complete summary take priority.
    Inconsistent counters are not evidence, and build banners never fill in
    fields missing from a truncated summary.
    """
    positive = False
    for pattern in (_MAVEN_TEST_SUMMARY_RE, _GRADLE_TEST_SUMMARY_RE):
        for match in pattern.finditer(text):
            # 被捆绑的工具尾巴可能仍然含有巨大的小数字符串;
            # 留下这些未经验证的，而不是打出 Python 的入分限。
            fields = match.groupdict()
            if any(len(value) > 9 for value in fields.values() if value is not None):
                continue
            total = int(fields["total"])
            failed = int(fields.get("failed") or 0)
            errors = int(fields.get("errors") or 0)
            skipped = int(fields.get("skipped") or 0)
            if failed + errors + skipped > total:
                continue
            if failed or errors:
                return False
            positive = positive or total > skipped
    return True if positive else None


_TEST_FAIL_SHAPE_RE = re.compile(
    r"\b[1-9]\d*[ \t]+failed\b"  # pytest / jest: same-line "1 failed", never a diagnostic location on the previous line
    r"|\b[1-9]\d*[ \t]+errors?\b"  # pytest:" 1 错误"——一个错误的收藏，是指从未运行的选中的一部分
    r"|^FAILED\b"  # 单位测试摘要行
    r"|^ERROR\s+\S"  # 试验简况: " ERROR 试验/单元/ test_auth.py "
    r"|test result: FAILED"  # 货物测试
    r"|^FAIL\s+\S"  # 进行测试: " FAIL \tpkg/ath"
    r"|\bBUILD FAILURE\b",  # 母体/ 格氏
    re.IGNORECASE | re.MULTILINE,
)


class AcceptanceLeaf(TypedDict):
    criterion: str  # 标准文本原件(已绑定)
    family: str  # file_exists | file_non_empty | file_json_valid | file_csv_columns | file_written | tests_passed 无法判定
    checked: bool  # 检查了决定性
    holds: bool  # 检查 AND 条件是否有效。如果不加限制，则总是 False
    detail: str  # 简短证据说明(已附载)


class AcceptanceVerdict(TypedDict):
    source: str
    requirement: str
    leaves: list[AcceptanceLeaf]
    unchecked: list[str]  # 标准，不进行确定性检查 PR5 法官投入)
    all_hold: bool  # 检查和保存的叶子


def parse_file_criterion(criterion: str) -> tuple[str, str] | None:
    """Classify normalized file criteria for both sandbox admission and checks.

    Keep admission on the same Unicode-aware patterns as the checker so no
    recognized spelling can fall through to an unowned lazy acquisition.
    """
    file_match = _FILE_LEAF_RE.match(criterion)
    if file_match is not None:
        family = "file_exists" if file_match.group("mode").lower() == "exists" else "file_non_empty"
        return family, file_match.group("path")
    json_match = _JSON_FILE_LEAF_RE.match(criterion)
    if json_match is not None:
        return "file_json_valid", json_match.group("path")
    csv_match = _CSV_FILE_LEAF_RE.match(criterion)
    if csv_match is not None:
        return "file_csv_columns", csv_match.group("path")
    written_match = _FILE_WRITTEN_RE.match(criterion)
    if written_match is not None:
        return "file_written", written_match.group("path")
    return None


def _bound_detail(text: str) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= _DETAIL_MAX_CHARS:
        return cleaned
    return f"{cleaned[: _DETAIL_MAX_CHARS - 3]}..."


def _resolve_scoped_path(path: str, thread_data: Mapping[str, Any] | None, *, resolve_symlinks: bool = False) -> str | None:
    """Resolve a criterion path to its sandbox-native virtual form, else ``None``.

    Virtual ``/mnt/user-data/...`` prefixes map to the thread's host paths
    (``replace_virtual_path``); relative spellings resolve against
    ``workspace_path``. The normalized host result must sit under
    ``workspace_path`` or ``outputs_path`` — everything else is outside the
    shared domain and the caller marks the leaf UNVERIFIED. The returned
    path is converted back to the virtual form because the sandbox read
    path (local validation and provider mount tables alike) resolves
    virtual paths, not host paths.
    """
    if not thread_data:
        return None
    roots = [("workspace", thread_data.get("workspace_path")), ("outputs", thread_data.get("outputs_path"))]
    roots = [(kind, root) for kind, root in roots if isinstance(root, str) and root.strip()]
    if not roots:
        return None
    workspace = thread_data.get("workspace_path")
    candidate = path.strip()
    if not candidate:
        return None
    # 懒惰进口: sandbox.tools 拉出提供方堆栈，这个包被循环进口，与
    # deerflow.tools (模式与 report_contract 相同).
    from deerflow.sandbox.tools import replace_virtual_path

    candidate = replace_virtual_path(candidate, thread_data)  # type: ignore[arg-type]
    if not os.path.isabs(candidate):
        if not isinstance(workspace, str) or not workspace.strip():
            return None
        candidate = os.path.join(workspace, candidate)
    normalized = os.path.normpath(candidate)
    for kind, root in roots:
        root_normalized = os.path.normpath(root)
        if normalized == root_normalized or normalized.startswith(root_normalized + os.sep):
            if resolve_symlinks:
                # 词典检查在本地沙箱上是不够的:工作空
                # 间内部的同义链接可以指向被范围化的根
                # 外 e.g. 上传，后被读取者会跟着
                # 它来。 坎诺尼化两侧后才能接受范围。
                canonical = os.path.realpath(normalized)
                canonical_root = os.path.realpath(root_normalized)
                if canonical != canonical_root and not canonical.startswith(canonical_root + os.sep):
                    return None
            relative = normalized[len(root_normalized) :].lstrip(os.sep).replace(os.sep, "/")
            return f"{VIRTUAL_PATH_PREFIX}/{kind}" + (f"/{relative}" if relative else "")
    return None


# 失败的存在测试可以指: EACCES. 在报告缺席前证
# 明一个可搜索的祖先和犬科封存。断开的同义词仍然不确定。
_REMOTE_ABSENCE_GUARD = (
    'if [ ! -e "$1" ]; then '
    '[ ! -L "$1" ] || { echo NONREGULAR; exit 0; }; '
    'd=$(/usr/bin/dirname -- "$1") || { echo UNREADABLE; exit 0; }; '
    'while [ ! -e "$d" ]; do '
    '[ ! -L "$d" ] && [ "$d" != / ] || { echo UNREADABLE; exit 0; }; '
    'd=${d%/*}; [ -n "$d" ] || d=/; '
    "done; "
    '[ -d "$d" ] && [ -x "$d" ] || { echo UNREADABLE; exit 0; }; '
    'r=$(/usr/bin/realpath -- "$2") || { echo UNREADABLE; exit 0; }; '
    'p=$(/usr/bin/realpath -m -- "$1") || { echo UNREADABLE; exit 0; }; '
    'case $p in "$r"/*) echo NOFILE ;; *) echo ESCAPED ;; esac; exit 0; '
    "fi; "
)


#: 远程大小- 探测脚本 POSIX s, 位置参数: ``$1`` 路径
#``$2`` root. 回答普通文件的赤字节数， 或一个: of ``NOFILE``
#/ ``UNREADABLE`` / ``NONREGULAR``
#``ESCAPED``. 一切: 从有绝对路径的新鲜 ``env -i`` 外壳上跑
#出， 所以: 已完成子智能体外壳状态不能引导它。 ``stat`` 永远不打开。
#:内容，所以 a FIFO 不能被阻。 封存被cononican:文
#件的: ``realpath`` 必须被留在"山根"下
#``realpath``. 克onicot: root-而不是字面拼写，是参考，
#因为e2b和Tenki:默认实现 ``/mnt/user-data``
#作为与家用目录的同音。 a:: 犬根也正是提供方自己的读取路径。
#: 解析，所以探测器和后回读时保持相容。 A: 叶平相接链被不引
#用者直接拒绝 : ``stat -c %F``; 中间的
#dir-link 逃出在理智根下仍然: 在犬根外地(ESCAPED).
#GNU stat 标签为 0字节: 正则文件为
#``regular empty file``;两个正则文件标签都符合条件。
_SIZE_PROBE_INNER_SCRIPT = (
    _REMOTE_ABSENCE_GUARD + 't=$(/usr/bin/stat -c %F -- "$1") || { echo UNREADABLE; exit 0; }; '
    'case "$t" in "regular file"|"regular empty file") ;; *) echo NONREGULAR; exit 0 ;; esac; '
    'r=$(/usr/bin/realpath -- "$2") || { echo UNREADABLE; exit 0; }; '
    'p=$(/usr/bin/realpath -- "$1") || { echo UNREADABLE; exit 0; }; '
    'case $p in "$r"/*) /usr/bin/stat -c %s -- "$p" ;; *) echo ESCAPED ;; esac'
)


def _probe_file_size(runtime: Any, resolved: str, thread_data: Mapping[str, Any] | None) -> int | None:
    """Bounded byte size of the resolved file, else ``None`` when it cannot be
    established without reading content.

    Local sandbox: a direct ``os.stat`` of the validated host path — the same
    filesystem access the read itself would perform, no shell, so the
    host-bash kill switch (a shell-execution policy) does not apply and the
    supported host-bash-disabled configuration keeps working. Remote
    providers: a metadata-only probe in a fresh ``env -i`` shell — utilities
    by absolute path (a poisoned persistent session's functions, aliases,
    exported functions, ``PATH``, ``IFS``, or locale cannot steer it; the
    marker env also routes AIO off its persistent shell onto a fresh
    per-call session), no content opens (``stat`` only, so a FIFO cannot
    block the parent for the provider's idle timeout), a regular-file type
    requirement, and canonicalized containment: the file's ``realpath``
    must stay under the mount root's ``realpath`` — the reference is
    canonical because e2b and Tenki realize ``/mnt/user-data`` as a symlink
    to the home dir by default, and a canonical root is exactly what the
    provider's own read path resolves, so probe and read-back stay
    consistent. A final-component symlink is rejected outright
    (``stat -c %F`` without dereference); an intermediate dir-link escape
    under a sane root lands outside the canonical root (``ESCAPED``).
    Outcomes are rendered in the probe's own words (``NOFILE`` /
    ``UNREADABLE`` / ``NONREGULAR`` / ``ESCAPED``), never parsed from
    provider error text. Only a bare integer is a size; every other outcome
    is ``None`` and the caller degrades to UNVERIFIED rather than
    performing an unbounded read. Residual: a root-privileged subagent
    (replacing the container's own binaries, or remounting the storage
    root) is only answerable by provider-side metadata APIs, which the
    sandbox contract does not expose.

    Non-regular local entries (directories, fifos) and mount-mapped virtual
    paths the parent cannot resolve to a host path yield ``None``. The size
    is a point-in-time probe: the subagent has completed, so a grow-between-
    probe-and-read race is accepted (same tradeoff as ``download_file``).

    Raises ``FileNotFoundError`` when the file is provably absent — the same
    contract ``content_reader`` has.
    """
    try:
        from deerflow.sandbox.tools import _resolve_local_read_path, ensure_sandbox_initialized, is_local_sandbox

        if is_local_sandbox(runtime):
            host_path = _resolve_local_read_path(resolved, thread_data)
            if host_path == resolved:
                # 挂载的虚拟路径: 只有提供方的挂载
                # 表能解决它， 而父目录不能按此进行。
                return None
            stat_result = os.stat(host_path)
            return stat_result.st_size if stat.S_ISREG(stat_result.st_mode) else None
        sandbox = ensure_sandbox_initialized(runtime)
        root = "/".join(resolved.split("/")[:4])  # 显示根 /mnt/user-data/ {工作空间 {输出}
        output = sandbox.execute_command(
            f"/usr/bin/env -i /bin/sh -c {shlex.quote(_SIZE_PROBE_INNER_SCRIPT)} probe {shlex.quote(resolved)} {shlex.quote(root)}",
            env={"_DEERFLOW_SIZE_PROBE": "1"},
        )
    except FileNotFoundError:
        raise
    except Exception:
        # 相对于特定提供者的故障模式，最佳优化。调用器被降格为
        # UNVERIFIED. 仅在卸载的核对表呼叫中运行，因此这个宽
        # 度的捕获不能掩盖事件回路上的a BlockingError
        # (与_safe_load_agent_config相同).
        return None
    text = str(output or "").strip()
    if text == "NOFILE":
        raise FileNotFoundError(resolved)
    return int(text) if text.isdigit() else None


#:远程读取-probe脚本 POSIX s,位置参数: ``$1`` 路径: ``$2``
#root. Answers ``READABLE`` / ``UNREADABLE``
#(或其中之一: 共享 ``NOFILE`` / ``NONREGULAR`` /
#``ESCAPED`` 拒绝) 同一: 新鲜壳，绝对通路， 不引用， 被可禁用: 纪律
#为 ``_SIZE_PROBE_INNER_SCRIPT``; 只有一个被约束的开口。
#: ``head -c 1`` )证明文件可以打开阅读—— ``stat``:
#单凭:一个模式-000可交付数据是好的，而任何开放的提升:
#EACCES,和元数据决不能代表 ``file_written`` 的回读:
#主张。普通文件的大门是先运行的，所以没有 FIFO 或设备是永远的。
#: opened.
_READ_PROBE_INNER_SCRIPT = (
    _REMOTE_ABSENCE_GUARD + 't=$(/usr/bin/stat -c %F -- "$1") || { echo UNREADABLE; exit 0; }; '
    'case "$t" in "regular file"|"regular empty file") ;; *) echo NONREGULAR; exit 0 ;; esac; '
    'r=$(/usr/bin/realpath -- "$2") || { echo UNREADABLE; exit 0; }; '
    'p=$(/usr/bin/realpath -- "$1") || { echo UNREADABLE; exit 0; }; '
    'case $p in "$r"/*) ;; *) echo ESCAPED; exit 0 ;; esac; '
    '/usr/bin/head -c 1 -- "$p" >/dev/null 2>&1 && echo READABLE || echo UNREADABLE'
)


def _probe_file_readable(runtime: Any, resolved: str, thread_data: Mapping[str, Any] | None) -> bool | None:
    """Whether the resolved file can be opened for reading — one bounded byte —
    else ``None`` when the probe itself cannot answer.

    Backs the ``file_written`` read-back claim above the content read cap:
    metadata (``stat``) proves existence and size, not readability. Local
    sandbox: a direct one-byte ``open`` of the validated host path — the
    same filesystem access the read itself would perform, no shell.
    Remote providers: one bounded open in a fresh ``env -i`` shell with
    absolute-path utilities (same discipline as the size probe; the marker
    env also routes AIO off its persistent shell), after the
    non-dereferencing regular-file gate — a FIFO is rejected before any
    open, so nothing can block — and canonicalized containment.
    ``False`` means the open provably failed (e.g. EACCES); any
    probe-level failure is ``None`` and the caller degrades to UNVERIFIED.
    """
    try:
        from deerflow.sandbox.tools import _resolve_local_read_path, ensure_sandbox_initialized, is_local_sandbox

        if is_local_sandbox(runtime):
            host_path = _resolve_local_read_path(resolved, thread_data)
            if host_path == resolved:
                # 挂载的虚拟路径: 只有提供方的挂载
                # 表才能解决它， 而父进程无法打开。
                return None
            try:
                with open(host_path, "rb") as handle:
                    handle.read(1)
                return True
            except OSError:
                return False
        sandbox = ensure_sandbox_initialized(runtime)
        root = "/".join(resolved.split("/")[:4])  # 显示根 /mnt/user-data/ {工作空间 {输出}
        output = sandbox.execute_command(
            f"/usr/bin/env -i /bin/sh -c {shlex.quote(_READ_PROBE_INNER_SCRIPT)} probe {shlex.quote(resolved)} {shlex.quote(root)}",
            env={"_DEERFLOW_SIZE_PROBE": "1"},
        )
    except Exception:
        # 与_probe_file_size相同的故障-同位化先
        # 例是: 相对于提供者特定故障模式，最优。 呼叫器会降解。
        return None
    text = str(output or "").strip()
    if text == "READABLE":
        return True
    if text == "UNREADABLE":
        return False
    return None


# 带有已读出出站代码的编码内容。外标检测出提供方截取，而文件内容无法伪造出站代码。
_JSON_READ_INNER_SCRIPT = (
    _REMOTE_ABSENCE_GUARD + 't=$(/usr/bin/stat -c %F -- "$1") || exit 1; '
    'case "$t" in "regular file"|"regular empty file") ;; *) exit 1 ;; esac; '
    'r=$(/usr/bin/realpath -- "$2") || exit 1; '
    'p=$(/usr/bin/realpath -- "$1") || exit 1; '
    'case $p in "$r"/*) ;; *) exit 1 ;; esac; '
    'printf "JSON\\n"; '
    '{ /usr/bin/timeout 5 /usr/bin/head -c "$3" -- "$p"; printf "\\n%03d" "$?"; } | /usr/bin/base64 -w 0; '
    'printf "\\nEND\\n"'
)


def _read_bounded_file_content(runtime: Any, resolved: str, thread_data: Mapping[str, Any] | None, *, deadline: float | None = None) -> bytes | None:
    """Read up to the cap plus one byte to detect growth; return None if completeness is uncertain."""
    from deerflow.authz.sandbox_authz import authorize_sandbox_execution, safe_app_config
    from deerflow.sandbox.tools import _resolve_local_read_path, ensure_sandbox_initialized, is_local_sandbox

    if not is_local_sandbox(runtime):
        sandbox = ensure_sandbox_initialized(runtime)
        root = "/".join(resolved.split("/")[:4])
        output = sandbox.execute_command(
            f"/usr/bin/env -i /bin/sh -c {shlex.quote(_JSON_READ_INNER_SCRIPT)} json-read {shlex.quote(resolved)} {shlex.quote(root)} {_FILE_CONTENT_READ_CAP_BYTES + 1}",
            env={"_DEERFLOW_SIZE_PROBE": "1"},
            timeout=10,
        )
        if not isinstance(output, str):
            return None
        output = output.strip()
        if output == "NOFILE":
            raise FileNotFoundError(resolved)
        if not output.startswith("JSON\n") or not output.endswith("\nEND"):
            return None
        encoded = output[5:-4]
        if len(encoded) > 4 * ((_FILE_CONTENT_READ_CAP_BYTES + 5 + 2) // 3):
            return None
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return None
        return payload[:-4] if payload.endswith(b"\n000") else None
    # 重新使用活沙箱授权。坚持本地沙箱ID不能绕过被撤销的许可。
    authorize_sandbox_execution(context=getattr(runtime, "context", None) or {}, app_config=safe_app_config())
    host_path = _resolve_local_read_path(resolved, thread_data)
    if host_path == resolved:
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(host_path, flags), "rb", buffering=0) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        content = bytearray()
        # 禁用缓冲读取头。 继续短读为 EOF 或盖加一，以区分完整和短读内容。
        while len(content) <= _FILE_CONTENT_READ_CAP_BYTES:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            chunk = handle.read(_FILE_CONTENT_READ_CAP_BYTES + 1 - len(content))
            if not chunk:
                break
            content.extend(chunk)
        if deadline is not None and time.monotonic() >= deadline:
            return None
        return bytes(content)


class _NonStandardJSONConstant(ValueError):
    """Distinguish nonstandard constants from parser resource limits."""


def _reject_json_constant(value: str) -> None:
    raise _NonStandardJSONConstant(value)


def _check_json_file(base: AcceptanceLeaf, runtime: Any, resolved: str, thread_data: Mapping[str, Any] | None, probed_size: int) -> AcceptanceLeaf:
    """Check JSON syntax only for complete UTF-8 documents within the read cap."""
    from deerflow.sandbox.exceptions import SandboxError, SandboxFileNotFoundError

    if probed_size > _FILE_CONTENT_READ_CAP_BYTES:
        base["detail"] = f"JSON file exceeds {_FILE_CONTENT_READ_CAP_BYTES}-byte read cap; content not read"
        return base
    try:
        content = _read_bounded_file_content(runtime, resolved, thread_data)
    except (FileNotFoundError, SandboxFileNotFoundError):
        base["checked"] = True
        base["detail"] = "file does not exist"
        return base
    except (OSError, SandboxError):
        base["detail"] = "bounded JSON read failed"
        return base
    if content is None or len(content) > _FILE_CONTENT_READ_CAP_BYTES or len(content) != probed_size:
        base["detail"] = "complete JSON content unavailable within the read cap"
        return base
    try:
        # 验证数值语法，而不会转换出大整数或溢出浮点值。
        json.loads(content.decode("utf-8"), parse_constant=_reject_json_constant, parse_int=str, parse_float=str)
    except (UnicodeDecodeError, json.JSONDecodeError, _NonStandardJSONConstant):
        base["checked"] = True
        base["detail"] = "invalid UTF-8 JSON syntax"
        return base
    except (RecursionError, ValueError, MemoryError):
        base["detail"] = "JSON parser resource limit; syntax unverified"
        return base
    base["checked"] = True
    base["holds"] = True
    base["detail"] = f"valid JSON syntax, {len(content)} bytes; no schema validation"
    return base


def _parse_csv_columns(criterion: str) -> list[str] | None:
    """Require an explicit JSON array of unique, nonempty, exact column names."""
    match = _CSV_FILE_LEAF_RE.match(criterion)
    if match is None:
        return None
    try:
        columns = json.loads(match.group("columns"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(columns, list) or not columns or any(not isinstance(column, str) or not column for column in columns):
        return None
    try:
        for column in columns:
            column.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return columns if len(set(columns)) == len(columns) else None


def _check_csv_header(base: AcceptanceLeaf, runtime: Any, resolved: str, thread_data: Mapping[str, Any] | None, probed_size: int, columns: list[str]) -> AcceptanceLeaf:
    """Check only the first CSV record from a bounded prefix, never the data rows."""
    from deerflow.sandbox.exceptions import SandboxError, SandboxFileNotFoundError
    from deerflow.sandbox.tools import is_local_sandbox

    deadline = time.monotonic() + 5 if is_local_sandbox(runtime) else None
    try:
        content = _read_bounded_file_content(runtime, resolved, thread_data, deadline=deadline)
    except (FileNotFoundError, SandboxFileNotFoundError):
        base["checked"] = True
        base["detail"] = "file does not exist"
        return base
    except (OSError, SandboxError):
        base["detail"] = "bounded CSV read failed"
        return base
    # 远程运输拥有其超时。返回后启动剖析器预算。
    if deadline is None:
        deadline = time.monotonic() + 5
    if time.monotonic() >= deadline:
        base["detail"] = "CSV header deadline exceeded"
        return base
    if content is None or len(content) != min(probed_size, _FILE_CONTENT_READ_CAP_BYTES + 1):
        base["detail"] = "complete CSV prefix unavailable within the read cap"
        return base
    # 代理逃脱让数据行中的无效或分拆 UTF -8序列仍然
    # 无关紧要。 校验 UTF -8仅在下方被消耗的页眉中。
    text = content.decode("utf-8-sig", errors="surrogateescape")
    stream = io.StringIO(text, newline="")
    complete = len(content) == probed_size
    malformed = False
    try:
        header = next(csv.reader(stream, strict=True), [])
    except csv.Error as exc:
        if "field larger than field limit" in str(exc):
            base["detail"] = "CSV parser resource limit; header unverified"
            return base
        if str(exc) == "unexpected end of data" and not complete:
            base["detail"] = "CSV header incomplete within the read cap"
            return base
        # 在标题中已经观察到的语法错误无法被后期的数据行所修复。
        malformed = True
        header = []
    except MemoryError:
        base["detail"] = "CSV parser resource limit; header unverified"
        return base
    consumed = text[: stream.tell()]
    header_bytes = len(consumed.encode("utf-8", errors="surrogateescape")) + (3 if content.startswith(b"\xef\xbb\xbf") else 0)
    if not malformed and not complete and not consumed.endswith(("\r", "\n")):
        base["detail"] = "CSV header incomplete within the read cap"
        return base
    if header_bytes > _FILE_CONTENT_READ_CAP_BYTES:
        base["detail"] = f"CSV header exceeds the {_FILE_CONTENT_READ_CAP_BYTES}-byte read budget"
        return base
    if time.monotonic() >= deadline:
        base["detail"] = "CSV header deadline exceeded"
        return base
    if malformed:
        base["checked"] = True
        base["detail"] = "invalid CSV header"
        return base
    try:
        consumed.encode("utf-8")
    except UnicodeEncodeError:
        base["checked"] = True
        base["detail"] = "CSV header is not UTF-8"
        return base
    base["checked"] = True
    if not header or any(not column for column in header) or len(set(header)) != len(header):
        base["detail"] = "CSV header is empty or contains empty or duplicate column names"
    elif not set(columns).issubset(header):
        missing = sorted(set(columns) - set(header))
        base["detail"] = f"CSV header is missing required columns: {json.dumps(missing, ensure_ascii=False)}"
    else:
        base["holds"] = True
        base["detail"] = "CSV header contains required columns; data rows not validated"
    return base


def _check_file_leaf(
    family: str,
    path: str,
    *,
    runtime: Any,
    thread_data: Mapping[str, Any] | None,
    content_reader: Callable[[Any, str], str],
    size_prober: Callable[[Any, str, Mapping[str, Any] | None], int | None],
    readable_prober: Callable[[Any, str, Mapping[str, Any] | None], bool | None],
    csv_columns: list[str] | None = None,
) -> AcceptanceLeaf:
    criterion_path = path.strip()
    # 懒惰进口:沙箱帮助者拉出提供方堆栈，这个包被循环
    # 地导入到 deerflow.tools (模式与
    # report_contract).
    from deerflow.sandbox.exceptions import SandboxError, SandboxFileNotFoundError
    from deerflow.sandbox.tools import is_local_sandbox

    base: AcceptanceLeaf = {"criterion": "", "family": family, "checked": False, "holds": False, "detail": ""}
    if family == "file_csv_columns" and csv_columns is None:
        base["detail"] = "csv-columns requires a nonempty JSON array of unique nonempty strings"
        return base
    if family in ("file_json_valid", "file_csv_columns") and is_local_sandbox(runtime):
        from deerflow.authz.sandbox_authz import authorize_sandbox_execution, safe_app_config

        # 在被禁闭之前授权，或者元数据探针可以披露文件存在。
        try:
            authorize_sandbox_execution(context=getattr(runtime, "context", None) or {}, app_config=safe_app_config())
        except SandboxError:
            base["detail"] = "sandbox access denied; file unverified"
            return base

    # 共通出逃是本地-散放箱的关心(host-可被看
    # 见的链接);远程提供方解析出父母无法被坎通化的
    # 沙箱内部的路径，所以检查时会停留在此处有通俗。
    resolved = _resolve_scoped_path(criterion_path, thread_data, resolve_symlinks=is_local_sandbox(runtime))
    if resolved is None:
        base["detail"] = "path is outside the shared thread workspace" if thread_data else "shared thread workspace unavailable"
        return base
    try:
        probed_size = size_prober(runtime, resolved, thread_data)
    except (FileNotFoundError, SandboxFileNotFoundError):
        base["checked"] = True
        base["detail"] = "file does not exist"
        return base
    if probed_size is None:
        # 无法用有界探测器(无法读取或非常规文件、挂
        # 载路径、无法取出探针)来确定其大小。 阅读
        # 内容无论如何都可能实现无界可交付给工人 —
        # — 反而会降解为 UNVERIFIED。
        base["detail"] = "file size could not be established by a bounded probe; content not read"
        return base
    if family == "file_csv_columns" and csv_columns is not None:
        return _check_csv_header(base, runtime, resolved, thread_data, probed_size, csv_columns)
    if family == "file_json_valid":
        return _check_json_file(base, runtime, resolved, thread_data, probed_size)
    if probed_size > _FILE_CONTENT_READ_CAP_BYTES:
        # 大型可交付性:大小探测器证明文件存在，是正则的，并
        # 且是非空(大小 > 上限 > 0)的——在不装载内
        # 容的情况下(及其utf-8重编码)回答存在/非空叶。
        # 元数据是 NOT 回读，不过:一个模式-000
        # 文件数据很好，而任何开放的加价 EACCES,所以
        # ``file_written`` 另外需要有界一字节开
        # 口探针。没有其证明，叶子会留下 UNVERIFIED.
        base["checked"] = True
        base["holds"] = True
        if family == "file_non_empty":
            base["detail"] = f"{probed_size} bytes (size probe; content not loaded)"
        elif family == "file_written":
            readable = readable_prober(runtime, resolved, thread_data)
            if readable is not True:
                base["checked"] = False
                base["holds"] = False
                base["detail"] = "file cannot be opened for reading (bounded open probe failed)" if readable is False else "readability could not be established by a bounded probe; content not read"
                return base
            base["detail"] = f"read probe ok, {probed_size} bytes (content above the read cap not loaded)"
        else:  # file_exists
            base["detail"] = f"exists, {probed_size} bytes (size probe; content not loaded)"
        return base
    try:
        content = content_reader(runtime, resolved)  # 解析为虚拟读取路径
    except (FileNotFoundError, SandboxFileNotFoundError):
        base["checked"] = True
        base["detail"] = "file does not exist"
        return base
    except UnicodeDecodeError:
        # 二进制可交付文件 PDF,图像，电子表格:
        # 不可解码字节证明文件存在，且不为空—
        # —每个文件叶都是有效的结果，而不是出错。
        base["checked"] = True
        base["holds"] = True
        base["detail"] = "binary file (undecodable as text)"
        return base
    except (OSError, SandboxError) as exc:
        base["detail"] = _bound_detail(f"read failed: {exc}")
        return base
    if not is_local_sandbox(runtime) and content.startswith(_PROVIDER_ERROR_PREFIX):
        # 缺少/无法读取的文档 REMOTE 提供方返回
        # 时为错误字符串，而非例外——检查运行了文件无法确
        # 认，因此叶片确定性不坚固。本地沙箱而不是升，所
        # 以一个 ``Error:``-prefixed
        # 其中的字符串是真实的文件内容，不得归类为失败。
        base["checked"] = True
        base["detail"] = _bound_detail(f"read returned an error: {content}")
        return base
    byte_count = len(content.encode("utf-8"))
    base["checked"] = True
    if family == "file_non_empty":
        base["holds"] = byte_count > 0
        base["detail"] = f"{byte_count} bytes" if byte_count > 0 else "file is empty"
    elif family == "file_written":
        # 存在 + 重读: 持续字节可以检索。
        base["holds"] = True
        base["detail"] = f"read-back ok, {byte_count} bytes"
    else:  # file_exists
        base["holds"] = True
        base["detail"] = f"exists, {byte_count} bytes"
    return base


_SHELL_OPERATORS = ";&|"
#:领跑 ``VAR=value`` 任务是环境设置，而不是可执行。
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WINDOWS_DRIVE_QUALIFIED_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_DRIVE_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:/")
_WINDOWS_UNC_ABSOLUTE_RE = re.compile(r"^//[^/]+/[^/]+(?:/|$)")
#:一个生成的8.3元件在一:一位数 ``~N``
#后方最多有六个法律干字符，并且最多可以保留
#三个法律的延伸:字符。 莱克西尔正常化不能证明
#它与一:在短名生成活跃的卷上对应的长名有不同。
_WINDOWS_SHORT_NAME_COMPONENT_RE = re.compile(r"^[A-Za-z0-9$%_'@~`!(){}^#&-]{1,6}~[1-9](?:\.[A-Za-z0-9$%_'@~`!(){}^#&-]{1,3})?$")
#: PowerShell 路径可能命名为提供/PSDrive在 ``:`` 之前(例如:
#``FileSystem::C:/tmp`` 或 ``External:/tmp``
#). 这些形式在 PowerShell 中是绝对的，但相对 POSIX 路径正常化。
_POWERSHELL_DRIVE_QUALIFIED_RE = re.compile(r"^[^/\\:]+:")
#: 提供商合格的文件系统路径，或带有驱动器代号，或: a UNC 根在后
#面 PowerShell's ``Provider::`` 前缀。保留此
#分隔符: 区别 pytest 的后缀 ``::nodeid`` 分分仪。
_POWERSHELL_PROVIDER_QUALIFIED_RE = re.compile(r"^[^/\\:]+::(?P<path>(?:[^/\\:]+:|//))")
#: 与驱动字母路径不同，一个被命名的PSDrive可能有一个多字符的名称。
#: 结肠后分隔符区分root-anchored和驱动器
#相接的:其解析度取决于PSDrive所记忆位置的拼音。
_POWERSHELL_DRIVE_ABSOLUTE_RE = re.compile(r"^[^/\\:]+:/")
#: ``cmd.exe`` 在运行前会扩展成对-%的环境引用: 命
#令。 没有 shell出处， 诸如 ``%TEMP%`` 等符号不
#能: 被作为 POSIX parser 所看到的字面相对路径处理。
_CMD_ENV_EXPANSION_RE = re.compile(r"%[^%\r\n]+%")
_CMD_DELAYED_ENV_EXPANSION_RE = re.compile(r"![^!\r\n]+!")
#:由 ``LocalSandbox`` 支持的壳体不同意巴什韧带扩张。
#: 目前的证据没有显示外壳类型， 因此匹配必须拒绝:
#在 POSIX 剖析器将表达式变成无害外观之前
#: token.
_BASH_BRACE_EXPANSION_RE = re.compile(r"\{[^{}\r\n]*(?:,|\.\.)[^{}\r\n]*\}")
#: PowerShell 将七个打字单和双引号作为字符串: 分隔
#符，而 POSIX ``shlex`` )保留为普通的符符符字符。
_POWERSHELL_QUOTE_DELIMITERS = frozenset("‘’‚‛“”„")


def _carries_summary_shape(text: str) -> bool:
    """Whether *text* carries any recognized test-summary shape (pass, fail,
    or zero-test veto). The pass shapes match as substrings, so
    subagent-chosen strings — a ``cd`` argument, a ``CDPATH`` value — must
    not be allowed to lend the recorded tail a summary shape."""
    text = _ANSI_SGR_RE.sub("", text)
    return bool(
        _TEST_PASS_SHAPE_RE.search(text)
        or _GO_TEST_PASS_SHAPE_RE.search(text)
        or _UNITTEST_RESULT_LINE_RE.search(text)
        or _TEST_FAIL_SHAPE_RE.search(text)
        or _TEST_ZERO_SHAPE_RE.search(text)
        or _MAVEN_TEST_SUMMARY_RE.search(text)
        or _GRADLE_TEST_SUMMARY_RE.search(text)
        or _BUILD_SUCCESS_RE.search(text)
        or _NODE_TEST_SUMMARY_RE.search(text)
    )


def _normalize_cd_scope_path(path: str) -> tuple[str, bool] | None:
    """Normalize a ``cd`` path and retain Windows-absolute provenance.

    ``posixpath.normpath`` drops the slash from a bare Windows drive root and
    collapses traversal above that root into a relative-looking path. Handle
    drive-qualified absolute and UNC paths component by component so those
    spellings remain absolute, and fail closed when ``..`` would cross the
    drive or share root. Drive-relative forms such as ``C:tmp`` also fail
    closed because their resolution depends on the process's remembered
    directory for that drive.
    """
    slash_path = path.replace("\\", "/")
    if slash_path.startswith(("//?/", "//./")):
        # Win32设备命名空间可以别名普通驱动器/
        # UNC 路径，但词典检查器没有文件系统出处来解决。
        return None
    if _POWERSHELL_DRIVE_QUALIFIED_RE.match(slash_path) and not _WINDOWS_DRIVE_QUALIFIED_RE.match(slash_path):
        return None
    if _WINDOWS_DRIVE_QUALIFIED_RE.match(slash_path) and not _WINDOWS_DRIVE_ABSOLUTE_RE.match(slash_path):
        return None
    if _WINDOWS_UNC_ABSOLUTE_RE.match(slash_path):
        unc_parts = slash_path[2:].split("/")
        share_root = unc_parts[:2]
        parts: list[str] = []
        for part in unc_parts[2:]:
            if not part or part == ".":
                continue
            if part == "..":
                if not parts:
                    return None
                parts.pop()
            else:
                parts.append(part)
        normalized = "//" + "/".join((*share_root, *parts))
        return normalized, True
    if not _WINDOWS_DRIVE_ABSOLUTE_RE.match(slash_path):
        return posixpath.normpath(slash_path), False

    parts: list[str] = []
    for part in slash_path[3:].split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    normalized = slash_path[:2] + "/" + "/".join(parts)
    return normalized, True


def _cd_target_in_scope(target: str, thread_data: Mapping[str, Any] | None) -> bool:
    """Whether a preceding ``cd`` target provably keeps the criterion's
    relative path-like targets resolving inside the thread's data roots.

    A relative target with no ``..`` component descends from the current
    directory without escaping it; an absolute target must sit under the
    thread's workspace/outputs/uploads paths or the virtual data prefix
    (``/mnt/user-data/...``) — the roots a subagent is expected to work in,
    so ``cd /mnt/user-data/workspace && …`` and the local auto-prefix stay
    verifiable. ``cd /tmp/fake && pytest tests/`` (a directory the subagent
    fully controls, outside any data root), ``cd ../out`` (walks out),
    ``~`` spellings (the subagent's home), and ``-`` (prints OLDPWD) are
    all out. A symlink INSIDE an allowed root pointing out is a
    filesystem-layer concern this text matcher cannot see — see the Known
    boundaries note in subagents/AGENTS.md.
    """
    if not target or target == "-" or target.startswith("~"):
        return False
    if ".." in target.replace("\\", "/").split("/"):
        # 活化清理并不是遏制的证据: OS 在解决以下
        # ``..`` 组件之前遵循目录的同义链接。
        return False
    # 在依赖 shell 的拼写失败后，即使这个检查器本身运行
    # 在Windows上，仍要保持定语 POSIX 的词汇语义。
    normalized_target = _normalize_cd_scope_path(target)
    if normalized_target is None:
        return False
    normalized, is_windows_absolute = normalized_target
    if _thread_uses_windows_paths(thread_data) and normalized.startswith("/") and not is_windows_absolute:
        # ``/mnt/...`` 在巴什语下是绝对的，但在
        # PowerShell 下是根植的驱动器。 没有执行外壳，一个Windows
        # 工作空间无法证明虚拟 POSIX 拼写保留在其数据根中。
        return False
    if normalized.startswith("/") or is_windows_absolute:
        roots = [VIRTUAL_PATH_PREFIX]
        for key in ("workspace_path", "outputs_path", "uploads_path"):
            value = (thread_data or {}).get(key)
            if isinstance(value, str) and value:
                roots.append(value)
        for root in roots:
            normalized_root_result = _normalize_cd_scope_path(root)
            if normalized_root_result is None:
                continue
            normalized_root, root_is_windows_absolute = normalized_root_result
            use_windows_comparison = is_windows_absolute and root_is_windows_absolute
            candidate_for_comparison = ntpath.normcase(normalized) if use_windows_comparison else normalized
            root_for_comparison = ntpath.normcase(normalized_root) if use_windows_comparison else normalized_root
            separator = "\\" if use_windows_comparison else "/"
            root_prefix = root_for_comparison if root_for_comparison.endswith(separator) else root_for_comparison + separator
            if candidate_for_comparison == root_for_comparison or candidate_for_comparison.startswith(root_prefix):
                return True
        return False
    return ".." not in normalized.split("/")


def _is_silent_segment(tokens: list[str], thread_data: Mapping[str, Any] | None = None) -> bool:
    """Whether a preceding segment is provably output-free, by invocation
    form — not by executable name alone: ``pushd``/``popd`` print
    the directory stack, ``umask``/``ulimit`` print on several forms, and
    ``source``/``.`` execute arbitrary file content — a ``*/bin/activate``
    path shape says nothing about what the script emits (the subagent
    controls the filesystem and can craft one), so sourced prefixes are
    never provably silent. ``export``/``unset`` are never provably silent
    either: an invalid identifier makes bash print ``export: <arg>: not a
    valid identifier`` — subagent-chosen text that can itself carry a
    summary shape (``export 'all tests passed'; make test``) — and valid
    argument forms mutate shell state (see ``_segment_pollutes_state``).

    ``cd`` is silent only with exactly one argument that is literal and
    shape-free: with CDPATH set it prints the resolved destination —
    subagent-chosen text — so a shaped (``mkdir 'all tests passed'``) or
    runtime-expanded (``cd $D``, ``cd all*``) argument could lend the tail
    a summary shape. The target must also stay in scope
    (``_cd_target_in_scope``): the criterion's relative path-like targets
    resolve in whatever directory the wrapper sets, and an out-of-scope
    ``cd /tmp/fake`` would let a subagent-crafted directory certify them.
    Bare ``cd`` (goes HOME) and ``cd old new`` (substitution) are likewise
    unprovable. Behavior-changing assignments that feed the print
    (``CDPATH=``) are state pollution and degrade the match upstream; the
    everyday shape-free ``cd dir &&`` wrapper stays silent (bash_tool
    auto-prefixes it for every local command).
    """
    stripped = _strip_env_assignments(tokens)
    if not stripped:
        return True  # 纯 VAR =价值分配
    executable = os.path.basename(stripped[0])
    args = stripped[1:]
    if executable == "cd":
        if len(args) != 1:
            return False
        target = args[0]
        if _carries_summary_shape(target) or _EXPANSION_CHAR_RE.search(target) or _GLOB_CHAR_RE.search(target):
            return False
        return _cd_target_in_scope(target, thread_data)
    # 按下/ 流行( 打印堆栈), umask/ ulimit
    # ( 打印表), 导出/ 设置( 见多克字符串),
    # 源/. 以及所有其他可执行文件都无法证明是沉默。
    return False


#: 运行者选项，其值 * 不包括* 目标而未运行它: (pytest
#``--ignore`` / ``--deselect`` 和通用跳出/ 排除家族).
#: 匹配这种值的标准将确认明确存在的测试:
#取消选取，因此否定的符号不合格为匹配证据。
_NEGATING_OPTION_TOKENS = frozenset({"--ignore", "--ignore-glob", "--deselect", "--exclude", "--exclude-glob", "--skip", "--skip-file"})


def _negated_positions(tokens: list[str]) -> tuple[set[int], set[int]]:
    """Split *tokens* positions into (negating option tokens, their values).

    Both are accounted-for shell structure rather than free extras: the
    option names a known exclusion mechanism and the value names what did
    NOT run, so neither is eligible as match evidence and neither is
    classified as a behavior-changing *extra* flag.
    """
    options: set[int] = set()
    values: set[int] = set()
    for index, token in enumerate(tokens):
        if token in _NEGATING_OPTION_TOKENS:
            options.add(index)
            if index + 1 < len(tokens):
                values.add(index + 1)
        elif any(token.startswith(f"{option}=") for option in _NEGATING_OPTION_TOKENS):
            options.add(index)
            values.add(index)
    return options, values


def _negated_value(token: str) -> str:
    """The exclusion target a negated token names: the bare value as-is, or
    the part after ``=`` for the glued form (``--deselect=tests/x.py``)."""
    for option in _NEGATING_OPTION_TOKENS:
        if token.startswith(f"{option}="):
            return token.split("=", 1)[1]
    return token


def _thread_uses_windows_paths(thread_data: Mapping[str, Any] | None) -> bool:
    """Whether the thread roots establish Windows filesystem semantics."""
    for key in ("workspace_path", "outputs_path", "uploads_path"):
        value = (thread_data or {}).get(key)
        if not isinstance(value, str):
            continue
        slash_path = value.replace("\\", "/")
        if _WINDOWS_DRIVE_ABSOLUTE_RE.match(slash_path) or _WINDOWS_UNC_ABSOLUTE_RE.match(slash_path):
            return True
    return False


def _selection_path_parts(value: str) -> tuple[str, str | None]:
    """Split a runner selection into its filesystem path and pytest nodeid."""
    provider_match = _POWERSHELL_PROVIDER_QUALIFIED_RE.match(value)
    nodeid_start = provider_match.end() if provider_match is not None else 0
    marker_index = value.find("::", nodeid_start)
    if marker_index < 0:
        return value, None
    return value[:marker_index], value[marker_index + 2 :]


def _without_powershell_provider(path: str) -> str:
    """Return the rooted portion of a provider-qualified filesystem path."""
    provider_match = _POWERSHELL_PROVIDER_QUALIFIED_RE.match(path)
    if provider_match is None:
        return path
    return path[provider_match.start("path") :]


def _has_parent_path_component(value: str) -> bool:
    path, _nodeid = _selection_path_parts(value)
    return ".." in path.replace("\\", "/").split("/")


def _uses_windows_selection_semantics(value: str, *, windows_path_context: bool) -> bool:
    path, _nodeid = _selection_path_parts(value)
    slash_path = _without_powershell_provider(path).replace("\\", "/")
    return bool(windows_path_context or _POWERSHELL_DRIVE_QUALIFIED_RE.match(slash_path) or _WINDOWS_UNC_ABSOLUTE_RE.match(slash_path))


def _selection_path_kind(value: str) -> str:
    path, _nodeid = _selection_path_parts(value)
    slash_path = _without_powershell_provider(path).replace("\\", "/")
    if _WINDOWS_DRIVE_ABSOLUTE_RE.match(slash_path):
        return "windows_drive_absolute"
    if _WINDOWS_UNC_ABSOLUTE_RE.match(slash_path):
        return "windows_unc_absolute"
    if slash_path.startswith("/"):
        return "posix_absolute"
    if _POWERSHELL_DRIVE_QUALIFIED_RE.match(slash_path) and not _WINDOWS_DRIVE_QUALIFIED_RE.match(slash_path):
        if _POWERSHELL_DRIVE_ABSOLUTE_RE.match(slash_path):
            return "powershell_drive_absolute"
        return "powershell_drive_relative"
    return "relative"


def _windows_volume_identifier(value: str) -> tuple[str, str] | None:
    """Return a comparable drive, PSDrive, or UNC-root identifier."""
    path, _nodeid = _selection_path_parts(value)
    slash_path = _without_powershell_provider(path).replace("\\", "/")
    if _WINDOWS_DRIVE_QUALIFIED_RE.match(slash_path):
        return "drive", ntpath.normcase(slash_path[:2])
    if _WINDOWS_UNC_ABSOLUTE_RE.match(slash_path):
        server, share, *_rest = slash_path[2:].split("/")
        return "unc", ntpath.normcase(f"//{server}/{share}")
    if _POWERSHELL_DRIVE_QUALIFIED_RE.match(slash_path):
        drive, _separator, _rest = slash_path.partition(":")
        return "psdrive", ntpath.normcase(drive)
    return None


def _has_ambiguous_windows_component(value: str, *, windows_path_context: bool) -> bool:
    """Whether ordinary Win32 cleanup may alias a textual path component.

    Windows APIs normally discard trailing spaces and periods from path
    components, while extended-length paths can preserve them. Generated 8.3
    short names can also identify a longer component without any lexical
    relationship. Without shell and filesystem provenance, these spellings
    must make an overlap decision fail closed.
    """
    if not _uses_windows_selection_semantics(value, windows_path_context=windows_path_context):
        return False
    path, _nodeid = _selection_path_parts(value)
    path = _without_powershell_provider(path)
    return any(component not in {"", ".", ".."} and (component.endswith((" ", ".")) or _WINDOWS_SHORT_NAME_COMPONENT_RE.fullmatch(component)) for component in path.replace("\\", "/").split("/"))


def _normalize_selection_path(value: str, *, windows_path_context: bool) -> tuple[str, str | None, bool]:
    """Normalize safe lexical aliases without erasing pytest nodeid case.

    Parent traversal is rejected by the caller because resolving ``..``
    lexically can cross symlinks. ``.`` and duplicate separators are safe to
    collapse. Drive-qualified and UNC paths always use ``ntpath`` semantics;
    when the thread roots establish a Windows workspace, every runner path
    does, including drive-rooted ``/tests`` and mapped virtual paths.
    """
    path, nodeid = _selection_path_parts(value)
    slash_path = _without_powershell_provider(path).replace("\\", "/")
    is_windows_path = _uses_windows_selection_semantics(value, windows_path_context=windows_path_context)
    if is_windows_path:
        normalized = ntpath.normcase(ntpath.normpath(slash_path))
    else:
        normalized = posixpath.normpath(slash_path)
    return normalized, nodeid, is_windows_path


def _nodeids_overlap(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return True
    return a == b or a.startswith(b + "::") or b.startswith(a + "::")


def _negation_overlaps(criterion_token: str, negated_value: str, *, windows_path_context: bool = False) -> bool:
    """Whether a negated value overlaps a matched criterion target: equal, or
    one nested under the other at a path boundary (``tests`` vs
    ``tests/unit/test_auth.py``) or a pytest nodeid boundary (``tests/x.py``
    vs ``tests/x.py::test_y``). Overlap means part of the criterion's
    selection never ran, so the passing summary may not cover it; unrelated
    exclusions (``--ignore tests/slow`` against ``pytest tests/unit``) do not
    overlap and keep matching. Safe lexical aliases are normalized, while
    mixed path families fail closed because evidence does not carry enough
    filesystem provenance to prove that their spellings are distinct."""
    a_kind = _selection_path_kind(criterion_token)
    b_kind = _selection_path_kind(negated_value)
    if a_kind != b_kind:
        # 相对选择可以解决未记录的cwd,而Windows
        # 可以解决 POSIX - 将固定的拼写与当前驱
        # 动器或将驱动器映射到一个 UNC 共享上。 因
        # 此，跨家族拼写即使其词汇前缀不同，也可以被别名。
        return True
    a_volume = _windows_volume_identifier(criterion_token)
    b_volume = _windows_volume_identifier(negated_value)
    if a_volume is not None and b_volume is not None and a_volume != b_volume:
        # 区别驱动字母可以别名通过 SUBST 或映射驱动器，而区
        # 别 UNC 根可以别名通过 DFS, DNS,或共享映射。
        # 执行证据没有记录任何数量的来源。
        return True
    if a_kind == "relative":
        a_path, _a_nodeid = _selection_path_parts(criterion_token)
        b_path, _b_nodeid = _selection_path_parts(negated_value)
        a_is_drive_relative = bool(_WINDOWS_DRIVE_QUALIFIED_RE.match(a_path.replace("\\", "/")))
        b_is_drive_relative = bool(_WINDOWS_DRIVE_QUALIFIED_RE.match(b_path.replace("\\", "/")))
        if a_is_drive_relative != b_is_drive_relative:
            # 当进程 cwd 和 D 时 ``tests/x`` 和
            # ``D:tests/x`` 可以指定相同的路径。 记住
            # cwd 的值是绝对的， 而执行证据中也没有 cwd。
            return True
    a, a_nodeid, a_is_windows = _normalize_selection_path(criterion_token, windows_path_context=windows_path_context)
    b, b_nodeid, b_is_windows = _normalize_selection_path(negated_value, windows_path_context=windows_path_context)
    if not a or not b or a == "." or b == ".":
        return False
    if a == b:
        return _nodeids_overlap(a_nodeid, b_nodeid)
    if a_is_windows != b_is_windows:
        # 驱动相通的拼写可以和普通的相对符一样解决
        # 同道，但每道驱动相通的cwd没有被记录。
        return True
    separator = "\\" if a_is_windows else "/"
    a_prefix = a if a.endswith(separator) else a + separator
    b_prefix = b if b.endswith(separator) else b + separator
    return a.startswith(b_prefix) or b.startswith(a_prefix)


def _normalize_command(command: str) -> str:
    return " ".join(command.split())


def _shell_parse_line(line: str, *, posix: bool = True) -> tuple[str | None, list[list[str]], list[str]] | None:
    """Tokenize one physical line into segments plus the operators joining them.

    Returns ``(leading_op, segments, ops)``: ``ops[i]`` is the operator
    between segment ``i`` and segment ``i+1`` (``;``, ``&&``, ``||``, ``|``,
    ``&``, or a rarer punctuation run), and ``leading_op`` is an operator
    the line STARTS with (``cmd1\\n|| cmd2``) — real control flow the caller
    must join with, never drop: a continuation ``||`` after a successful
    first line SKIPS the line's commands while exiting 0, so parsing it as
    ``;`` would overstate what provably ran. Comments are stripped (a
    ``# pytest ...`` remark executes nothing) and quotes are honored, so an
    operator inside an argument cannot split a segment. Returns ``None`` on
    malformed shell (unbalanced quotes). ``posix=False`` is reserved for the
    raw-token safety pass: it keeps backslashes and surrounding quotes visible
    before the normal POSIX parse can consume them as escaping syntax.
    """
    lexer = shlex.shlex(line, posix=posix, punctuation_chars=_SHELL_OPERATORS)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = []
    ops: list[str] = []
    current: list[str] = []
    leading_op: str | None = None
    for token in tokens:
        if token and all(char in _SHELL_OPERATORS for char in token):
            if current:
                segments.append(current)
                current = []
                ops.append(token)
            elif not segments and leading_op is None:
                leading_op = token
            # 双倍运算符 ``cmd;; esac``
            # 样式不附加后段。它永远不能使证据
            # 更能被证明，所以它根本就没有被记录。
        else:
            current.append(token)
    if current:
        segments.append(current)
    # 操作[i]是继一段之后的操作者。是后继操作者 e.g.
    # ``make test &`` ),只要部分和必
    # 须保持可见，就离开行动——背景使得执行无法被证实。
    return leading_op, segments, ops


def _shell_parse(command: str, *, posix: bool = True) -> tuple[list[list[str]], list[str]] | None:
    """Tokenize a shell command into segments plus the operators joining them.

    Physical newlines are command separators with ``;`` semantics — bash
    executes ``pytest tests/\\nseq 1 90000\\necho '3 passed'`` as three
    sequential commands whose overall exit status is the LAST one's. shlex
    treats ``\\n`` as ordinary whitespace, so parsing the raw string would
    merge the lines into one segment: the trailing ``echo`` would pass for an
    extra positional, its exit status for the run's, and its text for the
    test summary while bulk output (``seq``) pushes the real one out of the
    bounded tail. Each line is parsed on its own and joined with a ``;`` op —
    with the previous line's trailing operator when it ends on one
    (``cmd &``), or with the continuation operator the next line opens with
    (``cmd1\\n&& cmd2`` parses as ``&&``, and ``cmd1\\n|| cmd2`` as ``||`` —
    a continuation ``||`` after a successful first command skips the rest
    while exiting 0, which ``;`` would overstate). A newline inside an open
    quote breaks that line's parse and falls back to exact-equality matching
    — fail closed.
    """
    segments: list[list[str]] = []
    ops: list[str] = []
    for line in command.split("\n"):
        parsed = _shell_parse_line(line, posix=posix)
        if parsed is None:
            return None
        leading_op, line_segments, line_ops = parsed
        if not line_segments:
            continue  # 空白行: 无命令， 无分隔符效果
        if segments and len(ops) < len(segments):
            # 上行结束时没有接线员:新行本身将两
            # 个命令分开——由接线员
            # ``cmd1\\n&& cmd2`` 来接通，
            # 而本行开口不是硬码 ``;``.
            ops.append(leading_op or ";")
        segments.extend(line_segments)
        ops.extend(line_ops)
    return segments, ops


def _has_shell_ambiguous_whitespace(command: str) -> bool:
    """Whether whitespace can split differently across supported shells.

    ASCII space, tab, LF, and CRLF are shared separators. PowerShell also
    separates on bare CR, vertical tab, form feed, NEL, and Unicode separator
    characters, while Python's POSIX ``shlex`` can retain them inside a token.
    """
    command_without_crlf = command.replace("\r\n", "\n")
    return any(character in "\r\v\f\x85" or (character != " " and unicodedata.category(character) in {"Zs", "Zl", "Zp"}) for character in command_without_crlf)


def _has_cmd_control_operator_in_single_quotes(command: str) -> bool:
    """Whether POSIX single quotes hide cmd.exe control syntax.

    Cmd does not use single quotes for grouping, so metacharacters within them
    remain active there. Ordinary single-quoted text stays verifiable for the
    POSIX execution path. Shell-specific ways to escape quotes are already
    rejected by the other provenance checks below.
    """
    in_double_quotes = False
    in_single_quotes = False
    for character in command:
        if character == '"':
            in_double_quotes = not in_double_quotes
        elif character == "'" and not in_double_quotes:
            in_single_quotes = not in_single_quotes
        elif in_single_quotes and character in "&|<>()":
            return True
    return False


def _has_unquoted_parenthesis(command: str) -> bool:
    """Whether a parenthesis appears outside a quoted string.

    PowerShell evaluates an unquoted parenthesized command expression and
    expands its output into native arguments. POSIX tokenization instead
    leaves the parentheses attached to ordinary tokens, which can hide an
    injected runner option. Parentheses inside double- or single-quoted
    strings are data; cmd-specific control syntax inside single quotes is
    rejected separately because cmd does not honor those quotes.
    """
    in_double_quotes = False
    in_single_quotes = False
    for character in command:
        if character == '"' and not in_single_quotes:
            in_double_quotes = not in_double_quotes
        elif character == "'" and not in_double_quotes:
            in_single_quotes = not in_single_quotes
        elif character in "()" and not in_double_quotes and not in_single_quotes:
            return True
    return False


def _has_unquoted_single_quote(text: str) -> bool:
    """Whether *text* contains a single quote outside double quotes.

    The raw ``posix=False`` token stream retains surrounding quotes. Cmd.exe
    passes a POSIX single quote to the child process instead of using it for
    grouping, so such a token cannot be compared with its quote-stripped
    POSIX form without knowing which shell executed it.
    """
    in_double_quotes = False
    for character in text:
        if character == '"':
            in_double_quotes = not in_double_quotes
        elif character == "'" and not in_double_quotes:
            return True
    return False


def _raw_segment_has_unquoted_single_quote(segment: list[str]) -> bool:
    return any(_has_unquoted_single_quote(token) for token in segment)


def _matched_span_has_ambiguous_single_quotes(
    expected_raw: list[list[str]],
    actual_raw: list[list[str]],
    actual: list[list[str]],
    *,
    start: int,
    span: int,
    thread_data: Mapping[str, Any] | None,
) -> bool:
    """Whether cmd.exe single-quote semantics can change a candidate match.

    Every expected segment and the matching actual span define the invocation
    being certified, so a POSIX single quote in any of them is ambiguous.
    Before the span, only segments accepted as provably silent can contribute
    to a successful match; a quoted ``cd`` or assignment can change the state
    in which the runner executes and therefore also requires shell provenance.
    Non-silent prefixes remain governed by output-attribution checks, preserving
    authoritative failure results such as ``echo '12 passed'; make test``.
    """
    if any(_raw_segment_has_unquoted_single_quote(segment) for segment in expected_raw):
        return True
    if any(_raw_segment_has_unquoted_single_quote(segment) for segment in actual_raw[start : start + span]):
        return True
    return any(_raw_segment_has_unquoted_single_quote(actual_raw[index]) and _is_silent_segment(actual[index], thread_data) for index in range(start))


def _command_requires_shell_provenance(command: str) -> bool:
    """Whether raw command tokens have shell-dependent Windows semantics.

    The acceptance evidence does not currently record which shell executed a
    command. Inspect a non-POSIX tokenization before the authoritative POSIX
    parser can discard backslashes anywhere in the candidate command: PowerShell
    and native Windows runners preserve them as path separators while POSIX
    shells treat them as escapes. Cmd percent/bang references and ``^``, Bash
    tilde/brace expansion, and PowerShell splatting, typographic quotes, or
    unquoted parentheses can all rewrite the native argv differently. ``#``
    starts a comment for the POSIX parser but is an ordinary argument to
    cmd.exe. Cmd also does not treat single quotes as quoting, so cmd control
    syntax hidden inside POSIX single quotes is unsafe. PowerShell recognizes
    more separators than POSIX ``shlex``, including bare carriage returns and
    Unicode separator characters; normal CRLF remains unambiguous. These forms
    fail closed rather than certifying arguments that depend on an unknown
    shell.
    """
    if (
        _has_shell_ambiguous_whitespace(command)
        or _has_cmd_control_operator_in_single_quotes(command)
        or "#" in command
        or "^" in command
        or _CMD_DELAYED_ENV_EXPANSION_RE.search(command)
        or _BASH_BRACE_EXPANSION_RE.search(command)
        or any(quote in command for quote in _POWERSHELL_QUOTE_DELIMITERS)
        or _has_unquoted_parenthesis(command)
    ):
        return True
    parsed = _shell_parse(command, posix=False)
    if parsed is None:
        return "\\" in command or bool(_CMD_ENV_EXPANSION_RE.search(command))
    segments, _ops = parsed
    return any("\\" in token or token.startswith(("~", "@")) or (token.startswith("(") and token.endswith(")")) or _CMD_ENV_EXPANSION_RE.search(token) for segment in segments for token in segment)


def _strip_env_assignments(tokens: list[str]) -> list[str]:
    index = 0
    while index < len(tokens) and _ENV_ASSIGNMENT_RE.match(tokens[index]):
        index += 1
    return tokens[index:]


def _leading_assignment_tokens(tokens: list[str]) -> list[str]:
    """The leading ``NAME=value`` assignment tokens (the env-setup prefix)."""
    assignments: list[str] = []
    for token in tokens:
        if not _ENV_ASSIGNMENT_RE.match(token):
            break
        assignments.append(token)
    return assignments


def _effective_env_assignments(tokens: list[str]) -> dict[str, str]:
    """The effective leading environment as a name → final-value mapping.

    A set of raw tokens is only order-insensitive when names are distinct:
    shell assignments may repeat a name and the LAST value wins, so
    ``CI=0 CI=1`` and ``CI=1 CI=0`` are the same token set but different
    environments (effective ``CI`` of 1 vs 0).
    """
    effective: dict[str, str] = {}
    for token in _leading_assignment_tokens(tokens):
        name, _, value = token.partition("=")
        effective[name] = value
    return effective


def _segment_pollutes_state(tokens: list[str]) -> bool:
    """Whether a preceding segment mutates shell state the matcher cannot
    see: ANY assignment (prefix or pure-assignment segment) or any
    ``export``/``unset`` with arguments. No variable is provably inert across
    repositories — ``CI``/``DEBUG``/``VERBOSE`` are routinely read by tests
    and can change or skip execution, and PATH/LD_PRELOAD/PYTHONPATH/
    PYTEST_ADDOPTS/MAKEFILES/BASH_ENV change what runs outright."""
    if _leading_assignment_tokens(tokens):
        return True
    stripped = _strip_env_assignments(tokens)
    if not stripped:
        return False
    if os.path.basename(stripped[0]) in ("export", "unset"):
        # ``export NAME`` 标志着后期孩子的继承价值，
        # ``export NAME=…`` 设置了它， ``unset NAME``
        # 去掉它——所有匹配的运行执行的状态都变了。 (
        # 无参数 ``export`` 打印出环境。沉默检查拒绝它。 )
        return bool(stripped[1:])
    return False


#: 键盘，其运行时扩展后匹配者无法看到: 命令/参数:
#替换 ``$(cat args)``, ``$TARGET``,
#后缀。 相匹配的: 跨替换可以注入选择变化的旗帜
#或未知的: 排除。 任何地方，它都使得跑跑的论据不可知。
_EXPANSION_CHAR_RE = re.compile(r"[$`]")
#额外执行参数中的 glob
#展开结果无法预先确定。条件
#一侧的参数按字面匹配，保证
#glob 规则的判断一致。
_GLOB_CHAR_RE = re.compile(r"[*?[]")


#: 消耗 NEXT 符号作为它们的值( 单独形式),
#因此 : 该符号不是一个位置目标: 否定家族( 值 :
#名称) NOT 运行),选择旗，以及输出/配置家族。
#: Glued form ``--opt=value``
#不需要输入——整个符号是: 选择任意。
_VALUE_TAKING_OPTION_TOKENS = frozenset(
    {
        "-k",
        "-m",
        "-c",
        "-p",
        "-n",
        "-r",
        "--maxfail",
        "--junitxml",
        "--basetemp",
        "--cov",
        "--cov-report",
        "--durations-min",
        "--capture",
        "--tb",
        "--color",
        "--dist",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--exclude",
        "--exclude-glob",
        "--skip",
        "--skip-file",
    }
)

#:标准参数只当运行的路径类似时才对运行的选择范围进行范围:
#``tests/security``, ``tests/test_auth.py``;
#点化模块名， 使: 目标， 光跑者引用
#让跑者默认负责，: 如此外加位置， 之后它们会缩小而不是扩大。
_CRITERION_PATHLIKE_ARG_RE = re.compile(r"[/\\]|\.(?:py|jsx?|tsx?|go|rs|java|rb|php)$")


def _criterion_positional_args(expected: list[str]) -> list[str] | None:
    """Criterion tokens that are positional arguments — the tokens that can
    name a test selection. Options and their values are skipped by arity,
    so a path embedded in an option (``--basetemp=/tmp/p``,
    ``--junitxml=/tmp/r.xml``) is never mistaken for a selection target.

    Returns ``None`` when the positional set is unknowable: an option whose
    arity is NOT known (absent from the value-taking table, no glued
    ``=``) immediately followed by a path-like token — that token may be
    the option's separate value (``--rootdir /tmp/project``) rather than a
    selection target, and the table stays incomplete across runners and
    plugins by construction, so the unknown case must fail closed rather
    than lend the criterion a scoped-selection proof it does not have."""
    args: list[str] = []
    tokens = expected[1:]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-"):
            if token in _VALUE_TAKING_OPTION_TOKENS:
                index += 2
                continue
            if "=" not in token:
                following = tokens[index + 1] if index + 1 < len(tokens) else None
                if following is not None and not following.startswith("-") and _CRITERION_PATHLIKE_ARG_RE.search(following):
                    return None
            index += 1
            continue
        args.append(token)
        index += 1
    return args


def _criterion_scopes_selection(expected: list[str]) -> bool:
    positionals = _criterion_positional_args(expected)
    # 未知的ality None 失败关闭: 没有范围选择证明。
    return positionals is not None and any(_CRITERION_PATHLIKE_ARG_RE.search(token) for token in positionals)


#: 额外标记， 证明不会改变 * 测试 * 运行的: 动词 : 输出
#格式化， 并行化， 覆盖度， 退出失败。 其他的: ()``-k``/
#``-m`` 选择， ``--lf``, ``--collect-only``,
#``-c`` 配置， : ``-p`` 插件,...)使
#所记录的运行成为"不同*测试选择": 而不是标准的，并且不能锁定它。
_EXTRA_TOKEN_SAFE_RE = re.compile(
    r"^(-[vqxsl]+|-r\S*|-n\d*"
    r"|--verbose|--quiet|--capture=\S+|--tb=\S+|--color=\S+"
    r"|--durations(=\S+)?|--durations-min=\S+|--disable-warnings"
    r"|--junitxml=\S+|--basetemp=\S+|--dist=\S+"
    r"|--cov(=\S*)?|--cov-report=\S+"
    r"|--strict-markers|--strict-config|--exitfirst|--showlocals|--maxfail=\d+"
    r"|--no-header|--no-summary)$"
)


def _normalize_executable(token: str) -> str:
    """Canonical spelling of an executable token: forward slashes, no ``.`` or
    duplicate-separator noise — ``./venv/bin/pytest`` and ``venv/bin/pytest``
    are the same invocation. Lexical only: callers must reject ``..``
    components BEFORE comparing (normpath collapses them textually, but the
    OS resolves them after following symlinks)."""
    return os.path.normpath(token.replace("\\", "/"))


def _segment_matches(expected: list[str], actual: list[str], *, windows_path_context: bool = False) -> str:
    """Match one segment against the criterion's, classifying extra flags.

    Returns ``"match"`` when the executable agrees — directional: a bare
    criterion executable (``pytest``) accepts any path spelling of the same
    name, while an explicitly path-spelled criterion
    (``/opt/project/.venv/bin/pytest``, and also ``./pytest`` — spelling is
    judged on the raw token because normpath collapses ``./``) requires a
    path-spelled execution of the same normalized path, and a ``..``
    component on either side is unprovable outright (``link/../pytest``
    normalizes to ``pytest`` textually, but the OS follows ``link`` first —
    it may be a different binary) —
    the criterion's arguments appear in order among the executed ones
    (tokens consumed by a negating option — ``--ignore tests/security`` —
    are ineligible evidence, they name what did NOT run), and every extra
    executed token is provably selection-preserving. Extra *positional*
    targets are safe only when the criterion itself scopes the selection
    with a path-like argument (``pytest tests/security``): they widen it,
    so the criterion's tests still ran and the overall result covers them.
    After a bare criterion the same extra positional NARROWS the runner's
    default selection (``python -m unittest pkg.OneTest``). Returns
    ``"unprovable"`` when the textual match carries a behavior-changing
    extra (``pytest -k smoke tests/security``), a negating option excludes
    the matched target or a sub-path of it (``--deselect
    tests/unit/test_auth.py`` against ``pytest tests``), the env-assignment
    prefix differs at all (extra, missing, or different value — no variable
    is provably inert across repositories), or any span token carries a
    runtime expansion (``$VAR``/``$( )``/backticks — expanded arguments are
    unknowable) or an extra token carries glob metacharacters
    (option-looking filenames can narrow invisibly), ``"no_match"``
    otherwise.
    """
    if _effective_env_assignments(expected) != _effective_env_assignments(actual):
        # 环境是援引的一部分:标准没有
        # 作出或以不同价值作出的转让可
        # 以改变或跳过执行——没有变量在
        # 存储器之间可以证明是惰性的，
        # 因此只有完全相同的环境匹配。
        # 生代号集:自取名顺序无关紧要，但重复名称为"最后胜利
        # "-. ``CI=0 CI=1`` 比较
        # ``CI=1 CI=0`` 与反效果相等 ``CI`` 数值。
        return "unprovable"
    expected = _strip_env_assignments(expected)
    actual = _strip_env_assignments(actual)
    if not expected or not actual:
        return "no_match"
    if any(_EXPANSION_CHAR_RE.search(token) for token in (*expected, *actual)):
        # 替代在运行时扩展为匹配者无法看见的参数——隐藏旗帜
        # ``pytest tests/security $(cat args)``
        # 或未知目标 ``pytest $T``.
        return "unprovable"
    if expected[0] != actual[0]:
        # A ``..`` 组件使得可执行文件的身份在逻辑上无法证明: ``os.path.normpath``
        # 倒塌 ``link/../pytest`` 至 ``pytest``
        # TEXTUALLY,但 OS 在同音后解决了 ``..`` AFTER —
        # —与 ``link`` - ``/tmp/attacker/subdir`` 被执
        # 行的二进制是 ``/tmp/attacker/pytest``,而不是项目-局部。
        # ``./pytest`` 正常化表单的主张。
        # 两个恢复正常的符号可以指定不同的二进制，
        # 因此两侧的任何父向组件都无法关闭。 (
        # 两侧的同一种符号完全跳过这个分支—— 标准
        # 和执行后指定相同的奇异路径， 也很好。 )
        if ".." in expected[0].replace("\\", "/").split("/") or ".." in actual[0].replace("\\", "/").split("/"):
            return "unprovable"
        # Path-spelling is judged on the RAW token, not the normalized form:
        # ``./pytest`` 命名项目本地文件，但规范路径
        # 崩溃使其暴露 ``pytest`` ——决定正常化表
        # 格将使 PATH 查询或 ``/tmp/fake/pytest``
        # 站出来，以证明所要求的标准可以明确执行。
        if "/" in expected[0] or "\\" in expected[0]:
            # 明确路径拼写的标准名 THAT 可执行文件: 不同路径
            # (或赤色 PATH 的查找解决谁知道哪里)的同基名二进
            # 制可以选择不同的环境——只有同一正态路径的路径拼写执行才
            # 能为其提供证据 ``venv/bin/pytest``
            # --- ``./venv/bin/pytest``.
            if "/" not in actual[0] and "\\" not in actual[0]:
                return "no_match"
            if _normalize_executable(expected[0]) != _normalize_executable(actual[0]):
                return "no_match"
        elif os.path.basename(expected[0]) != os.path.basename(actual[0]):
            # 一个赤裸裸的标准故意让跑道 PATH 出行，
            # 所以任何同一可执行名的路径拼写都是它的证据。
            return "no_match"
    option_positions, negated = _negated_positions(actual)
    consumed: set[int] = {0}
    index = 1
    for token in expected[1:]:
        found = False
        while index < len(actual):
            candidate = actual[index]
            eligible = index not in negated
            if candidate == token and eligible:
                consumed.add(index)
                index += 1
                found = True
                break
            index += 1
        if not found:
            return "no_match"
    if negated and not _criterion_scopes_selection(expected):
        # 没有职位选择目标的标准(平方公尺) ``pytest``,
        # ``make test``代表跑者赛跑者 DEFAULT
        # 选择:任何否定选项都会缩小其范围，下面的重叠检查没有
        # 被消耗的标准符号来捕捉到它——
        # ``pytest --ignore tests/security`` 从未运行选择
        # 标准意味着。
        return "unprovable"
    # 同一命令中其他地方的预期目标被否定，但排除了，尽
    # 管位置发生情况与该目标相符——通过的摘要来自其余
    # 目标。 SUB-PATH 目标(第1款)
    # ``pytest tests --deselect tests/unit/test_auth.py``
    # )
    # 表示被排除的测试从未运行，因此汇总并不涵盖标准的选择。排除 a PARENT
    # ``pytest tests/unit --ignore tests``
    # 将目标本身排除在外。 无关联的排除 ``--ignore tests/slow``
    # 与 ``pytest tests/unit`` 保持匹配。
    negated_values = [_negated_value(actual[position]) for position in negated]
    if any(_EXPANSION_CHAR_RE.search(value) or _GLOB_CHAR_RE.search(value) or ".." in value.replace("\\", "/").split("/") for value in negated_values):
        # 未知、模糊或父母与另一方的排斥 ``--ignore $X``,
        # ``--ignore tests/slow*``, ``--ignore link/../tests/security``):
        # 重叠检查不能说明什么没有运行—— ``..``
        # 表，因为词汇前缀是谎言 OS,在解
        # 决 ``..`` 之前是 ``link``,
        # 所以文本上无关的值可以命名标准的目标。
        return "unprovable"
    compared_values = [actual[position] for position in consumed if position != 0] + negated_values
    if negated_values and any(_has_ambiguous_windows_component(value, windows_path_context=windows_path_context) for value in compared_values):
        return "unprovable"
    if negated_values and any(_has_parent_path_component(actual[position]) for position in consumed if position != 0):
        # 匹配的目标本身可能向被排除的路径正常化，但崩溃的
        # ``..`` 组件将无法在连锁关系上正常运行。
        return "unprovable"
    if any(_negation_overlaps(actual[position], value, windows_path_context=windows_path_context) for position in consumed if position != 0 for value in negated_values):
        return "unprovable"
    for position, token in enumerate(actual):
        if position in consumed or position in negated or position in option_positions:
            continue
        if _EXPANSION_CHAR_RE.search(token) or _GLOB_CHAR_RE.search(token):
            # 扩展或光滑结果不可知的附加符文——它可能
            # 注入旗帜 ``$(cat args)``
            # 或可选择的外观文件名来隐形地缩小跑道。
            return "unprovable"
        if token.startswith("-"):
            if not _EXTRA_TOKEN_SAFE_RE.fullmatch(token):
                return "unprovable"
        elif not _criterion_scopes_selection(expected):
            # 赤色标准 ``python -m unittest``,
            # 赤色 ``pytest`` 指跑者默认选择。外加位置
            # NARROWS 指特定目标 ``pkg.OneTest``,
            # 因此所记录的跑步是不同于标准的选择——无法证明。
            return "unprovable"
    return "match"


def _span_attributable(ops_before: list[str], ops_within: list[str], ops_after: list[str], executed_success: bool) -> bool:
    """Whether the matching span provably ran with the recorded exit status.

    The whole-command exit status belongs to the *last executed* segment, so
    the span must end at the last segment (checked by the caller) and every
    operator around it must keep execution provable:

    - ``;`` is unconditional; ``|`` before the span is unconditional too
      (pipeline stages all run), but ``|`` *within* the span breaks exit
      attribution (the pipeline's status is its last stage's, not the test's).
    - ``&&`` makes the next segment conditional on success — provable only
      when the recorded status is success.
    - ``||`` makes the next segment conditional on failure — provable only
      when the recorded status is failure.
    - ``&`` (background) and exotic punctuation runs are never provable.
    """
    if any(op != ";" for op in ops_after):
        # 跟踪 ``&`` (背景) 或拖曳条件意
        # 味着记录状态不是匹配命令本身的结果。 跟踪
        # ``;`` 是日常的外壳穿插和无害的。
        return False
    for op in ops_within:
        if op == ";":
            continue
        if op == "&&" and executed_success:
            continue
        return False
    for op in ops_before:
        if op in (";", "|", "|&"):
            continue
        if op == "&&" and executed_success:
            continue
        if op == "||" and not executed_success:
            continue
        return False
    return True


def _criterion_connectors_preserved(expected_ops: list[str], executed_within_ops: list[str], executed_success: bool) -> bool:
    """Whether the executed span keeps the criterion's control-flow connectors.

    Criterion operators carry semantics the match must preserve: an expected
    ``&&`` makes the next segment conditional on the previous segment's
    success, so executing it as ``;`` (``cd missing; pytest
    tests/test_auth.py`` against criterion ``cd missing && pytest
    tests/test_auth.py``) lets a failed preceding step be bypassed while the
    run still succeeds from the wrong state. The reverse substitution is
    sound: an unconditional criterion connector (``;``) executed as ``&&``
    is the stricter run — with a recorded success the final segment provably
    ran (a recorded failure already fails span attribution on its own). A
    trailing criterion operator other than ``;`` (``make test &``) has no
    executed counterpart — the span must end at the last executed segment —
    so it is never preserved.
    """
    trailing = expected_ops[len(executed_within_ops) :]
    if any(op != ";" for op in trailing):
        return False
    # 上面验证了 Trailing 标准
    # ``;`` 运算符。对接法的比较只涵盖跨度
    # 段之间的连接器前缀，或者拼接的标准
    # ``make test;`` 会提高严格的
    # 拉链上——任务工具会放弃整个例外判断。
    for expected_op, executed_op in zip(expected_ops[: len(executed_within_ops)], executed_within_ops, strict=True):
        if expected_op == executed_op:
            continue
        if expected_op == ";" and executed_op == "&&" and executed_success:
            continue
        return False
    return True


def _commands_match(
    criterion_command: str,
    executed_command: str,
    *,
    executed_success: bool,
    thread_data: Mapping[str, Any] | None = None,
) -> str:
    """Shell-structure match with control-flow attribution.

    Returns ``"match"`` when the criterion's segment sequence appears as
    consecutive executed segments ending at the last segment AND the span
    provably ran with the recorded status; ``"unprovable"`` when a span
    matches textually but control flow (``false && pytest x; echo done``,
    backgrounding, pipelines inside the span) means it cannot be proven to
    have executed; ``"no_match"`` otherwise. Containment of raw strings is
    deliberately not enough — ``echo '12 passed'; # pytest x.py`` must not
    anchor ``tests_passed:pytest x.py``.
    """
    expected_parsed = _shell_parse(criterion_command)
    actual_parsed = _shell_parse(executed_command)
    expected_raw_parsed = _shell_parse(criterion_command, posix=False)
    actual_raw_parsed = _shell_parse(executed_command, posix=False)
    needs_shell_provenance = _command_requires_shell_provenance(criterion_command) or _command_requires_shell_provenance(executed_command)
    if expected_parsed is None or actual_parsed is None:
        # 畸形外壳:只有完全正常化的平等才能活下来。
        expected_norm = _normalize_command(criterion_command)
        if not expected_norm or expected_norm != _normalize_command(executed_command):
            return "no_match"
        has_ambiguous_single_quote = _has_unquoted_single_quote(criterion_command) or _has_unquoted_single_quote(executed_command)
        return "unprovable" if needs_shell_provenance or has_ambiguous_single_quote else "match"
    expected, expected_ops = expected_parsed
    actual, ops = actual_parsed
    if not expected or not actual or len(expected) > len(actual):
        return "no_match"
    raw_segments_align = expected_raw_parsed is not None and actual_raw_parsed is not None and len(expected_raw_parsed[0]) == len(expected) and len(actual_raw_parsed[0]) == len(actual)
    if not raw_segments_align:
        needs_shell_provenance = True
    expected_raw = expected_raw_parsed[0] if raw_segments_align and expected_raw_parsed is not None else []
    actual_raw = actual_raw_parsed[0] if raw_segments_align and actual_raw_parsed is not None else []
    span = len(expected)
    saw_unprovable = False
    windows_path_context = _thread_uses_windows_paths(thread_data)
    for start in range(len(actual) - span + 1):
        if any(_segment_pollutes_state(segment) for segment in actual[:start]):
            # 前段变异外壳状态为火柴无法看见
            # PATH /出:以后没有东西可以证明。
            saw_unprovable = True
            continue
        outcomes = [_segment_matches(expected[i], actual[start + i], windows_path_context=windows_path_context) for i in range(span)]
        if any(outcome == "no_match" for outcome in outcomes):
            continue
        if any(outcome == "unprovable" for outcome in outcomes):
            saw_unprovable = True
            continue
        # 退出状态只能归因于指挥部的最后一段。
        if start + span != len(actual):
            saw_unprovable = True
            continue
        if not _criterion_connectors_preserved(expected_ops, ops[start : start + span - 1], executed_success):
            # 文字等同的分线，其控制流比标准弱(
            # 预期 ``&&``,以 ``;``
            # 执行)——前一步失败可能已经绕过。
            saw_unprovable = True
            continue
        if _span_attributable(ops[:start], ops[start : start + span - 1], ops[start + span - 1 :], executed_success):
            if needs_shell_provenance or _matched_span_has_ambiguous_single_quotes(
                expected_raw,
                actual_raw,
                actual,
                start=start,
                span=span,
                thread_data=thread_data,
            ):
                saw_unprovable = True
                continue
            return "match"
        saw_unprovable = True
    return "unprovable" if saw_unprovable else "no_match"


#: ``<``/``>`` 普通字字符到解析器( 只有)
#``;&|`` : puncture),所以对应的末段中的重
#定向是隐形的: 给匹配者: ``pytest tests/ > /dev/null``
#仍然匹配，而跑者的真实摘要则去
#向方向定位目标并记录:尾部随所剩的——文本中任何前段(或无)
#:生产出。 任何带有重定向字符的符文使尾部:不可取号。 ("活"
#字:"活"字。``&>``/``2>&1`` 已降解上游赤裸的:
#``&`` 将操作员描述为一个操作员，并打破跨度/出处归属。 )
_REDIRECTION_CHAR_RE = re.compile(r"[<>]")


def _output_attribution(executed_command: str, thread_data: Mapping[str, Any] | None = None) -> str | None:
    """Why the recorded output tail cannot be attributed to the matched
    final segment, or ``None`` when it can.

    The matched segment is always the command's last (the matcher requires
    the span to end there). Two channels break attribution:

    - A redirection token in that final segment (``pytest tests/ > log``):
      the real summary may have gone to the target while the recorded tail
      carries text from anywhere, so neither a pass nor a fail shape in it
      is test evidence.
    - A preceding segment that is not provably silent by invocation form
      (``echo '12 passed'; make test``, a ``pushd``/``export -p`` that
      prints): it could have emitted the very summary the shape check reads.
    """
    parsed = _shell_parse(executed_command)
    if parsed is None:
        return None  # 无法解析的命令已经返回到完全平等
    segments, _ops = parsed
    if any(_REDIRECTION_CHAR_RE.search(token) for token in segments[-1]):
        return "matched segment redirects its output; the recorded tail is not test evidence"
    if not all(_is_silent_segment(segment, thread_data) for segment in segments[:-1]):
        return "recorded output is not attributable to the matched segment"
    return None


# 完整的节点计数器已经存在，只有独立形状的接地手跑者摘要才能提供证据。 程
# 序日志中的"N通过/errors"没有了这些计数器，不能覆盖这些计数器。
# leave the legnance 回退 without Node.
_SIBLING_TEST_SUMMARY_RE = re.compile(
    r"^[ \t=]*(?:[0-9]+ (?:passed|failed|errors?|warnings?|skipped|deselected|xfailed|xpassed)(?:, )?)+ in [0-9]+(?:\.[0-9]+)?s"
    r"(?: \((?:[0-9]+ days?, )?[0-9]+:[0-5][0-9]:[0-5][0-9]\))?[ \t=]*\r?$"
    r"|^test result: (?:ok|FAILED)\.[^\r\n]*$"
    r"|^(?:ok|FAIL)[ \t]+[^\r\n]+$"
    r"|^[ \t]*--- (?:PASS|FAIL|SKIP):[^\r\n]*$"
    r"|^Ran [0-9]+ tests? in [0-9]+(?:\.[0-9]+)?s\r?\n\r?\n(?:OK|FAILED)[^\r\n]*$",
    re.MULTILINE,
)


def summarize_test_output(output: str) -> Literal["passed", "failed", "unverified"]:
    """Classify the complete recorded tool output before evidence is truncated.

    This bounded stamp carries summary semantics without retaining full logs.
    It is execution evidence, not an acceptance verdict: consumers must still
    enforce command matching, exit status, output attribution and shell provenance.
    """
    # 测试名称是任意数据，而不是跑道摘要。将 TAP /分点标签也从
    # 负/零证据中排除 `test('1 failed',...)`。
    text = _NODE_TEST_POINT_RE.sub("", _ANSI_SGR_RE.sub("", output))
    build_summary = _build_test_summary_holds(text)
    node_summary = _node_test_summary_outcome(text)
    if node_summary is not None:
        # 完整的节点报告拥有其家族。 不可识别的兄弟会报告
        # 仍然参与( 对于运行多个框架的制作/测试脚本)。
        # 保留pytest警告/期限和Go / 个案标记:
        # 这些是兄弟间证据的一部分，而不是一次性诊断文本。
        text = "\n".join(match[0] for pattern in (_SIBLING_TEST_SUMMARY_RE, _MAVEN_TEST_SUMMARY_RE, _GRADLE_TEST_SUMMARY_RE) for match in pattern.finditer(text))
    if _TEST_FAIL_SHAPE_RE.search(text) or build_summary is False or node_summary == "failed":
        return "failed"
    # 空包/目标不能否决完整的正兄弟证据。
    summary_text = _without_empty_cargo_targets(_GO_ZERO_TEST_LINE_RE.sub("", text))
    go_ok = _GO_TEST_PASS_SHAPE_RE.search(summary_text) and _go_package_summary_is_evidence(summary_text)
    passing = _TEST_PASS_SHAPE_RE.search(summary_text) or go_ok or _unittest_test_summary_holds(summary_text) or build_summary is True or node_summary == "passed"
    if passing and not _TEST_ZERO_SHAPE_RE.search(summary_text):
        return "passed"
    return "unverified"


def _check_tests_passed_leaf(command: str, bash_executions: list[dict[str, Any]] | None, thread_data: Mapping[str, Any] | None = None) -> AcceptanceLeaf:
    base: AcceptanceLeaf = {"criterion": "", "family": "tests_passed", "checked": False, "holds": False, "detail": ""}
    matches: list[tuple[str, dict[str, Any]]] = []
    for execution in bash_executions or []:
        status = str(execution.get("status") or "")
        outcome = _commands_match(
            command,
            str(execution.get("command") or ""),
            executed_success=status == "success",
            thread_data=thread_data,
        )
        if outcome == "match" and execution.get("command_truncated"):
            # 被记录的命令被后缀丢失到证据封顶。一个选择变化的
            # 尾巴 ``-k smoke`` 可能已经被切去。
            outcome = "unprovable"
        if outcome != "no_match":
            matches.append((outcome, execution))
    if not matches:
        base["detail"] = "no matching bash execution recorded"
        return base
    # 最新的匹配跑有决定性:早些失败的尝试
    # 被后期的通关所取代，决不能让叶子出错。
    latest_outcome, latest = matches[-1]
    if latest_outcome == "unprovable":
        base["detail"] = "recorded command is truncated; the match cannot be proven" if latest.get("command_truncated") else "matching segment cannot be proven to have executed"
        return base
    shell_persistent = latest.get("shell_persistent")
    if shell_persistent is not False:
        # 证明来自收割邮票(``_harvest_bash_executions``
        # 决定 ``Sandbox.persistent_shell_sessions``
        # 反对: 沙箱记录在州内
        # CARRIED 证据—— 子智能体自己的图表状态——从不执行父任务运
        # 行时，没有 ``sandbox`` 键，当父母在触摸前授权)。
        # True:匹配的运行与先前的每次呼叫共用一
        # 个恒定外壳——其中任何一次(包括自封后或收缩
        # 后)都可以出口 PATH 或者重新定义跑者
        # None: 生产沙箱无法识别 OR 从未声
        # 明会话语义( 习惯) 提供方沉默不是新鲜的
        # ——失败时拒绝访问 ——无论哪种方式。
        # 重新执行属于只读验证人 RFC 第6条。
        if shell_persistent is True:
            base["detail"] = "recorded bash evidence comes from a persistent shell session; earlier calls' state cannot be proven clean"
        else:
            base["detail"] = "the producing sandbox does not declare one-shot shell sessions (or could not be identified); shell state cannot be proven clean"
        return base
    status = str(latest.get("status") or "")
    if status != "success":
        base["checked"] = True
        marker = latest.get("status_marker")
        if isinstance(marker, str) and marker.strip():
            # 所记录的失败出自一个后遗症出道标记，
            # 而这个标记被用管子无法区别于命令本身以
            # 同形状结束的输出——报告实际看到的。
            base["detail"] = f"recorded output carries an exit marker ({_bound_detail(marker)}); the harness cannot tell it from the command's own text"
        else:
            base["detail"] = f"latest matching run recorded status={status or 'unknown'}"
        return base
    unattributable = _output_attribution(str(latest.get("command") or ""), thread_data)
    if unattributable is not None:
        # 这里的传球和失败形状都无法相信
        base["detail"] = unattributable
        return base
    # 新收成在截断尾巴前将全 ToolMessage 分出。
    # 后遗症条目只有尾。保留了它们现有的保守检查。
    summary = latest.get("test_summary")
    if summary not in ("passed", "failed", "unverified"):
        summary = summarize_test_output(str(latest.get("output_tail") or ""))
    if summary == "failed":
        base["checked"] = True
        base["detail"] = "recorded output carries a failing test summary"
        return base
    if summary == "passed":
        base["checked"] = True
        base["holds"] = True
        base["detail"] = "recorded output carries a passing test summary"
        return base
    base["detail"] = "matching run recorded no test-summary shape"
    return base


def check_acceptance_criteria(
    acceptance_criteria: list[str] | None,
    *,
    runtime: Any = None,
    thread_data: Mapping[str, Any] | None = None,
    bash_executions: list[dict[str, Any]] | None = None,
    content_reader: Callable[[Any, str], str] | None = None,
    size_prober: Callable[[Any, str, Mapping[str, Any] | None], int | None] | None = None,
    readable_prober: Callable[[Any, str, Mapping[str, Any] | None], bool | None] | None = None,
) -> AcceptanceVerdict | None:
    """Check each decidable criterion against recorded execution evidence.

    Returns ``None`` when no usable criterion exists (caller stamps nothing).
    Synchronous: the async call site offloads via ``asyncio.to_thread`` —
    ``content_reader`` performs sandbox IO. The shared normalizer keeps the
    checked list identical to the persisted and delegated list.
    """
    criteria = normalize_acceptance_criteria(acceptance_criteria)
    if not criteria:
        return None

    if content_reader is None:
        # 懒惰导入: sandbox.tools 拉出提供方堆
        # 栈(参见_resolve_scoped_path).
        from deerflow.sandbox.tools import read_current_file_content

        content_reader = read_current_file_content
    if size_prober is None:
        size_prober = _probe_file_size
    if readable_prober is None:
        readable_prober = _probe_file_readable
    leaves: list[AcceptanceLeaf] = []
    for criterion in criteria:
        file_criterion = parse_file_criterion(criterion)
        tests_match = _TESTS_PASSED_RE.match(criterion)
        if file_criterion is not None:
            family, path = file_criterion
            leaf = _check_file_leaf(
                family,
                path,
                runtime=runtime,
                thread_data=thread_data,
                content_reader=content_reader,
                size_prober=size_prober,
                readable_prober=readable_prober,
                csv_columns=_parse_csv_columns(criterion) if family == "file_csv_columns" else None,
            )
        elif tests_match is not None:
            leaf = _check_tests_passed_leaf(tests_match.group("command"), bash_executions, thread_data)
        else:
            leaf = AcceptanceLeaf(criterion="", family="undecidable", checked=False, holds=False, detail="not deterministically checkable")
        leaf["criterion"] = criterion
        leaf["detail"] = _bound_detail(leaf["detail"])
        leaves.append(leaf)

    return AcceptanceVerdict(
        source=CHECK_SOURCE,
        requirement=CHECK_REQUIREMENT,
        leaves=leaves,
        unchecked=[leaf["criterion"] for leaf in leaves if not leaf["checked"]],
        all_hold=all(leaf["checked"] and leaf["holds"] for leaf in leaves),
    )


def validate_acceptance_verdict(value: object) -> AcceptanceVerdict | None:
    """Structural check for a persisted verdict (read side trusts nothing)."""
    if not isinstance(value, dict):
        return None
    source = value.get("source")
    requirement = value.get("requirement")
    all_hold = value.get("all_hold")
    if not isinstance(source, str) or not isinstance(requirement, str):
        return None
    if not isinstance(all_hold, bool):
        return None
    raw_leaves = value.get("leaves")
    raw_unchecked = value.get("unchecked")
    if not isinstance(raw_leaves, list) or len(raw_leaves) > MAX_ACCEPTANCE_CRITERIA:
        return None
    if not isinstance(raw_unchecked, list) or any(not isinstance(item, str) for item in raw_unchecked):
        return None
    leaves: list[AcceptanceLeaf] = []
    for entry in raw_leaves:
        if not isinstance(entry, dict):
            return None
        criterion = entry.get("criterion")
        family = entry.get("family")
        checked = entry.get("checked")
        holds = entry.get("holds")
        detail = entry.get("detail")
        if not all(isinstance(field, str) for field in (criterion, family, detail)):
            return None
        if not isinstance(checked, bool) or not isinstance(holds, bool):
            return None
        leaves.append(AcceptanceLeaf(criterion=criterion, family=family, checked=checked, holds=holds, detail=detail))
    return AcceptanceVerdict(
        source=source,
        requirement=requirement,
        leaves=leaves,
        unchecked=list(raw_unchecked),
        all_hold=all_hold,
    )


def render_acceptance_section(verdict: AcceptanceVerdict) -> str:
    """Render the per-criterion checklist section for the result text.

    One leaf is exactly one line: the criterion is model-supplied untrusted
    text (tag-neutralized, but newlines are not tags), so it is rendered
    whitespace-collapsed — a multi-line criterion would otherwise inject a
    forged ``- [holds] …`` line into the checklist the lead reads. The
    stored verdict keeps the verbatim criterion; only the display collapses.
    """
    lines = [f"Acceptance checklist (deterministic checks; {_LIMITATION}):"]
    for leaf in verdict["leaves"]:
        if not leaf["checked"]:
            marker = "UNVERIFIED"
        elif leaf["holds"]:
            marker = "holds"
        else:
            marker = "does not hold"
        lines.append(f"- [{marker}] {' '.join(leaf['criterion'].split())} — {leaf['detail']}")
    return "\n".join(lines)


def render_acceptance_segment(verdict: AcceptanceVerdict) -> str:
    """Render the compact delegation-ledger segment (counts only)."""
    holds = sum(1 for leaf in verdict["leaves"] if leaf["checked"] and leaf["holds"])
    does_not_hold = sum(1 for leaf in verdict["leaves"] if leaf["checked"] and not leaf["holds"])
    unverified = sum(1 for leaf in verdict["leaves"] if not leaf["checked"])
    parts: list[str] = []
    if holds:
        parts.append(f"{holds} hold")
    if does_not_hold:
        parts.append(f"{does_not_hold} does not hold")
    if unverified:
        parts.append(f"{unverified} UNVERIFIED")
    if not parts:
        return ""
    return f"acceptance: {', '.join(parts)} — {_LIMITATION}"
