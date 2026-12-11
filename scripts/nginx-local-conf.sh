#!/usr/bin/env bash
#
# nginx-local-conf.sh — 为本地(非 Docker) 运行打印 nginx 配置路径。
#
# docker/nginx/nginx.local.conf listens on loopback only, matching the Docker
# 堆栈默认值 BIND_HOST。 当 BIND_HOST 命
# 名另一个地址时， 将一个副本在临时/ 下复制， 并按该路径
# 打印， 因此本地运行符合与 Docker 堆栈相同的选择入内
# 值。 网关和前端停留在回回路上: nginx 是唯一的入口。
#
# 用法: NGINX_CONF ="(bash. /scripts/nginx-local-conf.sh )".

set -e

REPO_ROOT="$(builtin cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd -P)"
SOURCE_CONF="$REPO_ROOT/docker/nginx/nginx.local.conf"
RENDERED_CONF="$REPO_ROOT/temp/nginx.local.conf"

bind_host="${BIND_HOST:-127.0.0.1}"
if [ "$bind_host" = "127.0.0.1" ]; then
    # 丢掉为更早 BIND_HOST 提供的副本，这样其听行就不会被停留。
    rm -f "$RENDERED_CONF"
    printf '%s\n' "$SOURCE_CONF"
    exit 0
fi

# Dotted-quad IPv4,每分0-255个不带正0. nginx解决
# 了短指形式本身("0"绑定0.0.0.0,"1.2.3"绑定1.2.0.3).
is_ipv4() {
    local IFS=. octet
    local -a octets
    case "$1" in ''|*[!0-9.]*|.*|*.|*..*) return 1 ;; esac
    read -r -a octets <<< "$1"
    [ "${#octets[@]}" -eq 4 ] || return 1
    for octet in "${octets[@]}"; do
        case "$octet" in 0|[1-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-5]) ;; *) return 1 ;; esac
    done
}

# IPv6 字节:最多有8个 1-4 位数的六进制组， 最多一个"::
# ", 以及一个可选的后缀点- quad, 计为两个组。 无区索引 :
# nginx 拒绝在听取中“%eth0”。
is_ipv6() {
    local addr="$1" groups=0 group rest
    case "$addr" in *:*) ;; *) return 1 ;; esac
    case "$addr" in *[!0-9A-Fa-f:.]*|*:::*|*::*::*) return 1 ;; esac
    case "$addr" in :[!:]*|*[!:]:) return 1 ;; esac
    if [ "${addr%.*}" != "$addr" ]; then
        is_ipv4 "${addr##*:}" || return 1
        addr="${addr%:*}:0:0"
    fi
    rest="$addr:"
    while [ -n "$rest" ]; do
        group="${rest%%:*}"
        rest="${rest#*:}"
        case "$group" in
            '') ;;
            ?|??|???|????) case "$group" in *[!0-9A-Fa-f]*) return 1 ;; esac; groups=$((groups + 1)) ;;
            *) return 1 ;;
        esac
    done
    case "$addr" in
        *::*) [ "$groups" -le 7 ] ;;
        *) [ "$groups" -eq 8 ] ;;
    esac
}

# RFC )1123主机名:字母，数字和内连字符的点-相隔标
# 签，每个字符1-63个，共253个。 全数值为IPv4或无。
# 字符检查覆盖了整个值:在一行新行时，以下为停止。
is_hostname() {
    local IFS=. label
    local -a labels
    [ "${#1}" -le 253 ] || return 1
    case "$1" in ''|*[!A-Za-z0-9.-]*|.*|*.|*..*) return 1 ;; esac
    case "$1" in *[!0-9.]*) ;; *) return 1 ;; esac
    read -r -a labels <<< "$1"
    for label in "${labels[@]}"; do
        [ "${#label}" -le 63 ] || return 1
        case "$label" in -*|*-) return 1 ;; esac
    done
}

# 值被写入nginx的收听指令，所以它必须是完全一个
# 地址或主机名。括号只被接受在一个IPv6地址周围。
invalid_bind_host() {
    echo "BIND_HOST must be an IP address or hostname: ${BIND_HOST}" >&2
    exit 1
}
case "$bind_host" in
    \[*\]) bind_host="${bind_host#\[}"; bind_host="${bind_host%\]}"; is_ipv6 "$bind_host" || invalid_bind_host ;;
    *[][]*) invalid_bind_host ;;
    *:*) is_ipv6 "$bind_host" || invalid_bind_host ;;
    *) is_ipv4 "$bind_host" || is_hostname "$bind_host" || invalid_bind_host ;;
esac

case "$bind_host" in
    0.0.0.0) listen_lines='listen 2026;\nlisten [::]:2026;' ;;
    *:*) listen_lines="listen [$bind_host]:2026;" ;;
    *) listen_lines="listen $bind_host:2026;" ;;
esac

# awk -v expands the \n separator; BSD awk rejects a literal newline there.
mkdir -p "$REPO_ROOT/temp"
awk -v listen_lines="$listen_lines" '
    /^[[:space:]]*listen 127\.0\.0\.1:2026;[[:space:]]*$/ {
        match($0, /^[[:space:]]*/)
        indent = substr($0, 1, RLENGTH)
        n = split(listen_lines, lines, "\n")
        for (i = 1; i <= n; i++) print indent lines[i]
        replaced++
        next
    }
    /^[[:space:]]*listen \[::1\]:2026;[[:space:]]*$/ { next }
    { print }
    END { if (replaced != 1) exit 1 }
' "$SOURCE_CONF" > "$RENDERED_CONF.tmp" || {
    rm -f "$RENDERED_CONF.tmp"
    echo "Could not find the loopback listen directive in $SOURCE_CONF" >&2
    exit 1
}
mv "$RENDERED_CONF.tmp" "$RENDERED_CONF"
printf '%s\n' "$RENDERED_CONF"
