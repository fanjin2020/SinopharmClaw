#!/usr/bin/env bash
#
# deploy.sh - 建设，起步，或起站 Sinopharm 生产服务。
#
# Commands:
#   deploy.sh -建+起 deploy.sh
#   -建-建-建-出(模-不可知)
#   deploy.sh -从已建预生的图像
#   deploy.sh 起-停放并取出容器。
#
# 沙箱模式(local / aio / 提供)是从 config.yaml 自动被检测出来的。
#
# 实例:
#   deploy.sh #建设+启动
#   deploy.sh #建设#建设所有图像
#   deploy.sh 开始#开始预建图像
#   deploy.sh 下行#停止并去除容器
#
# 必须从仓库根目录运行。

set -e

case "${1:-}" in
    build|start|down)
        CMD="$1"
        if [ -n "${2:-}" ]; then
            echo "Unknown argument: $2"
            echo "Usage: deploy.sh [build|start|down]"
            exit 1
        fi
        ;;
    "")
        CMD=""
        ;;
    *)
        echo "Unknown argument: $1"
        echo "Usage: deploy.sh [build|start|down]"
        exit 1
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV_FILE="${SINOPHARM_COMPOSE_ENV_FILE:-$REPO_ROOT/.env}"
# 在创建目录和生成密钥之前检查迁移状态，防止旧配置被误当作空配置。
if [ "$CMD" != "down" ] && compgen -e 'DEER_FLOW_' >/dev/null; then
    echo '请将已导出的 DEER_FLOW_* 变量改为 SINOPHARM_*，保留原值后重新部署。' >&2
    exit 1
fi
# Docker Compose'interplation 文件和服务
# env_file 必须在此检查中根植相对选择器， 而不是 docker/。
if command -v cygpath >/dev/null 2>&1; then
    ENV_FILE="$(cygpath -au -- "$ENV_FILE")"
elif [[ "$ENV_FILE" != /* ]]; then
    ENV_FILE="$REPO_ROOT/$ENV_FILE"
fi
if [ -n "${SINOPHARM_COMPOSE_ENV_FILE:-}" ] && [ "$CMD" != "down" ] && { [ ! -f "$ENV_FILE" ] || [ ! -r "$ENV_FILE" ]; }; then
    echo "SINOPHARM_COMPOSE_ENV_FILE must name a readable file: $ENV_FILE" >&2
    exit 1
fi
if [ "$CMD" != "down" ] && [ -f "$ENV_FILE" ] &&
    LC_ALL=C grep -Eq "^("$'\xef\xbb\xbf'")?[[:space:]]*(export[[:space:]]+)?DEER_FLOW_[A-Z0-9_]+[[:space:]]*([=:]|$)" "$ENV_FILE"; then
    echo '请将 dotenv 中的 DEER_FLOW_* 变量改为 SINOPHARM_*，保留原值后重新部署。' >&2
    exit 1
fi
export SINOPHARM_COMPOSE_ENV_FILE="$ENV_FILE"
DOCKER_DIR="$REPO_ROOT/docker"
COMPOSE_ENV_FILE_ARGS=()
if [ -f "$ENV_FILE" ]; then
    COMPOSE_ENV_FILE_ARGS=(--env-file "$ENV_FILE")
fi
COMPOSE_CMD=(docker compose "${COMPOSE_ENV_FILE_ARGS[@]}" -p deer-flow -f "$DOCKER_DIR/docker-compose.yaml")

load_uv_extras_from_dotenv() {
    local line=""
    local value=""

    [ -f "$ENV_FILE" ] || return 0
    [ -z "${UV_EXTRAS+x}" ] || return 0

    line="$(grep -E '^[[:space:]]*(export[[:space:]]+)?UV_EXTRAS[[:space:]]*=' "$ENV_FILE" | tail -n 1 || true)"
    [ -n "$line" ] || return 0

    value="${line#*=}"
    value="${value%$'\r'}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    case "$value" in
        \"*\") value="${value#\"}"; value="${value%\"}" ;;
        \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac
    export UV_EXTRAS="$value"
}

load_uv_extras_from_dotenv

# 从 $ENV_FILE 路边 Compose --env-file
# 插入， 因此最后摘要会报告堆栈实际产生的值。
# shell 不源代码 $ENV_FILE,所以从环境上单
# 独读这些就会报告“只回落” 的堆栈， 并且被网络所暴露。
read_dotenv_value() {
    local key="$1"
    local line=""
    local value=""

    # 输出的 shell 变量获胜， 匹配 Compose 优先。
    if [ -n "${!key+x}" ]; then
        printf '%s' "${!key}"
        return 0
    fi

    [ -f "$ENV_FILE" ] || return 0

    line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*=" "$ENV_FILE" | tail -n 1 || true)"
    [ -n "$line" ] || return 0

    value="${line#*=}"
    value="${value%$'\r'}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    case "$value" in
        \"*\") value="${value#\"}"; value="${value%\"}" ;;
        \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac
    printf '%s' "$value"
}

# 颜色 :

GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

# ── SINOPHARM_HOME ────────────────────────────────────────────────────────────

if [ -z "$SINOPHARM_HOME" ]; then
    export SINOPHARM_HOME="$REPO_ROOT/backend/.deer-flow"
fi
echo -e "${BLUE}SINOPHARM_HOME=$SINOPHARM_HOME${NC}"
mkdir -p "$SINOPHARM_HOME"

# ── SINOPHARM_HOME 飞行前的可写性

# `make docker-start` 将主机目录
# `backend/` 绑入网关容器，其过程作为根运
# 行，所以状态在后端/.鹿流下创建的会归主机上所拥有。
# 后来 `make up` 作为引用用户运行此脚本，
# 并且只以裸露的"拒绝"来深入运行，同时持续产生秘密。
# 打印确切的恢复命令。
fail_home_permission() {
    echo -e "${RED}✗ $1 is not $2 by '$(id -un)'.${NC}" >&2
    echo -e "${RED}  This usually happens when the dev stack (make docker-start) created it as root.${NC}" >&2
    echo -e "${YELLOW}  Recover with: sudo chown -R $(id -u):$(id -g) '$SINOPHARM_HOME'${NC}" >&2
    exit 1
}

if [ "$CMD" != "down" ] && [ ! -w "$SINOPHARM_HOME" ]; then
    fail_home_permission "$SINOPHARM_HOME" writable
fi

# _______________ SINOPHARM_REPO_ROOT (关于杜奥D中的技能主机路径)________________________

export SINOPHARM_REPO_ROOT="$REPO_ROOT"

# ── config.yaml ───────────────────────────────────────────────────────────────

if [ -z "$SINOPHARM_CONFIG_PATH" ]; then
    export SINOPHARM_CONFIG_PATH="$REPO_ROOT/config.yaml"
fi

if  [ "$CMD" != "down" ] && [ ! -f "$SINOPHARM_CONFIG_PATH" ]; then
    # 尝试从仓库 config.example.yaml 种子是犬科的模板
    if [ -f "$REPO_ROOT/config.example.yaml" ]; then
        cp "$REPO_ROOT/config.example.yaml" "$SINOPHARM_CONFIG_PATH"
        echo -e "${GREEN}✓ Seeded config.example.yaml → $SINOPHARM_CONFIG_PATH${NC}"
        echo -e "${YELLOW}⚠ config.yaml was seeded from the example template.${NC}"
        echo "  Run 'make setup' to generate a minimal config, or edit $SINOPHARM_CONFIG_PATH manually before use."
    else
        echo -e "${RED}✗ No config.yaml found.${NC}"
        echo "  Run 'make setup' from the repo root (recommended),"
        echo "  or 'make config' for the full template, then set the required model API keys."
        exit 1
    fi
else
    echo -e "${GREEN}✓ config.yaml: $SINOPHARM_CONFIG_PATH${NC}"
fi

# ── extensions_config.json ───────────────────────────────────────────────────

if [ -z "$SINOPHARM_EXTENSIONS_CONFIG_PATH" ]; then
    export SINOPHARM_EXTENSIONS_CONFIG_PATH="$REPO_ROOT/extensions_config.json"
fi

if [ ! -f "$SINOPHARM_EXTENSIONS_CONFIG_PATH" ]; then
    if [ -f "$REPO_ROOT/extensions_config.json" ]; then
        cp "$REPO_ROOT/extensions_config.json" "$SINOPHARM_EXTENSIONS_CONFIG_PATH"
        echo -e "${GREEN}✓ Seeded extensions_config.json → $SINOPHARM_EXTENSIONS_CONFIG_PATH${NC}"
    else
        # 创建最小空配置， 以使网关启动时不会失败
        echo '{"mcpServers":{},"skills":{}}' > "$SINOPHARM_EXTENSIONS_CONFIG_PATH"
        echo -e "${YELLOW}⚠ extensions_config.json not found, created empty config at $SINOPHARM_EXTENSIONS_CONFIG_PATH${NC}"
    fi
else
    echo -e "${GREEN}✓ extensions_config.json: $SINOPHARM_EXTENSIONS_CONFIG_PATH${NC}"
fi


# Compose 首先从外壳环境 ${BETTER_AUTH_SECRET}
# 和 ${SINOPHARM_INTERNAL_AUTH_TOKEN}
# 中插出--env-file,因此操作员写给 $ENV_FILE 的一个秘密
# 只到达了堆栈，而这个脚本不输出相竞值:在这里生成或重新装入一个将默默地取
# 而代之。留下一个dotenv提供的秘密，不出口 Compose 将其描述为
# 从 $ENV_FILE 并且只有回到坚固的
# /生成的状态， $ENV_FILE 提供它。
#
# "提供"必须指 Compose 将看到什么，而不是一个 KEY = VALUE
# grep发现: Compose 还接受 `KEY: VALUE` 行和内值
# 的内值 `${VAR}`,所以 `TOKEN: abc` 设为并
# `TOKEN=${UNSET}` 为空。 问 Compose 本身:使一个站台工程，其唯
# 一的环境条目是 `${KEY}`,项目目录与真实的--env-file相同。
# 命令，并读取插值。这在每 Compose v2(与
# `config --environment` 不同，需要2.28)
# 上有效，不需要守护进程，在决定机密之前不能在真实
# Compose 文件中失败。空的或未设置的变量会变成 `""`。
compose_interpolated_value() {
    local key="$1"
    local rendered=""
    if ! rendered="$(printf 'services:\n  probe:\n    image: scratch\n    environment:\n      SINOPHARM_PROBE_VALUE: ${%s}\n' "$key" \
        | docker compose "${COMPOSE_ENV_FILE_ARGS[@]}" --project-directory "$DOCKER_DIR" -f - config 2>&1)"; then
        echo -e "${RED}✗ docker compose could not resolve $key from the environment and $ENV_FILE:${NC}" >&2
        printf '%s\n' "$rendered" >&2
        exit 1
    fi
    printf '%s\n' "$rendered" | sed -n 's/^[[:space:]]*SINOPHARM_PROBE_VALUE: //p' | head -n 1
}

dotenv_provides_secret() {
    local value=""
    # 探测器在子壳中运行，所以它的出口1必须在这里重新提升。
    value="$(compose_interpolated_value "$1")" || exit 1
    [ -n "$value" ] && [ "$value" != '""' ]
}

# ── BETTER_AUTH_SECRET ───────────────────────────────────────────────────────
# 生产需要 Next.js。 生成一次并持续
# 进行， 这样验证会话在容器重启后仍然有效。

_secret_file="$SINOPHARM_HOME/.better-auth-secret"
if [ "$CMD" != "down" ] && [ -z "$BETTER_AUTH_SECRET" ] && dotenv_provides_secret BETTER_AUTH_SECRET; then
    echo -e "${GREEN}✓ BETTER_AUTH_SECRET loaded from $ENV_FILE${NC}"
elif [ "$CMD" != "down" ] && [ -z "$BETTER_AUTH_SECRET" ]; then
    if [ -f "$_secret_file" ]; then
        # 可写目录仍然可以包含一个由根拥有，无法读取的文件。
        # 模糊的秘密只读取。 只读文件及覆被是有效的。
        if [ ! -r "$_secret_file" ]; then
            fail_home_permission "$_secret_file" readable
        fi
        export BETTER_AUTH_SECRET
        BETTER_AUTH_SECRET="$(cat "$_secret_file")"
        echo -e "${GREEN}✓ BETTER_AUTH_SECRET loaded from $_secret_file${NC}"
    else
        export BETTER_AUTH_SECRET
        if command -v python3 > /dev/null 2>&1 && \
            BETTER_AUTH_SECRET="$(python3 -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import secrets; print(secrets.token_hex(32))' 2>/dev/null)"; then
            true
        elif command -v python > /dev/null 2>&1 && \
            BETTER_AUTH_SECRET="$(python -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import secrets; print(secrets.token_hex(32))' 2>/dev/null)"; then
            true
        elif command -v openssl > /dev/null 2>&1 && \
            BETTER_AUTH_SECRET="$(openssl rand -hex 32)"; then
            true
        else
            echo -e "${RED}✗ Cannot generate BETTER_AUTH_SECRET: python3, python, and openssl are all unavailable.${NC}" >&2
            echo -e "${RED}  Set BETTER_AUTH_SECRET manually before running make up.${NC}" >&2
            exit 1
        fi
        echo "$BETTER_AUTH_SECRET" > "$_secret_file"
        chmod 600 "$_secret_file"
        echo -e "${GREEN}✓ BETTER_AUTH_SECRET generated → $_secret_file${NC}"
    fi
fi

# ── SINOPHARM_INTERNAL_AUTH_TOKEN ────────────────────────────────────────────
# 共有网关工人，因此，即使请求是由不同的乌维克纳
# 工人处理的，信道工人也可以拨打内部网关API。

_internal_auth_token_file="$SINOPHARM_HOME/.internal-auth-token"
if [ "$CMD" != "down" ] && [ -z "$SINOPHARM_INTERNAL_AUTH_TOKEN" ] && dotenv_provides_secret SINOPHARM_INTERNAL_AUTH_TOKEN; then
    echo -e "${GREEN}✓ SINOPHARM_INTERNAL_AUTH_TOKEN loaded from $ENV_FILE${NC}"
elif [ "$CMD" != "down" ] && [ -z "$SINOPHARM_INTERNAL_AUTH_TOKEN" ]; then
    if [ -f "$_internal_auth_token_file" ]; then
        if [ ! -r "$_internal_auth_token_file" ]; then
            fail_home_permission "$_internal_auth_token_file" readable
        fi
        export SINOPHARM_INTERNAL_AUTH_TOKEN
        SINOPHARM_INTERNAL_AUTH_TOKEN="$(cat "$_internal_auth_token_file")"
        echo -e "${GREEN}✓ SINOPHARM_INTERNAL_AUTH_TOKEN loaded from $_internal_auth_token_file${NC}"
    else
        export SINOPHARM_INTERNAL_AUTH_TOKEN
        if command -v python3 > /dev/null 2>&1 && \
            SINOPHARM_INTERNAL_AUTH_TOKEN="$(python3 -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import secrets; print(secrets.token_urlsafe(32))' 2>/dev/null)"; then
            true
        elif command -v python > /dev/null 2>&1 && \
            SINOPHARM_INTERNAL_AUTH_TOKEN="$(python -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import secrets; print(secrets.token_urlsafe(32))' 2>/dev/null)"; then
            true
        elif command -v openssl > /dev/null 2>&1 && \
            SINOPHARM_INTERNAL_AUTH_TOKEN="$(openssl rand -hex 32)"; then
            true
        else
            echo -e "${RED}✗ Cannot generate SINOPHARM_INTERNAL_AUTH_TOKEN: python3, python, and openssl are all unavailable.${NC}" >&2
            echo -e "${RED}  Set SINOPHARM_INTERNAL_AUTH_TOKEN manually before running make up.${NC}" >&2
            exit 1
        fi
        echo "$SINOPHARM_INTERNAL_AUTH_TOKEN" > "$_internal_auth_token_file"
        chmod 600 "$_internal_auth_token_file"
        echo -e "${GREEN}✓ SINOPHARM_INTERNAL_AUTH_TOKEN generated → $_internal_auth_token_file${NC}"
    fi
fi

# ── SINOPHARM_CREDENTIALS_KEY ────────────────────────────────────────────────
# 收起费内的钥匙网关存储加密凭据失去它，就让这些凭据无法读取，
# 请将文件备份。 它以 $ name 继续使用 $。 网
# 关生成于运行时家庭(租户) $SINOPHARM_HOME
# 绑住上载),所以先创建的一面键是两边所保存的一面。
# noclobber 将重定向变为独有( 由 :O_EXCL)
# 创建: 当同时运行胜出时， 它的键会被读回而不是我们。

_credentials_key_file="$SINOPHARM_HOME/.credentials_key"
if [ "$CMD" != "down" ] && [ -z "$SINOPHARM_CREDENTIALS_KEY" ] && dotenv_provides_secret SINOPHARM_CREDENTIALS_KEY; then
    echo -e "${GREEN}✓ SINOPHARM_CREDENTIALS_KEY loaded from $ENV_FILE${NC}"
elif [ "$CMD" != "down" ] && [ -z "$SINOPHARM_CREDENTIALS_KEY" ]; then
    _generated_credentials_key=""
    if [ ! -f "$_credentials_key_file" ]; then
        # 32个随机字节的urlasefect base64,即费内键格式。
        if command -v python3 > /dev/null 2>&1 && \
            _generated_credentials_key="$(python3 -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' 2>/dev/null)"; then
            true
        elif command -v python > /dev/null 2>&1 && \
            _generated_credentials_key="$(python -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1); import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' 2>/dev/null)"; then
            true
        elif command -v openssl > /dev/null 2>&1 && \
            _generated_credentials_key="$(openssl rand -base64 32 | tr '+/' '-_')"; then
            true
        else
            echo -e "${RED}✗ Cannot generate SINOPHARM_CREDENTIALS_KEY: python3, python, and openssl are all unavailable.${NC}" >&2
            echo -e "${RED}  Set SINOPHARM_CREDENTIALS_KEY manually before running make up.${NC}" >&2
            exit 1
        fi
        if ! ( umask 077; set -o noclobber; printf '%s\n' "$_generated_credentials_key" > "$_credentials_key_file" ) 2>/dev/null; then
            _generated_credentials_key=""
        fi
    fi
    if [ -n "$_generated_credentials_key" ]; then
        export SINOPHARM_CREDENTIALS_KEY="$_generated_credentials_key"
        echo -e "${GREEN}✓ SINOPHARM_CREDENTIALS_KEY generated → $_credentials_key_file (back it up)${NC}"
    else
        if [ ! -r "$_credentials_key_file" ]; then
            fail_home_permission "$_credentials_key_file" readable
        fi
        export SINOPHARM_CREDENTIALS_KEY
        SINOPHARM_CREDENTIALS_KEY="$(cat "$_credentials_key_file")"
        echo -e "${GREEN}✓ SINOPHARM_CREDENTIALS_KEY loaded from $_credentials_key_file${NC}"
    fi
    unset _generated_credentials_key
fi

# ── UV_EXTRAS 自动检测 QQ 生产 Docker
# 文件接受 UV_EXTRAS 以单一的建构-弧形符号并添
# 加 --extra 转换探测器的 uV 旗弦( “)--extra
# 邮递 --extra 相去相去")取出逗号相接名符。

if [ "$CMD" != "down" ] && [ -z "$UV_EXTRAS" ]; then
    _detect_python=""
    for _python in python3 python; do
        if command -v "$_python" >/dev/null 2>&1 && \
            "$_python" -c 'import sys; sys.version_info >= (3, 6) or sys.exit(1)' >/dev/null 2>&1; then
            _detect_python="$_python"
            break
        fi
    done
fi

if [ "$CMD" != "down" ] && [ -z "$UV_EXTRAS" ] && [ -n "$_detect_python" ]; then
    _uv_extras_flags="$("$_detect_python" "$REPO_ROOT/scripts/detect_uv_extras.py" 2>/dev/null || true)"
    _uv_extras=""
    set -- $_uv_extras_flags
    while [ "$#" -gt 0 ]; do
        if [ "$1" = "--extra" ] && [ "$#" -gt 1 ]; then
            if [ -z "$_uv_extras" ]; then
                _uv_extras="$2"
            else
                _uv_extras="$_uv_extras,$2"
            fi
            shift 2
        else
            shift
        fi
    done
    if [ -n "$_uv_extras" ]; then
        export UV_EXTRAS="$_uv_extras"
        echo -e "${GREEN}✓ Auto-detected UV_EXTRAS=${UV_EXTRAS} from config.yaml${NC}"
    fi
fi

# ── detect_sandbox_mode ───────────────────────────────────────────────────────

detect_sandbox_mode() {
    bash "$REPO_ROOT/scripts/sandbox-mode.sh" "$SINOPHARM_CONFIG_PATH"
}

# 停止时也包含可选服务，兼容运行期间切换过沙箱模式的部署。
if [ "$CMD" = "down" ]; then
    COMPOSE_CMD+=(-f "$DOCKER_DIR/docker-compose.provisioner.yaml")
    export SINOPHARM_HOME="${SINOPHARM_HOME:-$REPO_ROOT/backend/.deer-flow}"
    export SINOPHARM_CONFIG_PATH="${SINOPHARM_CONFIG_PATH:-$SINOPHARM_HOME/config.yaml}"
    export SINOPHARM_EXTENSIONS_CONFIG_PATH="${SINOPHARM_EXTENSIONS_CONFIG_PATH:-$SINOPHARM_HOME/extensions_config.json}"
    export SINOPHARM_REPO_ROOT="${SINOPHARM_REPO_ROOT:-$REPO_ROOT}"
    export BETTER_AUTH_SECRET="${BETTER_AUTH_SECRET:-placeholder}"
    export SINOPHARM_INTERNAL_AUTH_TOKEN="${SINOPHARM_INTERNAL_AUTH_TOKEN:-placeholder}"
    "${COMPOSE_CMD[@]}" down
    exit 0
fi

# 构建与启动使用相同的模式，避免分步发布时选错镜像。
sandbox_mode="$(detect_sandbox_mode)"
case "$sandbox_mode" in
    provisioner)
        COMPOSE_CMD+=(-f "$DOCKER_DIR/docker-compose.provisioner.yaml")
        ;;
    aio)
        export SC_DOCKER_GATEWAY_TARGET=dood
        COMPOSE_CMD+=(-f "$DOCKER_DIR/docker-compose.dood.yaml")
        ;;
esac

if [ "$CMD" = "build" ]; then
    echo "SinopharmClaw — Building Images"
    "${COMPOSE_CMD[@]}" build
    echo "Next: deploy.sh start"
    exit 0
fi

echo "SinopharmClaw Production Deployment"
echo -e "${BLUE}Sandbox mode: $sandbox_mode${NC}"

echo -e "${BLUE}Runtime: Gateway embedded agent runtime${NC}"

services="redis frontend gateway nginx"

if [ "$sandbox_mode" = "provisioner" ]; then
    services="$services provisioner"
fi

# 只有使用宿主 Docker 的沙箱需要验证套接字。挂载后容器能控制宿主机。
docker_socket="$(read_dotenv_value SINOPHARM_DOCKER_SOCKET)"
docker_socket="${docker_socket:-/var/run/docker.sock}"

if [ "$sandbox_mode" = "aio" ]; then
    if [ ! -S "$docker_socket" ]; then
        # 在 Windows (Git Bash / MSYS ), Docker 桌面挂载默认
        # /var/run/docker.sock into containers even though no host socket file exists.
        if [ "$docker_socket" = "/var/run/docker.sock" ] && [[ "$(uname -s)" =~ ^(MINGW|MSYS|CYGWIN) ]] && docker info >/dev/null 2>&1; then
            :
        else
            echo -e "${RED}⚠ Docker socket not found at $docker_socket${NC}"
            echo "  AioSandboxProvider (DooD) will not work."
            exit 1
        fi
    fi
    # 在Windows(Git Bash / MSYS )上，导出 /var/run/docker.sock 导
    # 致 MSYS 文件\Git\var\run\ docker.sock 在引用本地多克 Compose 时将其
    # 转换为 C:\Program 文件，触发mkdir错误。 解开默认允许 Compose 评价自己的默认字回
    # 退 ${SINOPHARM_DOCKER_SOCKET:- /var/run/docker.sock }).
    if [[ "$(uname -s)" =~ ^(MINGW|MSYS|CYGWIN) ]] && [ "$SINOPHARM_DOCKER_SOCKET" = "/var/run/docker.sock" ]; then
        unset SINOPHARM_DOCKER_SOCKET
    fi
    echo -e "${GREEN}✓ Docker socket: $docker_socket${NC}"
    echo -e "${YELLOW}  Mounting host Docker socket into gateway (DooD = host root-equivalent). See SECURITY.md.${NC}"
fi

echo ""

# 启动/ 上启动

report_startup_failure() {
    echo -e "${RED}✗ Sinopharm services failed to become ready.${NC}" >&2
    echo '  If Docker Compose reports "unknown flag: --wait", upgrade to a version that' >&2
    echo '  supports `docker compose up --wait`.' >&2
    echo '  If it reports "env_file.0 must be a string", upgrade to Docker Compose 2.24+.' >&2
    echo "  Container status:" >&2
    "${COMPOSE_CMD[@]}" ps >&2 || true
    echo "" >&2
    echo "  Recent Gateway logs:" >&2
    "${COMPOSE_CMD[@]}" logs --no-color --tail 100 gateway >&2 || true
}

if [ "$CMD" = "start" ]; then
    echo "Starting containers (no rebuild)..."
    echo ""
    # shellcheck disable=SC2086
    if ! "${COMPOSE_CMD[@]}" up -d --remove-orphans --wait --wait-timeout 180 $services; then
        report_startup_failure
        exit 1
    fi
else
    # 默认: 构建+启动
    echo "Building images and starting containers..."
    echo ""
    # shellcheck disable=SC2086
    if ! "${COMPOSE_CMD[@]}" up --build -d --remove-orphans --wait --wait-timeout 180 $services; then
        report_startup_failure
        exit 1
    fi
fi

echo ""
echo "=========================================="
echo "  Sinopharm is running!"
echo "=========================================="
echo ""
RESOLVED_PORT="$(read_dotenv_value PORT)"
RESOLVED_PORT="${RESOLVED_PORT:-2026}"
RESOLVED_BIND_HOST="$(read_dotenv_value BIND_HOST)"
RESOLVED_BIND_HOST="${RESOLVED_BIND_HOST:-127.0.0.1}"

echo "  🌐 Application: http://localhost:${RESOLVED_PORT}"
echo "  📡 API Gateway: http://localhost:${RESOLVED_PORT}/api/*"
echo "  🤖 Runtime:     Gateway embedded"
echo "  API:            /api/langgraph/* → Gateway"
echo ""
if [ "$RESOLVED_BIND_HOST" = "127.0.0.1" ] || [ "$RESOLVED_BIND_HOST" = "::1" ] || [ "$RESOLVED_BIND_HOST" = "localhost" ]; then
    echo "  🔒 Bound to ${RESOLVED_BIND_HOST} — reachable from this machine only."
    echo "     To expose it, set BIND_HOST in the selected dotenv file, put TLS/auth in front, and"
    echo "     create the admin account before the host becomes reachable."
else
    echo "  ⚠️  Bound to ${RESOLVED_BIND_HOST} — reachable from the network."
    echo "     Open http://localhost:${RESOLVED_PORT} and complete first-run"
    echo "     setup now, before anyone else reaches this host."
fi
echo ""
echo "  Manage:"
echo "    make down        — stop and remove containers"
echo "    make docker-logs — view logs"
echo ""
