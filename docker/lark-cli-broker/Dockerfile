# syntax=docker/dockerfile:1
#
# Sinopharm "Lark-cli经纪人"形象(Pattern B,发行) 互联网档案馆的存檔，存档日期2013-10-02.,. #4338).
#
# 目的:持有 `lark-cli` + 用户方弧凭据长期运行中侧车
# 服务并且仅暴露命令表面覆盖回回回路，所以Plaintext
# app secret / OAuth 符号永远不会被挂入沙箱容器。
#
# 其中一个图像以两种模式运行( 由第一个 CLI arg 发送):
#
#   安装- sim <dest> init- container 模式:
#                         写入 Python 双子+ 运行时标记为共享 emptyDir 位于
#                         <dest> (默认) /mnt/integrations/lark-cli/runtime)
#                         ,所以， 沙箱发现 `bin/lark-cli`
#                         打开 PATH ——同版图Ainit图像生成，标记类型=shim.
#
#   服务( 默认) CMD) 侧车服务模式: 运行经纪人 HTTP
#                         与真实的回回路连接的服务器 `lark-cli` 并仅
#                         指向侧车的证书舱 /var/lark/{配置，数据}挂载。
#
# 在 BUILD 时间(网络可用),此图像下载和 SHA -验证官方 `larksuite/cli`
# Linux发布二进制(通过共享 build-runtime.sh 从多克/
# 拉尔克-克利-尼特)进入 /opt/lark-cli,因此侧车服务有一个真正的二进制。
#
# shim本身由过程内常数 LARK_CLI_BROKER_SHIM_SCRIPT
# sinopharm.integrations.lark_broker
# 所写出，因此图像的shim永远不能从网关的复制中漂出。
#
# 构建( 默认为下面所标注的版本 ):
#   活塞-t鹿流/一克-克利-经纪人:v1.0.65\
#     --build-arg LARK_CLI_VERSION=v1.0.65 \
#     玩家/家家/经纪人/家家文件。
#
# NOTE: 构建上下文是仓库根 (模块活在后端/ 下).

FROM debian:bookworm-slim AS builder

ARG APT_MIRROR
ARG LARK_CLI_VERSION=v1.0.65

RUN if [ -n "${APT_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list 2>/dev/null || true; \
    fi

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 重用图案A构建脚本，所以真侧车服务二进制会以
# 相同的下载+ SHA -256验证路径来进行。
COPY docker/lark-cli-init/build-runtime.sh /usr/local/bin/build-runtime.sh
RUN chmod +x /usr/local/bin/build-runtime.sh \
    && LARK_CLI_VERSION="${LARK_CLI_VERSION}" /usr/local/bin/build-runtime.sh /opt/lark-cli

# QQ最终图像:python3+所上演的真二进制+经纪人运行时QQ
FROM python:3.12-slim

ARG LARK_CLI_VERSION=v1.0.65
ENV LARK_CLI_VERSION=${LARK_CLI_VERSION}

COPY --from=builder /opt/lark-cli /opt/lark-cli
# 装入经纪人的仅限依赖性关闭而不安装控制带
COPY backend/packages/harness/sinopharm/integrations/lark_broker.py /opt/broker/lark_broker.py
COPY backend/packages/harness/sinopharm/utils/atomic_write.py \
     backend/packages/harness/sinopharm/utils/file_revision_metadata.py \
     /opt/broker/sinopharm/utils/
COPY docker/lark-cli-broker/entrypoint.sh /usr/local/bin/lark-cli-broker
RUN chmod +x /usr/local/bin/lark-cli-broker

# 服务模式:侧车服务运行真正的拱门发射装置，
# 并只将供给器所挂载的证书式底盘读入侧车服务。
ENV DEERFLOW_LARK_BROKER_CLI=/opt/lark-cli/bin/lark-cli \
    LARKSUITE_CLI_CONFIG_DIR=/var/lark/config \
    LARKSUITE_CLI_DATA_DIR=/var/lark/data \
    DEERFLOW_LARK_BROKER_HOST=127.0.0.1 \
    DEERFLOW_LARK_BROKER_PORT=8788 \
    LARK_CLI_RUNTIME_DEST=/mnt/integrations/lark-cli/runtime

ENTRYPOINT ["/usr/local/bin/lark-cli-broker"]
CMD ["serve"]
