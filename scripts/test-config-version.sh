#!/usr/bin/env bash
# 运行配置升级集成套件而无需继承主机uv镜像。
# 这是一个选择入选测试命令。正常的uv和
# 配置升级调用会保持操作员所配置的包索引。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# uv的额外索引优先于默认索引，在选择公共的PyPI
# 之前，既清除当前环境拼写，又清除已贬值的环境拼写。
unset UV_INDEX UV_EXTRA_INDEX_URL UV_INDEX_URL
export UV_DEFAULT_INDEX=https://pypi.org/simple

cd "$REPO_ROOT/backend"
exec uv run --locked pytest -q tests/test_config_version.py "$@"
