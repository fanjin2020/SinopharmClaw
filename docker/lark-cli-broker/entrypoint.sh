#!/bin/sh
# Sinopharm 拉克-克利经纪人入场点(Pattern B, issue #4338.).
#
# 向经纪人脚本上的两种模式之一发送:
#
#   安装- sim [dest] 写 sim + 运行时标记为共享
#                         emptyDir (init-container模式),然后出站为0.
#   管理经纪人 HTTP 循环服务器( N)侧车服务模式)。
#
# 脚本及其共享的帮助者生活在 /opt/broker 下，
# 只使用 Python 标准库。在此图像中不需要安装被带。
set -eu

MODULE="/opt/broker/lark_broker.py"

case "${1:-serve}" in
  install-shim)
    shift
    exec python3 "${MODULE}" install-shim "$@"
    ;;
  serve)
    exec python3 "${MODULE}"
    ;;
  *)
    echo "Unknown lark-cli-broker mode: ${1:-}" >&2
    echo "Usage: lark-cli-broker [install-shim <dest> | serve]" >&2
    exit 2
    ;;
esac
