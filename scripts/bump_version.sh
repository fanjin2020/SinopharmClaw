#!/usr/bin/env bash
# 将工程版本跳出锁定步骤的每个版本源。
#
# 用法 :
#   脚本/ bump_version.sh "版"# e.g. 脚本/ bump_version.sh 2.2.0
#
# Updates:
#   后端/ pyproject.toml (版本=".")后端/包装/harness/
#   pyproject.toml (鹿流-harness版本=".")后端/
#   uv.lock (root + habel package版本，通过
#   `uv lock` )前端/ package.json ("版本":".") 部署
#   /helm/鹿流/ Chart.yaml (版本:+ appVersion:)
#
# 需要 `uv` 在 PATH:后端/ uv.lock 也将根包版本钉入，而
# lint CI 运行 `uv lock --check`,所以锁必须随源而移动。
#
# 这样做 NOT 编辑 CHANGELOG.md 或创建/推出一克标记——保存这些手册。
# 运行后，承诺并标记 v <version> 以触发发布工作流程 container.yaml
# + chart.yaml ),该出入口在脚本上/ verify_versions.sh.

set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "Usage: $0 <version>   (e.g. $0 2.2.0)" >&2
  exit 1
fi

VERSION="${1#v}"  # 如果错误通过， 容忍领先的"v"(tag形式)

if ! printf '%s' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+([0-9A-Za-z.+-]+)?$'; then
  echo "error: '$VERSION' is not a valid SemVer (expected X.Y.Z[, -prerelease])" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYPROJECT="$ROOT/backend/pyproject.toml"
HARNESS_PYPROJECT="$ROOT/backend/packages/harness/pyproject.toml"
PACKAGE="$ROOT/frontend/package.json"
CHART="$ROOT/deploy/helm/sinopharm/Chart.yaml"

for f in "$PYPROJECT" "$HARNESS_PYPROJECT" "$PACKAGE" "$CHART"; do
  if [ ! -f "$f" ]; then
    echo "error: expected version file not found: $f" >&2
    exit 1
  fi
done

# 后端/ uv.lock 记录了根包的版本以及(uv 使预放程序正常化，所
# 以 `2.1.0-rc0` 被保存为 `2.1.0rc0`。 留下它不是化
# 妆品漂移: `uv lock --check` 在 lint CI 上失
# 败， `uv sync --locked` 拒绝树—— 因此， 释放步骤将
# 产生一个自有 CI 为红色的约定。 在这里刷新它，在编辑任何内容前失败。
# 而不是留下一棵被砍了半根的树
if ! command -v uv >/dev/null 2>&1; then
  echo "error: 'uv' is required to refresh backend/uv.lock in lockstep; install it from https://docs.astral.sh/uv/ and re-run" >&2
  exit 1
fi

python3 - "$PYPROJECT" "$HARNESS_PYPROJECT" "$PACKAGE" "$CHART" "$VERSION" <<'PY'
import re
import sys

pyproject, harness, package, chart, version = sys.argv[1:6]

# backend/pyproject.toml and backend/packages/harness/pyproject.toml —
# version = "..." (sinopharm-harness is a workspace member; `uv lock` below
# moves its backend/uv.lock entry in lockstep)
for path in (pyproject, harness):
    with open(path) as f:
        src = f.read()
    new = re.sub(r'(?m)^version\s*=\s*".*?"', f'version = "{version}"', src, count=1)
    if new == src:
        sys.exit(f"error: no top-level 'version' field in {path}")
    with open(path, "w") as f:
        f.write(new)

# frontend/package.json — "version": "..." (preserve indentation; minimal diff)
with open(package) as f:
    src = f.read()
new = re.sub(
    r'(?m)^(\s*)"version"\s*:\s*".*?"',
    lambda m: f'{m.group(1)}"version": "{version}"',
    src,
    count=1,
)
if new == src:
    sys.exit(f'error: no top-level "version" field in {package}')
with open(package, "w") as f:
    f.write(new)

# deploy/helm/sinopharm/Chart.yaml — version: X.Y.Z and appVersion: "X.Y.Z"
with open(chart) as f:
    src = f.read()
new = re.sub(r'(?m)^version:\s*\S+', f'version: {version}', src, count=1)
new = re.sub(r'(?m)^appVersion:\s*".*?"', f'appVersion: "{version}"', new, count=1)
if new == src:
    sys.exit(f"error: could not find version/appVersion in {chart}")
with open(chart, "w") as f:
    f.write(new)
PY

if ! (cd "$ROOT/backend" && uv lock); then
  echo "error: 'uv lock' failed; backend/uv.lock still pins the previous version. Fix the resolution error and re-run, or revert the version edits above." >&2
  exit 1
fi

echo "Bumped version to $VERSION in:"
echo "  backend/pyproject.toml"
echo "  backend/packages/harness/pyproject.toml"
echo "  backend/uv.lock"
echo "  frontend/package.json"
echo "  deploy/helm/sinopharm/Chart.yaml (version + appVersion)"
echo

if ! bash "$ROOT/scripts/verify_versions.sh" "$VERSION"; then
  echo "error: post-bump verification failed." >&2
  exit 1
fi

echo
echo "Next steps:"
echo "  1. Update CHANGELOG.md"
echo "  2. git add -A && git commit -m \"release: v$VERSION\""
echo "  3. git tag v$VERSION && git push origin v$VERSION"
