#!/usr/bin/env bash
#
# serve.sh -统一 DeerFlow 服务发射器。
#
# 用法 :
#   调用方式为 ./scripts/serve.sh [--dev|--prod] [--daemon] [--stop|--restart]
#
# Modes:
#   --dev 开发模式有热重载(默认)--prod
#   生产模式，预建前端，无热重载--daemon
#   运行背景中的所有服务(nohup),启动后退出
#
# 行动:
#   --skip-install 跳过依赖性安装(更快地重启)
#   --skip-frontend-build 使用 -- prod,再使用通过 `next start`
#                         而不是 `next build` 的已存在的.nntbuilt built
#   by (98730) (opt-in;如果没有构建则失败)--stop
#   停止所有运行服务和退出--restart 停止所有服务，然后从给定模式旗开始
#
# 实例:
#   ./scripts/serve.sh --dev # 网关热量重载
#   /scripts/serve.sh --prod # 网关脚踏车。
#   /scripts/serve.sh --dev --daemon # 网关德文，背景介绍。
#   /scripts/serve.sh --stop 停止所有服务。
#   /scripts/serve.sh --restart --dev 重新开始dev服务
#
# 必须从仓库根目录运行。

set -e

REPO_ROOT="$(builtin cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd -P)"
cd "$REPO_ROOT"

_pick_python() {
    local candidate
    for candidate in python3 python py; do
        # 探测通过 `env` 也: 前端作为
        # `env PORT=3000 "$DEERFLOW_PNPM_PYTHON" ...` (
        # FRONTEND_CMD 微软商店的蟒蛇化名 WindowsApps
        # 被巴什自己跳过 PATH 内部的搜索尚未解决( 且未能执行)
        # /usr/bin/env. 赤裸 "$candidate探测器在
        # 真实发射的终止方式为: env: “ python3” : 没有这样的文件或目录
        if command -v "$candidate" >/dev/null 2>&1 \
            && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info.major >= 3 else 1)' >/dev/null 2>&1 \
            && env "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info.major >= 3 else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

# 装入.env ==

# .env是数据，不是脚本: 来源:将其 `$$` 变成这个外壳 PID,
# 跑回了"回想"和 `$(...)`,并用一个空格作为命令运行了第二个未引用
# 值的字。 dotenv_exports.py 将其描述为"活字-多腾夫",
# 保持了发射机的 `$NAME` / `${NAME:-default}`
# /引领 `~` 扩展，并优先于所继承的变量，并打印出外壳被引用的输出。
if [ -f "$REPO_ROOT/.env" ]; then
    if ! DOTENV_PYTHON="$(_pick_python)"; then
        echo "✗ Python 3 is required to read .env." >&2
        exit 1
    fi
    DOTENV_EXPORTS="$("$DOTENV_PYTHON" "$REPO_ROOT/scripts/dotenv_exports.py" "$REPO_ROOT/.env")" || exit 1
    eval "$DOTENV_EXPORTS"
    unset DOTENV_PYTHON DOTENV_EXPORTS
fi

# ── 参数解析 ──

DEV_MODE=true
DAEMON_MODE=false
SKIP_INSTALL=false
SKIP_FRONTEND_BUILD=false
ACTION="start"   # 开始停止重新开始

for arg in "$@"; do
    case "$arg" in
        --dev)     DEV_MODE=true ;;
        --prod)    DEV_MODE=false ;;
        --daemon)  DAEMON_MODE=true ;;
        --skip-install) SKIP_INSTALL=true ;;
        --skip-frontend-build) SKIP_FRONTEND_BUILD=true ;;
        --stop)    ACTION="stop" ;;
        --restart) ACTION="restart" ;;
        *)
            echo "Unknown argument: $arg"
            echo "Usage: $0 [--dev|--prod] [--daemon] [--skip-install] [--skip-frontend-build] [--stop|--restart]"
            exit 1
            ;;
    esac
done

# 停止帮助。

# 每条鹿流的工作树(主取出+每个相联的工作树)硬码都是相同的dev端口
# (8001/300/2026),所以从其中 ANY 开始的服务必须
# 从这里开垦——否则 `make stop` / `make dev`
# 在这个工作树上既不能杀死也不能接管由同父异母的工作树所持有的港口。
# DEERFLOW_ROOTS 是那一套根。 生活在所有根基之外的
# 过程(e.g. 3000号港口上一个无关的项目仍然从未被触动过。
# 排序最具体的第一个(最长路径第一):连接的工作树
# 生活在主检出站下，所以两个根都是其文件的下行——检
# 查更深的根首先将一个被回收的端口归为正的工作树。
DEERFLOW_ROOTS="$(
    {
        printf '%s\n' "$REPO_ROOT"
        git -C "$REPO_ROOT" worktree list --porcelain 2>/dev/null |
            awk '/^worktree /{sub(/^worktree /, ""); print}'  # 全行: 路径未引用， 可能包含空格
    } | awk 'NF && !seen[$0]++ {print length($0)"\t"$0}' | sort -rn | sed 's/^[0-9]*\t//'
)"

# True 如果您是 PID 任何鹿流工作树根下都有打开的文件
# / cwd。 后继的斜线会保留像" .../deer-flow-notes
# 从匹配".../deer-flow" 根来。
_is_deerflow_pid() {
    local pid=$1 files root

    # 守护进程子继承 DEERFLOW_DAEMON_ROOT
    # 从 run_service。检查它(仅列纳克- macOS
    # 没有 /proc) 识别像下一位服务器这样的进程，它缺失，
    # 所以名称/端口收获在 stop_all 也可以要求他们。
    if [ -r "/proc/$pid/environ" ] &&
        tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep -Fxq "DEERFLOW_DAEMON_ROOT=$REPO_ROOT"; then
        return 0
    fi

    files=$(lsof -b -w -p "$pid" 2>/dev/null) || return 1
    while IFS= read -r root; do
        [ -n "$root" ] || continue
        case "$files" in
            *"$root"/*) return 0 ;;
        esac
    done <<< "$DEERFLOW_ROOTS"
    return 1
}

# 报告即将从一棵“不同”
# 的工作树上收回的港口,
_report_reclaimed_ports() {
    local port pid files root owner
    for port in 8001 3000 2026; do
        for pid in $(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null); do
            _is_deerflow_pid "$pid" || continue
            files=$(lsof -b -w -p "$pid" 2>/dev/null)
            case "$files" in *"$REPO_ROOT"/*) continue ;; esac  # 这条工作树——正常
            owner=""
            while IFS= read -r root; do
                [ -n "$root" ] || continue
                case "$files" in *"$root"/*) owner="$root"; break ;; esac
            done <<< "$DEERFLOW_ROOTS"
            echo "  ↻ Reclaiming port $port from another worktree: ${owner:-?}"
            break
        done
    done
}

_kill_repo_processes() {
    local pattern=$1
    local pid
    local pids=""

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_deerflow_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    done < <(pgrep -f "$pattern" 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill $pids 2>/dev/null || true
    fi
}

_kill_repo_port() {
    local port=$1
    local pid
    local pids=""

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_deerflow_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    done < <(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill -9 $pids 2>/dev/null || true
    fi
}

_is_port_listening() {
    local port=$1

    if command -v lsof >/dev/null 2>&1; then
        if lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
            return 0
        fi
    fi

    if command -v ss >/dev/null 2>&1; then
        if ss -ltn "( sport = :$port )" 2>/dev/null | tail -n +2 | grep -q .; then
            return 0
        fi
    fi

    if command -v netstat >/dev/null 2>&1; then
        if netstat -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "(^|[.:])${port}$"; then
            return 0
        fi
    fi

    return 1
}

_is_repo_nginx_pid() {
    local pid=$1
    local command
    local args

    command=$(ps -p "$pid" -o comm= 2>/dev/null) || return 1
    # nginx 重写 argv[0] 用于主/ 工人进程。 在 macOS,
    # `ps -o comm=` 上可以报告重写的形式，而不是二进制名称。
    case "$command" in
        nginx|*/nginx|nginx:*) ;;
        *) return 1 ;;
    esac

    args=$(ps -p "$pid" -o args= 2>/dev/null) || return 1
    local root
    while IFS= read -r root; do
        [ -n "$root" ] || continue
        case "$args" in
            *"$root"/docker/nginx/nginx.local.conf*|*"$root"/*) return 0 ;;
        esac
    done <<< "$DEERFLOW_ROOTS"

    _is_deerflow_pid "$pid"
}

_kill_repo_nginx() {
    local pid
    local pids=""

    if [ -f "$REPO_ROOT/logs/nginx.pid" ]; then
        read -r pid < "$REPO_ROOT/logs/nginx.pid" || true
        if [ -n "$pid" ] && _is_repo_nginx_pid "$pid"; then
            pids="$pids $pid"
        fi
    fi

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_repo_nginx_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    done < <(pgrep -f nginx 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill -9 $pids 2>/dev/null || true
    fi
}

stop_all() {
    echo "Stopping all services..."
    _report_reclaimed_ports
    _kill_repo_processes "uvicorn app.gateway.app:app"
    _kill_repo_processes "next dev"
    _kill_repo_processes "next start"
    _kill_repo_processes "next-server"
    # -s退出通过配置的pid指令找到主机。 A BIND_HOST
    # 由 nginx-local-conf.sh 提供的副本保留
    # 了同一个， 跟踪的配置也用于 -- stop, 它跳过渲染。
    nginx -c "$REPO_ROOT/docker/nginx/nginx.local.conf" -p "$REPO_ROOT" -s quit 2>/dev/null || true
    sleep 1
    _kill_repo_nginx
    # 2026年被包含在内，一个挥之不去的nginx(或任
    # 何鹿流过程),以至于_kill_repo_nginx
    # 名字不符的活生生的幸存者仍然被收回，否则
    # `make dev` 就未能在ngintx港口进行飞行前飞行。
    _kill_repo_port 8001
    _kill_repo_port 3000
    _kill_repo_port 2026
    bash ./scripts/cleanup-containers.sh deer-flow-sandbox 2>/dev/null || true
    echo "✓ All services stopped"
}

# 在任何 stop_all 运行前验证可重复使用的前端构建， 因此
# 启动和重启时绝不拆下健康堆栈， 仅在此失败。 --stop 免责。
if [ "$ACTION" != "stop" ] && ! $DEV_MODE && $SKIP_FRONTEND_BUILD; then
    if [ ! -f "$REPO_ROOT/frontend/.next/BUILD_ID" ]; then
        echo "✗ --skip-frontend-build requires an existing frontend build."
        echo "  Run 'make start' once (full build), or: cd frontend && pnpm run build"
        exit 1
    fi
fi

# 在任何 stop_all 之前解决 nginx 配置: 无效
# BIND_HOST 不得拆掉运行的堆栈网关， 前端总是绑回回回路;
# nginx是唯一的入站，如 Docker 堆栈。
if [ "$ACTION" != "stop" ]; then
    GATEWAY_STARTUP_TIMEOUT="${DEER_FLOW_GATEWAY_STARTUP_TIMEOUT-30}"
    if [[ ! "$GATEWAY_STARTUP_TIMEOUT" =~ ^[0-9]+$ ]] || ! [ "$GATEWAY_STARTUP_TIMEOUT" -gt 0 ] 2>/dev/null; then
        echo "✗ DEER_FLOW_GATEWAY_STARTUP_TIMEOUT must be a positive integer (seconds)." >&2
        exit 1
    fi
    NGINX_CONF="$(bash "$REPO_ROOT/scripts/nginx-local-conf.sh")" || exit 1
fi

# 行动路线

if [ "$ACTION" = "stop" ]; then
    stop_all
    exit 0
fi

ALREADY_STOPPED=false
if [ "$ACTION" = "restart" ]; then
    stop_all
    sleep 1
    ALREADY_STOPPED=true
fi

# 横幅模式标签
if $DEV_MODE; then
    MODE_LABEL="DEV (Gateway runtime, hot-reload enabled)"
else
    MODE_LABEL="PROD (Gateway runtime, optimized)"
fi

if $DAEMON_MODE; then
    MODE_LABEL="$MODE_LABEL [daemon]"
fi

# 通过同一种进行检查/安装所用的跑道解析 pnpm。 当 run_service
# 引用 sH - c 时，导出这些值时， 路径会保持空格完整。
if ! DEERFLOW_PNPM_PYTHON="$(_pick_python)"; then
    echo "Python 3 is required to run pnpm."
    exit 1
fi
DEERFLOW_PNPM_RUNNER="$REPO_ROOT/scripts/pnpm.py"
export DEERFLOW_PNPM_PYTHON DEERFLOW_PNPM_RUNNER

# 前端命令
if $DEV_MODE; then
    FRONTEND_CMD='env PORT=3000 "$DEERFLOW_PNPM_PYTHON" "$DEERFLOW_PNPM_RUNNER" run dev --hostname 127.0.0.1'
    if $SKIP_FRONTEND_BUILD; then
        echo "  Note: --skip-frontend-build is ignored in dev mode (next dev does not build)."
    fi
elif $SKIP_FRONTEND_BUILD; then
    # 上面的 BUILD_ID 飞行前保证了可重复使用的建筑的存在。
    FRONTEND_CMD="env PORT=3000 BETTER_AUTH_SECRET=$($DEERFLOW_PNPM_PYTHON -c 'import secrets; print(secrets.token_hex(16))') \"\$DEERFLOW_PNPM_PYTHON\" \"\$DEERFLOW_PNPM_RUNNER\" run start --hostname 127.0.0.1"
else
    FRONTEND_CMD="env PORT=3000 BETTER_AUTH_SECRET=$($DEERFLOW_PNPM_PYTHON -c 'import secrets; print(secrets.token_hex(16))') \"\$DEERFLOW_PNPM_PYTHON\" \"\$DEERFLOW_PNPM_RUNNER\" run preview --hostname 127.0.0.1"
fi

# 运行时路径默认。 本地 `make dev` 从 `backend/`
# 发射网关，因此pin DeerFlow - 拥有状态到
# 预期后端运行时目录，并在乌维克星建造再装入排除过滤器之前创建。
if [ -z "$DEER_FLOW_PROJECT_ROOT" ]; then
    export DEER_FLOW_PROJECT_ROOT="$REPO_ROOT"
fi

BACKEND_RUNTIME_HOME="$REPO_ROOT/backend/.deer-flow"
if [ -z "$DEER_FLOW_HOME" ]; then
    export DEER_FLOW_HOME="$BACKEND_RUNTIME_HOME"
fi

# `backend/sandbox` 被从乌维克纳下面的重装监视器中排除。 乌维
# 克纳只在一个绝对路径已经作为目录存在时直接排除。 被排除的绝对路径是被排除的。
# 否则它会掩盖模式， Python 3.12的路径lib拒绝绝对的光彩图案，使用
# NotImplementedError,崩溃 `make dev` 重新检出( E)
# #3459 / #3454。在这里创建它，使每一个绝对排除 is_dir 路径。
mkdir -p "$DEER_FLOW_HOME" "$BACKEND_RUNTIME_HOME" "$REPO_ROOT/backend/sandbox"
DEER_FLOW_HOME="$(cd "$DEER_FLOW_HOME" && pwd -P)"
BACKEND_RUNTIME_HOME="$(cd "$BACKEND_RUNTIME_HOME" && pwd -P)"
export DEER_FLOW_HOME

# 乌维克兰的额外旗子
if $DEV_MODE && ! $DAEMON_MODE; then
    GATEWAY_EXTRA_FLAGS="--reload --reload-include='*.yaml' --reload-include='.env' --reload-exclude='*.pyc' --reload-exclude='__pycache__' --reload-exclude='$REPO_ROOT/backend/sandbox' --reload-exclude='$DEER_FLOW_HOME' --reload-exclude='$BACKEND_RUNTIME_HOME'"
else
    GATEWAY_EXTRA_FLAGS=""
fi

# QQ 停止已有服务( 如果重新启动的话， 将先完成) QQ

if ! $ALREADY_STOPPED; then
    stop_all
    sleep 1
fi

# 配置检查 {}

if ! { \
        [ -n "$DEER_FLOW_CONFIG_PATH" ] && [ -f "$DEER_FLOW_CONFIG_PATH" ] || \
        [ -f "$DEER_FLOW_PROJECT_ROOT/config.yaml" ] || \
        [ -f backend/config.yaml ] || \
        [ -f config.yaml ]; \
    }; then
    echo "✗ No DeerFlow config file found."
    echo "  Run 'make setup' (recommended) or 'make config' to generate config.yaml."
    exit 1
fi

bash "$REPO_ROOT/scripts/config-upgrade.sh"

# ++ 安装依赖性 ++

# 为外加探测器选择可操作性 Python. Windows/Git
# Bash上 `python3` 可以解析出 WindowsApps 中
# 微软商店的别名，该软件在 PATH 上存在，但无法从Bash上执行。
DETECT_PYTHON="$(_pick_python || true)"

# 解决从 UV_EXTRAS 或减减 config.yaml 这样
# `uv sync` 并不消除每次重新启动时的可选依赖。请参见脚本
# /detect_uv_extras.py 投资、技术和 #2754 上下
# 文。检测器白名单中的额外名称对应 `^[A-Za-z][A-Za-z0-9_-]*$`,
# 所以下面的未引用的平板只看到有效的uv参数符。
#
# 硬币被故意 NOT 重新定向，所以用户会看到:
#   - 白名单警告 e.g. "点名无效 UV_EXTRAS 条目";";"
#   - 探测器相撞 e.g. 出乎意料 Python 错误。
# `|| true` 防止 `set -e` 在探测器故障时杀死已启动的装置;
# 结果是空的 UV_EXTRAS_FLAGS,意思是"没有额外".
UV_EXTRAS_FLAGS=""
if [ -n "$DETECT_PYTHON" ]; then
    UV_EXTRAS_FLAGS=$("$DETECT_PYTHON" "$REPO_ROOT/scripts/detect_uv_extras.py" || { echo "[serve.sh] detect_uv_extras.py failed (exit $?) — proceeding without extras" >&2; echo ""; })
fi

if ! $SKIP_INSTALL; then
    echo "Syncing dependencies..."
    if [ -n "$UV_EXTRAS_FLAGS" ]; then
        echo "  • uv extras: $UV_EXTRAS_FLAGS"
    fi
    # `--all-packages` 向工作空间成员宣传额外工作
    # (特别是脱胎-缺骨),需要额外工作——见 PR #2584。
    # 有意地不引用来给多相 `--extra X` 对相。
    (cd backend && uv sync --locked --quiet --all-packages $UV_EXTRAS_FLAGS) || { echo "✗ Backend dependency install failed"; exit 1; }
    (cd frontend && "$DEERFLOW_PNPM_PYTHON" "$DEERFLOW_PNPM_RUNNER" install --silent) || { echo "✗ Frontend dependency install failed"; exit 1; }
    echo "✓ Dependencies synced"
else
    echo "⏩ Skipping dependency install (--skip-install)"
fi

# 班纳

echo ""
echo "=========================================="
echo "  Starting DeerFlow"
echo "=========================================="
echo ""
echo "  Mode: $MODE_LABEL"
if ! $DEV_MODE && $SKIP_FRONTEND_BUILD; then
    echo "  (frontend: reusing existing build)"
fi
echo ""
echo "  Services:"
echo "    Gateway     → localhost:8001  (REST API + agent runtime)"
echo "    Frontend    → localhost:3000  (Next.js)"
echo "    Nginx       → localhost:2026  (reverse proxy)"
echo ""

# 清理处理器

cleanup() {
    local status="${1:-0}"
    trap - INT TERM
    echo ""
    stop_all
    exit "$status"
}

trap 'cleanup 130' INT
trap 'cleanup 143' TERM

# QQ 帮助者:启动服务QQ

# run_service NAME COMMAND PORT TIMEOUT
# 在守护进程模式下， 以 nohup 来包装。 等待端口准备。
run_service() {
    local name="$1" cmd="$2" port="$3" timeout="$4"

    if _is_port_listening "$port"; then
        echo "✗ $name cannot start because port $port is already in use."
        echo "  If it belongs to this worktree, run 'make stop'; otherwise free the port manually."
        cleanup 1
    fi

    echo "Starting $name..."
    if $DAEMON_MODE; then
        # 标记守护进程， 让每个后人(pnpm )-下个 / server)
        # 在其环境中携带 DEERFLOW_DAEMON_ROOT,
        # 让_is_deerflow_pid 在停止时认出它。
        nohup env DEERFLOW_DAEMON_ROOT="$REPO_ROOT" sh -c "$cmd" > /dev/null 2>&1 &
    else
        sh -c "$cmd" &
    fi

    bash ./scripts/wait-for-port.sh "$port" "$timeout" "$name" || {
        local logfile="logs/$(echo "$name" | tr '[:upper:]' '[:lower:]' | tr ' ' '-').log"
        echo "✗ $name failed to start."
        [ -f "$logfile" ] && tail -20 "$logfile"
        if [ "$name" = "Gateway" ]; then
            echo "  Check logs/gateway.log for startup errors. If Gateway is still initializing,"
            echo "  increase DEER_FLOW_GATEWAY_STARTUP_TIMEOUT (seconds; current: $GATEWAY_STARTUP_TIMEOUT)."
        fi
        cleanup 1
    }
    echo "✓ $name started on localhost:$port"
}

# ── 启动服务 ──

mkdir -p logs
mkdir -p temp/client_body_temp temp/proxy_temp temp/fastcgi_temp temp/uwsgi_temp temp/scgi_temp

# 1. 网关 API
run_service "Gateway" \
    "cd backend && PYTHONPATH=. uv run --no-sync uvicorn app.gateway.app:app --host 127.0.0.1 --port 8001 $GATEWAY_EXTRA_FLAGS > ../logs/gateway.log 2>&1" \
    8001 "$GATEWAY_STARTUP_TIMEOUT"

# 2. 前端
run_service "Frontend" \
    "cd frontend && $FRONTEND_CMD > ../logs/frontend.log 2>&1" \
    3000 300

# 3. Nginx 语录
run_service "Nginx" \
    "nginx -g 'daemon off;' -c '$NGINX_CONF' -p '$REPO_ROOT' > logs/nginx.log 2>&1" \
    2026 10

# 准备

echo ""
echo "=========================================="
echo "  ✓ DeerFlow is running!  [$MODE_LABEL]"
echo "=========================================="
echo ""
echo "  🌐 http://localhost:2026"
if [ "${BIND_HOST:-127.0.0.1}" != "127.0.0.1" ]; then
    echo "  ⚠ Nginx also accepts connections on BIND_HOST=$BIND_HOST."
    echo "    Complete first-run setup at /setup before other machines can reach it."
fi
echo ""
echo "  Routing: Frontend → Nginx → Gateway"
echo "  API:     /api/langgraph/*  →  Gateway agent runtime"
echo "           /api/*              →  Gateway REST API (8001)"
echo ""
echo "  📋 Logs: logs/{gateway,frontend,nginx}.log"
echo ""

if $DAEMON_MODE; then
    echo "  🛑 Stop: make stop"
    # 脱口而出——不再需要陷阱
    trap - INT TERM
else
    echo "  Press Ctrl+C to stop all services"
    wait
fi
