"""网关与发布检查共用的目标地址语法。仅规范化文本，不解析 DNS 或打开网络连接。"""

import json
import re
from ipaddress import IPv6Address


def normalize_host(host):
    if not isinstance(host, str) or not host or len(host) > 255:
        raise ValueError("目标主机无效")
    if ":" in host:
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if "%" in host:
            raise ValueError("不支持带网络接口标识的 IPv6 地址")
        return IPv6Address(host).compressed
    if not re.fullmatch(r"[A-Za-z0-9._-]+", host):
        raise ValueError("目标主机无效")
    return host.lower()


def parse_target(value):
    """端口必须单独给出，兼容历史未加方括号的 IPv6 清单。"""
    if not isinstance(value, str):
        raise ValueError("目标地址无效")
    host, _, port = value.rpartition(":")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("目标端口无效")
    return normalize_host(host), int(port)


def target_policy(raw):
    config = json.loads(raw)
    if not isinstance(config, dict) or any(not isinstance(items, list) for items in config.values()):
        raise ValueError("应用目标清单格式错误")
    return {aid: {parse_target(item) for item in items} for aid, items in config.items()}
