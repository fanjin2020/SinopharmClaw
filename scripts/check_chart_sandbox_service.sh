#!/usr/bin/env bash
# 显示 Helm 图正确释放沙箱服务型内涵:
#   - 默认( sandboxServiceType unset - > ClusterIP):
#       SANDBOX_SERVICE_TYPE =ClusterIP, NODE_HOST 缺席。
#   - provisioner.sandboxServiceType=NodePort:
#       SANDBOX_SERVICE_TYPE = NodePort, NODE_HOST 现为
#   - NodePort 配合 provisioner.nodeHost=<ip>。
#       NODE_HOST 取字面值(而不是下行值 API ).
#
# 添加到的指向的锁定 #3929 未来会有所改变 e.g重新添加
# 无条件 NODE_HOST,或丢弃 `default "ClusterIP"`
# 回退保持了停滞 values.yaml 发送
# 一个空字符串时， 提供方拒绝 - 失败 CI 而不是悄悄地倒退
# 沙箱接触表面。 提供者本身具有模式意识，因为 #4016保护着
# 选择模式的图表线程。
#
# 用法 :
#   scripts/check_chart_sandbox_service.sh
#
# 由.github/workflows/ chart.yaml 所取名(验证-图，在PRs + v*标签上).
# 需要 helm。ubuntu-latest 环境预装 Helm 3。
#
# 退出状态是0 当所有断言通过时， 1 否则。

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHART="$ROOT/deploy/helm/sinopharm"

if ! command -v helm >/dev/null 2>&1; then
  echo "::error::helm is required to run this check" >&2
  exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if ! helm template sinopharm "$CHART" --include-crds >"$TMP/default.yaml"; then
  echo "::error::default chart render failed" >&2
  exit 1
fi
if ! helm template sinopharm "$CHART" --include-crds \
  --set provisioner.sandboxServiceType=NodePort >"$TMP/nodeport.yaml"; then
  echo "::error::NodePort chart render failed" >&2
  exit 1
fi
if ! helm template sinopharm "$CHART" --include-crds \
  --set provisioner.sandboxServiceType=NodePort \
  --set provisioner.nodeHost=192.168.1.10 >"$TMP/nodeport-host.yaml"; then
  echo "::error::NodePort+nodeHost chart render failed" >&2
  exit 1
fi

# 一份内置列表项目是 ` - name: <NAME>`。
# 匹配该条目(不是仅仅提到名称的评论),
# 才使 NODE_HOST -缺席的断言有意义。
has_env() { grep -qE "^[[:space:]]*- name: $1\$" "$2"; }
env_value() { grep -A1 -E "^[[:space:]]*- name: $1\$" "$2" | grep -oE 'value: "[^"]*"' | head -1; }

errors=0
check() {  # 检查 <0>###1> > <desc> (0 == ass)
  if [ "$1" -eq 0 ]; then
    echo "  PASS  $2"
  else
    echo "  FAIL  $2"
    errors=$((errors + 1))
  fi
}

echo "## Default render (provisioner.sandboxServiceType unset -> ClusterIP)"
has_env SANDBOX_SERVICE_TYPE "$TMP/default.yaml"; check $? "SANDBOX_SERVICE_TYPE env present"
[ "$(env_value SANDBOX_SERVICE_TYPE "$TMP/default.yaml")" = 'value: "ClusterIP"' ]; check $? "SANDBOX_SERVICE_TYPE == ClusterIP"
if has_env NODE_HOST "$TMP/default.yaml"; then check 1 "NODE_HOST env absent"; else check 0 "NODE_HOST env absent"; fi

echo "## NodePort opt-in (provisioner.sandboxServiceType=NodePort)"
has_env SANDBOX_SERVICE_TYPE "$TMP/nodeport.yaml"; check $? "SANDBOX_SERVICE_TYPE env present"
[ "$(env_value SANDBOX_SERVICE_TYPE "$TMP/nodeport.yaml")" = 'value: "NodePort"' ]; check $? "SANDBOX_SERVICE_TYPE == NodePort"
has_env NODE_HOST "$TMP/nodeport.yaml"; check $? "NODE_HOST env present"

echo "## NodePort + provisioner.nodeHost=192.168.1.10"
[ "$(env_value NODE_HOST "$TMP/nodeport-host.yaml")" = 'value: "192.168.1.10"' ]; check $? "NODE_HOST == 192.168.1.10 (literal, not downward API)"

echo
if [ "$errors" -eq 0 ]; then
  echo "All sandbox Service-type render assertions passed."
  exit 0
fi
echo "::error::$errors assertion(s) failed (see above)" >&2
exit 1
