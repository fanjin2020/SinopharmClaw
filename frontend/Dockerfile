# 从仓库根目录构建。开发和生产阶段共用锁文件及 pnpm 版本。

ARG PNPM_STORE_PATH=/root/.local/share/pnpm/store
ARG NPM_REGISTRY

# 构建基础环境，指定包缓存目录。
FROM node:22-alpine AS base
ARG PNPM_STORE_PATH
ARG NPM_REGISTRY
# 如果内网提供镜像，先让 Corepack 从该镜像下载 pnpm。
RUN if [ -n "${NPM_REGISTRY}" ]; then \
      export COREPACK_NPM_REGISTRY="${NPM_REGISTRY}"; \
    fi && \
    corepack enable && corepack install -g pnpm@10.26.2
RUN pnpm config set store-dir ${PNPM_STORE_PATH}
# 安装项目依赖时继续使用同一镜像。
RUN if [ -n "${NPM_REGISTRY}" ]; then pnpm config set registry "${NPM_REGISTRY}"; fi
WORKDIR /app
COPY frontend ./frontend

# 开发镜像只安装依赖，启动命令由开发环境提供。
FROM base AS dev
RUN cd /app/frontend && pnpm install --frozen-lockfile
EXPOSE 3000

# 构建生产版 Next.js 应用。
FROM base AS builder
RUN cd /app/frontend && pnpm install --frozen-lockfile
# 版本号写入前端资源。构建时跳过环境变量校验，部署时注入所需配置。
ARG APP_VERSION=""
ENV NEXT_PUBLIC_APP_VERSION=$APP_VERSION
# 重写规则编译进运行包，构建时使用容器网络中的网关地址。
ARG SINOPHARM_INTERNAL_GATEWAY_BASE_URL=http://gateway:8001
RUN cd /app/frontend && NEXT_CONFIG_BUILD_OUTPUT=standalone SKIP_ENV_VALIDATION=1 pnpm build

# 运行阶段复用编译产物和依赖，不重新构建。
FROM node:22-alpine AS prod
WORKDIR /app/frontend
ENV NODE_ENV=production HOSTNAME=0.0.0.0 PORT=3000
COPY --from=builder /app/frontend/.next/standalone ./
COPY --from=builder /app/frontend/.next/static ./.next/static
# 搜索索引在 Next.js 构建完成后写入 public/_pagefind。
COPY --from=builder /app/frontend/public ./public
# 只允许运行账号写入 Next.js 缓存，依赖和应用代码仍由镜像提供。
RUN mkdir -p .next/cache && chown -R node:node .next/cache
USER node
EXPOSE 3000
CMD ["node", "server.js"]
