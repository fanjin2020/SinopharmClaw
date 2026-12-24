#!/usr/bin/env bash
#
# cleanup-containers.sh - 清理 Sinopharm 沙箱容器
#
# 这个脚本对 Docker 和"苹果集装箱"运行时两
# 个容器进行清理，以确保不同集装箱运行时间的相容性。
#

set -e

PREFIX="${1:-deer-flow-sandbox}"

# 输出的颜色
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # 无颜色

echo "Cleaning up sandbox containers with prefix: ${PREFIX}"

# 清理 Docker 集装箱的功能
cleanup_docker() {
    if command -v docker &> /dev/null; then
        echo -n "Checking Docker containers... "
        # Docker 的名称过滤器匹配子字符串。 请检查返回的名称，
        # 这样一个像非鹿流- sasandbox 的容器就永远不会停止。
        DOCKER_LIST=$(docker ps --filter "name=${PREFIX}-" --format '{{.ID}} {{.Names}} {{.Status}}' 2>/dev/null || true)
        docker_ids=()
        docker_rows=()
        while read -r cid name status; do
            case "$name" in
                "$PREFIX"-*) docker_ids+=("$cid"); docker_rows+=("$cid $name $status") ;;
            esac
        done <<< "$DOCKER_LIST"

        if [ "${#docker_ids[@]}" -gt 0 ]; then
            echo ""
            echo "Found Docker containers to clean up:"
            printf '  %s\n' "${docker_rows[@]}"
            echo "Stopping Docker containers..."
            docker stop "${docker_ids[@]}" >/dev/null 2>&1 || true
            echo -e "${GREEN}✓ Docker containers stopped${NC}"
        else
            echo -e "${GREEN}none found${NC}"
        fi
    else
        echo "Docker not found, skipping..."
    fi
}

# 清理苹果集装箱的功能
cleanup_apple_container() {
    if command -v container &> /dev/null; then
        echo -n "Checking Apple Container containers... "

        # 按名称列出所有容器和过滤器
        CONTAINER_LIST=$(container list --format json 2>/dev/null || echo "[]")

        if [ "$CONTAINER_LIST" != "[]" ] && [ -n "$CONTAINER_LIST" ]; then
            # 提取与前缀相匹配的容器ID
            CONTAINER_IDS=$(echo "$CONTAINER_LIST" | CLEANUP_CONTAINER_PREFIX="$PREFIX" python3 -c '
import json
import os
import sys
try:
    containers = json.load(sys.stdin)
    if isinstance(containers, list):
        prefix = os.environ["CLEANUP_CONTAINER_PREFIX"] + "-"
        for c in containers:
            if isinstance(c, dict):
                configuration = c.get("configuration")
                cid = configuration.get("id") if isinstance(configuration, dict) else None
                if isinstance(cid, str) and cid.startswith(prefix):
                    print(cid)
except:
    pass
' 2>/dev/null || echo "")

            if [ -n "$CONTAINER_IDS" ]; then
                echo ""
                echo "Found Apple Container containers to clean up:"
                echo "$CONTAINER_IDS" | while read -r cid; do
                    echo "  - $cid"
                done

                echo "Stopping Apple Container containers..."
                echo "$CONTAINER_IDS" | while read -r cid; do
                    container stop "$cid" 2>/dev/null || true
                done
                echo -e "${GREEN}✓ Apple Container containers stopped${NC}"
            else
                echo -e "${GREEN}none found${NC}"
            fi
        else
            echo -e "${GREEN}none found${NC}"
        fi
    else
        echo "Apple Container not found, skipping..."
    fi
}

# 清理两个运行时间
cleanup_docker
cleanup_apple_container

echo -e "${GREEN}✓ Container cleanup complete${NC}"
