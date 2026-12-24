#!/usr/bin/env bash
#
# start-daemon.sh — 启动 Sinopharm 守护进程( 背面) 模式
#
# Thin wrapper around serve.sh --prod --daemon.
# 用于后向相容性。

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$REPO_ROOT/scripts/serve.sh" --prod --daemon "$@"
