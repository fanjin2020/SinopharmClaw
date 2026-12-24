"""Regression coverage for #3758: macOS nginx argv rewriting broke make stop."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import pytest
from support.shell import require_script_bash

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVE_SH = REPO_ROOT / "scripts" / "serve.sh"


def _extract_shell_function(name: str) -> str:
    text = SERVE_SH.read_text(encoding="utf-8")
    marker = f"{name}() {{"
    start = text.index(marker)
    depth = 0
    chunks: list[str] = []

    for line in text[start:].splitlines(keepends=True):
        chunks.append(line)
        depth += line.count("{") - line.count("}")
        if depth == 0:
            return "".join(chunks)

    raise AssertionError(f"Could not extract shell function {name}")


def _is_repo_nginx_pid(
    *,
    command: str,
    args: str,
    repo_root: Path | str,
    deerflow_pid: bool = False,
) -> bool:
    bash = require_script_bash()

    function = _extract_shell_function("_is_repo_nginx_pid")
    script = f"""
REPO_ROOT={shlex.quote(str(repo_root))}
DEERFLOW_ROOTS={shlex.quote(str(repo_root))}
FAKE_COMMAND={shlex.quote(command)}
FAKE_ARGS={shlex.quote(args)}
FAKE_SINOPHARM_PID={1 if deerflow_pid else 0}

_is_sinopharm_pid() {{
    [ "$FAKE_SINOPHARM_PID" = "1" ]
}}

ps() {{
    case "$*" in
        *"-o comm="*) printf '%s\\n' "$FAKE_COMMAND" ;;
        *"-o args="*) printf '%s\\n' "$FAKE_ARGS" ;;
        *) return 1 ;;
    esac
}}

{function}

_is_repo_nginx_pid 12345
"""
    result = subprocess.run([bash, "-c", script], check=False)
    return result.returncode == 0


def test_repo_nginx_pid_accepts_macos_rewritten_master_command(tmp_path):
    # 模拟 macOS ps行嵌入 POSIX -不管由哪个主机
    # 进行这项测试，都形成路径，因此用前向斜线明确构建测试夹具;
    # 在 Windows 上，路径将使用回击来渲染，而永远无法匹配 " $root
    # " /docker/nginx/... 外壳函数greps的图案。
    repo_root = (tmp_path / "sinopharm").as_posix()
    nginx_conf = f"{repo_root}/docker/nginx/nginx.local.conf"

    assert _is_repo_nginx_pid(
        command=f"nginx: master process /opt/homebrew/bin/nginx -c {nginx_conf}",
        args=f"nginx: master process /opt/homebrew/bin/nginx -c {nginx_conf} -p {repo_root}",
        repo_root=repo_root,
    )


def test_repo_nginx_pid_accepts_bind_host_rendered_config(tmp_path):
    # 使用 BIND_HOST 设定， nginx-local-conf.sh 在临时/ nginx.local.conf 上开始nginx.
    repo_root = (tmp_path / "sinopharm").as_posix()
    nginx_conf = f"{repo_root}/temp/nginx.local.conf"

    assert _is_repo_nginx_pid(
        command="nginx",
        args=f"nginx: master process nginx -g daemon off; -c {nginx_conf} -p {repo_root}",
        repo_root=repo_root,
    )


def test_repo_nginx_pid_accepts_macos_rewritten_worker_after_repo_check(tmp_path):
    repo_root = tmp_path / "sinopharm"

    assert _is_repo_nginx_pid(
        command="nginx: worker process",
        args="nginx: worker process",
        repo_root=repo_root,
        deerflow_pid=True,
    )


@pytest.mark.parametrize(
    ("command", "args", "deerflow_pid"),
    [
        ("nginx: worker process", "nginx: worker process", False),
        ("python", "python -m nginx /tmp/sinopharm/docker/nginx/nginx.local.conf", True),
    ],
)
def test_repo_nginx_pid_rejects_unowned_or_non_nginx_processes(
    tmp_path,
    command: str,
    args: str,
    deerflow_pid: bool,
):
    assert not _is_repo_nginx_pid(
        command=command,
        args=args,
        repo_root=tmp_path / "sinopharm",
        deerflow_pid=deerflow_pid,
    )
