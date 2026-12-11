# 前端 Docker
# 文件支持两个目标:
#   --target dev – 仅安装道口，在集装箱起动时运行 `pnpm dev` 在集装箱起动时运行
#   --target – 完全建置在集装箱起动时烘焙，运行 `pnpm start` (如果未指定--target则默认)

ARG PNPM_STORE_PATH=/root/.local/share/pnpm/store
ARG NPM_REGISTRY

# QQ基地:共享设置QQ
FROM node:22-alpine AS base
ARG PNPM_STORE_PATH
ARG NPM_REGISTRY
# 在安装 pnpm 之前配置 Corepack 注册， 因此下
# 载本身在限制网络 COREPACK_NPM_REGISTRY
# 中成功， Corepack 获取软件包管理器所在的控制器。
RUN if [ -n "${NPM_REGISTRY}" ]; then \
      export COREPACK_NPM_REGISTRY="${NPM_REGISTRY}"; \
    fi && \
    corepack enable && corepack install -g pnpm@10.26.2
RUN pnpm config set store-dir ${PNPM_STORE_PATH}
# 可选地推翻受限制网络npm注册 e.g. NPM_REGISTRY = https://registry.npmmirror.com ).
RUN if [ -n "${NPM_REGISTRY}" ]; then pnpm config set registry "${NPM_REGISTRY}"; fi
WORKDIR /app
COPY frontend ./frontend

# ── Dev: install only, CMD 被涂鸦所覆盖。
FROM base AS dev
RUN cd /app/frontend && pnpm install --frozen-lockfile
EXPOSE 3000

# ++ 构建器:安装 + 编译 Next.js ++
FROM base AS builder
RUN cd /app/frontend && pnpm install --frozen-lockfile
# 跳过内存验证... 运行时 vars由 nginx/Container
# App版本的邮票为About页面所注入。 Nightly(夜想) CI 过
# APP_VERSION=<base>-nightly.<date>-<sha>; release/local builds leave it empty
# 和前端倒回 package.json 的版本。
ARG APP_VERSION=""
ENV NEXT_PUBLIC_APP_VERSION=$APP_VERSION
RUN cd /app/frontend && SKIP_ENV_VALIDATION=1 pnpm build

# ++ Prod: 最小运行时有预建输出 +++
FROM node:22-alpine AS prod
ARG PNPM_STORE_PATH
ARG NPM_REGISTRY
RUN if [ -n "${NPM_REGISTRY}" ]; then \
      export COREPACK_NPM_REGISTRY="${NPM_REGISTRY}"; \
    fi && \
    corepack enable && corepack install -g pnpm@10.26.2
RUN pnpm config set store-dir ${PNPM_STORE_PATH}
RUN if [ -n "${NPM_REGISTRY}" ]; then pnpm config set registry "${NPM_REGISTRY}"; fi
WORKDIR /app
COPY --from=builder /app/frontend ./frontend
EXPOSE 3000
CMD ["sh", "-c", "cd /app/frontend && pnpm start"]
