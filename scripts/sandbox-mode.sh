#!/usr/bin/env bash
# 共享， 只读模式检测 Docker 脱壳和生产发射器。
# 调用者拥有配置路径分辨率。 只使用 Bash/awk: 只使
# 用 Docker 主机不需要 Python 或安装后端依赖。
set -e

config_file="$1"
if [ ! -f "$config_file" ]; then
    echo "local"
    exit 0
fi

# 保留现有的块映射取出，而不是一个通则 YAML 解析器。
# 在丢弃引用信息前， 识别空单行缩写: 引用的 "
# null " 和 "~" 是非空字符串。 URL 验证， 化
# 名， 多行缩写和可环境变长度仍然位于此轻量级探测器之外。
awk '
    function empty_scalar(value) {
        sub(/[[:space:]]+$/, "", value)
        return value == "" || value ~ /^#/ || value ~ /^(null|Null|NULL|~|""|\047\047)([[:space:]]+#.*)?$/
    }
    /^[[:space:]]*sandbox:[[:space:]]*$/ { in_sandbox=1; next }
    in_sandbox && /^[^[:space:]#]/ { in_sandbox=0 }
    in_sandbox && !seen_use && /^[[:space:]]*use:[[:space:]]*/ {
        sandbox_use=$0
        sub(/^[[:space:]]*use:[[:space:]]*/, "", sandbox_use)
        seen_use=1
    }
    in_sandbox && !seen_url && /^[[:space:]]*provisioner_url:[[:space:]]*/ {
        provisioner_url=$0
        sub(/^[[:space:]]*provisioner_url:[[:space:]]*/, "", provisioner_url)
        seen_url=1
    }
    END {
        if (index(sandbox_use, "sinopharm.sandbox.local:LocalSandboxProvider")) {
            print "local"
        } else if (index(sandbox_use, "sinopharm.community.aio_sandbox:AioSandboxProvider")) {
            print empty_scalar(provisioner_url) ? "aio" : "provisioner"
        } else {
            print "local"
        }
    }
' "$config_file"
