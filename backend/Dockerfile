# 后端 Dockerfile –多相相建相第1阶段(
# builder):编译原生 Python 扩展，并配有相建必需
# 第2阶段(dev):为dev容器保留工具链(在启动时uv
# 同步) 第3阶段运行时:没有编译器工具链的清洁图像来生产

# UV 源图像(覆盖无法到达的受限制网络 ghcr.io ).
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.1
FROM ${UV_IMAGE} AS uv-source

# ── 第一阶段构建器 ──
FROM python:3.12-slim-bookworm AS builder

ARG NODE_MAJOR=22
ARG APT_MIRROR
ARG UV_INDEX_URL
ARG NPM_REGISTRY
ARG LARK_CLI_NPM_VERSION=1.0.65
# 可选额外安装 e.g.. "postgres" for PostgreSQL 支持。
# 用法:多克建--build-arg UV_EXTRAS =后置，分出。.
ARG UV_EXTRAS

# 可选重置受限网络的相机镜 e.g. APT_MIRROR = mirrors.aliyun.com
RUN if [ -n "${APT_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list 2>/dev/null || true; \
    fi

# 安装建构工具+ Node.js (土建所需的建构-必要 Python 扩展)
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

# 安装管理下的拉克集成所使用的官用拉克/费许 CLI.
RUN if [ -n "${NPM_REGISTRY}" ]; then npm config set registry "${NPM_REGISTRY}"; fi \
    && npm install -g @larksuite/cli@${LARK_CLI_NPM_VERSION} \
    && lark-cli --version

# 安装 uv( 源图像可压倒通过 UV_IMAGE 构建 arg)
COPY --from=uv-source /uv /uvx /usr/local/bin/

# 设定工作目录
WORKDIR /app

# 复制后端源代码
COPY backend ./backend

# 安装有缓存挂载 `redis` 的依赖性总是被安装的，因为
# Docker Compose 默认了溪桥为 Redis
# DEER_FLOW_STREAM_BRIDGE_REDIS_URL;
# 它是其他地方的可选额外，如此瘦小的非多克安装不会拉出。
# 当 UV_EXTRAS 设定(comma-或白空相隔)时，会安装可选的依赖性。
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

# UTF -8 地语阻塞 UnicodeEncodeError 地语可能缺失
# 地语配置而默认编码不存在的最小容器中中中/emoji内容上 UTF -8.
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV PYTHONIOENCODING=utf-8

# QQ 第2阶段: Dev QQ 从构建器
# 中保留编译器工具链，这样启动时间
# `uv sync` 可以在开发容器中构建源发行。
FROM builder AS dev

# 安装 Docker CLI (用于DooD:允许通过主机启动沙箱集装箱 Docker 套接字)
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

EXPOSE 8001

# exec: uv must replace sh as PID 1 or `docker stop`'s SIGTERM never reaches uvicorn (#6835).
CMD ["sh", "-c", "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app --host 0.0.0.0 --port 8001"]

# · 阶段3: 运行时 · 清洁图像，不作基本
# 建设——缩小尺寸(~200 MB)和攻击地表。
FROM python:3.12-slim-bookworm

ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV PYTHONIOENCODING=utf-8

# PDF 内嵌中文字体，下载后无需依赖阅读器字体。
COPY --from=builder /usr/share/fonts/truetype/wqy/ /usr/share/fonts/truetype/wqy/

# 复制 Node.js 运行时从构建器复制(为 MCP 服务器提供npx)
COPY --from=builder /usr/bin/node /usr/bin/node
COPY --from=builder /usr/lib/node_modules /usr/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/bin/npx \
    && LARK_CLI_BIN="$(node -p 'const bin=require("/usr/lib/node_modules/@larksuite/cli/package.json").bin; typeof bin === "string" ? bin : (bin["lark-cli"] || Object.values(bin)[0])')" \
    && ln -s "../lib/node_modules/@larksuite/cli/${LARK_CLI_BIN#./}" /usr/bin/lark-cli \
    && lark-cli --version

# 安装 Docker CLI (用于DooD:允许通过主机启动沙箱集装箱 Docker 套接字)
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

# 安装 uv( 源图像可压倒通过 UV_IMAGE 构建 arg)
COPY --from=uv-source /uv /uvx /usr/local/bin/

# 设定工作目录
WORKDIR /app

# 从构建器复制预建的后端虚拟env
COPY --from=builder /app/backend ./backend

# 出道口网关 API.
EXPOSE 8001

# 默认命令( 可以在嵌入器编程中覆盖)
# exec: uv must replace sh as PID 1 or `docker stop`'s SIGTERM never reaches uvicorn (#6835).
CMD ["sh", "-c", "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app --host 0.0.0.0 --port 8001"]
