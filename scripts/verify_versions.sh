#!/usr/bin/env bash
# 验证每个项目版本源都同意。
#
# 已检查来源 :
#   部署/helm/sinopharm/ Chart.yaml -版本+
#   appVersion 后端/ pyproject.toml -版本后端
#   /包装/harness/ pyproject.toml -已脱出
#   -harness前端/ package.json -已脱出-后端/ uv.lock
#   -已脱出-根+被取出，通过 `uv lock --check`.
#
# 用法 :
#   脚本/ verify_versions.sh #所有出处必须是相等脚本/
#   verify_versions.sh 2.1.0# 所有出处必须等同 2.1.0
#
# 退出状态为 0 当一致， 1 否则。 发布工作流程(. github/work flows/)
# chart.yaml 财务报告和已审计财务报表 container.yaml)通过可
# 再使用的.github/workflows/调用 v* 标签。verify-versions.yml
# ——当一个版本来源被遗忘时，要发布出门。 `uv` 打开 PATH 锁检查。

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

CHART="$ROOT/deploy/helm/sinopharm/Chart.yaml"
PYPROJECT="$ROOT/backend/pyproject.toml"
HARNESS_PYPROJECT="$ROOT/backend/packages/harness/pyproject.toml"
PACKAGE="$ROOT/frontend/package.json"
UV_LOCK="$ROOT/backend/uv.lock"

for f in "$CHART" "$PYPROJECT" "$HARNESS_PYPROJECT" "$PACKAGE" "$UV_LOCK"; do
  if [ ! -f "$f" ]; then
    echo "::error::missing version file: $f" >&2
    exit 1
  fi
done

CHART_VERSION=$(awk '/^version:/ {print $2; exit}' "$CHART")
APP_VERSION=$(awk '/^appVersion:/ {gsub(/"/, ""); print $2; exit}' "$CHART")
PY_VERSION=$(awk -F'"' '/^version[[:space:]]*=/ {print $2; exit}' "$PYPROJECT")
HARNESS_VERSION=$(awk -F'"' '/^version[[:space:]]*=/ {print $2; exit}' "$HARNESS_PYPROJECT")
JS_VERSION=$(grep -m1 '"version"' "$PACKAGE" | awk -F'"' '{print $4}')
PY_NAME=$(awk -F'"' '/^name[[:space:]]*=/ {print $2; exit}' "$PYPROJECT")
LOCK_VERSION=$(awk -v name="$PY_NAME" '
  /^\[\[package\]\]/ { root = 0 }
  $0 == "name = \"" name "\"" { root = 1 }
  root && /^version = / { gsub(/"/, "", $3); print $3; exit }
' "$UV_LOCK")
# 仅显示以下 `uv lock --check` 是通过或失败锁的部位。
[ -n "$LOCK_VERSION" ] || LOCK_VERSION="(root entry not found; 'uv lock --check' is authoritative)"

printf 'Chart.yaml version:     %s\n' "$CHART_VERSION"
printf 'Chart.yaml appVersion:  %s\n' "$APP_VERSION"
printf 'backend/pyproject.toml: %s\n' "$PY_VERSION"
printf 'harness/pyproject.toml: %s\n' "$HARNESS_VERSION"
printf 'frontend/package.json:  %s\n' "$JS_VERSION"
printf 'backend/uv.lock:        %s\n' "$LOCK_VERSION"

# 错配 < name > < react > < expected >: 打
# 印 a GitHub 动作注释， 当动作不同时返回 1, 当相等时返回 0。
mismatch() {
  if [ "$2" != "$3" ]; then
    echo "::error::$1 is '$2' but expected '$3'." >&2
    return 1
  fi
  return 0
}

EXPECTED="${1:-}"
status=0

if [ -n "$EXPECTED" ]; then
  printf 'Expected:               %s (from tag v%s)\n\n' "$EXPECTED" "$EXPECTED"
  mismatch "Chart.yaml version"     "$CHART_VERSION" "$EXPECTED" || status=1
  mismatch "Chart.yaml appVersion"  "$APP_VERSION"   "$EXPECTED" || status=1
  mismatch "backend/pyproject.toml" "$PY_VERSION"    "$EXPECTED" || status=1
  mismatch "backend/packages/harness/pyproject.toml" "$HARNESS_VERSION" "$EXPECTED" || status=1
  mismatch "frontend/package.json"  "$JS_VERSION"    "$EXPECTED" || status=1
else
  echo
  mismatch "Chart.yaml appVersion"  "$APP_VERSION"  "$CHART_VERSION" || status=1
  mismatch "backend/pyproject.toml" "$PY_VERSION"   "$CHART_VERSION" || status=1
  mismatch "backend/packages/harness/pyproject.toml" "$HARNESS_VERSION" "$CHART_VERSION" || status=1
  mismatch "frontend/package.json"  "$JS_VERSION"   "$CHART_VERSION" || status=1
fi

# 后端/ uv.lock 记录了 uv's PEP 中根包版本 440
# 个形式 (2.1.0-rc0 被存储为 2.1.0rc0), 所以让
# uv 判断它是否仍然匹配 pyproject.toml 而不是重新执行
# 正常化。 一个 stale 锁通过上面的检查， 然后在图表和其他图像已
# 经发布之后， 后端的图像 `uv sync --locked` 失败。
if ! command -v uv >/dev/null 2>&1; then
  echo "::error::uv is required to check backend/uv.lock; install it from https://docs.astral.sh/uv/." >&2
  status=1
elif ! lock_output=$(cd "$ROOT/backend" && uv lock --check 2>&1); then
  printf '%s\n' "$lock_output" >&2
  echo "::error::'uv lock --check' failed on backend/uv.lock (output above); if the lock is stale, run scripts/bump_version.sh." >&2
  status=1
fi

if [ "$status" -ne 0 ]; then
  if [ -n "$EXPECTED" ]; then
    echo "Tip: run scripts/bump_version.sh $EXPECTED to align all sources." >&2
  else
    echo "Tip: run scripts/bump_version.sh <version> to align all sources." >&2
  fi
  exit 1
fi

echo "OK — all version sources agree on ${CHART_VERSION}."
