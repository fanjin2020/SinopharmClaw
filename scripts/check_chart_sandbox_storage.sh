#!/usr/bin/env bash
# 显示 Helm 图表保存网关和提供者在同一逻辑上
# Sinopharm 共享主机时状态根 PVC 背对沙箱投影挂载。
#
# 提供方网关发送了基于 SINOPHARM_HOST_BASE_DIR
# 的提供方 extra_mount 主机路径。在 USERDATA_PVC
# 模式中，提供方根据自己的 SINOPHARM_HOST_BASE_DIR
# 验证这些路径，然后将相对后缀转换为鹿流/后缀 PVC
# subPath。网关必须在逻辑状态根上挂起同样的 PVC 子树。
# 或拒绝以 HTTP )400为有效山峰，或以错误的树为首。
#
# 当 persistence.home.enabled = false
# 时，提供方没有接收网关的家 PVC,因此这一检查故意地让其国
# 根洞不设所，而不是让出行-地道网关外观 hostPath 相容。

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHART="$ROOT/deploy/helm/sinopharm"

if ! command -v helm >/dev/null 2>&1; then
  echo "::error::helm is required to run this check" >&2
  exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

render_component() {
  local template="$1"
  local output="$2"
  shift 2
  helm template sinopharm "$CHART" --include-crds --show-only "$template" "$@" >"$output"
}

if ! render_component templates/gateway-deployment.yaml "$TMP/gateway.yaml"; then
  echo "::error::gateway chart render failed" >&2
  exit 1
fi
if ! render_component templates/provisioner-deployment.yaml "$TMP/provisioner.yaml"; then
  echo "::error::provisioner chart render failed" >&2
  exit 1
fi
if ! render_component templates/provisioner-deployment.yaml "$TMP/provisioner-ephemeral.yaml"   --set persistence.home.enabled=false; then
  echo "::error::ephemeral provisioner chart render failed" >&2
  exit 1
fi

env_value() {
  grep -A1 -E "^[[:space:]]*- name: $1$" "$2" |
    grep -E "^[[:space:]]*value:" |
    head -1 |
    sed -E 's/^[[:space:]]*value:[[:space:]]*"?([^"]*)"?[[:space:]]*$/\1/'
}

has_env() { grep -qE "^[[:space:]]*- name: $1$" "$2"; }

has_gateway_home_mount_contract() {
  grep -A1 -E '^[[:space:]]*mountPath: /app/backend/\.deer-flow$' "$1" |
    grep -qE '^[[:space:]]*subPath: sinopharm$'
}

errors=0
check() {
  if [ "$1" -eq 0 ]; then
    echo "  PASS  $2"
  else
    echo "  FAIL  $2"
    errors=$((errors + 1))
  fi
}

gateway_root="$(env_value SINOPHARM_HOST_BASE_DIR "$TMP/gateway.yaml")"
provisioner_root="$(env_value SINOPHARM_HOST_BASE_DIR "$TMP/provisioner.yaml")"

echo "## Shared home PVC render"
[ -n "$gateway_root" ]; check $? "Gateway SINOPHARM_HOST_BASE_DIR is present"
[ -n "$provisioner_root" ]; check $? "Provisioner SINOPHARM_HOST_BASE_DIR is present"
[ "$gateway_root" = "$provisioner_root" ]; check $? "Gateway and provisioner state roots match"
[ "$gateway_root" = "/app/backend/.deer-flow" ]; check $? "Shared logical state root is /app/backend/.deer-flow"
has_env USERDATA_PVC_NAME "$TMP/provisioner.yaml"; check $? "Provisioner USERDATA_PVC_NAME is present"
has_gateway_home_mount_contract "$TMP/gateway.yaml"; check $? "Gateway home mount keeps subPath sinopharm at the shared logical root"

echo "## persistence.home.enabled=false render"
if has_env SINOPHARM_HOST_BASE_DIR "$TMP/provisioner-ephemeral.yaml"; then
  check 1 "Provisioner state root stays unset without the shared home PVC"
else
  check 0 "Provisioner state root stays unset without the shared home PVC"
fi

echo
if [ "$errors" -eq 0 ]; then
  echo "All sandbox storage path-contract assertions passed."
  exit 0
fi

echo "::error::$errors assertion(s) failed (see above)" >&2
exit 1
