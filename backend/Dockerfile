# 从仓库根目录构建。开发阶段保留构建工具，生产阶段只复制运行所需的文件。

# 受限网络中可指定 uv 镜像，版本与持续集成配置保持一致。
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.1
FROM ${UV_IMAGE} AS uv-source

# 准备 Python、系统依赖与编译工具。
FROM python:3.12-slim-bookworm AS builder

ARG NODE_MAJOR=22
ARG APT_MIRROR
ARG UV_INDEX_URL
ARG NPM_REGISTRY
ARG LARK_CLI_NPM_VERSION=1.0.65
# 可选依赖组用空格或逗号分隔。
ARG UV_EXTRAS

# 仅在指定镜像时调整软件源地址。
RUN if [ -n "${APT_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list 2>/dev/null || true; \
    fi

# 安装编译工具、中文字体和命令行集成所需的 Node.js。
RUN apt-get update && apt-get install -y \
    curl \
    git \
    fonts-wqy-zenhei \
    build-essential \
    gnupg \
    ca-certificates \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_${NODE_MAJOR}.x nodistro main" > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

# 安装飞书集成所需的命令行工具。
RUN if [ -n "${NPM_REGISTRY}" ]; then npm config set registry "${NPM_REGISTRY}"; fi \
    && npm install -g @larksuite/cli@${LARK_CLI_NPM_VERSION} \
    && lark-cli --version

# 从固定版本镜像复制 uv 和 uvx。
COPY --from=uv-source /uv /uvx /usr/local/bin/

# 设置项目根目录。
WORKDIR /app

# 后端源代码包含工作区内的本地依赖。
COPY backend ./backend

# Compose 使用 Redis 转发事件，因此始终安装 redis 依赖组。
# 校验其余依赖组名称，防止把构建参数解释成额外命令选项。
RUN --mount=type=cache,target=/root/.cache/uv \
    sh -c 'cd backend && \
    set -f; \
    extras_flags=""; \
    for extra in $(printf "%s" "$UV_EXTRAS" | tr "," " "); do \
        case "$extra" in \
            [!A-Za-z]* | *[!A-Za-z0-9_-]*) \
                echo "UV_EXTRAS entry $extra is invalid (must match [A-Za-z][A-Za-z0-9_-]*)" >&2; \
                exit 1; \
                ;; \
        esac; \
        extras_flags="$extras_flags --extra $extra"; \
    done; \
    UV_INDEX_URL=${UV_INDEX_URL:-https://pypi.org/simple} uv sync --locked --extra redis $extras_flags'

# 统一使用 UTF-8 输出中文日志和报表。
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV PYTHONIOENCODING=utf-8

# 开发镜像保留编译环境。
FROM builder AS dev

# 仅在部署方配置容器服务后，Docker 客户端才能管理沙箱。
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

EXPOSE 8001

# 使用 exec 将停止信号传递给网关。
CMD ["sh", "-c", "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app --host 0.0.0.0 --port 8001 --no-proxy-headers"]

# 生产镜像使用与构建阶段相同的 Python 版本。
FROM python:3.12-slim-bookworm AS runtime

ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV PYTHONIOENCODING=utf-8

# 复制中文字体，供离线生成 PDF 使用。
COPY --from=builder /usr/share/fonts/truetype/wqy/ /usr/share/fonts/truetype/wqy/

# 复制运行命令行集成所需的 Node.js 文件。
COPY --from=builder /usr/bin/node /usr/bin/node
COPY --from=builder /usr/lib/node_modules /usr/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/bin/npx \
    && LARK_CLI_BIN="$(node -p 'const bin=require("/usr/lib/node_modules/@larksuite/cli/package.json").bin; typeof bin === "string" ? bin : (bin["lark-cli"] || Object.values(bin)[0])')" \
    && ln -s "../lib/node_modules/@larksuite/cli/${LARK_CLI_BIN#./}" /usr/bin/lark-cli \
    && lark-cli --version

# 运行时与构建阶段使用同一版本的 uv。
COPY --from=uv-source /uv /uvx /usr/local/bin/

# 设置项目根目录。
WORKDIR /app

# 复制源代码和已安装依赖的虚拟环境。
COPY --from=builder /app/backend ./backend

# 生产进程只写入运行目录。绑定挂载时，宿主机需给同一账号授予对应目录的读写权限。
RUN groupadd --gid 1000 sc && useradd --create-home --uid 1000 --gid sc sc && \
    install -d -o sc -g sc /app/backend/.deer-flow
ENV HOME=/home/sc PYTHONDONTWRITEBYTECODE=1
USER 1000:1000

# 声明网关容器内的服务端口。
EXPOSE 8001

# 跳过启动时依赖同步，通过 exec 确保网关收到停止信号。
CMD ["sh", "-c", "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app --host 0.0.0.0 --port 8001 --no-proxy-headers"]

# 仅显式选用宿主 Docker 沙箱时构建客户端，保留运行阶段的非特权账号。
FROM runtime AS dood
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

# 不指定目标时默认生成精简的生产镜像。
FROM runtime AS prod
