#!/bin/sh
# 阶段 Sinopharm 沙箱 lark-cli 运行时从官方
# 发布二进制的布局。 运行在图像 BUILD 时间(网络可用)。
#
# 用法: LARK_CLI_VERSION =v1.0.65( build-runtime.sh /opt/lark-cli
#
# Produces:
#   <dest> /bin/lark-cli 拱发射装置(uname-m)
#   <dest>/linux-amd64/lark-cli
#   <dest>/linux-arm64/lark-cli
#   <dest> /.sinopharm-lark-cli-runtime.json {"版本":" vX.Y.Z "}
#
# 布局与网关写入器 _write_lark_cli_sandbox_launcher 一致，并符合
# _validate_lark_cli_sandbox_runtime 要求的沙箱 PATH 契约。
# unchanged.
set -eu

DEST="${1:?destination directory required}"
VERSION="${LARK_CLI_VERSION:?LARK_CLI_VERSION required}"
REPO="larksuite/cli"
ARCHES="amd64 arm64"

# 将正版化为正版V标签和赤版。
case "$VERSION" in
  v*) TAG="$VERSION" ;;
  *)  TAG="v$VERSION" ;;
esac
BARE="${TAG#v}"

BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "Downloading lark-cli ${TAG} release checksums..."
curl -fsSL "${BASE_URL}/checksums.txt" -o "${WORK}/checksums.txt"

mkdir -p "${DEST}/bin"

for arch in $ARCHES; do
  asset="lark-cli-${BARE}-linux-${arch}.tar.gz"
  echo "Downloading ${asset}..."
  curl -fsSL "${BASE_URL}/${asset}" -o "${WORK}/${asset}"

  expected="$(awk -v f="${asset}" '$2 == f || $2 == "*"f {print $1}' "${WORK}/checksums.txt" | head -n1)"
  if [ -z "$expected" ]; then
    echo "ERROR: no checksum for ${asset} in checksums.txt" >&2
    exit 1
  fi
  actual="$(sha256sum "${WORK}/${asset}" | awk '{print $1}')"
  if [ "$expected" != "$actual" ]; then
    echo "ERROR: checksum mismatch for ${asset} (expected ${expected}, got ${actual})" >&2
    exit 1
  fi

  mkdir -p "${DEST}/linux-${arch}"
  # 从归档中取出只可执行的单个 lark- cli。
  tar -xzf "${WORK}/${asset}" -C "${WORK}"
  found="$(find "${WORK}" -type f -name lark-cli ! -path "${DEST}/*" | head -n1)"
  if [ -z "$found" ]; then
    echo "ERROR: lark-cli executable not found in ${asset}" >&2
    exit 1
  fi
  install -m 0755 "$found" "${DEST}/linux-${arch}/lark-cli"
  rm -f "$found"
done

# 发射装置与发射装置相同
# LARK_CLI_SANDBOX_LAUNCHER_SCRIPT in
# 后端/包装/冷却/干燥/综合/
# lark_cli.py (单位测试表明两者从未漂移)。
cat > "${DEST}/bin/lark-cli" <<'LAUNCHER'
#!/bin/sh
set -eu
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "Unsupported sandbox architecture: $(uname -m)" >&2; exit 126 ;;
esac
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$script_dir/../linux-$arch/lark-cli" "$@"
LAUNCHER
chmod 0755 "${DEST}/bin/lark-cli"

printf '{\n  "version": "%s"\n}\n' "$TAG" > "${DEST}/.sinopharm-lark-cli-runtime.json"

echo "Staged lark-cli ${TAG} runtime at ${DEST}:"
ls -R "${DEST}"
