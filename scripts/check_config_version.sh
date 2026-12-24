#!/usr/bin/env bash
# 请检查access-date=中的日期值 (帮助) Helm 地表嵌入 config_version 并非后方 config.example.yaml.
#
# 图表的 `config:` 块在部署/helm/sinopharm/
# values.yaml 中嵌入了一定不能落后的 config_version 一个
# config.example.yaml. 沉积版是静默地在集群中(图像船没有
# 比对的例子，所以_check_config_version从不警告),但表示
# 图表的配置是针对更古老的策略而作的——因此这个构件失败了，而不是用户的安装。
# config_version 门号运行时行为。它
# 只驱动过时的警告，所以光版的凸起不需要字段变化。
#
# 用法 :
#   scripts/check_config_version.sh
#
# 由.github/workflows/调用chart.yaml (验证图，在PRs + v * 标签
# 上)和.github/workflows/nightly.yaml (验证图) 所以，两者保持同步。
#
# 当图表为当前时， 退出状态为 0, 否则为 1。

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

EXAMPLE_YAML="$ROOT/config.example.yaml"
VALUES_YAML="$ROOT/deploy/helm/sinopharm/values.yaml"

for f in "$EXAMPLE_YAML" "$VALUES_YAML"; do
  if [ ! -f "$f" ]; then
    echo "::error::missing file: $f" >&2
    exit 1
  fi
done

example=$(grep -E '^config_version:[[:space:]]+[0-9]+' "$EXAMPLE_YAML" | head -1 | awk '{print $2}')
chart=$(awk '/^config:[[:space:]]*\|/{f=1; next} f && /^[[:space:]]+config_version:[[:space:]]+[0-9]+/ {print $2; exit}' "$VALUES_YAML")

printf 'config.example.yaml config_version=%s\n' "$example"
printf 'chart values.yaml     config_version=%s\n' "$chart"

if [ -z "$example" ] || [ -z "$chart" ]; then
  echo "::error::could not parse config_version from one of the files" >&2
  exit 1
fi

if [ "$chart" -lt "$example" ]; then
  echo "::error::chart config_version ($chart) is behind config.example.yaml ($example). Bump 'config_version' in deploy/helm/sinopharm/values.yaml (and the README example) to $example." >&2
  exit 1
fi

echo "OK - chart config_version ($chart) is current with config.example.yaml ($example)."
