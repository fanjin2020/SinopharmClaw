#!/usr/bin/env bash
# 推前沙箱容器图像 Sinopharm

set -uo pipefail

echo "=========================================="
echo "  Pre-pulling Sandbox Container Image"
echo "=========================================="
echo ""

# 尝试从 config.yaml 中取出图像(处理已评论和未评论的沙箱部分)
IMAGE=""
CONFIGURED=1
if [ -f "config.yaml" ]; then
    # 脱去一行正线 UTF -8行 BOM 和 CRLF 行尾后再相配。
    # 巴什扩展了字节，所以这个方法与 GNU 和 BSD sed同时起作用。
    IMAGE=$(sed $'1s/^\xef\xbb\xbf//;s/\r$//' config.yaml 2>/dev/null | grep -A 20 "^sandbox:" | grep "^  image:" | awk '{print $2}' | head -1 || true)
fi

if [ -z "$IMAGE" ]; then
    # NOTE: 而不是“:latest”。 镜像的 `:latest` 标记被冻结在旧的
    # – 1. 9. 3 文摘上， 因为它缺少 /v1/bash/ * 需
    # 要保密技能的路线( 见#3921 / #3922 ) —— 把它拉在这里
    # 会击败这个前拉帮助器的整个点。 把这个固定在 – 1.9. 3 版本上。
    IMAGE="enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0"
    CONFIGURED=0
    echo "Using default image: $IMAGE"
else
    echo "Using configured image: $IMAGE"
fi

echo ""

APPLE_PULL_SUCCEEDED=0
if command -v container >/dev/null 2>&1 && [ "$(uname)" = "Darwin" ]; then
    echo "Detected Apple Container on macOS, pulling image..."
    if container image pull "$IMAGE"; then
        APPLE_PULL_SUCCEEDED=1
        echo "✓ Sandbox image pulled successfully using Apple Container"
    else
        echo "⚠ Apple Container pull failed, will try Docker"
    fi
fi

if command -v docker >/dev/null 2>&1; then
    echo "Pulling image using Docker..."
    if docker pull "$IMAGE"; then
        echo ""
        echo "✓ Sandbox image pulled successfully"
    else
        echo ""
        echo "⚠ Failed to pull sandbox image (this is OK for local sandbox mode)"
    fi
elif [ "$APPLE_PULL_SUCCEEDED" -eq 0 ]; then
    echo "✗ Neither Docker nor Apple Container is available"
    echo "  Please install Docker: https://docs.docker.com/get-docker/"
    exit 1
fi

if [ "$CONFIGURED" -eq 0 ]; then
    echo ""
    echo "⚠ NOTE: pulling this image does not make the sandbox use it."
    echo "  config.yaml has no uncommented 'sandbox.image', so AioSandboxProvider"
    echo "  falls back to its own built-in default at runtime, which is still"
    echo "  pinned to ':latest' (frozen on an old pre-1.9.3 digest — see #3921)."
    echo "  To actually run on $IMAGE, add it explicitly:"
    echo ""
    echo "    sandbox:"
    echo "      image: $IMAGE"
fi
