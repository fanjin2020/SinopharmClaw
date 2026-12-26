"""从标准输入校验合并后的 Compose JSON，报告违规项并保护配置值。"""

import json
import re
import sys
from pathlib import Path

# 直接运行脚本时也使用网关同一份标准库解析器，无需安装应用依赖。
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.data_targets import target_policy
from app.production_policy import LEGACY_ENV_PREFIX, violations


def _production_services(name, service, env):
    """只检查部署形态与密钥引用，不解析或打印实际凭据。"""
    if name in {"redis", "gateway"}:
        bound = service.get("secrets") or []
        if not any(
            isinstance(item, dict)
            and item.get("source") == "sc_redis_password"
            and item.get("target", "sc_redis_password")
            in {"sc_redis_password", "/run/secrets/sc_redis_password"}
            for item in bound
        ):
            yield name + " 未绑定 Redis 专用密钥文件"
    if name == "redis":
        command = str(service.get("command", ""))
        health = str((service.get("healthcheck") or {}).get("test", ""))
        if (
            "--aclfile" not in command
            or "/run/secrets/sc_redis_password" not in command
            or "--requirepass" in command
        ):
            yield "Redis 必须使用密钥文件生成访问规则"
        if (
            "REDISCLI_AUTH" not in health
            or "PONG" not in health
            or service.get("ports")
        ):
            yield "Redis 需要认证健康检查且不得发布主机端口"
    if name == "gateway":
        if (env.get("SC_DM_TLS_VERIFIED") == "1" or env.get("SC_DM_SSL_PATH")) and (
            env.get("SC_DM_TLS_VERIFIED") != "1"
            or env.get("SC_DM_SSL_PATH") != "/run/sc/dm-certs"
            or not _readonly_mount(service, "/run/sc/dm-certs")
        ):
            yield "达梦连接必须只读挂载已验收的客户端证书目录"
        entrypoint = str(service.get("entrypoint", ""))
        if (
            "/run/secrets/sc_redis_password" not in entrypoint
            or "SINOPHARM_STREAM_BRIDGE_REDIS_URL" not in entrypoint
        ):
            yield "生产网关必须通过密钥文件配置 Redis 连接"
        if env.get("SINOPHARM_STREAM_BRIDGE_REDIS_URL") != "redis://redis:6379/0":
            yield "生产组合必须使用内部缓存地址，凭据由启动脚本读取"
        # 网关自身按加载后的真实配置验证 PostgreSQL、事务和事件存储。部署侧补查副本声明。
        replicas = (service.get("deploy") or {}).get(
            "replicas", service.get("scale", 1)
        )
        try:
            multi = int(replicas) > 1
        except (TypeError, ValueError):
            yield "网关副本数无效"
        else:
            if multi and env.get("SINOPHARM_MULTI_INSTANCE") != "1":
                yield "多个网关副本必须声明 SINOPHARM_MULTI_INSTANCE=1"
    if name == "nginx":
        if not _readonly_mount(service, "/etc/nginx/sc-boundary/production.conf"):
            yield "生产代理未挂载只读入口限制规则"
    if name == "provisioner":
        if env.get("KUBECONFIG_PATH") != "/run/sc/kubeconfig" or not _readonly_mount(
            service, "/run/sc/kubeconfig"
        ):
            yield "沙箱调度器必须使用只读集群配置"


def _readonly_mount(service, target):
    return any(
        isinstance(v, dict)
        and v.get("type") == "bind"
        and v.get("target") == target
        and v.get("read_only") is True
        for v in service.get("volumes") or []
    )


def verify(config):
    services = config.get("services", {})
    errors = []
    if not ((config.get("secrets") or {}).get("sc_redis_password") or {}).get("file"):
        errors.append("缺少 Redis 密钥文件定义")
    for key in ("gateway", "frontend", "nginx", "redis"):
        if key not in services:
            errors.append(key + " 缺少必要服务")
    for name, service in services.items():
        refs = [service.get("image", "")]
        env = service.get("environment", {})
        if name == "provisioner":
            refs.append(env.get("SANDBOX_IMAGE", ""))
            # 运行时注入的辅助镜像也属于本次发布制品。
            refs.extend(
                env[name]
                for name in ("LARK_CLI_INIT_IMAGE", "LARK_CLI_BROKER_IMAGE")
                if env.get(name)
            )
        if any(
            not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", ref or "") for ref in refs
        ):
            errors.append(name + " 缺少不可变镜像摘要")
        if (
            service.get("build")
            or service.get("privileged")
            or any("docker.sock" in str(x) for x in service.get("volumes", []))
        ):
            errors.append(name + " 禁止构建、特权容器或宿主套接字")
        errors.extend(_production_services(name, service, env))
        if name in {"frontend", "gateway", "redis", "nginx", "provisioner"}:
            account = str(service.get("user", "")).split(":", 1)[0]
            if (
                not re.fullmatch("[1-9][0-9]*", account)
                or "ALL" not in (service.get("cap_drop") or [])
                or "no-new-privileges:true" not in (service.get("security_opt") or [])
            ):
                errors.append(
                    name + " 需要非 root 数字账号、移除额外能力并禁止获取新权限"
                )
        if name == "gateway":
            errors.extend(violations(env))
            if (
                str(env.get("GATEWAY_ENABLE_DOCS", "false")).lower() != "false"
                or env.get("SINOPHARM_AUTH_DISABLED") == "1"
                or env.get("SC_ALLOW_DEV_TARGETS") == "1"
            ):
                errors.append("生产网关禁止开启接口文档、关闭认证或放宽目标检查")
            if env.get("SC_PAYROLL_DATASET", "simulated") not in {
                "simulated",
                "official",
            }:
                errors.append("薪酬数据来源标识无效")
            try:
                if env.get("SC_PRODUCTION") != "1":
                    raise ValueError
                target_policy(env.get("SC_DATA_TARGETS", ""))
            except (ValueError, TypeError):
                errors.append("网关生产开关或数据连接目标配置错误")
        elif any(key.startswith(LEGACY_ENV_PREFIX) for key in env):
            errors.append(name + " 包含未迁移的环境变量，请使用 SINOPHARM_ 前缀")
    return errors


if __name__ == "__main__":
    try:
        project = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        sys.exit("生产组合渲染失败，未收到有效的 Compose JSON")
    if not isinstance(project, dict) or not isinstance(project.get("services"), dict):
        sys.exit("请提供完整的生产 Compose 配置")
    problems = verify(project)
    if problems:
        sys.exit("\n".join(problems))
    print("生产镜像与基础配置校验通过")
