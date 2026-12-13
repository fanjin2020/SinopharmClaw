"""数据出口策略由部署方维护，不允许前台表单自行扩大范围。"""

import json
import os
from urllib.parse import urlsplit


def check_target(aid, cfg):
    host = cfg.get("host")
    port = cfg.get("port")
    if cfg.get("url"):
        url = urlsplit(cfg["url"])
        host, port = url.hostname, url.port or 443
    if not host or not port:
        raise ValueError("未配置目标地址")
    raw = os.getenv("SC_DATA_TARGETS", "")
    production = os.getenv("SC_PRODUCTION") == "1"
    if not raw and not production:
        return
    try:
        policy = json.loads(raw)
        targets = policy.get(aid, [])
        if not isinstance(targets, list) or f"{host.lower()}:{port}" not in targets:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("该应用未获准连接此服务器和端口，请联系部署管理员") from None
    if production and cfg.get("tls") is False:
        raise ValueError("生产数据库连接必须校验证书并加密传输")
    if production and cfg.get("connection") == "dameng" and os.getenv("SC_DM_TLS_VERIFIED") != "1":
        raise ValueError("请先由部署管理员验收达梦客户端证书与加密通道")
