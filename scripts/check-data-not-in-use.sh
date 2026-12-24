#!/usr/bin/env bash
#
# check-data-not-in-use.sh - 拒绝，而一个 Sinopharm 网关容器正在运行
#
# `make clean` 删除后端/.deer-flow, 即运行时数据目录(数据库、
# 用户、 会话上传、秘密。 Docker 堆栈将其挂入网关容器 :
# docker-compose.yaml 挂载 ${DEER_FLOW_HOME} (默认后端
# /.deer-flow)和 docker-compose-dev.yaml 装上
# .../backend/. `make stop` 只停止本地服务， 因此删除运行下的目录网关
# 将打开的数据库从下面拉出。
#
# 当 Docker 缺失或无法到达时退出
# 0: 那么任何容器都无法保存此退出的数据。
#
# 沙箱此处不检查容器 : AIO/杜欧D 沙箱绑定挂载会话同一树下
# 的目录，但是 `make clean` 运行 `make stop`
# 检查后和删除前，以及 `serve.sh --stop`
# 停止每个鹿花相接箱* 容器(如: `make docker-stop`。
# 在这里检查它们会拒绝普通的本地 AIO 已经清理干净了

set -e

GATEWAY_CONTAINER="deer-flow-gateway"

if ! command -v docker >/dev/null 2>&1; then
    exit 0
fi

# 匹配确切名称: `docker ps --filter name=` 是一款
# 子串行匹配。 Docker Windows上的可与 CRLF 相接而结束行。
if ! names=$(docker ps --format '{{.Names}}' 2>/dev/null); then
    exit 0
fi
if printf '%s\n' "$names" | tr -d '\r' | grep -qx "$GATEWAY_CONTAINER"; then
    echo "Refusing to delete Sinopharm runtime data: the $GATEWAY_CONTAINER container is running, and both Docker stacks mount backend/.deer-flow into it." >&2
    echo "Stop the Docker stack first (make down, or make docker-stop for the dev stack), then run make clean again." >&2
    exit 1
fi
