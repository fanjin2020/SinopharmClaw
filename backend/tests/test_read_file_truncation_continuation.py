"""Following the truncation marker's start_line reads a long file end to end.

Pins the real contract through ``read_file_tool`` and ``LocalSandbox.read_file``:
each truncated read names the next ``start_line`` in file line numbers, so the
kept text of successive reads reproduces the file without a gap or an overlap,
including the second hop, where the ranged read is itself truncated and the
provider has renumbered its lines from 1.
"""

import re
from pathlib import Path
from types import SimpleNamespace

from sinopharm.sandbox.local.local_sandbox import LocalSandbox
from sinopharm.sandbox.tools import read_file_tool

_CONTINUE = re.compile(r"Continue with start_line=(\d+)")
_WHOLE_LINE = re.compile(r"Read that line whole with start_line=(\d+), end_line=(\d+)(?:, then continue with start_line=(\d+))?")


def _local_runtime(tmp_path: Path) -> SimpleNamespace:
    for sub in ("workspace", "uploads", "outputs"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    thread_data = {
        "workspace_path": str(tmp_path / "workspace"),
        "uploads_path": str(tmp_path / "uploads"),
        "outputs_path": str(tmp_path / "outputs"),
    }
    return SimpleNamespace(
        state={"sandbox": {"sandbox_id": "local:t1"}, "thread_data": thread_data},
        context={"thread_id": "t1"},
    )


def _read(runtime, **kwargs) -> str:
    return read_file_tool.func(runtime=runtime, description="read", path="/mnt/user-data/uploads/long.txt", **kwargs)


def test_following_the_markers_reads_the_whole_file_without_gap_or_overlap(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    lines = [f"{i:05d} " + "x" * (50 + i % 7) for i in range(1, 2601)]  # 2 600行~57字符， > 150克字符
    content = "\n".join(lines) + "\n"
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)

    segments, starts, kwargs = [], [], {}
    for _hop in range(10):
        result = _read(runtime, **kwargs)
        assert len(result) <= 50000
        marker = result.find("... [truncated:")
        if marker == -1:
            segments.append(result)
            break
        kept = result[:marker]
        assert kept.endswith("\n"), "a cut on a line boundary ends with a complete line"
        segments.append(kept)
        match = _CONTINUE.search(result)
        assert match, result[marker:]
        start = int(match.group(1))
        assert start == sum(seg.count("\n") for seg in segments) + 1, "the named line is the first unread file line"
        assert not starts or start > starts[-1]
        starts.append(start)
        kwargs = {"start_line": start}
    else:
        raise AssertionError("did not reach the end of the file in 10 hops")

    assert len(starts) >= 2, "the second hop is a ranged read that is itself truncated"
    assert "".join(segments).rstrip("\n") == content.rstrip("\n")


def _follow_markers(runtime, content: str) -> tuple[str, list[str]]:
    """Read the file the way a model following the markers would; return (reconstruction, marker forms seen)."""
    segments, forms, kwargs = [], [], {}
    for _hop in range(20):
        result = _read(runtime, **kwargs)
        assert len(result) <= 50000
        marker = result.find("... [truncated:")
        if marker == -1:
            segments.append(result if result.endswith("\n") else result + "\n")
            return "".join(segments), forms
        if "cut inside line" in result:
            # A 回退切出中线并用新线开始其标记;
            # 将部分行，续作再读为全行。
            kept = result[: result.find("\n... [truncated:")]
            kept = kept[: kept.rfind("\n") + 1]
        else:
            kept = result[:marker]
        segments.append(kept)
        whole = _WHOLE_LINE.search(result)
        if whole:
            forms.append("whole_line")
            first, last = int(whole.group(1)), int(whole.group(2))
            assert first == last == sum(seg.count("\n") for seg in segments) + 1
            line = _read(runtime, start_line=first, end_line=last)
            assert "... [truncated:" not in line, "a single-line read the marker promised came back truncated"
            segments.append(line + "\n")
            if whole.group(3) is None:
                return "".join(segments), forms  # 这条线是最后一道
            kwargs = {"start_line": int(whole.group(3))}
            continue
        match = _CONTINUE.search(result)
        if not match:
            forms.append("bash")
            return "".join(segments), forms
        forms.append("next")
        start = int(match.group(1))
        assert start == sum(seg.count("\n") for seg in segments) + 1, "the named line is the first unread file line"
        kwargs = {"start_line": start}
    raise AssertionError("did not finish in 20 hops")


def test_long_lines_near_the_budget_are_followed_without_gap_or_overlap(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    tail = "".join(f"{i:05d} tail line\n" for i in range(1, 3001))
    for length in (49600, 49743, 49750, 49760, 50000):
        content = "a\n" + "y" * length + "\n" + tail
        (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
        rebuilt, forms = _follow_markers(runtime, content)
        assert rebuilt == content, (length, forms)
        assert "bash" not in forms, (length, forms)


def test_a_line_longer_than_max_chars_is_pointed_at_bash_not_at_a_read(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    content = "a\n" + "y" * 50001 + "\n" + "".join(f"{i:05d} tail line\n" for i in range(1, 301))
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    result = _read(runtime)
    assert "cut inside line 2 of 302 lines" in result
    assert "Continue with start_line" not in result and "Read that line whole" not in result
    assert "cut -c" in result
    # 号码 read_file 的调用可以回那条线，所以击打是唯一诚实的指针。
    assert "... [truncated:" in _read(runtime, start_line=2, end_line=2)


def test_a_ranged_read_ending_in_a_blank_line_reports_the_full_span(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    content = "".join(f"{i:05d} " + "x" * 51 + "\n" for i in range(1, 3001)) + "\n"  # 3 001行，最后一行空白
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    assert "of 3001 lines" in _read(runtime)
    assert "of 2-3001 lines" in _read(runtime, start_line=2)
    assert "of 3001 lines" in _read(runtime, start_line=1, end_line=3001)


def test_a_last_line_read_whole_is_the_end_of_the_walk(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    content = "a\n" + "y" * 50000 + "\n"
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    rebuilt, forms = _follow_markers(runtime, content)
    assert forms == ["whole_line"]
    assert rebuilt == content


def test_a_bounded_read_cut_inside_its_last_line_still_names_the_line_after_it(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    lines = [f"{i:05d} line" for i in range(1, 1002)] + ["y" * 49900] + [f"{i:05d} after" for i in range(1, 301)]
    content = "\n".join(lines) + "\n"
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    result = _read(runtime, start_line=1, end_line=1002)
    assert "cut inside line 1002 of 1002 lines" in result
    assert "Read that line whole with start_line=1002, end_line=1002, then continue with start_line=1003]" in result
    whole = _read(runtime, start_line=1002, end_line=1002)
    assert whole == "y" * 49900
    rest = _read(runtime, start_line=1003)
    assert "... [truncated:" not in rest and rest.startswith("00001 after")


def test_a_start_line_only_read_cut_inside_the_files_last_line_names_nothing_further(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    content = "a\n" + "x" * 40000 + "\n" + "y" * 49900 + "\n"
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    result = _read(runtime, start_line=2)  # 否 end_line: 读取到文件的结尾
    assert "cut inside line 3 of 2-3 lines" in result
    assert "Read that line whole with start_line=3, end_line=3]" in result
    assert "then continue" not in result


def test_a_blank_line_named_by_a_marker_reads_as_empty_not_as_past_the_end(tmp_path, monkeypatch) -> None:
    runtime = _local_runtime(tmp_path)
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_sandbox_initialized", lambda runtime: LocalSandbox("t1"))
    monkeypatch.setattr("sinopharm.sandbox.tools.ensure_thread_directories_exist", lambda runtime: None)
    lines = [f"{i:05d} line" for i in range(1, 1099)] + ["y" * 49800, ""] + [f"{i:05d} after" for i in range(1, 401)]
    content = "\n".join(lines) + "\n"  # 11100行是空白的,400行跟着它
    (tmp_path / "uploads" / "long.txt").write_text(content, encoding="utf-8", newline="\n")
    result = _read(runtime, start_line=958, end_line=1100)
    assert "Read that line whole with start_line=1099, end_line=1099, then continue with start_line=1100]" in result
    assert _read(runtime, start_line=1100, end_line=1100) == "(empty)"
    assert _read(runtime, start_line=1100).startswith("\n00001 after")
    assert _read(runtime, start_line=2000) == "(start_line exceeds file length)"
