"""Tests for the SKILL.md parser regression introduced in issue #1803.

The previous hand-rolled YAML parser stored quoted string values with their
surrounding quotes intact (e.g. ``name: "my-skill"`` → ``'"my-skill"'``).
This caused a mismatch with ``_validate_skill_frontmatter`` (which uses
``yaml.safe_load``) and broke skill lookup after installation.

The parser now uses ``yaml.safe_load`` consistently with ``validation.py``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from sinopharm.skills.parser import parse_skill_file

# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _write_skill(tmp_path: Path, front_matter: str, body: str = "# My Skill\n", encoding: str = "utf-8") -> Path:
    """Write a minimal SKILL.md and return the path."""
    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(f"---\n{front_matter}\n---\n{body}", encoding=encoding)
    return skill_file


# ---------------------------------------------------------------------------
# 基本分析
# ---------------------------------------------------------------------------


def test_parse_plain_name(tmp_path):
    """Unquoted name is parsed correctly."""
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: A test skill")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.name == "my-skill"


def test_parse_quoted_name_no_quotes_in_result(tmp_path):
    """Quoted name (YAML string) must not include surrounding quotes in result.

    Regression: the old hand-rolled parser stored ``'"my-skill"'`` instead of
    ``'my-skill'`` when the YAML value was wrapped in double-quotes.
    """
    skill_file = _write_skill(tmp_path, 'name: "my-skill"\ndescription: A test skill')
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.name == "my-skill", f"Expected 'my-skill', got {skill.name!r}"


def test_parse_single_quoted_name(tmp_path):
    """Single-quoted YAML strings are also handled correctly."""
    skill_file = _write_skill(tmp_path, "name: 'my-skill'\ndescription: A test skill")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.name == "my-skill"


def test_parse_description_returned(tmp_path):
    """Description field is correctly extracted."""
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Does amazing things")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.description == "Does amazing things"


def test_parse_multiline_description(tmp_path):
    """Multi-line YAML descriptions are collapsed correctly by yaml.safe_load."""
    front_matter = "name: my-skill\ndescription: >\n  A folded\n  description"
    skill_file = _write_skill(tmp_path, front_matter)
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert "folded" in skill.description


def test_parse_license_field(tmp_path):
    """Optional license field is captured when present."""
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Test\nlicense: MIT")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.license == "MIT"


def test_parse_missing_allowed_tools_returns_none(tmp_path):
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Test")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.allowed_tools is None


def test_parse_allowed_tools_list(tmp_path):
    skill_file = _write_skill(tmp_path, 'name: my-skill\ndescription: Test\nallowed-tools: ["bash", "read_file"]')
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.allowed_tools == ("bash", "read_file")


def test_parse_empty_allowed_tools_list(tmp_path):
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Test\nallowed-tools: []")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.allowed_tools == ()


def test_parse_allowed_tools_string(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: Bash WebFetch Read Write Edit Bash(git:*)",
    )
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.allowed_tools == (
        "bash",
        "web_fetch",
        "read_file",
        "write_file",
        "str_replace",
        "Bash(git:*)",
    )


def test_parse_allowed_tools_string_preserves_parenthesized_spaces(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: Bash(tvly *) Bash(playwright-cli:*) Bash(npx:*) Bash(npm:*)",
    )

    skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.allowed_tools == (
        "Bash(tvly *)",
        "Bash(playwright-cli:*)",
        "Bash(npx:*)",
        "Bash(npm:*)",
    )


def test_parse_allowed_tools_string_preserves_scalar_custom_tool_names(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: mcp__arxiv__SearchPapers MyCustomTool write",
    )

    skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.allowed_tools == ("mcp__arxiv__SearchPapers", "MyCustomTool", "write")


def test_parse_allowed_tools_string_normalizes_glob_and_grep_aliases(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: Glob Grep",
    )

    skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.allowed_tools == ("glob", "grep")


@pytest.mark.parametrize(
    "allowed_tools",
    [
        'Bash("echo )")',
        "Bash('echo )')",
        r"Bash(echo \) literal)",
    ],
)
def test_parse_allowed_tools_string_preserves_quoted_and_escaped_parentheses(tmp_path, allowed_tools):
    skill_file = _write_skill(tmp_path, f"name: my-skill\ndescription: Test\nallowed-tools: {allowed_tools}")

    skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.allowed_tools == (allowed_tools,)


def test_parse_allowed_tools_list_preserves_exact_runtime_names(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: [mcp__arxiv__SearchPapers, Read, 'Bash(tvly *)']\n",
    )

    skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.allowed_tools == ("mcp__arxiv__SearchPapers", "Read", "Bash(tvly *)")


def test_parse_allowed_tools_string_rejects_unbalanced_parentheses(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: Bash(tvly *",
    )

    assert parse_skill_file(skill_file, category="custom") is None


def test_parse_allowed_tools_string_rejects_unmatched_closing_parenthesis(tmp_path):
    skill_file = _write_skill(
        tmp_path,
        "name: my-skill\ndescription: Test\nallowed-tools: Bash(tvly *) )",
    )

    assert parse_skill_file(skill_file, category="custom") is None


def test_parse_invalid_allowed_tools_returns_none(tmp_path):
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Test\nallowed-tools: {bash: true}")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is None


def test_parse_missing_name_returns_none(tmp_path):
    """Skills missing a name field are rejected."""
    skill_file = _write_skill(tmp_path, "description: A test skill")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is None


def test_parse_missing_description_returns_none(tmp_path):
    """Skills missing a description field are rejected."""
    skill_file = _write_skill(tmp_path, "name: my-skill")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is None


def test_parse_no_front_matter_returns_none(tmp_path):
    """Files without YAML front-matter delimiters return None."""
    skill_dir = tmp_path / "no-fm"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("# No front matter here\n", encoding="utf-8")
    skill = parse_skill_file(skill_file, category="public")
    assert skill is None


def test_parse_invalid_yaml_returns_none(tmp_path):
    """Malformed YAML front-matter is handled gracefully (returns None)."""
    skill_file = _write_skill(tmp_path, "name: [unclosed")
    skill = parse_skill_file(skill_file, category="custom")
    assert skill is None


def test_parse_category_stored(tmp_path):
    """Category is propagated into the returned Skill object."""
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: Test")
    skill = parse_skill_file(skill_file, category="public")
    assert skill is not None
    assert skill.category == "public"


def test_parse_nonexistent_file_returns_none(tmp_path):
    """Non-existent files are handled gracefully."""
    skill = parse_skill_file(tmp_path / "ghost" / "SKILL.md", category="custom")
    assert skill is None


# ---------------------------------------------------------------------------
# 友好 YAML 错误报告
# ---------------------------------------------------------------------------


def test_parse_unquoted_colon_value_logs_line_and_hint(tmp_path, caplog):
    """Unquoted value with ': ' produces a log that exposes the full offending line
    (PyYAML truncates long lines with `...`) and a copy-pasteable quoting hint.

    Regression for issue #3333: SKILL.md authored by an LLM frequently
    contains ``description: foo: bar`` which PyYAML rejects with
    ``mapping values are not allowed here``. The skill is correctly skipped
    (the file is not silently accepted). Before this change the only
    diagnostic was PyYAML's own message, which (a) numbers lines within
    the front-matter body rather than the file and (b) truncates long
    values with '...'. The new behaviour pins:
      * the line number an author sees in their editor (file-line, not
        front-matter-line),
      * the *full* offending line (no '...' truncation), and
      * a copy-pasteable `key: "value"` hint.
    """

    # 描述值故意足够长， 以触发 PyYAML 在已渲染的字
    # 符串( exc) 中自导出“ ... ” 的切入。
    # 我们的提示必须回响 * full * 值， 不管如何。
    long_value = "StarRun collector: progress, errors, tables out, plus assorted diagnostic notes"
    front_matter = f"name: collect-startrun\ndescription: {long_value}"
    skill_file = _write_skill(tmp_path, front_matter)

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is None
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "Invalid YAML front-matter" in combined

    # 1. 文件行，不是前事行。 `description`
    #    是前事行体的2行，即文件行3(一行为前事行
    #    `---` 栅栏). 在此之前 PR,日志上
    #    说 `line 2`,它把作者送入了错误的行。
    assert f"line 3: description: {long_value}" in combined

    # 2. 完整值被保存——PyYAML自己的
    #    消息将长值与"."相切，所以未通缩
    #    尾巴的存在证明了我们自己正在读取源
    #    行，而不是回應PyYAML的片断。
    assert "plus assorted diagnostic notes" in combined
    assert "..." not in [line for line in combined.splitlines() if line.startswith("  line ")][0]

    # 3. 复制-可复制的引用提示是实际的新诊断。
    assert f'hint: values containing ":" must be quoted, e.g. description: "{long_value}"' in combined


def test_parse_unquoted_colon_value_preserves_nested_key_indent(tmp_path, caplog):
    """Nested keys must keep their leading indentation in the quoting hint.

    Regression guard for CR feedback on PR #3335: an earlier version of
    the hint called ``key.strip()``, which turned ``  author: foo: bar``
    into ``author: "foo: bar"``. Pasting that back under a parent mapping
    silently moved the field to the top level. The hint must preserve
    the original indentation so authors can copy-paste-fix in place.
    """

    # 双相距缩入式嵌入式键触发了同一种
    # 扫描仪出错，但其提示必须保持缩入。
    front_matter = "name: nested-skill\nmetadata:\n  author: Jane: Doe"
    skill_file = _write_skill(tmp_path, front_matter)

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is None
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    # 前面的两个领先空间 `author` 被保留。
    assert 'hint: values containing ":" must be quoted, e.g.   author: "Jane: Doe"' in combined


def test_parse_unrelated_yaml_error_omits_quoting_hint(tmp_path, caplog):
    """Errors other than 'mapping values are not allowed' must NOT carry the quoting hint."""

    # 被关闭的流序是不同形状的扫描器错
    # 误。引用提示会误导，必须被压制。
    skill_file = _write_skill(tmp_path, "name: [unclosed\ndescription: x")

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is None
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "Invalid YAML front-matter" in combined
    assert "hint:" not in combined


def test_parse_valid_skill_emits_no_error_log(tmp_path, caplog):
    """Sanity check: a valid SKILL.md must not produce any error logs."""

    skill_file = _write_skill(tmp_path, 'name: ok-skill\ndescription: "Foo: bar"')

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is not None
    assert skill.description == "Foo: bar"
    assert not caplog.records, "valid SKILL.md must not log errors"


def test_parse_unquoted_colon_value_escapes_backslashes_in_hint(tmp_path, caplog):
    """Backslashes in the offending value must be doubled in the hint.

    Regression guard for CR feedback on PR #3335: an earlier version of
    the hint only escaped ``"`` but left ``\\`` untouched. Pasting the
    suggested ``key: "..."`` back into the file would then be reparsed
    as an escape sequence by PyYAML's double-quoted scalar rules and
    either fail to load or silently change meaning (e.g. ``C:\\Temp``
    becoming ``C:<TAB>emp``). The hint must double the backslash so the
    suggested scalar is valid YAML when pasted back.
    """

    # 第二 ``: `` (后为 ``path`` 是
    # PyYAML的"这里不允许映射值"的出行。
    # ``C:\Temp`` 段带有暗示必须逃脱的回击。
    front_matter = "name: path-skill\ndescription: Windows path: C:\\Temp"
    skill_file = _write_skill(tmp_path, front_matter)

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is None
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert r'description: "Windows path: C:\\Temp"' in combined


def test_parse_unquoted_colon_value_escapes_regex_in_hint(tmp_path, caplog):
    """Regex-style ``\\d`` must also be escaped in the hint.

    Same root cause as the Windows-path guard above, but with a
    regex-style escape that is even more likely to appear in
    LLM-authored skills (e.g. a ``description`` that quotes a regex).
    PyYAML rejects ``\\d`` in double-quoted scalars, so the hint must
    emit ``\\\\d`` to remain valid.
    """

    front_matter = "name: regex-skill\ndescription: match: \\d+ digits"
    skill_file = _write_skill(tmp_path, front_matter)

    with caplog.at_level(logging.ERROR, logger="sinopharm.skills.parser"):
        skill = parse_skill_file(skill_file, category="custom")

    assert skill is None
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert r'description: "match: \\d+ digits"' in combined


# ---------------------------------------------------------------------------
# UTF - 8 字节顺序标记
# ---------------------------------------------------------------------------


def test_parse_skill_file_saved_with_utf8_bom(tmp_path):
    """A SKILL.md saved as "UTF-8 with BOM" is a skill, not a broken file.

    Windows Notepad and PowerShell's ``Set-Content -Encoding UTF8`` prepend U+FEFF to
    every file they save. The front-matter anchor began at ``^---``, so that mark made
    ``parse_skill_file`` return ``None`` and the catalog builder dropped the skill with
    no log line and no error - the skill simply never existed as far as Sinopharm was
    concerned, while the exact same file edited on Linux loaded fine.
    """
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: A test skill", encoding="utf-8-sig")
    assert skill_file.read_bytes().startswith(b"\xef\xbb\xbf"), "fixture must carry a real BOM"

    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.name == "my-skill"
    assert skill.description == "A test skill"


def test_parse_skill_file_without_bom_is_unaffected(tmp_path):
    """Control: the same document written as plain UTF-8 parses exactly as before."""
    skill_file = _write_skill(tmp_path, "name: my-skill\ndescription: A test skill", encoding="utf-8")
    assert not skill_file.read_bytes().startswith(b"\xef\xbb\xbf")

    skill = parse_skill_file(skill_file, category="custom")
    assert skill is not None
    assert skill.name == "my-skill"
    assert skill.description == "A test skill"
