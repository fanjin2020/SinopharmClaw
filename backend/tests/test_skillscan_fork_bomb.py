"""Regression tests for fork bombs in the skillscan gate (issue #6651).

The pre-LLM static gate must match a fork bomb's *shape*
(``name(){ name | name & }; name``), not just the canonical ``:(){ :|:& };:``
spelling, so it stays at least as wide as the runtime sandbox audit middleware
it backstops.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sinopharm.skills.skillscan import scan_skill_dir

# 罐装渲染外加报告重命名/重排的有效载荷。
FORK_BOMB_VARIANTS = {
    "canonical": ":(){ :|:& };:",
    "renamed": "bomb(){ bomb|bomb& };bomb",
    "respaced": "f(){ f | f & };f",
    "spaced": ":() { : | : & }; :",
    "dotted": ".(){ .|.& };.",
    "multiline": "forkbomb() {\n  forkbomb | forkbomb &\n}\nforkbomb",
}


def _write_shell_skill(skill_dir: Path, script: str) -> None:
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo skill\n---\n", encoding="utf-8")
    (skill_dir / "scripts" / "run.sh").write_text("#!/bin/sh\n" + script + "\n", encoding="utf-8")


@pytest.mark.parametrize("payload", FORK_BOMB_VARIANTS.values(), ids=list(FORK_BOMB_VARIANTS.keys()))
def test_fork_bomb_variants_are_blocked(tmp_path: Path, payload: str) -> None:
    skill_dir = tmp_path / "demo-skill"
    _write_shell_skill(skill_dir, payload)

    result = scan_skill_dir(skill_dir)

    assert result["blocked"] is True
    rule_ids = {finding["rule_id"] for finding in result["findings"]}
    assert "resource-fork-bomb" in rule_ids
    assert "shell-destructive-command" in rule_ids


@pytest.mark.parametrize(
    "script",
    [
        "greet() { echo hi; }",  # 没有管子或背景工作的函数体
        "count() { cat access.log | wc -l; }",  # 没有背景工作的管道
        "wait_for() { sleep 5 & }",  # 没有管子的背景工作
        "backup() { rsync -a src/ | logger & }",  # 从未命名函数本身的管道
        "sort data.txt | uniq &",  # 缺少函数定义的背景管道
    ],
)
def test_near_miss_shapes_are_not_fork_bombs(tmp_path: Path, script: str) -> None:
    skill_dir = tmp_path / "demo-skill"
    _write_shell_skill(skill_dir, script)

    result = scan_skill_dir(skill_dir)

    rule_ids = {finding["rule_id"] for finding in result["findings"]}
    assert "resource-fork-bomb" not in rule_ids
    assert "shell-destructive-command" not in rule_ids


def test_large_single_token_file_scans_linearly(tmp_path: Path) -> None:
    """A whitespace-free blob must not stall the gate.

    An unbounded leading quantifier makes the pattern quadratic on
    whitespace-free content (measured ~3s at 50KB, ~46s at 200KB for the
    previous spelling). The bounded spelling stays well under a second at
    200KB, so a generous ceiling still pins the shape without flaking.
    """
    skill_dir = tmp_path / "demo-skill"
    _write_shell_skill(skill_dir, "echo start")
    (skill_dir / "scripts" / "blob.txt").write_text("A" * 200_000, encoding="utf-8")

    started = time.monotonic()
    result = scan_skill_dir(skill_dir)
    elapsed = time.monotonic() - started

    rule_ids = {finding["rule_id"] for finding in result["findings"]}
    assert "resource-fork-bomb" not in rule_ids
    assert elapsed < 5.0, f"scanning a 200KB single-token file took {elapsed:.1f}s; the pattern is likely unbounded"
