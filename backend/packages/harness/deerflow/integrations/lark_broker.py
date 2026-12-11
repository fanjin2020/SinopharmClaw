"""Lark CLI sandbox credential broker (Pattern B, issue #4338).

Pattern A (PR #3971) provisions the ``lark-cli`` *binary* into the sandbox but
still mounts the per-user credential directories (``config`` with the long-lived
``appSecret`` and ``data`` with OAuth tokens) into the sandbox container, where
the agent's ``bash`` tool can read them.

This module implements the broker half of Pattern B: a long-lived process that
owns ``lark-cli`` + the credentials and exposes only the *command surface* over
loopback. The sandbox gets a tiny ``lark-cli`` shim on ``PATH`` that forwards
argv/stdin to the broker, so the raw credential files never exist in the sandbox
filesystem.

The broker and its bundled DeerFlow utility modules use only Python's standard
library, so the minimal sidecar needs no third-party Python packages.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# 保持独立图像 Python COPY 列表中与此导入及其中转依赖同步:
# docker/lark-cli-broducer/Dockerfile。
from deerflow.utils.atomic_write import cleanup_failed_atomic_write

logger = logging.getLogger(__name__)

# 环回线合同

# 接通沙箱和经纪人侧车服务共享了Pod网络名片空间，因此
# shim通过回回路到达经纪人。 接通端口被固定并注入到沙
# 箱为 DEERFLOW_LARK_BROKER_URL.
LARK_BROKER_DEFAULT_HOST = "127.0.0.1"
LARK_BROKER_DEFAULT_PORT = 8788
LARK_BROKER_URL_ENV = "DEERFLOW_LARK_BROKER_URL"
LARK_BROKER_EXEC_PATH = "/v1/exec"
LARK_BROKER_HEALTH_PATH = "/v1/health"

# 守卫被打得如此地折腾沙箱无法让经纪人疲惫不堪
LARK_BROKER_MAX_REQUEST_BYTES = 1 * 1024 * 1024
LARK_BROKER_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
LARK_BROKER_DEFAULT_TIMEOUT_SECONDS = 120
LARK_BROKER_MAX_CONCURRENCY = 8
# 连接套接字超时。 Threading HTTPServer
# 生成了 a 会话每条连接， 因此如果没有这个沙箱就可以宣布一个
# 大内容- Length, 并且永远不发送尸体， 停车 a 会
# 话。 将读取的读取的慢/ stuck 客户端锁定在会话中。 (
# 仅循环， 所以这个只守护沙箱， 防止绑取自己的经纪人。 )
LARK_BROKER_SOCKET_TIMEOUT_SECONDS = 30

# 下方的子命令拒绝列表可选 env knob( comma- septembered)。
LARK_BROKER_DENY_SUBCOMMANDS_ENV = "DEERFLOW_LARK_BROKER_DENY_SUBCOMMANDS"

# 运行时版面图沙箱是 ``bin/`` 的两个文件:
#
#   宾克-克利 POSIX-sh * 发射器 * (下方) —— 可执行文件 PATH
#   宾/ 宾lark-cli-shim.py 编号 Python * 身体(下) 它执行
#
# 原型A的发射装置是纯正的 ``#!/bin/sh`` (它只是执行拱门分发的二进制)
# 因此没有运行时先生，经纪人Shim要说话 HTTP,所以这是 Python 但它的
# 运输作为赤裸裸的 ``#!/usr/bin/env python3`` 脚本会制作
# 每 ``lark-cli`` 调用 ENOEXEC/ 离开127 a 沙箱无图像
# ``python3`` 打开 PATH,并且因为经纪人模式是可选择的，可能会滑过 CI
# 并且只为操作员提供表面。 ``/bin/sh`` 发射装置解决 a
# Python 3 个解释器本身(只使用外壳内置，所以在 PATH 空而解
# 译器被固定),如果没有，则以可操作信息而不是不透明信息* 粗略地* 失
# 败 ENOEXEC. ``DEERFLOW_LARK_BROKER_PYTHON``
# 给传送的图像刻出一个特定的解译器 Python 标准下
# name.
#
# 发射人到shim身体的路径在安装时间被烘焙出自 ``$0``:
# 当沙箱运行 ``lark-cli`` 关闭 PATH,
# ``$0`` 是赤色的命令名称，没有目录，所以一
# 对兄弟的搜索会失败。 安装dir是一个稳定的，共享的上架，
# 因此绝对路径在写它和读它时的沙箱的内装箱中都是有效的。
#
# 两本剧本都保存在这里，作为真实的单一出处，由经纪人图像所建的镜像通过
# ``install_shim`` 来取出，与 ``LARK_CLI_SANDBOX_LAUNCHER_SCRIPT``
# 图案A完全相同，因此图像副本永远不能从网关的出处漂移。
LARK_BROKER_PYTHON_ENV = "DEERFLOW_LARK_BROKER_PYTHON"
LARK_CLI_BROKER_SHIM_FILENAME = "lark-cli-shim.py"
_LARK_CLI_BROKER_SHIM_PATH_PLACEHOLDER = "@@LARK_CLI_BROKER_SHIM_PATH@@"

LARK_CLI_BROKER_LAUNCHER_TEMPLATE = (
    "#!/bin/sh\n"
    "# DeerFlow lark-cli broker launcher (Pattern B). Resolves a Python 3\n"
    "# interpreter and execs the forwarding shim. Fails loudly (not with an opaque\n"
    "# ENOEXEC) when the sandbox image ships no python3. Uses only shell built-ins\n"
    "# so it still works when PATH is empty and DEERFLOW_LARK_BROKER_PYTHON pins\n"
    "# the interpreter.\n"
    "set -eu\n"
    'shim="' + _LARK_CLI_BROKER_SHIM_PATH_PLACEHOLDER + '"\n'
    'if [ -n "${DEERFLOW_LARK_BROKER_PYTHON:-}" ]; then\n'
    '  exec "$DEERFLOW_LARK_BROKER_PYTHON" "$shim" "$@"\n'
    "fi\n"
    "for _py in python3 python; do\n"
    '  if command -v "$_py" >/dev/null 2>&1; then\n'
    '    exec "$_py" "$shim" "$@"\n'
    "  fi\n"
    "done\n"
    'echo "lark-cli: broker mode needs a Python 3 interpreter but none was found;" >&2\n'
    'echo "          set DEERFLOW_LARK_BROKER_PYTHON to a python3 path in the sandbox image." >&2\n'
    "exit 127\n"
)


def render_launcher_script(shim_path: str) -> str:
    """Render the ``/bin/sh`` launcher with the shim body's absolute path baked in."""
    return LARK_CLI_BROKER_LAUNCHER_TEMPLATE.replace(_LARK_CLI_BROKER_SHIM_PATH_PLACEHOLDER, shim_path)


# shim读取了 argv/stdin, POSTs 给经纪人， 并重放经纪人的
# stdout/ stderr/ exit 代码。 在任何运输故障上， 它都响亮地和不0,
# 所以经纪人的出局从来不像成功的 lark- cli 跑道。 它被上面的发射机引用为
# ``<python> lark-cli-shim.py <args...>`` (所
# 以它不依赖自己的 shebang 来解), 并且 stdin/ argv 直接通过。
# 它作为一个独立的脚本运行在沙箱内部，所以它携带着
# 自己的进口(包括选择/时间),故意复制这个模块的。
LARK_CLI_BROKER_SHIM_SCRIPT = r'''#!/usr/bin/env python3
"""DeerFlow lark-cli broker shim (Pattern B). Forwards argv/stdin to the broker.

Note: the broker runs lark-cli in the *sidecar's* working directory and cannot
see the sandbox filesystem, so cwd is intentionally not forwarded. Subcommands
that read/write files relative to the sandbox cwd are unsupported in broker mode.
"""
import base64
import json
import math
import os
import select
import sys
import time
import urllib.error
import urllib.request

BROKER_URL = os.environ.get("DEERFLOW_LARK_BROKER_URL", "http://127.0.0.1:8788")

# Non-interactive executors must close inherited session stdin, while explicit
# pipes/files are drained to EOF. These idle windows are safety budgets, never
# evidence that input is complete: timeout must abort before calling the broker.
_STDIN_GRACE_DEFAULT = 2.0
_STDIN_TAIL_DEFAULT = 2.0
STDIN_CHUNK_BYTES = 65536


def _stdin_window_seconds(name, default):
    """Read an operator override for a stdin window; fall back on junk values."""
    try:
        value = float(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and 0 < value <= 600 else default


STDIN_GRACE_SECONDS = _stdin_window_seconds("DEERFLOW_LARK_BROKER_STDIN_GRACE_SECONDS", _STDIN_GRACE_DEFAULT)
STDIN_TAIL_SECONDS = _stdin_window_seconds("DEERFLOW_LARK_BROKER_STDIN_TAIL_SECONDS", _STDIN_TAIL_DEFAULT)


def _fail(message, code=127):
    sys.stderr.write("lark-cli: " + message + "\n")
    sys.exit(code)


def _read_stdin():
    """Read complete input, or abort without executing a partial command."""
    if sys.stdin is None or sys.stdin.isatty():
        return b""
    if os.name == "nt":
        # select() cannot wait on Windows pipes; deployed sandbox images are POSIX.
        return sys.stdin.buffer.read()
    fd = sys.stdin.fileno()
    chunks = []
    idle_deadline = time.monotonic() + STDIN_GRACE_SECONDS
    while True:
        remaining = idle_deadline - time.monotonic()
        if remaining <= 0:
            _fail("stdin timed out before EOF; command was not executed", 124)
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            _fail("stdin timed out before EOF; command was not executed", 124)
        chunk = os.read(fd, STDIN_CHUNK_BYTES)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        idle_deadline = time.monotonic() + STDIN_TAIL_SECONDS


def main():
    try:
        stdin_bytes = _read_stdin()
    except Exception:
        _fail("cannot read stdin; command was not executed")
    payload = json.dumps(
        {
            "args": sys.argv[1:],
            "stdin_b64": base64.b64encode(stdin_bytes).decode("ascii"),
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        BROKER_URL.rstrip("/") + "/v1/exec",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", "")
        except Exception:
            detail = ""
        _fail("broker rejected request (HTTP %d%s)" % (exc.code, ": " + detail if detail else ""))
    except (urllib.error.URLError, OSError) as exc:
        _fail("broker unreachable at %s (%s)" % (BROKER_URL, exc))
    except Exception as exc:  # noqa: BLE001
        _fail("broker call failed (%s)" % exc)
    sys.stdout.buffer.write(base64.b64decode(body.get("stdout_b64", "")))
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(base64.b64decode(body.get("stderr_b64", "")))
    sys.stderr.buffer.flush()
    sys.exit(int(body.get("exit_code", 1)))


if __name__ == "__main__":
    main()
'''


# ++ 经纪服务器 ++


@dataclass(frozen=True)
class BrokerConfig:
    """Runtime configuration for the broker sidecar."""

    lark_cli_path: str
    config_dir: str
    data_dir: str
    host: str = LARK_BROKER_DEFAULT_HOST
    port: int = LARK_BROKER_DEFAULT_PORT
    timeout_seconds: int = LARK_BROKER_DEFAULT_TIMEOUT_SECONDS
    # 拒绝列表 ``lark-cli`` 代理商拒绝运行的子命令路
    # 径( 问题) #4338 每个条目都是空格命令路径， e.g.
    # 配置显示或“ 自动令牌 ”, 与请求的非标记令牌相匹配(
    # 见 ``_denied_subcommand`` )。
    # 缩小命令表面可迅速插入智能体。 经纪人已经删除证书
    # * 文件 *, 但完整命令表面仍然可以到达， 除非在此拒
    # 绝设置一个秘密的倾销子命令。 默认情况下空出( 无行为)
    # change).
    deny_subcommands: tuple[tuple[str, ...], ...] = ()

    def credential_env(self) -> dict[str, str]:
        """Env the broker injects into every lark-cli invocation.

        The client never supplies these — the broker owns the credential paths,
        so a sandbox process cannot point lark-cli at a different profile.
        """
        return {
            "LARKSUITE_CLI_CONFIG_DIR": self.config_dir,
            "LARKSUITE_CLI_DATA_DIR": self.data_dir,
            "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1",
            "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1",
        }


def parse_deny_subcommands(raw: str | None) -> tuple[tuple[str, ...], ...]:
    """Parse the comma-separated denylist env into command-path tuples.

    ``"config show, auth token"`` → ``(("config", "show"), ("auth", "token"))``.
    Blank/whitespace-only entries are dropped.
    """
    if not raw:
        return ()
    paths: list[tuple[str, ...]] = []
    for entry in raw.split(","):
        tokens = tuple(entry.split())
        if tokens:
            paths.append(tokens)
    return tuple(paths)


def _denied_subcommand(deny: tuple[tuple[str, ...], ...], args: list[str]) -> tuple[str, ...] | None:
    """Return the matched denylist rule if ``args`` may run a denied subcommand.

    The broker cannot know which ``lark-cli`` options take a value, so a value
    passed as its own token (``--profile work``) is indistinguishable from a
    subcommand name and may sit before or between the command-path tokens. A
    rule therefore matches when its tokens appear *in order* among the non-flag
    tokens, with anything in between: the command path the CLI resolves is
    always such a subsequence, so ``--profile work config show`` and
    ``config --profile work show`` are both caught by a ``config show`` rule.
    The cost is a fail-closed refusal when argument values happen to spell a
    denied path in order.
    """
    if not deny:
        return None
    positional = [token for token in args if not token.startswith("-")]
    for rule in deny:
        # ``in`` 推进共享的活化器:一个命令-子序列测试。
        remaining = iter(positional)
        if all(token in remaining for token in rule):
            return rule
    return None


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: bytes
    stderr: bytes
    truncated: bool


def run_lark_cli(config: BrokerConfig, args: list[str], stdin: bytes) -> ExecResult:
    """Run a single ``lark-cli`` invocation with broker-owned credentials.

    ``args`` is passed as an argv list with ``shell=False`` so a sandbox-supplied
    argument can never be shell-interpreted into a second command. A configured
    ``deny_subcommands`` command path is refused before the binary is ever
    spawned.
    """
    denied = _denied_subcommand(config.deny_subcommands, args)
    if denied is not None:
        message = f"lark-cli: subcommand '{' '.join(denied)}' is disabled in broker mode\n"
        return ExecResult(126, b"", message.encode("utf-8"), False)
    env = {**os.environ, **config.credential_env()}
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, shell=False, fixed binary
            [config.lark_cli_path, *args],
            input=stdin,
            capture_output=True,
            timeout=config.timeout_seconds,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return ExecResult(124, b"", b"lark-cli: broker timed out\n", False)
    except FileNotFoundError:
        return ExecResult(127, b"", b"lark-cli: binary not found in broker\n", False)

    stdout, out_trunc = _cap(completed.stdout or b"")
    stderr, err_trunc = _cap(completed.stderr or b"")
    return ExecResult(completed.returncode, stdout, stderr, out_trunc or err_trunc)


def _cap(data: bytes) -> tuple[bytes, bool]:
    if len(data) <= LARK_BROKER_MAX_OUTPUT_BYTES:
        return data, False
    return data[:LARK_BROKER_MAX_OUTPUT_BYTES], True


def make_handler(config: BrokerConfig) -> type[BaseHTTPRequestHandler]:
    """Build a request handler bound to ``config``.

    A bounded semaphore caps concurrency so a flood of sandbox calls cannot spawn
    unbounded ``lark-cli`` subprocesses.
    """
    semaphore = threading.BoundedSemaphore(LARK_BROKER_MAX_CONCURRENCY)

    class Handler(BaseHTTPRequestHandler):
        # 连接对象读取的客户端是: 宣布一个大内容 -
        # Length 并且从未发送身体无法永久停放会话 (
        # Threading HTTPServer是一字读取/每
        # 通取). Stdlib读取此内容以解除套接字超时。
        timeout = LARK_BROKER_SOCKET_TIMEOUT_SECONDS

        # 静音:默认 BaseHTTP RequestHandler 日志为 stderr 每个请求。
        def log_message(self, *_args: Any) -> None:  # noqa: D401
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802 - stdlib API
            if self.path.rstrip("/") == LARK_BROKER_HEALTH_PATH:
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - stdlib API
            if self.path.rstrip("/") != LARK_BROKER_EXEC_PATH:
                self._send_json(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "bad content-length"})
                return
            if length <= 0 or length > LARK_BROKER_MAX_REQUEST_BYTES:
                self._send_json(413, {"error": "request too large"})
                return
            try:
                request = json.loads(self.rfile.read(length).decode("utf-8"))
                args = request["args"]
                if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                    raise ValueError("args must be a list of strings")
                stdin = base64.b64decode(request.get("stdin_b64", "") or "")
            except Exception:  # noqa: BLE001 - untrusted client input
                self._send_json(400, {"error": "invalid request"})
                return

            if not semaphore.acquire(blocking=False):
                logger.warning("lark-cli exec rejected: broker busy (concurrency cap %d)", LARK_BROKER_MAX_CONCURRENCY)
                self._send_json(503, {"error": "broker busy"})
                return
            started = time.monotonic()
            try:
                result = run_lark_cli(config, args, stdin)
            except Exception:  # noqa: BLE001 - keep the wire contract uniform
                # run_lark_cli 已经将预期的故障(出站，缺二
                # 进制)映射到 ExecResults;其他任何(
                # OSError, PermissionError,.)否则会将
                # 连接与无机和地表相接，作为shim中不透明的运输错误。
                # 返回一个结构化的500,所以shim报告一个有意义的错误。
                logger.exception("lark-cli exec failed unexpectedly")
                self._send_json(500, {"error": "broker exec failed"})
                return
            finally:
                semaphore.release()

            logger.info(
                "lark-cli exec argc=%d exit=%d in %.2fs%s",
                len(args),
                result.exit_code,
                time.monotonic() - started,
                " (output truncated)" if result.truncated else "",
            )
            self._send_json(
                200,
                {
                    "exit_code": result.exit_code,
                    "stdout_b64": base64.b64encode(result.stdout).decode("ascii"),
                    "stderr_b64": base64.b64encode(result.stderr).decode("ascii"),
                    "truncated": result.truncated,
                },
            )

    return Handler


def serve(config: BrokerConfig) -> ThreadingHTTPServer:
    """Start the broker HTTP server bound to loopback and return it."""
    if not shutil.which(config.lark_cli_path) and not os.path.isfile(config.lark_cli_path):
        logger.warning("lark-cli not found at %s; broker will report 127 for exec", config.lark_cli_path)
    server = ThreadingHTTPServer((config.host, config.port), make_handler(config))
    logger.info("lark-cli broker listening on %s:%d", config.host, config.port)
    return server


def _write_text_atomically(path: str, content: str, *, mode: int) -> None:
    """Publish complete *content* and its final *mode* together at *path*.

    Set permissions on the temporary file before fsync and ``os.replace`` so
    an interrupted install cannot publish a non-executable launcher. A write,
    permission, or publish failure leaves the previous file untouched.
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    temporary = Path(temporary_name)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
        fd = None  # 文件对象现在拥有描述符。
        with handle:
            handle.write(content)
            handle.flush()
            os.chmod(temporary, mode)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        cleanup_failed_atomic_write(temporary, fd)
        raise


def install_shim(dest_dir: str, *, version: str | None = None) -> str:
    """Write the launcher + shim + runtime marker into the sandbox runtime dir.

    Called by the broker image's ``install-shim`` init-container mode. Produces
    the same ``bin/lark-cli`` + ``.deerflow-lark-cli-runtime.json`` layout Pattern
    A stages, but marked ``kind="shim"`` so the runtime validator knows the
    ``linux-*`` binaries are intentionally absent (the sidecar holds the real
    binary).

    Two files are written into ``bin/``: the executable-on-PATH ``lark-cli`` is a
    ``/bin/sh`` *launcher* that resolves a Python 3 interpreter and execs the
    ``lark-cli-shim.py`` *body* next to it. Splitting them keeps broker mode from
    silently failing with ENOEXEC on a sandbox image that has no ``python3`` (the
    launcher fails loudly with an actionable message instead). Both come from the
    in-process constants so the image copy can never drift from the Gateway's.
    """
    dest = os.path.abspath(dest_dir)
    bin_dir = os.path.join(dest, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    shim_body = os.path.join(bin_dir, LARK_CLI_BROKER_SHIM_FILENAME)
    _write_text_atomically(shim_body, LARK_CLI_BROKER_SHIM_SCRIPT, mode=0o755)
    launcher = os.path.join(bin_dir, "lark-cli")
    _write_text_atomically(launcher, render_launcher_script(shim_body), mode=0o755)
    marker = os.path.join(dest, ".deerflow-lark-cli-runtime.json")
    _write_text_atomically(marker, json.dumps({"version": version or "unknown", "kind": "shim"}), mode=0o644)
    return launcher


def _config_from_env() -> BrokerConfig:
    return BrokerConfig(
        lark_cli_path=os.environ.get("DEERFLOW_LARK_BROKER_CLI", "lark-cli"),
        config_dir=os.environ.get("LARKSUITE_CLI_CONFIG_DIR", "/var/lark/config"),
        data_dir=os.environ.get("LARKSUITE_CLI_DATA_DIR", "/var/lark/data"),
        host=os.environ.get("DEERFLOW_LARK_BROKER_HOST", LARK_BROKER_DEFAULT_HOST),
        # 空白值表示"unset" `-e DEERFLOW_LARK_BROKER_PORT=`; int (""""""""""") 将中止启动。
        port=int(os.environ.get("DEERFLOW_LARK_BROKER_PORT") or LARK_BROKER_DEFAULT_PORT),
        timeout_seconds=int(os.environ.get("DEERFLOW_LARK_BROKER_TIMEOUT") or LARK_BROKER_DEFAULT_TIMEOUT_SECONDS),
        deny_subcommands=parse_deny_subcommands(os.environ.get(LARK_BROKER_DENY_SUBCOMMANDS_ENV)),
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    argv = sys.argv[1:]
    if argv and argv[0] == "install-shim":
        dest = argv[1] if len(argv) > 1 else os.environ.get("LARK_CLI_RUNTIME_DEST", "/mnt/integrations/lark-cli/runtime")
        launcher = install_shim(dest, version=os.environ.get("LARK_CLI_VERSION"))
        logger.info("Installed lark-cli broker shim at %s", launcher)
        return
    server = serve(_config_from_env())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
