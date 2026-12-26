#!/usr/bin/env sh
#
# Sinopharm 网关dev入站-运行在多克-组成-dev 网关容器内。
# 从多克/ docker-compose-dev.yaml 的内线
# 取出 `command:` PR #2767,涉及问题审查#2754.
#
# Responsibilities:
#   1. 通过脚本/ detect_uv_extras.py 解析 `--extra X`
#      旗帜，使用所选的配置加明文 UV_EXTRAS 和运行时需要的后端。
#   2. 验证每个额外的对 [A-Za-z][A-Za-z0-9_-]*,所
#      以 `.env` 中的出轨外壳元能被无法达到 `uv sync`.
#   3. `uv sync --locked --all-packages`
#      所以所申报的扩展组和工作空间成员外加(尤其是鹿
#      流-harness的后加)安装了——见 PR #2584.
#   4. 自愈:如果第一次同步失败，则重制.venv并重试一次。
#      重试会停留 `--locked`,因此它修复一个已损坏
#      的.venv而不是一个坚固的锁。第二次失败会中止使用恢
#      复指令，而不是启动乌维克星来对抗一个与锁不匹配的环境。
#   5. 将乌维克纳交给了重新装入的乌维克纳， 替换了
#      这个壳， 乌维克纳在容器内变成了 PID 1。
#
# 被困在 /bin/sh (不是被打) 因为高山基站的图像可能不会被运入
# bash. Uses POSIX-only constructs throughout.

set -e

# `--print-extras` 是干燥的钩子: parse + 验证 UV_EXTRAS,
# 将所生成的 `--extra X` 旗印为 stdout,并出道。 被单位测试
# 后端/测试/ test_dev_entrypoint.py 使用，并用于进行相接调试。
PRINT_EXTRAS_ONLY=0
if [ "${1:-}" = "--print-extras" ]; then
    PRINT_EXTRAS_ONLY=1
fi

# 镜像后遗症指令的行为:将 stdout 和 stderr 两个都重定向到主机挂载的日志文
# 件(. /logs/gateway.log - /app/logs/gateway.log
# ). 跳过--print-extras下重定向，使测试跑者能够捕捉 stdout.
if [ "$PRINT_EXTRAS_ONLY" = "0" ]; then
    exec >/app/logs/gateway.log 2>&1
fi

# 解决额外问题

EXTRAS_FLAGS=""
EXTRA_NAMES=""
set -f

append_extra() {
    extra_name="$1"
    case "$extra_name" in
        [!A-Za-z]* | *[!A-Za-z0-9_-]*)
            echo "[startup] UV_EXTRAS entry '$extra_name' is invalid (must match [A-Za-z][A-Za-z0-9_-]*) — aborting" >&2
            exit 1
            ;;
    esac
    case " $EXTRA_NAMES " in
        *" $extra_name "*) return ;;
    esac
    EXTRA_NAMES="$EXTRA_NAMES $extra_name"
    EXTRAS_FLAGS="$EXTRAS_FLAGS --extra $extra_name"
}

# 在检测器恢复正常前验证明确的输入。 共享的检测器
# 会故意以警告方式丢弃无效名称， 而容器启动失败关
# 闭， 如此不正确. env 输入不能被默默忽略。
if [ -n "${UV_EXTRAS:-}" ]; then
    for raw in $(printf '%s' "$UV_EXTRAS" | tr ',' ' '); do
        [ -z "$raw" ] || append_extra "$raw"
    done
fi

# Docker dev将主机的出票点挂在 /app/project 上。而
# SINOPHARM_PROJECT_ROOT 则将 /app 出票点挂
# 在运行时路径翻译上。 偏好两个位置，然后是直接引用时使用的出票相对路径。
ENTRYPOINT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DETECTOR_PATH=""
for candidate in \
    "${SINOPHARM_PROJECT_ROOT:+$SINOPHARM_PROJECT_ROOT/scripts/detect_uv_extras.py}" \
    /app/project/scripts/detect_uv_extras.py \
    "$ENTRYPOINT_DIR/../scripts/detect_uv_extras.py"
do
    if [ -n "$candidate" ] && [ -f "$candidate" ]; then
        DETECTOR_PATH="$candidate"
        break
    fi
done
if [ -z "$DETECTOR_PATH" ]; then
    echo "[startup] scripts/detect_uv_extras.py is unavailable" >&2
    exit 1
fi
if command -v python3 >/dev/null 2>&1; then
    DETECTOR_PYTHON=python3
elif command -v python >/dev/null 2>&1; then
    DETECTOR_PYTHON=python
else
    echo "[startup] Python is required to resolve optional dependencies" >&2
    exit 1
fi
if ! DETECTED_FLAGS=$("$DETECTOR_PYTHON" "$DETECTOR_PATH"); then
    echo "[startup] detect_uv_extras.py failed" >&2
    exit 1
fi

# 探测器只发出验证 `--extra NAME` 对。
# 分析小接口而不是评价 shell 文本， 在任何值到
# 达 uv 之前， 在最后 shell 边界再次验证。
set -- $DETECTED_FLAGS
while [ "$#" -gt 0 ]; do
    if [ "$1" != "--extra" ] || [ "$#" -lt 2 ]; then
        echo "[startup] detect_uv_extras.py returned invalid output" >&2
        exit 1
    fi
    append_extra "$2"
    shift 2
done

if [ "$PRINT_EXTRAS_ONLY" = "1" ]; then
    # 去掉参数开头的空格后输出并退出。
    printf '%s\n' "${EXTRAS_FLAGS# }"
    exit 0
fi

if [ -n "$EXTRAS_FLAGS" ]; then
    echo "[startup] uv extras:$EXTRAS_FLAGS"
fi

# 提前创建运行目录，便于 Uvicorn 将它们识别为热重载排除目录。
# 缺失的绝对路径可能被当成通配符，导致 Python 3.12 启动失败。
: "${SINOPHARM_HOME:=/app/backend/.deer-flow}"
export SINOPHARM_HOME
mkdir -p "$SINOPHARM_HOME" /app/backend/.deer-flow /app/backend/sandbox

# 按锁文件同步工作区依赖，首次失败时重建环境并重试一次。

cd /app/backend

# 已校验的附加依赖参数按空格拆分，确保共享探测器生成的每个 --extra 单独传入。
# shellcheck disable=SC2086
if ! uv sync --locked --all-packages $EXTRAS_FLAGS; then
    echo "[startup] uv sync failed; recreating .venv and retrying once"
    uv venv --clear .venv
    # 重试仍须遵守锁文件。若再次失败，明确报告恢复步骤并停止启动。
    # shellcheck disable=SC2086
    if ! uv sync --locked --all-packages $EXTRAS_FLAGS; then
        echo "[startup] uv sync --locked failed again after recreating .venv." >&2
        echo "[startup] backend/uv.lock does not match backend/pyproject.toml, or a locked artifact is unreachable." >&2
        echo "[startup] Run 'make install' on the host to refresh the lock, then restart this container." >&2
        exit 1
    fi
fi

# 启动 Uvicorn。限制收到 SIGTERM 后等待流式连接关闭的时间，给服务清理任务留出余量。
PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app \
    --host 0.0.0.0 --port 8001 --no-proxy-headers \
    --timeout-graceful-shutdown 10 \
    --reload \
    --reload-include='*.yaml' \
    --reload-include='.env' \
    --reload-exclude=/app/backend/sandbox \
    --reload-exclude="$SINOPHARM_HOME" \
    --reload-exclude=/app/backend/.deer-flow
