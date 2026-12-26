"""供发布检查和网关共用的生产策略。只读取配置，不连接服务、不记录密钥值。"""

from collections.abc import Mapping

UNVERIFIED = "SINOPHARM_ALLOW_UNVERIFIED_GITHUB_WEBHOOKS"
INSECURE_COOKIE = "SINOPHARM_AUTH_ALLOW_INSECURE_PERSISTENT_COOKIE"
LEGACY_ENV_PREFIX = "DEER_FLOW_"
_TRUE = frozenset({"1", "yes", "true", "on"})
_FALSE = frozenset({"", "0", "no", "false", "off"})


def normalized(env: Mapping, key: str) -> str:
    return str(env.get(key) or "").strip().lower()


def production(env: Mapping) -> bool:
    return normalized(env, "SC_PRODUCTION") in _TRUE or any(normalized(env, key) in {"prod", "production"} for key in ("ENVIRONMENT", "SINOPHARM_ENV"))


def development_exception(env: Mapping, key: str) -> bool:
    return not production(env) and normalized(env, key) in _TRUE


def violations(env: Mapping, *, multi_instance: bool = False) -> list[str]:
    errors = []
    # 旧变量被忽略会使部署悄悄改用默认值，启动前应明确提示迁移。
    legacy_keys = sorted(key for key in env if key.startswith(LEGACY_ENV_PREFIX))
    if legacy_keys:
        errors.append("请将环境变量前缀更换为 SINOPHARM_ 并从当前进程移除旧变量：" + "、".join(legacy_keys))
    if normalized(env, "SC_PRODUCTION") not in _TRUE | _FALSE:
        errors.append("SC_PRODUCTION 的开关值无效")
    if not production(env):
        return errors
    if normalized(env, "SINOPHARM_AUTH_DISABLED") not in _FALSE:
        errors.append("生产环境禁止关闭身份验证")
    for key in (UNVERIFIED, INSECURE_COOKIE):
        if normalized(env, key) not in _FALSE:
            errors.append(f"生产环境禁止开启 {key}")
    if multi_instance or normalized(env, "SINOPHARM_MULTI_INSTANCE") not in _FALSE:
        if not str(env.get("AUTH_JWT_SECRET") or "").strip():
            errors.append("多实例生产网关必须显式配置共享的 AUTH_JWT_SECRET")
    return errors
