#!/usr/bin/env sh
#
# DeerFlow 网关dev入站-运行在多克-组成-dev 网关容器内。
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
# DEER_FLOW_PROJECT_ROOT 则将 /app 出票点挂
# 在运行时路径翻译上。 偏好两个位置，然后是直接引用时使用的出票相对路径。
ENTRYPOINT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DETECTOR_PATH=""
for candidate in \
    "${DEER_FLOW_PROJECT_ROOT:+$DEER_FLOW_PROJECT_ROOT/scripts/detect_uv_extras.py}" \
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
    # 拖动后输出 tim 引导空间， 然后退出。
    printf '%s\n' "${EXTRAS_FLAGS# }"
    exit 0
fi

if [ -n "$EXTRAS_FLAGS" ]; then
    echo "[startup] uv extras:$EXTRAS_FLAGS"
fi

# 保留运行时拥有的文件， 退出乌维克纳的重装监视器。 每个被排除的路径必须在乌
# 维克纳开始前存在， 因此监视文件将它视为一个被排除的目录， 而不是一个平面
# 的光彩图案。 Python 3.12, 炫耀绝对模式上升
# NotImplementedError 并启动崩溃( E)#3459 / #3454。这意味
# 着 `sandbox` 一定要在这里创造，不只是 `.deer-flow`.
: "${DEER_FLOW_HOME:=/app/backend/.deer-flow}"
export DEER_FLOW_HOME
mkdir -p "$DEER_FLOW_HOME" /app/backend/.deer-flow /app/backend/sandbox

# QQ 同步依赖( 与自愈) QQ

cd /app/backend

# `--all-packages` 向工作空间成员宣传外聘 PR #2584.
# docker-compose-dev's default DEER_FLOW_STREAM_BRIDGE_REDIS_URL is translated
# 改为 `--extra redis` 由共享探测器进行配置，并 UV_EXTRAS.
# `$EXTRAS_FLAGS` 故意不引用，所以每个 `--extra X` 成为自己的地格。
# shellcheck disable=SC2086 # word-splitting is intentional here
if ! uv sync --locked --all-packages $EXTRAS_FLAGS; then
    echo "[startup] uv sync failed; recreating .venv and retrying once"
    uv venv --clear .venv
    # 重试保留 `--locked` 是故意的:它修复了一个腐败或
    # 部分的.venv,而不是一个不同意 pyproject.toml
    # 的锁。 Startup决不能默默地解决依赖性，因此第二次
    # 失败是致命的，而不是乌维克逊人跛倒过去，后来报告为导入错误。
    # `set -e` 已经在这里停下来了。 明确中止，
    # 使操作员得到固定而不是一个赤裸的 uv 退出代码。
    # shellcheck disable=SC2086
    if ! uv sync --locked --all-packages $EXTRAS_FLAGS; then
        echo "[startup] uv sync --locked failed again after recreating .venv." >&2
        echo "[startup] backend/uv.lock does not match backend/pyproject.toml, or a locked artifact is unreachable." >&2
        echo "[startup] Run 'make install' on the host to refresh the lock, then restart this container." >&2
        exit 1
    fi
fi

# 手拿开乌维克纳

# --timeout-graceful-shutdown 限制
# 在 SIGTERM 之后的开放时间 SSE 连接可能延迟寿命
# 的关闭记忆。 Compose 服务 stop_grace_period
# 覆盖这一界限，加上寿命最差的排水工作~61s)。
PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app \
    --host 0.0.0.0 --port 8001 \
    --timeout-graceful-shutdown 10 \
    --reload \
    --reload-include='*.yaml' \
    --reload-include='.env' \
    --reload-exclude=/app/backend/sandbox \
    --reload-exclude="$DEER_FLOW_HOME" \
    --reload-exclude=/app/backend/.deer-flow
