"""部署清单是访问上限。没有清单时，数据库还可以使用按应用审批的独立授权。"""

import os
from urllib.parse import urlsplit

from app.data_targets import normalize_host, target_policy
from app.gateway.applications.contracts import EXTERNAL_DATABASES
from app.gateway.auth_disabled import is_explicit_production_environment


def check_target(aid, cfg, *, database_grant=False):
    host = cfg.get("host")
    port = cfg.get("port")
    # 数据库配置中即使同时存在 URL，也必须核对驱动实际使用的主机和端口。
    online = bool(cfg.get("url")) and cfg.get("kind") != "database" and cfg.get("connection") not in EXTERNAL_DATABASES
    if online:
        url = urlsplit(cfg["url"])
        if url.scheme != "https" or url.username is not None or url.password is not None or url.port == 0:
            raise ValueError("在线来源必须使用 HTTPS，凭据单独配置")
        host, port = url.hostname, url.port or 443
    if not host or not port:
        raise ValueError("未配置目标地址")
    raw = os.getenv("SC_DATA_TARGETS", "")
    production = is_explicit_production_environment()
    # 测试环境也默认按应用授权，只有显式启用的本地联调才允许省略清单。
    if not raw and not production and os.getenv("SC_ALLOW_DEV_TARGETS") == "1":
        return
    try:
        allowed = {(normalize_host(host), port)} if not raw and database_grant and not online else target_policy(raw).get(aid, set())
        if type(port) is not int or (normalize_host(host), port) not in allowed:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("该应用未获准连接此服务器和端口，请联系部署管理员") from None
    # 独立驱动自行配置证书校验。历史连接需明确启用 TLS，HTTPS 由上面的协议检查负责。
    driver_tls = cfg.get("connection") in EXTERNAL_DATABASES and "tls" not in cfg
    if production and not online and not driver_tls and cfg.get("tls") is not True:
        raise ValueError("生产数据库连接必须校验证书并加密传输")
    if production and cfg.get("connection") == "dameng" and (os.getenv("SC_DM_TLS_VERIFIED") != "1" or not os.getenv("SC_DM_SSL_PATH", "").strip()):
        raise ValueError("请先由部署管理员验收达梦客户端证书与加密通道")
