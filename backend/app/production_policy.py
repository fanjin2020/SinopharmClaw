"""供发布检查和网关共用的生产策略。只读取配置，不连接服务、不记录密钥值。"""

from collections.abc import Mapping

UNVERIFIED = "DEER_FLOW_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS"
INSECURE_COOKIE = "DEER_FLOW_AUTH_ALLOW_INSECURE_PERSISTENT_COOKIE"
_TRUE = frozenset({"1", "yes", "true", "on"})
_FALSE = frozenset({"", "0", "no", "false", "off"})


def normalized(env: Mapping, key: str) -> str:
    return str(env.get(key) or "").strip().lower()


def production(env: Mapping) -> bool:
    return normalized(env, "SC_PRODUCTION") in _TRUE or any(normalized(env, key) in {"prod", "production"} for key in ("ENVIRONMENT", "DEER_FLOW_ENV"))


def development_exception(env: Mapping, key: str) -> bool:
    return not production(env) and normalized(env, key) in _TRUE


def violations(env: Mapping, *, multi_instance: bool = False) -> list[str]:
    errors = []
    if normalized(env, "SC_PRODUCTION") not in _TRUE | _FALSE:
        errors.append("SC_PRODUCTION 的开关值无效")
    if not production(env):
        return errors
    if normalized(env, "DEER_FLOW_AUTH_DISABLED") not in _FALSE:
        errors.append("生产环境禁止关闭身份验证")
    for key in (UNVERIFIED, INSECURE_COOKIE):
        if normalized(env, key) not in _FALSE:
            errors.append(f"生产环境禁止开启 {key}")
    if multi_instance or normalized(env, "DEER_FLOW_MULTI_INSTANCE") not in _FALSE:
        if not str(env.get("AUTH_JWT_SECRET") or "").strip():
            errors.append("多实例生产网关必须显式配置共享的 AUTH_JWT_SECRET")
    return errors
