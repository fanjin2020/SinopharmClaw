# syntax=docker/dockerfile:1
#
# Sinopharm "拉尔克-克利入内"形象(Patern A).
#
# 目的:提供沙箱 `lark-cli` 运行时二进制为 a Kubernetes
# 沙箱通过一个内装容器出货+共享 `emptyDir`,而不是从 Linux
# 下载二进制 GitHub 安装时间并把它们通过 hostPath/PVC.
#
# 在 BUILD 时间(网络可用),此图像下载和 SHA -256-验证官
# 方 `larksuite/cli` Linux发布二进制并分级运行时布局:
#
#   /opt/lark-cli/bin/lark-cli            # arch-dispatch launcher (uname -m)
#   /opt/lark-cli/linux-amd64/lark-cli
#   /opt/lark-cli/linux-arm64/lark-cli
#   /opt/lark-cli/.sinopharm-lark-cli-runtime.json   # {"version": "vX.Y.Z"}
#
# 这个布局与什么是字节相同网关写作员( 4)`_write_lark_cli_sandbox_launcher`
# 生产及生产 `_validate_lark_cli_sandbox_runtime`
# 执行，所以沙箱 PATH 合同(
# `/mnt/integrations/lark-cli/runtime/bin/lark-cli`) 不变。
#
# 在 RUN 时间，默认命令副本 `/opt/lark-cli/.` 被安装在
# `/mnt/integrations/lark-cli/runtime` 的共享 emptyDir 和出站。
#
# 图像标记应该将"云雀-克力"版本编码，使其能独立于上游
# `all-in-one-sandbox` 图像被撞出。
#
# 构建( 默认为下面所标注的版本 ):
#   构建命令为
#     `docker build -t sinopharm/lark-cli-init:v1.0.65 --build-arg LARK_CLI_VERSION=v1.0.65 docker/lark-cli-init`。

FROM debian:bookworm-slim AS builder

ARG APT_MIRROR
# larksuite/cli GitHub 放出(有或没有领跑"v")上的版本标记。
ARG LARK_CLI_VERSION=v1.0.65

RUN if [ -n "${APT_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list 2>/dev/null || true; \
    fi

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY build-runtime.sh /usr/local/bin/build-runtime.sh
RUN chmod +x /usr/local/bin/build-runtime.sh \
    && LARK_CLI_VERSION="${LARK_CLI_VERSION}" /usr/local/bin/build-runtime.sh /opt/lark-cli

# QQ 最后图像:最小，只是舞台运行时+复制入站点QQ
FROM debian:bookworm-slim

COPY --from=builder /opt/lark-cli /opt/lark-cli
COPY entrypoint.sh /usr/local/bin/lark-cli-init
RUN chmod +x /usr/local/bin/lark-cli-init

# 目的地是 emptyDir 供货商
# 上载到这个内装集装箱和主沙箱集装箱。
ENV LARK_CLI_RUNTIME_DEST=/mnt/integrations/lark-cli/runtime

ENTRYPOINT ["/usr/local/bin/lark-cli-init"]
