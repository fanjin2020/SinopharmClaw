#!/bin/sh
# Sinopharm 拉克-克利内特集装箱入站(Pattern A.
#
# 复制了舞台剧沙箱运行时排入共享的 emptyDir 供给者既会
# 进入这个集装箱，又会进入主集装箱沙箱容器，然后退出。 沙箱容器
# 在 ${LARK_CLI_RUNTIME_DEST}
# /bin/lark-cli - 确切位置 lark_cli_env_overlay
# (sandbox_paths=True)点 PATH.
set -eu

SRC="/opt/lark-cli"
DEST="${LARK_CLI_RUNTIME_DEST:-/mnt/integrations/lark-cli/runtime}"

if [ ! -x "${SRC}/bin/lark-cli" ]; then
  echo "ERROR: staged runtime missing at ${SRC}/bin/lark-cli" >&2
  exit 1
fi

mkdir -p "${DEST}"
# 复制内容(包括点文件清单)到目的地。
cp -a "${SRC}/." "${DEST}/"

echo "Provisioned lark-cli runtime into ${DEST}:"
ls -R "${DEST}"
