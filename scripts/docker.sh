#!/usr/bin/env bash
set -e

# 输出的颜色
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
NC='\033[0m' # 无颜色

# 获取脚本目录
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
DOCKER_DIR="$PROJECT_ROOT/docker"

# Docker Compose 命令有项目名称。
# 使用相对 DOCKER_DIR 的文件名( 我们总是 `cd` ) 所以 Windows
# Docker 桌面没有获得 Git Bash `/c/...` 路径， 它无法打开。
COMPOSE_FILE="docker-compose-dev.yaml"
# Dev stack 项目名称。 `logs --prod` 将两个值相换为由 `make up`
# 开始的生产堆栈(scripts/ deploy.sh: project `deer-flow`.).
COMPOSE_PROJECT="deer-flow-dev"
# 由 require_compose_version 所选: 更喜欢 V2 插件，其他为连字符二进制。
# 将“ docker Compose ” 保留在集合- u/ 引用下两个字。
COMPOSE_BIN=(docker compose)

_refresh_compose_cmd() {
    COMPOSE_CMD="${COMPOSE_BIN[*]} -p ${COMPOSE_PROJECT} -f ${COMPOSE_FILE}"
}
_refresh_compose_cmd

# 两个 Compose 文件都用长式 `- path:... / required: false`
# 语法来标记它们的 env_file 条目可选性，由 Compose v2.24.0和上通理解。
# 旧客户端在解析文件时中止， 之前， 下面的任何飞行前都可以运行。
COMPOSE_MIN_VERSION="2.24.0"

ensure_from_example() {
    local dest="$1"
    local src="$2"
    local label="$3"

    if [ -f "$dest" ]; then
        return 0
    fi
    if [ -f "$src" ]; then
        cp "$src" "$dest"
        echo -e "${BLUE}Created ${label} from $(basename "$src")${NC}"
        return 0
    fi
    echo -e "${YELLOW}✗ ${label} not found and no $(basename "$src") to copy from.${NC}"
    echo "Create ${dest} before starting Docker."
    exit 1
}

require_compose_file() {
    if [ -f "$DOCKER_DIR/$COMPOSE_FILE" ]; then
        return 0
    fi
    echo -e "${YELLOW}✗ ${COMPOSE_FILE} not found at ${DOCKER_DIR}/${COMPOSE_FILE}${NC}"
    echo "Run this from the Sinopharm repository root, e.g. 'make docker-start'."
    echo "Do not run 'docker compose -f docker/${COMPOSE_FILE}' from inside docker/ — that resolves to docker/docker/${COMPOSE_FILE}."
    exit 1
}

# 更喜欢 Compose V2 插件( 切换为`docker compose`);
# 倒回遗留的连字符二进制(`docker-compose`) 插件丢失时。无论二
# 进制答案保留在 COMPOSE_BIN / COMPOSE_CMD 因此，启动/日
# 志/停止/重新启动使用相同的可执行文件。必须在当前 shell 中运行(不是$(.
# )),所以 COMPOSE_BIN 任务存活。直接呼叫者不会得到这样的检查 :
# 见 CONTRIBUTING.md.
_probe_compose() {
    local out

    out="$(docker compose version --short 2>/dev/null || true)"
    if [ -n "$out" ]; then
        COMPOSE_BIN=(docker compose)
        _refresh_compose_cmd
        COMPOSE_VERSION_RAW="$out"
        return 0
    fi
    out="$(docker-compose version --short 2>/dev/null || true)"
    if [ -n "$out" ]; then
        COMPOSE_BIN=(docker-compose)
        _refresh_compose_cmd
        COMPOSE_VERSION_RAW="$out"
        return 0
    fi
    COMPOSE_VERSION_RAW=""
    return 1
}

# 无法使用可操作消息代替解析器错误， 旧客
# 户端会为可选语法 env_file 发布。
require_compose_version() {
    local raw major minor min_major min_minor

    min_major="${COMPOSE_MIN_VERSION%%.*}"
    min_minor="${COMPOSE_MIN_VERSION#*.}"
    min_minor="${min_minor%%.*}"

    COMPOSE_VERSION_RAW=""
    _probe_compose || true
    raw="${COMPOSE_VERSION_RAW#v}"
    major="${raw%%.*}"
    minor="${raw#*.}"
    minor="${minor%%.*}"
    major="${major//[!0-9]/}"
    minor="${minor//[!0-9]/}"

    if [ -z "$major" ] || [ -z "$minor" ]; then
        echo -e "${YELLOW}⚠ Could not determine the Docker Compose version; ${COMPOSE_MIN_VERSION} or newer is required.${NC}"
        return 0
    fi
    if [ "$major" -gt "$min_major" ] || { [ "$major" -eq "$min_major" ] && [ "$minor" -ge "$min_minor" ]; }; then
        return 0
    fi

    echo -e "${YELLOW}✗ Docker Compose ${raw} is too old — ${COMPOSE_MIN_VERSION} or newer is required.${NC}"
    echo "${COMPOSE_FILE} marks its env_file entries optional using the long-form"
    echo "'- path: ... / required: false' syntax, which your client cannot parse."
    echo "Update Docker Desktop, or install a current Compose v2 plugin:"
    echo "  https://docs.docker.com/compose/install/"
    exit 1
}

# Compose 插值 ${SINOPHARM_ROOT} 输入主机侧路径( E)
# SINOPHARM_HOST_BASE_DIR, THREADS_HOST_PATH),
# 该 AIO/ 备注沙箱模式绑定挂载。未设置，那些渲染为 /backend/.deer-flow
# —— 一条看似是非的绝对路径，在错误的根上，所以默默地挂起，错过了结账。
ensure_sinopharm_root() {
    if [ -z "$SINOPHARM_ROOT" ]; then
        export SINOPHARM_ROOT="$PROJECT_ROOT"
    fi
}

# 配置只读。对日志/站/启动安全。
compose_preflight() {
    require_compose_file
    require_compose_version
    ensure_sinopharm_root
}

# 只有 start 可以创建文件。Windows
# 下缺少 .env 时，Compose 的
# env_file 会拒绝继续，并报告文件找不到。
ensure_env_files() {
    ensure_from_example "$PROJECT_ROOT/.env" "$PROJECT_ROOT/.env.example" ".env"
    ensure_from_example "$PROJECT_ROOT/frontend/.env" "$PROJECT_ROOT/frontend/.env.example" "frontend/.env"
}

# 启动从 Docker/ 运行 Compose, 不包含 -- env- file, 所以 ${VAR} 插入
# docker-compose-dev.yaml sees the shell only, never the checkout .env. Export
# 内插所消耗的.env值。 已经设置在外壳(甚至空)中的值获胜，如同
# 它对于 Compose. AUTH_TRUSTED_PROXIES
# 和 SINOPHARM_CREDENTIALS_KEY 一样，因为
# 网关's `environment:` 's(默认为nginx和空)
# 条目的分数超过所装入的同键 env_file,并将取代操作者的值。
load_proxy_env_from_dotenv() {
    local env_file="$PROJECT_ROOT/.env"
    local var
    local line
    local value

    if [ ! -f "$env_file" ]; then
        return
    fi

    for var in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy AUTH_TRUSTED_PROXIES SINOPHARM_CREDENTIALS_KEY; do
        if [ -z "${!var+x}" ]; then
            line="$(grep -E "^[[:space:]]*${var}=" "$env_file" | tail -n 1 || true)"
            if [ -n "$line" ]; then
                value="${line#*=}"
                value="${value%$'\r'}"
                value="${value%\"}"
                value="${value#\"}"
                value="${value%\'}"
                value="${value#\'}"
                export "${var}=${value}"
            fi
        fi
    done
}

detect_sandbox_mode() {
    bash "$SCRIPT_DIR/sandbox-mode.sh" "$PROJECT_ROOT/config.yaml"
}

# Ctrl+C 的清理函数
cleanup() {
    echo ""
    echo -e "${YELLOW}Operation interrupted by user${NC}"
    exit 130
}

# 为 Ctrl+C 设置陷阱
trap cleanup INT TERM

docker_available() {
    # 请检查docker CLI 是否存在
    if ! command -v docker >/dev/null 2>&1; then
        return 1
    fi

    # 检查一下 Docker 可达守护进程
    if ! docker info >/dev/null 2>&1; then
        return 1
    fi

    return 0
}

# 初始化: 预装沙箱图像， 所以第一个 Pod 启动速度快
init() {
    echo "=========================================="
    echo "  Sinopharm Init — Pull Sandbox Image"
    echo "=========================================="
    echo ""

    SANDBOX_IMAGE="enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest"

    # 检测沙箱模式来自 config.yaml
    local sandbox_mode
    sandbox_mode="$(detect_sandbox_mode)"

    # 跳过本地沙箱模式的图像拉动( 不需要容器图像)
    if [ "$sandbox_mode" = "local" ]; then
        echo -e "${GREEN}Detected local sandbox mode — no Docker image required.${NC}"
        echo ""

        if docker_available; then
            echo -e "${GREEN}✓ Docker environment is ready.${NC}"
            echo ""
            echo -e "${YELLOW}Next step: make docker-start${NC}"
        else
            echo -e "${YELLOW}Docker does not appear to be installed, or the Docker daemon is not reachable.${NC}"
            echo "Local sandbox mode itself does not require Docker, but Docker-based workflows (e.g., docker-start) will fail until Docker is available."
            echo ""
            echo -e "${YELLOW}Install and start Docker, then run: make docker-init && make docker-start${NC}"
        fi

        return 0
    fi

    if ! docker images --format '{{.Repository}}:{{.Tag}}' | grep -q "^${SANDBOX_IMAGE}$"; then
        echo -e "${BLUE}Pulling sandbox image: $SANDBOX_IMAGE ...${NC}"
        echo ""

        if ! docker pull "$SANDBOX_IMAGE" 2>&1; then
            echo ""
            echo -e "${YELLOW}⚠ Failed to pull sandbox image.${NC}"
            echo ""
            echo "This is expected if:"
            echo "  1. You are using local sandbox mode (default — no image needed)"
            echo "  2. You are behind a corporate proxy or firewall"
            echo "  3. The registry requires authentication"
            echo ""
            echo -e "${GREEN}The Docker development environment can still be started.${NC}"
            echo "If you need AIO sandbox (container-based execution):"
            echo "  - Ensure you have network access to the registry"
            echo "  - Or configure a custom sandbox image in config.yaml"
            echo ""
            echo -e "${YELLOW}Next step: make docker-start${NC}"
            return 0
        fi
    else
        echo -e "${GREEN}Sandbox image already exists locally: $SANDBOX_IMAGE${NC}"
    fi

    echo ""
    echo -e "${GREEN}✓ Sandbox image is ready.${NC}"
    echo ""
    echo -e "${YELLOW}Next step: make docker-start${NC}"
}

# 启动 Docker 发展环境
start() {
    local sandbox_mode
    local services

    if [ "$#" -gt 0 ]; then
        echo -e "${YELLOW}Unknown option for start: $1${NC}"
        echo "Usage: $0 start"
        exit 1
    fi

    echo "=========================================="
    echo "  Starting Sinopharm Docker Development"
    echo "=========================================="
    echo ""

    # 在下面创建任何配置文件之前验证工具链。
    compose_preflight

    sandbox_mode="$(detect_sandbox_mode)"

    services="redis frontend gateway nginx"
    if [ "$sandbox_mode" = "provisioner" ]; then
        services="redis frontend gateway provisioner nginx"
        COMPOSE_CMD="$COMPOSE_CMD --profile provisioner"
    fi

    # 只有aio模式 AioSandboxProvider 没有 provisioner_url,
    # 需要主机 Docker 套接字。通过选入模式 docker-compose.dood.yaml
    # 挂载它，所以默认(局部)和提供模式永远不暴露主机守护进程。
    # 正在挂载套接字 = root等同主机控件。见 SECURITY.md.
    if [ "$sandbox_mode" = "aio" ]; then
        local docker_socket="${SINOPHARM_DOCKER_SOCKET:-/var/run/docker.sock}"
        if [ ! -S "$docker_socket" ]; then
            # 在 Windows (Git Bash / MSYS ), Docker 桌面挂载默认
            # /var/run/docker.sock into containers even though no host socket file exists.
            if [ "$docker_socket" = "/var/run/docker.sock" ] && [[ "$(uname -s)" =~ ^(MINGW|MSYS|CYGWIN) ]] && docker info >/dev/null 2>&1; then
                :
            else
                echo -e "${YELLOW}⚠ Docker socket not found at $docker_socket — AioSandboxProvider (DooD) will not work.${NC}"
                exit 1
            fi
        fi
        echo -e "${YELLOW}Mounting host Docker socket into gateway (DooD = host root-equivalent). See SECURITY.md.${NC}"
        # 开发模式保留源码挂载和开发依赖。
        export SC_DOCKER_GATEWAY_TARGET=dev
        COMPOSE_CMD="$COMPOSE_CMD -f docker-compose.dood.yaml"
    fi

    echo -e "${BLUE}Runtime: Gateway embedded agent runtime${NC}"
    echo -e "${BLUE}Detected sandbox mode: $sandbox_mode${NC}"
    if [ "$sandbox_mode" = "provisioner" ]; then
        echo -e "${BLUE}Provisioner enabled (Kubernetes mode).${NC}"
    else
        echo -e "${BLUE}Provisioner disabled (not required for this sandbox mode).${NC}"
    fi
    echo ""
    
    # 由上方 compose_preflight 设定。
    # 显示是因为提供方将其变为主机侧绑定挂载路径。
    echo -e "${BLUE}Using SINOPHARM_ROOT=$SINOPHARM_ROOT${NC}"
    echo ""

    # 确保 config.yaml 在开始前存在。
    if [ ! -f "$PROJECT_ROOT/config.yaml" ]; then
        if [ -f "$PROJECT_ROOT/config.example.yaml" ]; then
            cp "$PROJECT_ROOT/config.example.yaml" "$PROJECT_ROOT/config.yaml"
            echo ""
            echo -e "${YELLOW}============================================================${NC}"
            echo -e "${YELLOW}  config.yaml has been created from config.example.yaml.${NC}"
            echo -e "${YELLOW}  Please edit config.yaml to set your API keys and model   ${NC}"
            echo -e "${YELLOW}  configuration before starting Sinopharm.                  ${NC}"
            echo -e "${YELLOW}============================================================${NC}"
            echo ""
            echo -e "${YELLOW}  Recommended: run 'make setup' before starting Docker.    ${NC}"
            echo -e "${YELLOW}  Edit the file:  $PROJECT_ROOT/config.yaml${NC}"
            echo -e "${YELLOW}  Then run:        make docker-start${NC}"
            echo ""
            exit 0
        else
            echo -e "${YELLOW}✗ config.yaml not found and no config.example.yaml to copy from.${NC}"
            exit 1
        fi
    fi

    # 确保 extensions_config.json 在挂起前作为文件存在。
    # Docker 绑定挂载不存在的主机路径时创建目录。
    if [ ! -f "$PROJECT_ROOT/extensions_config.json" ]; then
        if [ -f "$PROJECT_ROOT/extensions_config.example.json" ]; then
            cp "$PROJECT_ROOT/extensions_config.example.json" "$PROJECT_ROOT/extensions_config.json"
            echo -e "${BLUE}Created extensions_config.json from example${NC}"
        else
            echo "{}" > "$PROJECT_ROOT/extensions_config.json"
            echo -e "${BLUE}Created empty extensions_config.json${NC}"
        fi
    fi

    ensure_env_files
    load_proxy_env_from_dotenv

    echo "Building and starting containers..."
    cd "$DOCKER_DIR" && $COMPOSE_CMD up --build -d --remove-orphans $services
    echo ""
    echo "=========================================="
    echo "  Sinopharm Docker is starting!"
    echo "=========================================="
    echo ""
    echo "  🌐 Application: http://localhost:2026"
    echo "  📡 API Gateway: http://localhost:2026/api/*"
    echo "  🤖 Runtime:     Gateway embedded"
    echo "  API:            /api/langgraph/* → Gateway"
    echo ""
    echo "  📋 View logs: make docker-logs"
    echo "  🛑 Stop:      make docker-stop"
    echo ""
}

# 查看 Docker 日志。 dev 堆栈( make docker- start) 是默认的;
# `--prod` 尾接由 `make up` 起步的生产堆栈(标本/ deploy.sh.
logs() {
    local service=""
    local is_prod=0

    while [ $# -gt 0 ]; do
        case "$1" in
            --prod)
                is_prod=1
                ;;
            --frontend|--gateway|--nginx|--redis|--provisioner)
                if [ -n "$service" ]; then
                    echo -e "${YELLOW}Only one service option is allowed (got --$service and $1).${NC}"
                    exit 1
                fi
                service="${1#--}"
                ;;
            *)
                echo -e "${YELLOW}Unknown option: $1${NC}"
                echo "Usage: $0 logs [--prod] [--frontend|--gateway|--nginx|--redis|--provisioner]"
                exit 1
                ;;
        esac
        shift
    done

    if [ "$is_prod" = 1 ]; then
        # 目标相同的项目 deploy.sh 已经开始。相对
        # 路径:运行时带 cwd= $DOCKER_DIR.
        COMPOSE_FILE="docker-compose.yaml"
        COMPOSE_PROJECT="deer-flow"
        # deploy.sh 在每次引用 Compose 之前都出口这些，因
        # 此 docker-compose.yaml 中量的分解插入。没有它
        # 们 `logs`,甚至无法在不使用.env的情况下解析出账的文件。
        export SINOPHARM_HOME="${SINOPHARM_HOME:-$PROJECT_ROOT/backend/.deer-flow}"
        export SINOPHARM_CONFIG_PATH="${SINOPHARM_CONFIG_PATH:-$SINOPHARM_HOME/config.yaml}"
        export SINOPHARM_EXTENSIONS_CONFIG_PATH="${SINOPHARM_EXTENSIONS_CONFIG_PATH:-$SINOPHARM_HOME/extensions_config.json}"
        export SINOPHARM_REPO_ROOT="${SINOPHARM_REPO_ROOT:-$PROJECT_ROOT}"
        export BETTER_AUTH_SECRET="${BETTER_AUTH_SECRET:-placeholder}"
        export SINOPHARM_INTERNAL_AUTH_TOKEN="${SINOPHARM_INTERNAL_AUTH_TOKEN:-placeholder}"
    elif [ -z "$service" ]; then
        # dev和生产堆栈使用不同的 Compose 项目，因此
        # `make up` 之后的 `make docker-logs` 将空出;
        # 点在生产入口而不是保持沉默。
        if [ -z "$(cd "$DOCKER_DIR" && $COMPOSE_CMD ps -q 2>/dev/null)" ]; then
            echo -e "${YELLOW}No dev containers are running.${NC}"
            echo "Started the production stack with 'make up'? View its logs with 'make prod-logs'."
        fi
    fi

    compose_preflight

    # 预检会重建命令，之后再按环境选择调度服务的日志。
    if [ "$is_prod" = 1 ]; then
        if [ "$service" = "provisioner" ] || { [ -z "$service" ] && [ "$(bash "$PROJECT_ROOT/scripts/sandbox-mode.sh" "$SINOPHARM_CONFIG_PATH")" = "provisioner" ]; }; then
            COMPOSE_CMD="$COMPOSE_CMD -f docker-compose.provisioner.yaml"
        fi
    elif [ "$service" = "provisioner" ] || { [ -z "$service" ] && [ "$(detect_sandbox_mode)" = "provisioner" ]; }; then
        COMPOSE_CMD="$COMPOSE_CMD --profile provisioner"
    fi

    if [ "$is_prod" = 1 ] && [ -f "$PROJECT_ROOT/.env" ]; then
        COMPOSE_CMD="$COMPOSE_CMD --env-file ../.env"
    fi

    if [ -n "$service" ]; then
        echo -e "${BLUE}Viewing $service logs...${NC}"
    elif [ "$is_prod" = 1 ]; then
        echo -e "${BLUE}Viewing production stack logs...${NC}"
    else
        echo -e "${BLUE}Viewing all logs...${NC}"
    fi

    cd "$DOCKER_DIR" && $COMPOSE_CMD logs -f $service
}

# 停止 Docker 开发环境
stop() {
    compose_preflight
    echo "Stopping Docker development services..."
    # 包含配置配置服务， 因此运行的提供器也被删除。
    cd "$DOCKER_DIR" && $COMPOSE_CMD --profile provisioner down
    echo "Cleaning up sandbox containers..."
    bash "$SCRIPT_DIR/cleanup-containers.sh" deer-flow-sandbox 2>/dev/null || true
    echo -e "${GREEN}✓ Docker services stopped${NC}"
}

# 重新启动 Docker 发展环境
restart() {
    local sandbox_mode

    compose_preflight
    sandbox_mode="$(detect_sandbox_mode)"
    if [ "$sandbox_mode" = "provisioner" ]; then
        COMPOSE_CMD="$COMPOSE_CMD --profile provisioner"
    fi
    echo "========================================"
    echo "  Restarting Sinopharm Docker Services"
    echo "========================================"
    echo ""
    echo -e "${BLUE}Restarting containers...${NC}"
    cd "$DOCKER_DIR" && $COMPOSE_CMD restart
    echo ""
    echo -e "${GREEN}✓ Docker services restarted${NC}"
    echo ""
    echo "  🌐 Application: http://localhost:2026"
    echo "  📋 View logs: make docker-logs"
    echo ""
}

# 显示帮助
help() {
    echo "Sinopharm Docker Management Script"
    echo ""
    echo "Usage: $0 <command> [options]"
    echo ""
    echo "Commands:"
    echo "  init              - Pull the sandbox image (speeds up first Pod startup)"
    echo "  start             - Start Docker services (auto-detects sandbox mode from config.yaml)"
    echo "  restart           - Restart all running Docker services"
    echo "  logs [option] - View Docker logs (dev stack by default, production with --prod)"
    echo "                  --prod       View production stack logs (containers from 'make up')"
    echo "                  --frontend   View frontend logs only"
    echo "                  --gateway    View gateway logs only"
    echo "                  --nginx      View nginx logs only"
    echo "                  --redis      View redis logs only"
    echo "                  --provisioner View provisioner logs only"
    echo "  stop          - Stop Docker development services"
    echo "  help          - Show this help message"
    echo ""
}

main() {
    # 主要指挥调度员
    case "$1" in
        init)
            init
            ;;
        start)
            shift
            start "$@"
            ;;
        restart)
            restart
            ;;
        logs)
            shift
            logs "$@"
            ;;
        stop)
            stop
            ;;
        help|--help|-h|"")
            help
            ;;
        *)
            echo -e "${YELLOW}Unknown command: $1${NC}"
            echo ""
            help
            exit 1
            ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
