"""Exercise startup in fresh processes without reading checkout dotenv files."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ENTRYPOINTS = {
    "config": "import deerflow.config.app_config",
    "auth": "from app.gateway.auth.config import get_auth_config; get_auth_config(); import deerflow.config.app_config",
    "debug": f"import runpy; runpy.run_path({str(BACKEND / 'debug.py')!r}); import deerflow.config.app_config",
}


def run_startup(tmp_path, entrypoint="config", selector=None, extra_env=None, prelude=""):
    # 仅传播翻译的必需品， 绝不是环境证书/ 配置。
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ}
    # 剥光的内衣掉下套房 UTF-8个针头(PYTHONUTF8/PYTHONIOENCODING
    # 从 `make test`),所以孩子的翻译写道: stderr
    # 位于主机的 ANSI 代码页(中文Windows上的cp936),而一个
    # UTF-8-模版父代码为 UTF-8 ——读者会话死在第一个非...ASCII
    # 字节和 stderr 回来 None。将孩子的翻译工作绑定到 UTF-8个像
    # 套接字是，并明确标出父的捕获，所以即使pytest运行时没
    # 有Makefile包装器(空地 `uv run pytest`,
    # 被bug类#6590被消除),圆通也是本地独立的。
    env.update(PYTHONPATH=os.pathsep.join((str(BACKEND), str(BACKEND / "packages/harness"))), AUTH_JWT_SECRET="test-only", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if selector is not None:
        env["DEER_FLOW_ENV_FILE"] = str(selector)
    env.update(extra_env or {})
    default = tmp_path / ".env"
    default.write_text("ENV_FILE_TEST_VALUE=default\nENV_FILE_TEST_DEFAULT_ONLY=unselected\n", encoding="utf-8")
    cwd = tmp_path / "unrelated"
    cwd.mkdir(exist_ok=True)
    # 仅控制发现。分析、优先和启动进口是真实的。
    # 这防止了默认发现读取任何开发者机密。
    script = f"""
import json, os
import dotenv.main
dotenv.main.find_dotenv = lambda *args, **kwargs: {str(default)!r}
{prelude}
{ENTRYPOINTS[entrypoint]}
print(json.dumps([os.getenv('ENV_FILE_TEST_VALUE'), os.getenv('ENV_FILE_TEST_DEFAULT_ONLY')]))
"""
    return subprocess.run([sys.executable, "-c", script], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
@pytest.mark.parametrize("relative", [False, True])
def test_explicit_selection_from_unrelated_cwd(tmp_path, entrypoint, relative):
    selected = tmp_path / "stage.env"
    selected.write_text("ENV_FILE_TEST_VALUE=selected\n", encoding="utf-8")
    result = run_startup(tmp_path, entrypoint, "../stage.env" if relative else selected)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["selected", None]


@pytest.mark.parametrize("value", ["exported", ""])
def test_process_environment_wins(tmp_path, value):
    selected = tmp_path / "stage.env"
    selected.write_text("ENV_FILE_TEST_VALUE=selected\n", encoding="utf-8")
    result = run_startup(tmp_path, selector=selected, extra_env={"ENV_FILE_TEST_VALUE": value})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [value, None]


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_a_bom_prefixed_selection_file_loads_its_first_variable(tmp_path, entrypoint):
    """Windows Notepad and the PowerShell 5.1 ``Set-Content -Encoding UTF8``
    switch write a UTF-8 BOM. Plain utf-8 decoding keeps U+FEFF, and dotenv
    then parses the first variable under a BOM-prefixed key no consumer
    reads — a silently dropped first variable. The BOM is an encoding
    artifact, so the selection loader consumes it."""
    selected = tmp_path / "bom.env"
    selected.write_bytes(b"\xef\xbb\xbf" + b"ENV_FILE_TEST_VALUE=bom-selected\nENV_FILE_TEST_DEFAULT_ONLY=from-bom\n")
    assert selected.read_bytes().startswith(b"\xef\xbb\xbf"), "fixture must carry a real BOM"
    result = run_startup(tmp_path, entrypoint, selected)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["bom-selected", "from-bom"]


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_unset_preserves_default_loading(tmp_path, entrypoint):
    result = run_startup(tmp_path, entrypoint)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["default", "unselected"]


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
@pytest.mark.parametrize("kind", ["missing", "directory", "empty", "unreadable", "invalid_encoding"])
def test_invalid_explicit_file_fails_without_fallback(tmp_path, entrypoint, kind):
    selected = tmp_path / "invalid.env"
    prelude = ""
    if kind == "directory":
        selected.mkdir()
    elif kind == "unreadable":
        selected.write_text("ENV_FILE_TEST_VALUE=do-not-print-this\n", encoding="utf-8")
        # 即使在根下和Windows上都有决定性:在开放时模拟 OS 否定。
        prelude = f"""
import sys
def deny_open(event, args):
    if event == 'open' and str(args[0]) == {str(selected)!r}:
        raise PermissionError('do-not-print-this')
sys.addaudithook(deny_open)
"""
    elif kind == "invalid_encoding":
        selected.write_bytes(b"ENV_FILE_TEST_VALUE=do-not-print-this\xff")
    result = run_startup(tmp_path, entrypoint, "" if kind == "empty" else selected, prelude=prelude)
    assert result.returncode != 0
    assert "DEER_FLOW_ENV_FILE" in result.stderr
    assert "readable UTF-8 regular file" in result.stderr
    assert "do-not-print-this" not in result.stderr
    assert "unselected" not in result.stdout


def test_empty_selected_file_does_not_load_defaults(tmp_path):
    selected = tmp_path / "empty.env"
    selected.touch()
    result = run_startup(tmp_path, selector=selected)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [None, None]


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
@pytest.mark.parametrize("disabled", ["1", "TRUE", "t", "YeS", "Y"])
def test_explicit_selection_rejects_disabled_dotenv(tmp_path, entrypoint, disabled):
    selected = tmp_path / "stage.env"
    selected.write_text("ENV_FILE_TEST_VALUE=do-not-print-this\n", encoding="utf-8")
    result = run_startup(tmp_path, entrypoint, selected, {"PYTHON_DOTENV_DISABLED": disabled})
    assert result.returncode != 0
    assert "DEER_FLOW_ENV_FILE" in result.stderr
    assert "PYTHON_DOTENV_DISABLED" in result.stderr
    assert "do-not-print-this" not in result.stderr
    assert "unselected" not in result.stdout


@pytest.mark.parametrize("disabled", ["0", "false", "no", "", " true "])
def test_non_disabling_values_allow_explicit_selection(tmp_path, disabled):
    selected = tmp_path / "stage.env"
    selected.write_text("ENV_FILE_TEST_VALUE=selected\n", encoding="utf-8")
    result = run_startup(tmp_path, selector=selected, extra_env={"PYTHON_DOTENV_DISABLED": disabled})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["selected", None]


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_disabled_dotenv_without_selector_keeps_default_behavior(tmp_path, entrypoint):
    result = run_startup(tmp_path, entrypoint, extra_env={"PYTHON_DOTENV_DISABLED": "1"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [None, None]


def test_empty_selected_file_still_rejects_disabled_dotenv(tmp_path):
    selected = tmp_path / "empty.env"
    selected.touch()
    result = run_startup(tmp_path, selector=selected, extra_env={"PYTHON_DOTENV_DISABLED": "true"})
    assert result.returncode != 0
    assert "PYTHON_DOTENV_DISABLED" in result.stderr


def test_auth_secret_warning_mentions_selected_env_file(tmp_path):
    selected = tmp_path / "stage.env"
    selected.write_text("ENV_FILE_TEST_VALUE=selected\n", encoding="utf-8")
    prelude = "import app.gateway.auth.config as auth_config; auth_config._load_or_create_secret = lambda: 'test-generated-secret'"
    result = run_startup(tmp_path, "auth", selected, {"AUTH_JWT_SECRET": ""}, prelude)
    assert result.returncode == 0, result.stderr
    assert "DEER_FLOW_ENV_FILE" in result.stderr
    assert ".env by default" in result.stderr
