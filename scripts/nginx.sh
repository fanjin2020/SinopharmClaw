#!/usr/bin/env bash
#
# nginx.sh -在前地与本地的dev配置中单独开始nginx.
#
# 镜像脚本/ serve.sh 如何发射 nginx(
# 相同的前缀，配置，和预创建的目录)——保持两者同步。
#
# 用法:从任何地方出产nginx(或。 /scripts/nginx.sh ).

set -e

REPO_ROOT="$(builtin cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd -P)"
cd "$REPO_ROOT"

mkdir -p logs
mkdir -p temp/client_body_temp temp/proxy_temp temp/fastcgi_temp temp/uwsgi_temp temp/scgi_temp

NGINX_CONF="$(bash "$REPO_ROOT/scripts/nginx-local-conf.sh")"
exec nginx -g 'daemon off;' -c "$NGINX_CONF" -p "$REPO_ROOT"
